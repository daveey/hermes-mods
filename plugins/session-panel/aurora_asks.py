"""Zero-LLM direct Aurora Control Plane client and ask adapter for session-panel.

Reads active asks directly from Aurora CP (``/v1/state/sessions/{id}``,
``/v1/sessions/{id}/asks``, ``/v1/state``) and submits human decisions and
withdrawals directly to ``POST /v1/state/actions``.

Stdlib-only (optional YAML loader for ``config.yaml``) so both ``session-panel``
and ``orchestrator`` operate directly against Aurora Control Plane.
"""
from __future__ import annotations

from collections import OrderedDict
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

log = logging.getLogger('session-panel')

_AURORA_GUARD: Optional[dict[str, Any]] = None
_BRIEF_HELPER: Optional[dict[str, Any]] = None


def _load_helper_vars(path):
    """Load a sibling helper file and return its namespace without touching ``sys.argv``.

    ``runpy.run_path`` rewrites the process-global ``sys.argv[0]`` while the helper executes,
    which corrupts concurrent readers (gateway publication). importlib has no such side effect.
    The module is registered in ``sys.modules`` only while executing (dataclasses/typing look
    ``cls.__module__`` up there) under a unique name, so consumers keep isolated copies.
    """
    import importlib.util
    import os
    import sys
    import uuid

    path = os.fspath(path)
    name = "_hermes_helper_%s_%s" % (os.path.splitext(os.path.basename(path))[0], uuid.uuid4().hex)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load helper %s" % path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return vars(module)


def _aurora_guard() -> dict[str, Any]:
    global _AURORA_GUARD
    if _AURORA_GUARD is None:
        _AURORA_GUARD = _load_helper_vars(str(Path(__file__).resolve().parents[1] / 'aurora_cp.py'))
    return _AURORA_GUARD


def _brief_helper() -> dict[str, Any]:
    global _BRIEF_HELPER
    if _BRIEF_HELPER is None:
        _BRIEF_HELPER = _load_helper_vars(str(Path(__file__).resolve().with_name('brief.py')))
    return _BRIEF_HELPER

DEFAULT_CP_URL = _aurora_guard()['DEFAULT_CP_URL']
DEFAULT_TIMEOUT_S = 5.0
MISSING_SESSION_TTL_S = 45.0
MISSING_SESSION_MAX = 512
_ENV_FILE_CACHE = _aurora_guard()['_ENV_FILE_CACHE']
_MISSING_SESSION_LOCK = threading.Lock()
_MISSING_SESSION_CACHE: 'OrderedDict[tuple[str, str], float]' = OrderedDict()
_VALID_EFFECTS = frozenset({'approve', 'answer', 'revise', 'decline'})


def _is_session_not_found_404(exc: 'AuroraAsksError') -> bool:
    """Return True when a 404 specifically names a missing session (not an unmounted route or unsupported query)."""
    if exc.status != 404:
        return False
    detail = exc.detail
    if isinstance(detail, Mapping):
        err_code = str(detail.get('error') or detail.get('code') or '').strip().lower()
        if err_code == 'session_not_found':
            return True
        msg = str(detail.get('detail') or detail.get('message') or '').strip().lower()
    else:
        msg = str(detail or exc).strip().lower()
    if not msg or msg in ('not found', '404: not found'):
        return False
    return 'session' in msg and ('not found' in msg or 'session_not_found' in msg or 'unknown session' in msg)


def _missing_session_cached(base_url: str, session_id: str, *, now: Optional[float] = None) -> bool:
    key = (base_url.rstrip('/'), str(session_id).strip())
    ts_now = time.monotonic() if now is None else now
    with _MISSING_SESSION_LOCK:
        exp = _MISSING_SESSION_CACHE.get(key)
        if exp is None:
            return False
        if ts_now >= exp:
            _MISSING_SESSION_CACHE.pop(key, None)
            return False
        return True


def _record_missing_session(base_url: str, session_id: str, *, now: Optional[float] = None) -> None:
    sid = str(session_id).strip()
    if not sid:
        return
    key = (base_url.rstrip('/'), sid)
    exp = (time.monotonic() if now is None else now) + MISSING_SESSION_TTL_S
    with _MISSING_SESSION_LOCK:
        _MISSING_SESSION_CACHE[key] = exp
        _MISSING_SESSION_CACHE.move_to_end(key)
        while len(_MISSING_SESSION_CACHE) > MISSING_SESSION_MAX:
            _MISSING_SESSION_CACHE.popitem(last=False)


def invalidate_missing_session_cache(base_url: Optional[str] = None, session_id: Optional[str] = None) -> None:
    """Invalidate cached 404 session entries on writes."""
    with _MISSING_SESSION_LOCK:
        if base_url is None and session_id is None:
            _MISSING_SESSION_CACHE.clear()
            return
        norm_base = base_url.rstrip('/') if base_url else None
        norm_sid = str(session_id).strip() if session_id else None
        if norm_base and norm_sid:
            _MISSING_SESSION_CACHE.pop((norm_base, norm_sid), None)
            return
        for k in list(_MISSING_SESSION_CACHE.keys()):
            if (norm_base is None or k[0] == norm_base) and (norm_sid is None or k[1] == norm_sid):
                _MISSING_SESSION_CACHE.pop(k, None)


class AuroraAsksError(RuntimeError):
    """Raised when an Aurora Control Plane HTTP call fails."""

    def __init__(self, status: Optional[int], message: str, *, detail: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.detail = detail

    @property
    def status_code(self) -> Optional[int]:
        return self.status


def _hermes_home(home: Optional[Path] = None, env: Optional[Mapping[str, str]] = None) -> Path:
    if home is not None:
        return Path(home)
    src = os.environ if env is None else env
    raw = src.get('HERMES_HOME')
    if raw:
        return Path(raw)
    return Path.home() / '.hermes'


def _load_aurora_env_file(home: Optional[Path] = None, env: Optional[Mapping[str, str]] = None) -> dict[str, str]:
    """Read Aurora CP env file if present (cached by mtime), including parent home for named profiles."""
    h = _hermes_home(home, env)
    candidates = [h]
    if h.parent.name == 'profiles':
        candidates.append(h.parent.parent)
    merged: dict[str, str] = {}
    guard = _aurora_guard()
    # Parent home defaults first, profile-local overrides second.
    for root_dir in reversed(candidates):
        merged.update(guard['read_root_env'](root_dir, env=env, include_dot_env=False))
    return merged


def _env_lookup(
    keys: tuple[str, ...],
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> str:
    src = os.environ if env is None else env
    for k in keys:
        val = src.get(k)
        if val is not None and str(val).strip() != '':
            return str(val).strip()
    if env is None:
        file_env = _load_aurora_env_file(home=home)
        for k in keys:
            val = file_env.get(k)
            if val is not None and str(val).strip() != '':
                return str(val).strip()
    return ''


def is_aurora_primary(
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> bool:
    """Return True when ``HERMES_AURORA_PRIMARY=1`` selects Aurora as primary."""
    truthy = _aurora_guard()['TRUTHY']
    src = os.environ if env is None else env
    raw = src.get('HERMES_AURORA_PRIMARY')
    if raw is not None and str(raw).strip() != '':
        return str(raw).strip().lower() in truthy
    if env is not None:
        return False
    file_env = _load_aurora_env_file(home=home)
    raw_file = str(file_env.get('HERMES_AURORA_PRIMARY') or '').strip().lower()
    return raw_file in truthy


def is_aurora_cp_configured(
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> bool:
    """Return True when Aurora CP is explicitly configured via env or aurora-cp.env."""
    if is_aurora_primary(env=env, home=home):
        return True
    guard = _aurora_guard()
    url = _env_lookup(guard['URL_KEYS'], env=env, home=home)
    if url:
        return True
    tok = _env_lookup(guard['TOKEN_KEYS'], env=env, home=home)
    return bool(tok)


def is_configured(
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> bool:
    """Alias for ``is_aurora_cp_configured`` used by sibling dashboard plugins."""
    return is_aurora_cp_configured(env=env, home=home)


def control_plane_url(
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> str:
    """Resolve Aurora Control Plane base URL."""
    guard = _aurora_guard()
    url = _env_lookup(guard['URL_KEYS'], env=env, home=home) or guard['DEFAULT_CP_URL']
    return url.rstrip('/')


def control_plane_token(
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> Optional[str]:
    """Resolve optional Bearer token for Aurora Control Plane calls."""
    tok = _env_lookup(_aurora_guard()['TOKEN_KEYS'], env=env, home=home)
    return tok or None


def _normalize_choice(raw: Any, index: int) -> Optional[dict[str, Any]]:
    if isinstance(raw, str):
        label = raw.strip()
        if not label:
            return None
        return {'id': f'choice_{index}', 'label': label, 'effect': 'answer'}
    if not isinstance(raw, dict):
        return None
    cid = str(raw.get('id') or raw.get('choice_id') or raw.get('value') or f'choice_{index}').strip()
    label = str(raw.get('label') or raw.get('name') or raw.get('text') or cid).strip()
    if not cid or not label:
        return None
    raw_effect = str(raw.get('effect') or '').strip().lower()
    effect = raw_effect if raw_effect in _VALID_EFFECTS else 'answer'
    out: dict[str, Any] = {'id': cid, 'label': label, 'effect': effect}
    val = str(raw.get('value') or '').strip()
    if val:
        out['value'] = val
    consequence = str(raw.get('consequence') or '').strip()
    explain = str(raw.get('explain') or raw.get('detail') or consequence).strip()
    if consequence:
        out['consequence'] = consequence
    elif 'hasExplicitConsequence' in raw:
        out['consequence'] = ''
    if explain:
        out['explain'] = explain
    cost_estimate = str(raw.get('cost_estimate') or '').strip()
    if cost_estimate:
        out['cost_estimate'] = cost_estimate
    reason = str(raw.get('reason') or '').strip()
    if reason:
        out['reason'] = reason
    action = str(raw.get('choice_action') or raw.get('action') or '').strip()
    if action:
        out['action'] = action
        out['choice_action'] = action
    if raw.get('recommended') is True:
        out['recommended'] = True
    if 'hasExplicitConsequence' in raw:
        out['hasExplicitConsequence'] = bool(raw['hasExplicitConsequence'])
    return out


def normalize_choices(raw_choices: Any) -> list[dict[str, Any]]:
    if isinstance(raw_choices, str):
        try:
            raw_choices = json.loads(raw_choices)
        except ValueError:
            return []
    if not isinstance(raw_choices, list):
        return []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_choices):
        norm = _normalize_choice(item, idx)
        if norm is not None:
            out.append(norm)
    return out


def _first_nonempty_str(*values: Any) -> str:
    for val in values:
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ''


def _working_session_fields(
    ask: Mapping[str, Any],
    card: Optional[Mapping[str, Any]] = None,
) -> tuple[str, str, str]:
    """Extract ``(worker_session_id, wip_branch, wip_commit_sha)`` from an ask and optional card."""
    card_map = card if isinstance(card, Mapping) else {}
    meta = card_map.get('metadata') if isinstance(card_map.get('metadata'), Mapping) else {}
    hr = meta.get('human_request') if isinstance(meta.get('human_request'), Mapping) else {}
    ask_ctx = ask.get('context') if isinstance(ask.get('context'), Mapping) else {}
    card_ctx = card_map.get('context') if isinstance(card_map.get('context'), Mapping) else {}
    hr_ctx = hr.get('context') if isinstance(hr.get('context'), Mapping) else {}

    worker_session_id = _first_nonempty_str(
        ask.get('worker_session_id'),
        card_map.get('worker_session_id'),
        ask_ctx.get('worker_session_id'),
        card_ctx.get('worker_session_id'),
        meta.get('worker_session_id'),
        hr.get('worker_session_id'),
        hr_ctx.get('worker_session_id'),
    )
    wip_branch = _first_nonempty_str(
        ask.get('wip_branch'),
        ask_ctx.get('wip_branch'),
        meta.get('wip_branch'),
        card_map.get('wip_branch'),
        card_ctx.get('wip_branch'),
        hr.get('wip_branch'),
        hr_ctx.get('wip_branch'),
    )
    wip_commit_sha = _first_nonempty_str(
        ask.get('wip_commit_sha'),
        ask_ctx.get('wip_commit_sha'),
        meta.get('wip_commit_sha'),
        card_map.get('wip_commit_sha'),
        card_ctx.get('wip_commit_sha'),
        hr.get('wip_commit_sha'),
        hr_ctx.get('wip_commit_sha'),
    )
    return worker_session_id, wip_branch, wip_commit_sha


def _synthesize_structured_scope_markdown(
    *,
    situation: str = '',
    tried: str = '',
    why_human: str = '',
    what_changes: str = '',
    why_extend_over_alternatives: str = '',
    if_skipped: str = '',
    worker_session_id: str = '',
    wip_branch: str = '',
    wip_commit_sha: str = '',
    fallback_body: str = '',
) -> str:
    """Render a crisp, scannable markdown brief via shared brief.render_structured_brief_markdown."""
    render_structured_brief_markdown = _brief_helper()['render_structured_brief_markdown']
    return render_structured_brief_markdown(
        situation=situation,
        tried=tried,
        why_human=why_human,
        what_changes=what_changes,
        why_extend_over_alternatives=why_extend_over_alternatives,
        if_skipped=if_skipped,
        worker_session_id=worker_session_id,
        wip_branch=wip_branch,
        wip_commit_sha=wip_commit_sha,
        fallback_body=fallback_body,
    )


def _apply_working_session(target: dict[str, Any], card: Optional[Mapping[str, Any]]) -> None:
    ws_id, wip_branch, wip_sha = _working_session_fields(target, card)
    if ws_id:
        target['worker_session_id'] = ws_id
        avail = list(target.get('available_actions') or [])
        if 'open_working_session' not in avail:
            avail.append('open_working_session')
        target['available_actions'] = avail
    if wip_branch:
        target['wip_branch'] = wip_branch
    if wip_sha:
        target['wip_commit_sha'] = wip_sha


def _extract_asks_from_state(payload: Any, session_id: str) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, dict[str, Any]]]:
    """Extract normalized raw asks, counts, and cards-by-id from a CP response."""
    if not isinstance(payload, dict):
        return [], {'needs_you': 0}, {}
    cards_raw = payload.get('cards') if isinstance(payload.get('cards'), list) else []
    cards_by_id = {str(c['id']): c for c in cards_raw if isinstance(c, dict) and c.get('id')}

    asks_raw = payload.get('asks')
    if not isinstance(asks_raw, list):
        asks_raw = payload.get('items') if isinstance(payload.get('items'), list) else []

    asks: list[dict[str, Any]] = []
    seen_card_ids: set[str] = set()
    for item in asks_raw:
        if not isinstance(item, dict):
            continue
        if str(item.get('state') or 'open').strip().lower() not in ('open', 'needs_context'):
            continue
        ask_dict = dict(item)
        ask_dict.setdefault('session_id', session_id)
        ask_dict['choices'] = normalize_choices(ask_dict.get('choices'))
        cid = str(ask_dict.get('card_id') or '').strip()
        _apply_working_session(ask_dict, cards_by_id.get(cid) if cid else None)
        if cid:
            seen_card_ids.add(cid)
        asks.append(ask_dict)

    for cid, card in cards_by_id.items():
        if cid in seen_card_ids:
            continue
        cp_bucket = card.get('panel_bucket')
        if isinstance(cp_bucket, str) and cp_bucket:
            is_red = cp_bucket == 'needs_you'
        else:
            holds = card.get('holds')
            active_holds = [
                h for h in holds
                if isinstance(h, Mapping) and str(h.get('state') or 'active').strip().lower() == 'active'
            ] if isinstance(holds, list) else []
            status = str(card.get('status') or '').strip().lower()
            is_red = (
                status == 'blocked' and any(str(h.get('clear_authority') or '').strip().lower() == 'human' for h in active_holds)
                if active_holds
                else bool(card.get('red')) or (status == 'blocked' and str(card.get('block_kind') or '').strip().lower() in ('human', 'needs_input'))
            )
        if not is_red:
            continue
        question = card.get('blocking_question') or card.get('last_error') or card.get('title') or f'Card {cid} requires human action'
        synth: dict[str, Any] = {
            'id': f'card:{cid}',
            'session_id': str(card.get('owning_session_id') or session_id),
            'card_id': cid,
            'title': card.get('title') or question,
            'question': question,
            'choices': normalize_choices(card.get('blocking_choices')),
            'state': 'open',
            'available_actions': list(card.get('available_actions') or ['answer', 'release', 'archive']),
            'created_at': card.get('blocked_at') or card.get('updated_at'),
        }
        _apply_working_session(synth, card)
        asks.append(synth)

    header = payload.get('header') if isinstance(payload.get('header'), dict) else {}
    counts = dict(header['counts']) if isinstance(header.get('counts'), dict) else {}
    counts.setdefault('needs_you', len(asks))
    return asks, counts, cards_by_id


def _normalize_peek_messages(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        role = str(item.get('role') or '').strip()
        content = str(item.get('content') or '').strip()
        if not role and not content:
            continue
        created_at = item.get('created_at') if item.get('created_at') is not None else item.get('timestamp')
        out.append({
            'role': role or 'assistant',
            'content': content,
            'created_at': created_at,
        })
    return out


_WORKING_SESSION_FOOTER_RE = re.compile(r'\n{1,3}\*\*Working session\*\*\s*\n\s*`?[a-zA-Z0-9_:-]+`?\s*$', re.I)
_BOILERPLATE_ASK_RE = re.compile(
    r'^(?:'
    r'hold\s*\([^)]+\)\s*requires human action'
    r'|required human step to unblock waiting work'
    r'|complete this hands-on step so the worker can resume'
    r'|needs your short direction or override to unblock waiting work'
    r'|recommended (?:default )?(?:option|action) to unblock waiting work'
    r'|recommended action proposed by hermes'
    r'|worker validated preconditions before escalating to you'
    r'|card\s+\S+\s+requires human action'
    r'|circuit\s+breaker\s+tripped\b[\s\S]*?(?:only\s+you\s+can|review\s+(?:prior\s+runs|thread|card\s+state)|approve\s+a\s+(?:budget|token))\b[\s\S]*'
    r'|only\s+(?:you|a\s+human(?:\s+actor)?|david|the\s+owner)\s+can\s+(?:(?:extend|raise|bump)\s+(?:caps|max_runs|max_comments|budget|tokens)|clear\s+(?:a\s+)?[^\n]*?(?:circuit[- ]breaker|hold)|override\s+caps)[^\n]*'
    r'|card\s+(?:exhausted\s+automatic\s+retries|reached\s+max\s+(?:runs|comments|budget|tokens))[^\n]*'
    r'|deadline\s+elapsed\s+\d+/\d+\s+consecutive\s+times[^\n]*'
    r')\.?$',
    re.I,
)
_STANDALONE_MIXED_SHA_RE = re.compile(
    r'(?<![0-9A-Za-z_-])(?=[0-9a-fA-F]{16,40}(?![0-9A-Za-z_-]))(?=[0-9a-fA-F]*[0-9])(?=[0-9a-fA-F]*[a-fA-F])([0-9a-fA-F]{16,40})(?![0-9A-Za-z_-])'
)
_NOISY_RUN_PREFIX_RE = re.compile(r'(?:^|(?<=:\s))NOT\s+COMPLETE;\s*NO\s+HOST\s+RECOVERY\s+EXECUTED\.?\s*', re.I)
_GENERIC_CB_PROMPT_RE = re.compile(r'^circuit\s+breaker\s+tripped:\s*card\s+reached\s+max\b[^\n]*\boverride\b[^\n]*$', re.I)
_RUNS_LINE_RE = re.compile(r'^(?:[-*•]\s*)?Runs\s+\d+/\d+\b', re.I)
_EXTEND_LABEL_RE = re.compile(r'\b(?:extend\s+caps|raise\s+(?:caps|max_runs|max_comments|budget))\b', re.I)
_TRIED_PREFIX_RE = re.compile(r'^(?:What\s+Hermes\s+(?:already\s+)?tried|Tried):\s*([^\n]+)(?:\n+([\s\S]*))?$', re.I)
_STEP_BULLET_RE = re.compile(r'^\s*(?:\d+[.)]\s+|[-*•]\s+)')
_HANDSON_ASK_KINDS = frozenset({'physical_step', 'user_terminal'})
_HANDSON_HOLD_KINDS = frozenset({'human_physical_step', 'capability_tcc', 'auth_revoked'})
_ATTENTION_PASSTHROUGH_KEYS = (
    'category',
    'archetype_label',
    'ask_source',
    'origin',
    'impact',
    'is_extension_recommended',
    'command',
    'step_instructions',
    'step_list',
    'action_question',
)


def _derive_ask_source(ask: Mapping[str, Any], ctx_obj: Mapping[str, Any]) -> str:
    """Classify who produced an Attention Inbox ask: ``vetter``, ``system``, or ``worker``."""
    explicit = _str(ask.get('ask_source') or ctx_obj.get('ask_source') or '').strip().lower()
    if explicit in ('vetter', 'system', 'worker'):
        return explicit

    ask_id = _str(ask.get('ask_id') or ask.get('id') or '').strip()
    ask_kind = _str(ask.get('ask_kind') or '').strip().lower()
    esc_cat = _str(ctx_obj.get('escalation_category') or '').strip().lower()
    if (
        _str(ctx_obj.get('vetter_rationale') or '').strip()
        or esc_cat in ('vetter_fallback', 'vetter_recalled', 'loop_escalation', 'spend_over_threshold')
    ):
        return 'vetter'

    card_obj = ask.get('card') if isinstance(ask.get('card'), Mapping) else {}
    holds = card_obj.get('active_holds') or card_obj.get('holds') or ask.get('active_holds') or []
    hold_creators = [
        _str(h.get('created_by') or '').strip().lower()
        for h in holds
        if isinstance(h, Mapping) and h.get('created_by')
    ]
    if any(c.startswith(('vetter', 'system:vetter')) for c in hold_creators):
        return 'vetter'

    if (
        bool(ctx_obj.get('materialized'))
        or ask_kind == 'turn_failed'
        or ask_id.startswith(('turn_failed:', 'stuck:'))
        or any(c.startswith(('system:', 'control-plane:')) for c in hold_creators)
    ):
        return 'system'

    return 'worker'


def _str(val: Any) -> str:
    return val if isinstance(val, str) else ('' if val is None else str(val))


def _first_line(val: Any) -> str:
    for line in _str(val).splitlines():
        s = line.strip()
        if s:
            return s
    return ''


def _clean_ask_text(val: Any) -> str:
    s = _str(val).replace('\r\n', '\n')
    s = _WORKING_SESSION_FOOTER_RE.sub('', s)
    s = re.sub(r'\*\*([^*\n]+)\*\*', r'\1', s)
    s = re.sub(r'^\s*Situation:\s*', '', s, flags=re.I)
    s = _NOISY_RUN_PREFIX_RE.sub('', s)
    if s:
        parts = re.split(r'(https?://\S+)', s, flags=re.I)
        s = ''.join(p if i % 2 else _STANDALONE_MIXED_SHA_RE.sub(lambda m: m.group(1)[:8], p) for i, p in enumerate(parts))
    return s.strip()


def _is_boilerplate_ask_text(val: Any, title: str = '') -> bool:
    s = _clean_ask_text(val)
    if not s or _BOILERPLATE_ASK_RE.match(s):
        return True
    t = _clean_ask_text(title)
    return bool(t and s.lower() == t.lower())


def _non_boilerplate_ask_text(val: Any, title: str = '') -> str:
    s = _clean_ask_text(val)
    return '' if _is_boilerplate_ask_text(s, title) else s


def _is_extension_choice_item(c: Any) -> bool:
    if not isinstance(c, Mapping):
        return False
    act = _str(c.get('action') or c.get('choice_action')).strip().lower()
    if act in ('retry', 'raise_caps'):
        return True
    cid = _str(c.get('id') or c.get('choice_id') or c.get('value')).strip().lower()
    return cid in ('retry', 'extend', 'extend_caps', 'raise_caps', 'bump_caps') or bool(_EXTEND_LABEL_RE.search(_str(c.get('label'))))


def _default_choice_consequence(cid: str, label: str, action: str) -> str:
    act, cid_l, lbl_l = action.strip().lower(), cid.strip().lower(), label.strip().lower()
    if act == 'raise_caps' or (act == 'retry' and 'extend caps' in lbl_l) or cid_l in ('extend', 'extend_caps'):
        return 'Raises card caps and immediately queues a new worker run.'
    if act == 'retry' or cid_l == 'retry':
        return 'Raises card caps and immediately queues a new worker run.' if 'extend caps' in lbl_l else 'Clears the hold and immediately queues a fresh retry run.'
    if act == 'release' or cid_l in ('release', 'release_guidance'):
        return 'Unblocks the card so you can steer scope or add guidance first.'
    if act == 'archive' or cid_l == 'archive':
        return 'Stops work and archives this card without running again.'
    return ''


def _split_tried(text: Any) -> tuple[str, str]:
    raw = _clean_ask_text(text)
    m = _TRIED_PREFIX_RE.match(raw) if raw else None
    return (_str(m.group(1)).strip(), _str(m.group(2) or '').strip()) if m else ('', raw)


def _summarize_peek_assistant(peek_messages: Any) -> str:
    if not isinstance(peek_messages, list):
        return ''
    for m in reversed(peek_messages):
        if not isinstance(m, Mapping) or _str(m.get('role')).lower() != 'assistant':
            continue
        content = _clean_ask_text(m.get('content') if m.get('content') is not None else m.get('text'))
        if not content or content.startswith('[tool_calls]'):
            continue
        paras = [p.strip() for p in re.split(r'\n{2,}', content) if p.strip()]
        first_para = paras[0] if paras else content
        return f'{first_para[:257].rstrip()}…' if len(first_para) > 260 else first_para
    return ''


def _can_passthrough_normalized_ask(ask: Mapping[str, Any]) -> bool:
    if ask.get('attention_normalized') is not True:
        return False
    if not all(k in ask for k in ('category', 'archetype_label', 'origin', 'impact', 'step_list', 'if_skipped')):
        return False
    title = _str(ask.get('title')).strip()
    sit = ask.get('situation')
    if not isinstance(sit, str) or not sit.strip() or '**Working session**' in sit:
        return False
    rec = ask.get('recommendation')
    if not isinstance(rec, Mapping):
        return False
    rec_lbl, rec_why = _str(rec.get('label')).strip(), _str(rec.get('why')).strip()
    if not rec_lbl or not rec_why or _is_boilerplate_ask_text(rec_why, title) or (title and rec_lbl.lower() == title.lower()):
        return False
    choices = ask.get('choices')
    return isinstance(choices, list) and all(
        isinstance(c, Mapping) and 'consequence' in c and 'hasExplicitConsequence' in c for c in choices
    )


def normalize_attention_ask(ask: Mapping[str, Any]) -> dict[str, Any]:
    """Canonicalize an Aurora human ask / card hold for the Unified Attention Inbox and Session Panel."""
    raw_ask_id = _str(ask.get('ask_id') if ask.get('ask_id') is not None else ask.get('id')).strip()
    card_id = _str(ask.get('card_id') or (raw_ask_id[5:] if raw_ask_id.startswith('card:') else '')).strip() or None
    ask_id = raw_ask_id if raw_ask_id and not raw_ask_id.startswith('card:') else None

    if _can_passthrough_normalized_ask(ask):
        rec = dict(ask['recommendation'])
        rec.setdefault('id', _str(rec.get('choice_id') or 'approve').strip() or 'approve')
        rec.setdefault('choice_id', None)
        out_fast = dict(ask)
        out_fast.update({'ask_id': ask_id, 'card_id': card_id, 'recommendation': rec})
        return out_fast

    owner = ask.get('owner') if isinstance(ask.get('owner'), Mapping) else {}
    session_id = _str(ask.get('session_id') or owner.get('storedSessionId') or '').strip()
    hold_obj = ask.get('hold') if isinstance(ask.get('hold'), Mapping) else {}
    ctx_obj = ask.get('context') if isinstance(ask.get('context'), Mapping) else {}
    ask_kind = _str(ask.get('ask_kind') or ask.get('kind') or '').strip().lower()
    hold_kind = _str(ask.get('hold_kind') or hold_obj.get('kind') or ask.get('reason_kind') or '').strip().lower()
    interaction = _str(ask.get('interaction') or '').strip().lower()
    is_handson = (
        ask_kind in _HANDSON_ASK_KINDS
        or hold_kind in _HANDSON_HOLD_KINDS
        or ask_kind in _HANDSON_HOLD_KINDS
        or interaction in ('physical', 'credential')
    )
    category = 'handson' if is_handson else 'decisions'

    if is_handson:
        archetype_label = (
            'Auth / Credential' if 'auth_revoked' in (hold_kind, ask_kind)
            else 'System Permission' if 'capability_tcc' in (hold_kind, ask_kind)
            else 'Hands-On Step'
        )
    elif ask_kind == 'pr_approval':
        archetype_label = 'PR Approval'
    elif ask_kind == 'stuck_card':
        archetype_label = 'Stuck Card'
    elif ask_kind == 'turn_failed':
        archetype_label = 'Turn Failed'
    elif card_id and not ask_id:
        archetype_label = 'Card Hold'
    else:
        archetype_label = _str(ask.get('type_label')).strip() or 'Decision'

    aliases = ask.get('aliases') if isinstance(ask.get('aliases'), list) else []
    alias_board = aliases[0].get('board') if aliases and isinstance(aliases[0], Mapping) else ''
    lane = _str(ask.get('lane') or ask.get('repo') or ask.get('board') or alias_board or 'default').strip() or 'default'
    origin = f'{lane} · {card_id}' if card_id else (_str(ask.get('session_title')).strip() or session_id or lane)

    try:
        unblocks_count = int(ask.get('unblocks_count') if ask.get('unblocks_count') is not None else (ask.get('unblocksCount') or 0))
    except (TypeError, ValueError):
        unblocks_count = 0
    impact = (
        f"Unblocks {unblocks_count} card{'' if unblocks_count == 1 else 's'}" if unblocks_count > 0
        else 'Ready to merge' if ask_kind == 'pr_approval'
        else 'Waiting on you'
    )

    title = _clean_ask_text(ask.get('title') or _first_line(ask.get('question')) or (f'Card {card_id}' if card_id else 'Needs your decision'))
    question = _clean_ask_text(ask.get('question') or '')
    up_rec = ask.get('recommendation') if isinstance(ask.get('recommendation'), Mapping) else {}
    raw_choices = ask.get('choices') if isinstance(ask.get('choices'), list) else []
    explicit_rec_cid = _str(ask.get('recommended_choice_id') or ctx_obj.get('recommended_choice_id') or '').strip()
    up_rec_cid = _str(up_rec.get('choice_id') or up_rec.get('id') or '').strip()
    has_explicit_choice_flag = any(
        isinstance(c, Mapping) and (c.get('recommended') is True or '(recommended)' in _str(c.get('label')).lower())
        for c in raw_choices
    )

    what_changes = _non_boilerplate_ask_text(ask.get('what_changes') or ctx_obj.get('what_changes') or up_rec.get('what_changes'), title)
    why_extend = _non_boilerplate_ask_text(
        ask.get('why_extend_over_alternatives') or ctx_obj.get('why_extend_over_alternatives') or up_rec.get('why_extend_over_alternatives'),
        title,
    )
    why_tried, why_rest = _split_tried(ask.get('why_human') or '')
    rec_tried, rec_rest = _split_tried(
        ask.get('recommendation_why')
        or ask.get('recommendation_reason')
        or ctx_obj.get('recommendation_reason')
        or ctx_obj.get('reason')
        or up_rec.get('why')
        or up_rec.get('reason')
        or ''
    )
    rec_only_reason = '' if _is_boilerplate_ask_text(rec_rest, title) else rec_rest
    has_justification_for_extend = bool(what_changes or why_extend or rec_only_reason or explicit_rec_cid or has_explicit_choice_flag)

    def _find_release_choice(items: list[Any]) -> Optional[Mapping[str, Any]]:
        return next(
            (
                c for c in items
                if isinstance(c, Mapping)
                and (
                    _str(c.get('id') or c.get('choice_id')).strip().lower() in ('release', 'release_guidance')
                    or _str(c.get('action') or c.get('choice_action')).strip().lower() == 'release'
                )
            ),
            None,
        )

    if explicit_rec_cid:
        effective_rec_cid = explicit_rec_cid
    elif has_explicit_choice_flag or not up_rec_cid:
        effective_rec_cid = ''
    else:
        up_match = next((c for c in raw_choices if isinstance(c, Mapping) and _str(c.get('id') or c.get('choice_id')).strip() == up_rec_cid), None)
        if up_match and _is_extension_choice_item(up_match) and not has_justification_for_extend:
            rel = _find_release_choice(raw_choices)
            effective_rec_cid = _str(rel.get('id') or rel.get('choice_id')).strip() if rel else up_rec_cid
        else:
            effective_rec_cid = up_rec_cid

    choices: list[dict[str, Any]] = []
    for c in raw_choices:
        if not isinstance(c, Mapping):
            continue
        cid = _str(c.get('id') or c.get('choice_id')).strip()
        if not cid:
            continue
        label = _str(c.get('label') or c.get('name') or c.get('title') or cid).strip() or cid
        action = _str(c.get('action') or c.get('choice_action') or '').strip()
        exp_cons = _clean_ask_text(c.get('consequence') or c.get('description') or c.get('explain') or c.get('detail') or '')
        consequence = exp_cons or _default_choice_consequence(cid, label, action)
        raw_reason = _clean_ask_text(c.get('reason') or '')
        is_rec = bool(
            c.get('recommended')
            or '(recommended)' in label.lower()
            or (effective_rec_cid and (cid == effective_rec_cid or _str(c.get('value')).strip() == effective_rec_cid))
        )
        choices.append({
            'id': cid,
            'choice_id': cid,
            'label': label,
            'consequence': consequence,
            'hasExplicitConsequence': bool(exp_cons),
            'cost_estimate': _str(c.get('cost_estimate') or '').strip(),
            'reason': raw_reason if raw_reason and raw_reason.lower() != consequence.lower() else '',
            'action': action,
            'effect': _str(c.get('effect') or '').strip(),
            'recommended': is_rec,
        })

    scope = ask.get('scope') if isinstance(ask.get('scope'), Mapping) else {}
    sit_raw = _clean_ask_text(ask.get('situation') or scope.get('markdown') or question or title or 'Worker needs your input to continue.')
    sit_tried, sit_rest = _split_tried(sit_raw)
    situation = sit_rest or sit_raw
    extracted_runs_tried = ''
    exp_tried = _clean_ask_text(ask.get('tried') or '')
    if not exp_tried and '\n' in situation:
        sit_lines = [ln.strip() for ln in situation.splitlines() if ln.strip()]
        run_lines = [ln for ln in sit_lines if _RUNS_LINE_RE.match(ln)]
        other_lines = [ln for ln in sit_lines if not _RUNS_LINE_RE.match(ln)]
        if run_lines and other_lines:
            extracted_runs_tried = '\n'.join(re.sub(r'^(?:[-*•]\s*)', '', ln) for ln in run_lines)
            situation = '\n'.join(re.sub(r'^(?:[-*•]\s*)', '', ln) for ln in other_lines)

    tried_cand = (
        _non_boilerplate_ask_text(exp_tried, title)
        or extracted_runs_tried
        or rec_tried
        or why_tried
        or sit_tried
        or _summarize_peek_assistant(ask.get('peek_messages'))
    )
    tried = '' if _is_boilerplate_ask_text(tried_cand, title) else tried_cand

    def _norm_cmp(line: Any) -> str:
        return re.sub(r'\s+', ' ', re.sub(r'^\s*(?:[-*•]|\d+[.)])\s*', '', _clean_ask_text(line))).strip().lower()

    known_brief_lines = {n for ln in (*situation.splitlines(), *tried.splitlines()) for n in [_norm_cmp(ln)] if n}
    deduped_q_lines = [
        s for ln in question.splitlines()
        for s in [ln.strip()]
        if s
        for norm in [_norm_cmp(s)]
        if norm and norm not in known_brief_lines and not any(len(k) >= 24 and (k in norm or norm in k) for k in known_brief_lines)
    ]
    deduped_question = '\n'.join(deduped_q_lines).strip()

    unblock_eff = _non_boilerplate_ask_text(ask.get('unblock_effect'), title)
    why_cand = (
        why_extend
        or rec_only_reason
        or ('' if _is_boilerplate_ask_text(why_rest, title) else why_rest)
        or unblock_eff
        or (
            _first_line(deduped_question)
            if not _is_boilerplate_ask_text(deduped_question, title) and not _GENERIC_CB_PROMPT_RE.match(deduped_question)
            else ''
        )
        or ('' if _is_boilerplate_ask_text(situation, title) else _first_line(situation))
        or (_first_line(tried) if tried else '')
    )

    picked = next((c for c in choices if c['recommended']), None)
    if picked is None and choices:
        picked = (
            (_find_release_choice(choices) or choices[0])
            if (_is_extension_choice_item(choices[0]) and not has_justification_for_extend)
            else choices[0]
        )

    if picked is not None:
        picked_is_ext = _is_extension_choice_item(picked)
        if picked_is_ext:
            fb_why = (
                why_extend
                or rec_only_reason
                or (
                    'No explanation was provided for why extending beats releasing with guidance or archiving — check What Hermes Already Tried before restarting.'
                    if not has_justification_for_extend
                    else _non_boilerplate_ask_text(picked.get('reason'), title) or picked['consequence'] or why_cand
                )
            )
        elif not has_justification_for_extend and any(_is_extension_choice_item(c) for c in choices) and not rec_only_reason:
            fb_why = 'No change since the last run was recorded — steer with guidance rather than restarting against the same state.'
        else:
            fb_why = (
                rec_only_reason
                or _non_boilerplate_ask_text(picked.get('reason'), title)
                or picked['consequence']
                or why_cand
                or 'Recommended option to unblock waiting work.'
            )
        use_up = bool(up_rec and (not effective_rec_cid or _str(up_rec.get('choice_id') or up_rec.get('id') or '').strip() == picked['id']))
        src_rec = up_rec if use_up else {}
        r_id = _str(src_rec.get('id') or src_rec.get('choice_id') or picked['id']).strip() or picked['id']
        r_cid = _str(src_rec.get('choice_id') or src_rec.get('id') or picked['id']).strip() or r_id
        r_lbl = _str(src_rec.get('label') or picked['label']).strip() or picked['label']
        r_why_raw = _str(src_rec.get('why') or src_rec.get('reason') or fb_why).strip() or fb_why
        r_why = fb_why if _is_boilerplate_ask_text(r_why_raw, title) else r_why_raw
        if picked_is_ext and why_extend:
            r_why = why_extend
        recommendation: dict[str, Any] = {
            'id': r_id,
            'choice_id': r_cid,
            'action': _str(src_rec.get('action') or picked['action']).strip(),
            'label': r_lbl,
            'why': r_why,
        }
    elif is_handson:
        raw_lbl = _clean_ask_text(up_rec.get('label') or ask.get('unblock_effect') or ask.get('action_label') or '')
        concise_lbl = raw_lbl if raw_lbl and raw_lbl.lower() != title.lower() and len(raw_lbl) <= 64 else 'Mark step done & unblock'
        up_why = _non_boilerplate_ask_text(up_rec.get('why') or up_rec.get('reason'), title)
        recommendation = {
            'id': _str(up_rec.get('choice_id') or up_rec.get('id') or 'release').strip() or 'release',
            'choice_id': _str(up_rec.get('choice_id') or '').strip() or None,
            'action': 'release',
            'label': concise_lbl,
            'why': up_why or why_cand or 'Complete this hands-on step so the worker can resume.',
        }
    else:
        up_cid = _str(up_rec.get('choice_id') or '').strip() or None
        up_lbl = _clean_ask_text(up_rec.get('label') or '')
        concise_unblock = unblock_eff if unblock_eff and len(unblock_eff) <= 64 else ''
        eff_lbl = up_lbl if (up_lbl and up_lbl.lower() != title.lower() and len(up_lbl) <= 64) else concise_unblock
        up_why = _non_boilerplate_ask_text(up_rec.get('why') or up_rec.get('reason'), title)
        if up_cid or eff_lbl:
            default_act = 'release' if (card_id and ask_kind == 'approval') else 'answer'
            recommendation = {
                'id': _str(up_cid or up_rec.get('id') or 'approve').strip() or 'approve',
                'choice_id': up_cid,
                'action': _str(up_rec.get('action') or default_act).strip() or default_act,
                'label': eff_lbl or 'Approve & unblock',
                'why': up_why or why_cand or 'Unblocks the waiting worker so execution can resume.',
            }
        else:
            recommendation = {
                'id': 'open_nuance',
                'choice_id': None,
                'action': 'open_nuance',
                'label': 'Reply with guidance',
                'why': up_why or why_cand or 'Needs your short direction or override to unblock waiting work.',
            }

    command = _str(ask.get('command') or ask.get('step_command') or ctx_obj.get('command') or '').strip()
    raw_steps_arr: list[Any] = next(
        (cand for cand in (ask.get('steps'), ctx_obj.get('steps'), ask.get('user_steps'), ctx_obj.get('user_steps')) if isinstance(cand, list) and cand),
        [],
    )
    explicit_steps = [
        cleaned
        for s in raw_steps_arr
        for cleaned in [
            _STEP_BULLET_RE.sub(
                '',
                _clean_ask_text(s if isinstance(s, str) else (s.get('text') or s.get('step') or s.get('label') or '' if isinstance(s, Mapping) else '')),
            ).strip()
        ]
        if cleaned
    ]
    explicit_instr = _clean_ask_text(ask.get('instructions') or ctx_obj.get('instructions') or ask.get('action') or '')
    is_generic_cb_prompt = len(choices) >= 2 and bool(_GENERIC_CB_PROMPT_RE.match(deduped_question))
    q_distinct = bool(
        deduped_question
        and not is_generic_cb_prompt
        and not _is_boilerplate_ask_text(deduped_question, title)
        and deduped_question.lower() != title.lower()
        and deduped_question.lower() != situation.lower()
        and deduped_question.lower() not in situation.lower()
    )
    step_instructions = (
        explicit_instr
        or ('\n'.join(f'{i + 1}. {s}' for i, s in enumerate(explicit_steps)) if explicit_steps else '')
        or (deduped_question if is_handson and deduped_question else '')
    )
    action_question = deduped_question if (not step_instructions and q_distinct) else ''
    is_extension_recommended = bool(
        picked is not None
        and _is_extension_choice_item(picked)
        and _str(recommendation.get('choice_id') or recommendation.get('id') or '').strip() == picked['id']
    )
    numbered_src = step_instructions or action_question
    parsed_steps: list[str] = []
    if not explicit_steps and numbered_src:
        lines = [ln.strip() for ln in numbered_src.splitlines() if ln.strip()]
        if len(lines) >= 2 and all(_STEP_BULLET_RE.match(ln) for ln in lines):
            parsed_steps = [s for ln in lines for s in [_STEP_BULLET_RE.sub('', ln).strip()] if s]
    step_list = explicit_steps if explicit_steps else parsed_steps
    if_skipped = _clean_ask_text(ask.get('if_skipped') or ask.get('archive_effect') or 'Card remains parked waiting on your input.')

    ask_source = _derive_ask_source(ask, ctx_obj)

    out = dict(ask)
    out.update({
        'attention_normalized': True,
        'ask_id': ask_id,
        'card_id': card_id,
        'category': category,
        'archetype_label': archetype_label,
        'ask_source': ask_source,
        'origin': origin,
        'impact': impact,
        'unblocks_count': unblocks_count,
        'title': title,
        'question': question,
        'choices': choices,
        'recommendation': recommendation,
        'is_extension_recommended': is_extension_recommended,
        'what_changes': what_changes,
        'why_extend_over_alternatives': why_extend,
        'command': command,
        'step_instructions': step_instructions,
        'step_list': step_list,
        'action_question': action_question,
        'situation': situation,
        'tried': tried,
        'if_skipped': if_skipped,
    })
    return out


def _derive_panel_recommendation(
    ask: Mapping[str, Any],
    *,
    choices: list[dict[str, Any]],
    structural_fields: Mapping[str, Any],
    raw_ctx: Any,
    recommendation_reason: Optional[str],
    card_id: Optional[str],
    title: str,
    question: str,
) -> dict[str, Any]:
    if _can_passthrough_normalized_ask(ask):
        rec = ask['recommendation']
        cid = _str(rec.get('choice_id')).strip() or None
        act = _str(rec.get('action')).strip()
        if not act:
            if cid:
                hit = next((c for c in choices if c['id'] == cid), None)
                act = _str((hit or {}).get('choice_action') or (hit or {}).get('action') or 'decide').strip() or 'decide'
            else:
                act = 'release' if card_id else 'answer'
        out_rec: dict[str, Any] = {
            'choice_id': cid,
            'label': _str(rec.get('label')).strip(),
            'why': _str(rec.get('why')).strip(),
            'action': act,
        }
        for ext_key in ('what_changes', 'why_extend_over_alternatives'):
            val = _str(ask.get(ext_key) or structural_fields.get(ext_key) or rec.get(ext_key)).strip()
            if val:
                out_rec[ext_key] = val
        return out_rec
    merged: dict[str, Any] = {
        **ask,
        **structural_fields,
        'card_id': card_id,
        'title': title,
        'question': question,
        'choices': choices,
    }
    if isinstance(raw_ctx, Mapping) and 'context' not in merged:
        merged['context'] = dict(raw_ctx)
    if recommendation_reason:
        merged['recommendation_reason'] = recommendation_reason
    merged.pop('attention_normalized', None)
    norm = normalize_attention_ask(merged)
    rec = norm['recommendation']
    cid = rec.get('choice_id')
    act = _str(rec.get('action')).strip()
    if not act:
        if cid:
            hit = next((c for c in choices if c['id'] == cid), None)
            act = _str((hit or {}).get('choice_action') or (hit or {}).get('action') or 'decide').strip() or 'decide'
        else:
            act = 'release' if card_id else 'answer'
    out_rec = {
        'choice_id': cid,
        'label': rec['label'],
        'why': rec['why'],
        'action': act,
    }
    if norm.get('what_changes'):
        out_rec['what_changes'] = norm['what_changes']
    if norm.get('why_extend_over_alternatives'):
        out_rec['why_extend_over_alternatives'] = norm['why_extend_over_alternatives']
    return out_rec


def to_panel_request(
    ask: Mapping[str, Any],
    *,
    session_id: Optional[str] = None,
    card: Optional[Mapping[str, Any]] = None,
    profile: str = 'default',
    gateway: Optional[str] = None,
) -> dict[str, Any]:
    """Convert an Aurora CP ask object into the canonical request dict consumed by model.py & orchestrator."""
    raw_id = str(ask.get('id') or ask.get('ask_id') or ask.get('requestId') or '').strip()
    card_id = str(ask.get('card_id') or (card.get('id') if isinstance(card, Mapping) else '') or '').strip() or None
    is_synth_card = bool(card_id and (not raw_id or raw_id == f'card:{card_id}'))
    ask_id: Optional[str] = None if is_synth_card else (raw_id or None)
    request_id = raw_id or (f'card:{card_id}' if card_id else '')

    resolved_session = str(ask.get('session_id') or session_id or '').strip()
    card_dict = dict(card) if isinstance(card, Mapping) else {}
    question = str(ask.get('question') or '').strip()
    explicit_ask_title = str(ask.get('title') or '').strip()
    raw_title = explicit_ask_title or str(card_dict.get('title') or '').strip()
    if not raw_title and question:
        raw_title = question.splitlines()[0].strip()
    title = raw_title or (f'Card {card_id}' if card_id else 'Needs your decision')

    meta = card_dict.get('metadata') if isinstance(card_dict.get('metadata'), Mapping) else {}
    hr = meta.get('human_request') if isinstance(meta.get('human_request'), Mapping) else {}

    structural_fields: dict[str, Any] = {}
    raw_ctx = ask.get('context') if isinstance(ask.get('context'), Mapping) else hr.get('context')
    for k in (
        'ask_kind',
        'situation',
        'tried',
        'why_human',
        'if_skipped',
        'recommended_choice_id',
        'what_changes',
        'why_extend_over_alternatives',
        'unblock_effect',
        'archive_effect',
    ):
        raw_val = ask.get(k) if ask.get(k) is not None else hr.get(k)
        if raw_val is None and isinstance(raw_ctx, Mapping):
            raw_val = raw_ctx.get(k)
        if isinstance(raw_val, str) and raw_val.strip():
            structural_fields[k] = raw_val.strip()
    if isinstance(raw_ctx, Mapping) and raw_ctx:
        structural_fields['context'] = dict(raw_ctx)

    worker_session_id, wip_branch, wip_commit_sha = _working_session_fields(ask, card_dict)
    if worker_session_id:
        structural_fields['worker_session_id'] = worker_session_id
    if wip_branch:
        structural_fields['wip_branch'] = wip_branch
    if wip_commit_sha:
        structural_fields['wip_commit_sha'] = wip_commit_sha

    raw_rr = (
        ask.get('recommendation_reason')
        or (raw_ctx.get('recommendation_reason') if isinstance(raw_ctx, Mapping) else None)
        or hr.get('recommendation_reason')
    )
    recommendation_reason = str(raw_rr).strip() if isinstance(raw_rr, str) and raw_rr.strip() else None

    peek_session_id = worker_session_id or resolved_session or None
    peek_messages = _normalize_peek_messages(ask.get('peek_messages'))
    try:
        unblocks_count = max(0, int(ask.get('unblocks_count') or card_dict.get('unblocks_count') or 0))
    except (TypeError, ValueError):
        unblocks_count = 0
    raw_stitle = ask.get('session_title')
    session_title = str(raw_stitle).strip() if isinstance(raw_stitle, str) and raw_stitle.strip() else None
    raw_scwd = ask.get('session_cwd')
    session_cwd = str(raw_scwd).strip() if isinstance(raw_scwd, str) and raw_scwd.strip() else None

    raw_scope = ask.get('scope')
    if isinstance(raw_scope, Mapping):
        explicit_scope_md = str(raw_scope.get('markdown') or '').strip()
    else:
        explicit_scope_md = str(ask.get('scope_markdown') or '').strip()

    fallback_scope_md = ''
    if not explicit_scope_md and meta:
        cb = meta.get('circuit_breaker')
        hr_scope = str(hr.get('scope') or '').strip()
        if isinstance(cb, Mapping) and isinstance(cb.get('digest'), list) and cb['digest']:
            lines = [str(line).strip() for line in cb['digest'] if str(line).strip()]
            if lines:
                fallback_scope_md = '\n'.join(f'- {line}' for line in lines)
        if not fallback_scope_md:
            if question and question != title:
                fallback_scope_md = question
            elif hr_scope:
                fallback_scope_md = hr_scope

    has_rich_brief_fields = bool(
        any(structural_fields.get(k) for k in ('situation', 'tried', 'why_human', 'if_skipped'))
        or wip_branch
        or worker_session_id
    )
    if explicit_scope_md:
        scope_md = explicit_scope_md
    elif has_rich_brief_fields:
        has_prose_v1 = any(structural_fields.get(k) for k in ('situation', 'tried', 'why_human', 'if_skipped'))
        base_body = fallback_scope_md or question or title
        if not has_prose_v1 and 'options:' in base_body.lower():
            # Preserve legacy inline `Options:` grammar untouched at the tail while prepending session context.
            ws_header = _synthesize_structured_scope_markdown(
                worker_session_id=worker_session_id,
                wip_branch=wip_branch,
                wip_commit_sha=wip_commit_sha,
            )
            scope_md = f'{ws_header}\n\n{base_body}' if ws_header else base_body
        else:
            scope_md = _synthesize_structured_scope_markdown(
                situation=structural_fields.get('situation', ''),
                tried=structural_fields.get('tried', ''),
                why_human=structural_fields.get('why_human', ''),
                what_changes=structural_fields.get('what_changes', ''),
                why_extend_over_alternatives=structural_fields.get('why_extend_over_alternatives', ''),
                if_skipped=structural_fields.get('if_skipped', ''),
                worker_session_id=worker_session_id,
                wip_branch=wip_branch,
                wip_commit_sha=wip_commit_sha,
                fallback_body=base_body if not structural_fields.get('situation') else '',
            )
    else:
        scope_md = fallback_scope_md or structural_fields.get('situation') or question or title

    choices = normalize_choices(ask.get('choices'))
    recommendation = _derive_panel_recommendation(
        ask,
        choices=choices,
        structural_fields=structural_fields,
        raw_ctx=raw_ctx,
        recommendation_reason=recommendation_reason,
        card_id=card_id,
        title=title,
        question=question,
    )
    gw = str(gateway or 'aurora').strip() or 'aurora'
    prof = str(profile or 'default').strip() or 'default'
    lane = str(card_dict.get('lane') or ask.get('lane') or 'default').strip() or 'default'

    aliases: list[dict[str, Any]] = []
    if card_id:
        aliases.append({
            'type': 'kanban',
            'id': card_id,
            'gatewayId': gw,
            'profile': prof,
            'board': lane,
            'target': 'aurora',
            'source': 'aurora',
        })

    rev_raw = ask.get('revision')
    revision = rev_raw if isinstance(rev_raw, int) and not isinstance(rev_raw, bool) and rev_raw > 0 else 1
    state = str(ask.get('state') or 'open').strip().lower() or 'open'
    resolution = ask.get('resolution')
    if resolution is None and state not in ('open', 'needs_context'):
        resolution = {
            'choice_id': ask.get('answer_choice_id'),
            'answer_text': ask.get('answer_text'),
            'answered_by': ask.get('answered_by'),
            'answered_at': ask.get('answered_at'),
        }

    available_actions = list(ask.get('available_actions') or [])
    if worker_session_id and state in ('open', 'needs_context') and not resolution:
        if 'open_working_session' not in available_actions:
            available_actions.append('open_working_session')

    source_refs: list[dict[str, Any]] = list(aliases)
    if worker_session_id:
        ws_ref: dict[str, Any] = {
            'type': 'working_session',
            'id': worker_session_id,
            'gatewayId': gw,
            'profile': prof,
            'target': 'aurora',
            'source': 'aurora',
        }
        if card_id:
            ws_ref['card_id'] = card_id
        if wip_branch:
            ws_ref['branch'] = wip_branch
        if wip_commit_sha:
            ws_ref['commit_sha'] = wip_commit_sha
        source_refs.append(ws_ref)

    out_req: dict[str, Any] = {
        'source': 'aurora',
        'target': 'aurora',
        'requestId': request_id,
        'ask_id': ask_id,
        'card_id': card_id,
        'session_id': resolved_session,
        'worker_session_id': worker_session_id,
        'peek_session_id': peek_session_id,
        'peek_messages': peek_messages,
        'unblocks_count': unblocks_count,
        'session_title': session_title,
        'session_cwd': session_cwd,
        'recommendation_reason': recommendation_reason,
        'recommendation': recommendation,
        'revision': revision,
        'state': state,
        'resolution': resolution,
        'title': title,
        'explicit_title': explicit_ask_title or None,
        'question': question or title,
        'choices': choices,
        'available_actions': available_actions,
        'created_at': ask.get('created_at'),
        'owner': {
            'gatewayId': gw,
            'profile': prof,
            'storedSessionId': resolved_session,
        },
        'aliases': aliases,
        'scope': {
            'complete': True,
            'markdown': scope_md or title,
            'sourceRefs': source_refs,
        },
    }
    out_req.update(structural_fields)
    if ask.get('attention_normalized') is True:
        out_req['attention_normalized'] = True
        for k in _ATTENTION_PASSTHROUGH_KEYS:
            if k in ask:
                out_req[k] = ask[k]
    return out_req


SYNTHETIC_CHOICE_ACTIONS: dict[str, str] = {
    '__aurora_release__': 'release',
    '__aurora_archive__': 'archive',
}

VALID_CHOICE_ACTIONS: frozenset[str] = frozenset({
    'release',
    'retry',
    'archive',
    'keep_parked',
    'select_value',
})


def normalize_choice_binding(
    choice_id: Optional[str],
    choice_action: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    """Strip panel-synthesized ``__aurora_*__`` choice IDs and drop non-CP ``choice_action`` values."""
    cid = str(choice_id).strip() if choice_id is not None and str(choice_id).strip() else None
    raw_cact = str(choice_action).strip().lower() if choice_action is not None and str(choice_action).strip() else None
    cact = raw_cact if raw_cact in VALID_CHOICE_ACTIONS else None
    if cid in SYNTHETIC_CHOICE_ACTIONS:
        return None, (cact or SYNTHETIC_CHOICE_ACTIONS[cid])
    return cid, cact


def normalize_decide_ids(ask_id: Optional[str], card_id: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Normalize synthetic ``card:<id>`` ask IDs so Aurora CP receives ``card_id`` without 404ing on ``session_asks``."""
    a = str(ask_id).strip() if ask_id else None
    c = str(card_id).strip() if card_id else None
    if a and a.startswith('card:'):
        extracted = a[len('card:'):].strip()
        if extracted and not c:
            c = extracted
        a = None
    return a or None, c or None


class AuroraAsksClient:
    """Thin zero-LLM HTTP client for Aurora Control Plane state & ask endpoints."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        api_token: Optional[str] = None,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        env: Optional[Mapping[str, str]] = None,
        home: Optional[Path] = None,
    ) -> None:
        self.base_url = (base_url or control_plane_url(env=env, home=home)).rstrip('/')
        self.api_token = api_token if api_token is not None else control_plane_token(env=env, home=home)
        self.timeout_s = float(timeout_s)

    def _request(
        self,
        method: str,
        path: str,
        *,
        query: Optional[Mapping[str, Any]] = None,
        body: Optional[Mapping[str, Any]] = None,
    ) -> Any:
        guard = _aurora_guard()
        params = None
        if query:
            params = {
                k: str(v).lower() if isinstance(v, bool) else str(v)
                for k, v in query.items()
                if v is not None
            }
        try:
            return guard['request_json'](
                self.base_url,
                self.api_token or '',
                method.upper(),
                path,
                params=params,
                body=body,
                timeout=self.timeout_s,
                allow_list=True,
                urlopen_fn=urllib.request.urlopen,
            )
        except urllib.error.HTTPError as exc:
            detail: Any = None
            raw_err = b''
            try:
                raw_err = exc.read()
                if raw_err:
                    detail = json.loads(raw_err.decode('utf-8'))
            except Exception:
                detail = raw_err.decode('utf-8', errors='replace') if raw_err else None
            msg = f'Aurora CP {method.upper()} {path} returned HTTP {exc.code}'
            if isinstance(detail, dict) and detail.get('detail'):
                msg = f'{msg}: {detail["detail"]}'
            raise AuroraAsksError(exc.code, msg, detail=detail) from exc
        except RuntimeError as exc:
            raise AuroraAsksError(None, str(exc)) from exc
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise AuroraAsksError(None, f'Aurora CP {method.upper()} {path} failed: {exc}') from exc

    def lane_control(self, lane: str, *, action: Optional[str] = None,
                     expected_epoch: Optional[int] = None, reason: str = '') -> dict[str, Any]:
        name = str(lane or '').strip()
        if not name:
            raise AuroraAsksError(400, 'lane is required')
        if action is None:
            res = self._request('GET', '/v1/lanes')
            for row in res.get('lanes', []) if isinstance(res, dict) else []:
                if isinstance(row, dict) and row.get('name') == name:
                    return {'lane': row}
            raise AuroraAsksError(404, 'Lane not found')
        if action not in ('pause', 'resume'):
            raise AuroraAsksError(400, 'Unsupported lane action')
        if type(expected_epoch) is not int or expected_epoch < 0:
            raise AuroraAsksError(400, 'expected_epoch must be a nonnegative integer')
        return self._request('POST', f'/v1/lanes/{urllib.parse.quote(name, safe="")}/{action}',
                             body={'actor': 'human:desktop', 'expected_epoch': expected_epoch,
                                   'reason': reason.strip() or 'Desktop operator request'})

    def steer_card(self, card_id: str, text: str, *, actor: str = 'human:desktop') -> dict[str, Any]:
        """Answer a card's open ask, or leave steering and clear only human holds."""
        cid, message, actor = card_id.strip(), text.strip(), actor.strip()
        if not cid or not message or not actor:
            raise AuroraAsksError(400, 'card_id, text and actor must not be blank')
        path = f'/v1/cards/{urllib.parse.quote(cid, safe="")}'

        def read_card():
            data = self._request('GET', path)
            card = data.get('card') if isinstance(data, dict) else None
            if not isinstance(card, dict) or not card.get('status'):
                raise AuroraAsksError(502, 'Aurora CP returned an invalid card')
            return card

        card = read_card()
        owner = card.get('owning_session_id')
        if owner:
            data = self._request('GET', f'/v1/sessions/{urllib.parse.quote(owner, safe="")}/asks')
        else:
            # Ownerless legacy cards still appear in the unified ask feed. Never
            # infer absence from a truncated feed and accidentally release a hold.
            data = self._request('GET', '/v1/asks', query={'limit': 500, 'lane': card.get('lane')})
        if not isinstance(data, dict) or not isinstance(data.get('asks'), list):
            raise AuroraAsksError(502, 'Aurora CP returned an invalid ask list')
        asks = data['asks']
        ask = next((a for a in asks if isinstance(a, dict)
                    and a.get('card_id') == cid and a.get('state', 'open') == 'open'
                    and (a.get('ask_id') or a.get('id'))
                    # CP projects human holds as card:<id> asks even when no
                    # persisted ask exists. Those must take the hold fallback.
                    and not str(a.get('ask_id') or a.get('id')).startswith('card:')), None)
        if ask is None and not owner and len(asks) >= 500:
            raise AuroraAsksError(409, 'Ask feed truncated; cannot safely steer ownerless card')
        aid = (ask.get('ask_id') or ask.get('id')) if ask else None
        if aid:
            self.resolve_ask(aid, answer_text=message, choice_action='release', actor=actor)
        else:
            self._request('POST', path + '/comments', body={
                'author': actor, 'author_kind': 'human', 'body': message})
            if card['status'] == 'blocked':
                for hold in card.get('holds', []):
                    if hold.get('clear_authority') == 'human' and hold.get('state', 'active') == 'active':
                        self._request('POST', f'/v1/holds/{urllib.parse.quote(hold["id"], safe="")}/clear',
                                      body={'actor': actor, 'note': message})
        current = read_card()
        return {'ok': True, 'mode': 'ask_resolved' if aid else 'comment_steered',
                'card_id': cid, 'ask_id': aid, 'card_status': current['status']}

    def send_directive(self, card_id: str, body: str) -> dict[str, Any]:
        cid, message = str(card_id or '').strip(), str(body or '').strip()
        if not cid or not message:
            raise AuroraAsksError(400, 'card_id and directive body are required')
        return self._request('POST', f'/v1/cards/{urllib.parse.quote(cid, safe="")}/directives',
                             body={'author': 'human:desktop', 'author_kind': 'human',
                                   'body': message, 'run_id': None})

    def get_session_state(self, session_id: str, *, include_lineage: bool = True) -> Optional[dict[str, Any]]:
        """Fetch session state from Aurora CP with clean endpoint fallback and negative 404 caching."""
        sid = str(session_id or '').strip()
        if not sid:
            return None
        if _missing_session_cached(self.base_url, sid):
            return None
        quoted = urllib.parse.quote(sid, safe='')
        if include_lineage:
            try:
                data = self._request('GET', f'/v1/state/sessions/{quoted}', query={'include_lineage': True})
                return data if isinstance(data, dict) else {}
            except AuroraAsksError as exc:
                if _is_session_not_found_404(exc):
                    _record_missing_session(self.base_url, sid)
                    return None
                if exc.status not in (400, 404, 405, 422, 501):
                    raise
        try:
            data = self._request('GET', f'/v1/sessions/{quoted}/asks')
            if isinstance(data, dict):
                return data
            if isinstance(data, list):
                return {'asks': data}
        except AuroraAsksError as exc:
            if _is_session_not_found_404(exc):
                _record_missing_session(self.base_url, sid)
                return None
            if exc.status not in (404, 405, 501):
                raise
        try:
            data = self._request('GET', f'/v1/state/sessions/{quoted}')
            return data if isinstance(data, dict) else {}
        except AuroraAsksError as exc:
            if exc.status == 404:
                _record_missing_session(self.base_url, sid)
                return None
            raise

    def get_session_asks(self, session_id: str, *, include_lineage: bool = True) -> dict[str, Any]:
        """Return ``{ok, session_id, asks, counts, cards_by_id, session_state}``."""
        payload = self.get_session_state(session_id, include_lineage=include_lineage)
        if payload is None:
            return {
                'ok': True,
                'session_id': session_id,
                'asks': [],
                'counts': {'needs_you': 0},
                'cards_by_id': {},
                'session_state': None,
            }
        asks, counts, cards_by_id = _extract_asks_from_state(payload, session_id)
        return {
            'ok': True,
            'session_id': session_id,
            'asks': asks,
            'counts': counts,
            'cards_by_id': cards_by_id,
            'session_state': payload,
        }

    def get_all_state(self, *, include_archived: bool = False, limit: int = 500) -> dict[str, Any]:
        data = self._request(
            'GET',
            '/v1/state',
            query={'include_archived': include_archived, 'limit': limit},
        )
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _unwrap_asks_response(data: Any) -> list[Any]:
        if isinstance(data, list):
            return data
        if isinstance(data, Mapping):
            if isinstance(data.get('asks'), list):
                return data['asks']
            if isinstance(data.get('items'), list):
                return data['items']
        return []

    @staticmethod
    def _append_unique_request(out: list[dict[str, Any]], seen: set[str], req: dict[str, Any]) -> None:
        dedup = str(req.get('ask_id') or req.get('card_id') or req.get('requestId') or '')
        if dedup and dedup in seen:
            return
        if dedup:
            seen.add(dedup)
        out.append(req)

    def list_open_asks(
        self,
        *,
        profile: str = 'default',
        gateway: Optional[str] = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Fetch all open human asks across sessions and cards for the Attention Inbox."""
        out: list[dict[str, Any]] = []
        seen: set[str] = set()

        try:
            data = self._request('GET', '/v1/asks', query={'limit': limit})
            for ask in self._unwrap_asks_response(data):
                if not isinstance(ask, Mapping):
                    continue
                if str(ask.get('state') or 'open').strip().lower() not in ('open', 'needs_context'):
                    continue
                card_obj = ask.get('card') if isinstance(ask.get('card'), Mapping) else None
                self._append_unique_request(
                    out,
                    seen,
                    to_panel_request(
                        ask,
                        session_id=ask.get('session_id'),
                        card=card_obj,
                        profile=profile,
                        gateway=gateway,
                    ),
                )
            return out[: max(1, int(limit))]
        except AuroraAsksError as exc:
            if exc.status not in (404, 405, 501):
                raise

        snap = self.get_all_state(limit=limit)
        seen_card_ids: set[str] = set()
        for entry in (snap.get('sessions') if isinstance(snap.get('sessions'), list) else ()):
            if not isinstance(entry, dict):
                continue
            ident = entry.get('identity') if isinstance(entry.get('identity'), Mapping) else {}
            sid = str(ident.get('id') or entry.get('session_id') or entry.get('id') or '').strip()
            sess_title = ident.get('title') or entry.get('title')
            sess_cwd = ident.get('cwd') or entry.get('cwd')
            asks_list, _, cards_by_id = _extract_asks_from_state(entry, sid)
            for ask_item in asks_list:
                if sess_title and not ask_item.get('session_title'):
                    ask_item['session_title'] = sess_title
                if sess_cwd and not ask_item.get('session_cwd'):
                    ask_item['session_cwd'] = sess_cwd
                cid = str(ask_item.get('card_id') or '').strip()
                if cid:
                    seen_card_ids.add(cid)
                self._append_unique_request(
                    out,
                    seen,
                    to_panel_request(
                        ask_item,
                        session_id=ask_item.get('session_id') or sid,
                        card=cards_by_id.get(cid),
                        profile=profile,
                        gateway=gateway,
                    ),
                )

        open_cards = snap.get('open_cards') if isinstance(snap.get('open_cards'), list) else []
        unseen_cards = [
            c for c in open_cards
            if isinstance(c, dict) and str(c.get('id') or '').strip() not in seen_card_ids
        ]
        if unseen_cards:
            card_asks, _, open_cards_by_id = _extract_asks_from_state({'cards': unseen_cards, 'asks': []}, '')
            for ask_item in card_asks:
                cid = str(ask_item.get('card_id') or '').strip()
                self._append_unique_request(
                    out,
                    seen,
                    to_panel_request(
                        ask_item,
                        session_id=ask_item.get('session_id'),
                        card=open_cards_by_id.get(cid),
                        profile=profile,
                        gateway=gateway,
                    ),
                )
        return out[: max(1, int(limit))]

    def panel_requests(
        self,
        session_id: str,
        lineage: Optional[Iterable[str]] = None,
        *,
        profile: str = 'default',
        gateway: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Read active asks for one session (and its lineage if needed) in canonical request shape."""
        res = self.get_session_asks(session_id, include_lineage=True)
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        cards_by_id = res['cards_by_id']
        for ask in res['asks']:
            self._append_unique_request(
                out,
                seen,
                to_panel_request(
                    ask,
                    session_id=session_id,
                    card=cards_by_id.get(str(ask.get('card_id') or '')),
                    profile=profile,
                    gateway=gateway,
                ),
            )
        return out

    def panel_requests_many(
        self,
        lineages: Mapping[str, Iterable[str]],
        *,
        profile: str = 'default',
        gateway: Optional[str] = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """Batch-fetch active asks for many sessions via a single ``GET /v1/asks`` call."""
        if not lineages:
            return {}

        asks_by_sid: Optional[dict[str, list[dict[str, Any]]]] = None
        asks_exhaustive = False
        try:
            raw_asks = self._unwrap_asks_response(self._request('GET', '/v1/asks', query={'limit': 500}))
            asks_by_sid = {}
            for ask in raw_asks:
                if not isinstance(ask, Mapping):
                    continue
                if str(ask.get('state') or 'open').strip().lower() not in ('open', 'needs_context'):
                    continue
                card_obj = ask.get('card') if isinstance(ask.get('card'), Mapping) else {}
                owner_sid = str(ask.get('session_id') or card_obj.get('owning_session_id') or '').strip()
                if owner_sid:
                    asks_by_sid.setdefault(owner_sid, []).append(dict(ask))
            asks_exhaustive = len(raw_asks) < 500
        except AuroraAsksError as exc:
            if exc.status not in (404, 405, 501):
                raise

        result: dict[str, list[dict[str, Any]]] = {}
        for session_id, lineage_ids in lineages.items():
            ids = list(dict.fromkeys([str(session_id), *(str(x) for x in (lineage_ids or ()) if x)]))
            if asks_by_sid is not None and asks_exhaustive:
                seen: set[str] = set()
                collected: list[dict[str, Any]] = []
                for member_id in ids:
                    for ask in asks_by_sid.get(member_id, ()):
                        card_obj = ask.get('card') if isinstance(ask.get('card'), Mapping) else None
                        self._append_unique_request(
                            collected,
                            seen,
                            to_panel_request(
                                ask,
                                session_id=member_id,
                                card=card_obj,
                                profile=profile,
                                gateway=gateway,
                            ),
                        )
                result[session_id] = collected
            else:
                result[session_id] = self.panel_requests(
                    session_id, ids, profile=profile, gateway=gateway
                )
        return result

    def resolve_ask(
        self,
        ask_id: str,
        *,
        choice_id: Optional[str] = None,
        choice_action: Optional[str] = None,
        answer_text: Optional[str] = None,
        actor: str = 'human:desktop',
    ) -> dict[str, Any]:
        """Resolve an ask directly via Aurora CP ``POST /v1/asks/{ask_id}/resolve``."""
        aid = str(ask_id or '').strip()
        if not aid or aid.startswith('card:'):
            raise AuroraAsksError(400, 'resolve_ask requires a non-synthetic ask_id')
        wire_choice_id, wire_choice_action = normalize_choice_binding(choice_id, choice_action)
        quoted = urllib.parse.quote(aid, safe='')
        payload: dict[str, Any] = {
            'choice_id': wire_choice_id,
            'answer_text': answer_text,
            'choice_action': wire_choice_action,
            'actor': actor,
        }
        res = self._request('POST', f'/v1/asks/{quoted}/resolve', body=payload)
        invalidate_missing_session_cache(self.base_url)
        return res if isinstance(res, dict) else {'ok': True, 'raw': res}

    def decide(
        self,
        *,
        session_id: str,
        ask_id: Optional[str] = None,
        card_id: Optional[str] = None,
        choice_id: Optional[str] = None,
        choice_action: Optional[str] = None,
        answer_text: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        actor: str = 'human:desktop',
    ) -> dict[str, Any]:
        """Submit a human decision directly to Aurora CP ``POST /v1/state/actions`` (falling back to ``POST /v1/asks/{id}/resolve``)."""
        wire_ask_id, wire_card_id = normalize_decide_ids(ask_id, card_id)
        if not wire_ask_id and not wire_card_id:
            raise AuroraAsksError(400, 'decide requires ask_id or card_id')
        wire_choice_id, wire_choice_action = normalize_choice_binding(choice_id, choice_action)
        payload: dict[str, Any] = {
            'action': 'answer',
            'session_id': session_id,
            'ask_id': wire_ask_id,
            'card_id': wire_card_id,
            'choice_id': wire_choice_id,
            'choice_action': wire_choice_action,
            'answer_text': answer_text,
            'idempotency_key': idempotency_key,
            'actor': actor,
        }
        try:
            res = self._request('POST', '/v1/state/actions', body=payload)
        except AuroraAsksError as exc:
            if wire_ask_id and exc.status in (404, 405, 501):
                return self.resolve_ask(
                    wire_ask_id,
                    choice_id=wire_choice_id,
                    choice_action=wire_choice_action,
                    answer_text=answer_text,
                    actor=actor,
                )
            raise
        invalidate_missing_session_cache(self.base_url, session_id)
        return res if isinstance(res, dict) else {'ok': True, 'raw': res}

    def withdraw(
        self,
        *,
        session_id: str,
        ask_id: str,
        actor: str = 'human:desktop',
    ) -> dict[str, Any]:
        """Withdraw an ask directly via Aurora CP ``POST /v1/state/actions``."""
        if not ask_id:
            raise AuroraAsksError(400, 'withdraw requires ask_id')
        payload: dict[str, Any] = {
            'action': 'withdraw',
            'session_id': session_id,
            'ask_id': ask_id,
            'actor': actor,
        }
        res = self._request('POST', '/v1/state/actions', body=payload)
        invalidate_missing_session_cache(self.base_url, session_id)
        return res if isinstance(res, dict) else {'ok': True, 'raw': res}

    def open_working_session(
        self,
        *,
        card_id: str,
        cwd: Optional[str] = None,
        actor: str = 'human:desktop',
    ) -> dict[str, Any]:
        """Materialize or re-open a card's working session via ``POST /v1/cards/{card_id}/open-working-session``.

        Falls back to ``POST /v1/state/actions`` with ``{"action": "open_working_session", "card_id": ..., "actor": ...}``
        when the dedicated endpoint returns 404/405/501.
        """
        cid = str(card_id or '').strip()
        if cid.startswith('card:'):
            cid = cid[len('card:'):].strip()
        if not cid:
            raise AuroraAsksError(400, 'open_working_session requires card_id')
        quoted = urllib.parse.quote(cid, safe='')
        req_cwd = str(cwd).strip() if (cwd is not None and str(cwd).strip()) else None
        body: dict[str, Any] = {'actor': actor}
        if req_cwd is not None:
            body['cwd'] = req_cwd
        try:
            res = self._request('POST', f'/v1/cards/{quoted}/open-working-session', body=body)
        except AuroraAsksError as exc:
            if exc.status not in (404, 405, 501):
                raise
            fallback_payload: dict[str, Any] = {
                'action': 'open_working_session',
                'card_id': cid,
                'actor': actor,
            }
            if req_cwd is not None:
                fallback_payload['cwd'] = req_cwd
            res = self._request('POST', '/v1/state/actions', body=fallback_payload)
        invalidate_missing_session_cache(self.base_url)
        out = dict(res) if isinstance(res, dict) else {'ok': True, 'raw': res}
        if req_cwd is not None:
            sess_obj = out.get('session')
            if isinstance(sess_obj, dict):
                ident_obj = sess_obj.get('identity')
                raw_scwd = (
                    ident_obj.get('cwd')
                    if isinstance(ident_obj, dict) and 'cwd' in ident_obj
                    else sess_obj.get('cwd')
                )
                server_cwd = str(raw_scwd or '').strip()
                out['cwd_bound'] = bool(server_cwd and server_cwd == req_cwd)
            else:
                out['cwd_bound'] = None
        return out

    def card_action(
        self,
        *,
        card_id: str,
        action: str,
        session_id: Optional[str] = None,
        note: Optional[str] = None,
        actor: str = 'human:desktop',
    ) -> dict[str, Any]:
        """Execute a direct human card action (release/retry/archive/undefer/dismiss_outcome) via Aurora CP."""
        act = str(action or '').strip().lower()
        if act not in ('release', 'retry', 'archive', 'undefer', 'dismiss_outcome'):
            raise AuroraAsksError(400, f'Unsupported card action: {action}')
        cid = str(card_id or '').strip()
        if not cid:
            raise AuroraAsksError(400, 'card_action requires card_id')
        if act == 'dismiss_outcome':
            patch_body: dict[str, Any] = {
                'metadata': {
                    'completion_outcome_resolved': True,
                    'completion_outcome_resolved_by': actor,
                },
                'actor': actor,
            }
            res = self._request('PATCH', f'/v1/cards/{urllib.parse.quote(cid, safe="")}', body=patch_body)
            if session_id:
                try:
                    self._request(
                        'POST',
                        f'/v1/sessions/{urllib.parse.quote(str(session_id), safe="")}/refresh-outcome',
                        body={},
                    )
                except AuroraAsksError:
                    pass
            invalidate_missing_session_cache(self.base_url, session_id)
            return res if isinstance(res, dict) else {'ok': True, 'raw': res}
        if act == 'undefer':
            undefer_payload: dict[str, Any] = {
                'card_ids': [cid],
                'actor': actor,
            }
            if session_id:
                undefer_payload['session_id'] = session_id
            if note is not None and str(note).strip():
                undefer_payload['note'] = str(note).strip()
            try:
                res = self._request('POST', '/v1/cards/bulk-undefer', body=undefer_payload)
                return res if isinstance(res, dict) else {'ok': True, 'raw': res}
            except AuroraAsksError as exc:
                if exc.status not in (404, 405):
                    raise
                # Older Aurora CP without /v1/cards/bulk-undefer: fall back to release.
                act = 'release'
        payload: dict[str, Any] = {
            'action': act,
            'card_id': cid,
            'actor': actor,
        }
        if session_id:
            payload['session_id'] = session_id
        if note is not None and str(note).strip():
            payload['answer_text'] = str(note).strip()
        res = self._request('POST', '/v1/state/actions', body=payload)
        invalidate_missing_session_cache(self.base_url, session_id)
        return res if isinstance(res, dict) else {'ok': True, 'raw': res}


def default_client(*, env: Optional[Mapping[str, str]] = None, home: Optional[Path] = None) -> AuroraAsksClient:
    return AuroraAsksClient(env=env, home=home)


def list_open_asks(
    *,
    profile: str = 'default',
    gateway: Optional[str] = None,
    limit: int = 200,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> list[dict[str, Any]]:
    return default_client(env=env, home=home).list_open_asks(
        profile=profile,
        gateway=gateway,
        limit=limit,
    )


def get_session_asks(
    session_id: str,
    *,
    include_lineage: bool = True,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> dict[str, Any]:
    return default_client(env=env, home=home).get_session_asks(session_id, include_lineage=include_lineage)


def panel_requests(
    session_id: str,
    lineage: Optional[Iterable[str]] = None,
    *,
    profile: str = 'default',
    gateway: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> list[dict[str, Any]]:
    return default_client(env=env, home=home).panel_requests(
        session_id, lineage, profile=profile, gateway=gateway
    )


def panel_requests_many(
    lineages: Mapping[str, Iterable[str]],
    *,
    profile: str = 'default',
    gateway: Optional[str] = None,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> dict[str, list[dict[str, Any]]]:
    return default_client(env=env, home=home).panel_requests_many(
        lineages, profile=profile, gateway=gateway
    )


def resolve_ask(
    ask_id: str,
    *,
    choice_id: Optional[str] = None,
    choice_action: Optional[str] = None,
    answer_text: Optional[str] = None,
    actor: str = 'human:desktop',
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> dict[str, Any]:
    return default_client(env=env, home=home).resolve_ask(
        ask_id,
        choice_id=choice_id,
        choice_action=choice_action,
        answer_text=answer_text,
        actor=actor,
    )


def decide(
    *,
    session_id: str,
    ask_id: Optional[str] = None,
    card_id: Optional[str] = None,
    choice_id: Optional[str] = None,
    choice_action: Optional[str] = None,
    answer_text: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    actor: str = 'human:desktop',
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> dict[str, Any]:
    return default_client(env=env, home=home).decide(
        session_id=session_id,
        ask_id=ask_id,
        card_id=card_id,
        choice_id=choice_id,
        choice_action=choice_action,
        answer_text=answer_text,
        idempotency_key=idempotency_key,
        actor=actor,
    )


def withdraw(
    *,
    session_id: str,
    ask_id: str,
    actor: str = 'human:desktop',
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> dict[str, Any]:
    return default_client(env=env, home=home).withdraw(
        session_id=session_id,
        ask_id=ask_id,
        actor=actor,
    )


def card_action(
    *,
    card_id: str,
    action: str,
    session_id: Optional[str] = None,
    note: Optional[str] = None,
    actor: str = 'human:desktop',
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> dict[str, Any]:
    return default_client(env=env, home=home).card_action(
        card_id=card_id,
        action=action,
        session_id=session_id,
        note=note,
        actor=actor,
    )


def open_working_session(
    *,
    card_id: str,
    cwd: Optional[str] = None,
    actor: str = 'human:desktop',
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> dict[str, Any]:
    return default_client(env=env, home=home).open_working_session(
        card_id=card_id,
        cwd=cwd,
        actor=actor,
    )


def submit_decide(
    *,
    session_id: str = '',
    ask_id: Optional[str] = None,
    card_id: Optional[str] = None,
    choice_id: Optional[str] = None,
    choice_action: Optional[str] = None,
    answer_text: Optional[str] = None,
    idempotency_key: Optional[str] = None,
    actor: str = 'human:desktop',
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> dict[str, Any]:
    """Shared /decide submission and response-envelope builder for session-panel and inbox."""
    res = decide(
        session_id=session_id,
        ask_id=ask_id,
        card_id=card_id,
        choice_id=choice_id,
        choice_action=choice_action,
        answer_text=answer_text,
        idempotency_key=idempotency_key,
        actor=actor,
        env=env,
        home=home,
    )
    norm_ask_id, norm_card_id = normalize_decide_ids(ask_id, card_id)
    return {
        'ok': True,
        'state': 'delivered',
        'ask_id': norm_ask_id,
        'card_id': norm_card_id,
        'session': session_id,
        'idempotency_key': idempotency_key,
        'result': res,
    }


def submit_card_action(
    *,
    card_id: str,
    action: str,
    session_id: Optional[str] = None,
    note: Optional[str] = None,
    actor: str = 'human:desktop',
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> dict[str, Any]:
    """Shared /card-action submission and response-envelope builder for session-panel and inbox."""
    res = card_action(
        card_id=card_id,
        action=action,
        session_id=session_id,
        note=note,
        actor=actor,
        env=env,
        home=home,
    )
    return {
        'ok': True,
        'action': action,
        'card_id': card_id,
        'session': session_id,
        'result': res,
    }
