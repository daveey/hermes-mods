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

DEFAULT_CP_URL = 'http://127.0.0.1:8780'
DEFAULT_TIMEOUT_S = 5.0
MISSING_SESSION_TTL_S = 45.0
MISSING_SESSION_MAX = 512
_ENV_FILE_CACHE = _aurora_guard()['_ENV_FILE_CACHE']
_MISSING_SESSION_LOCK = threading.Lock()
_MISSING_SESSION_CACHE: 'OrderedDict[tuple[str, str], float]' = OrderedDict()
_VALID_EFFECTS = frozenset({'approve', 'answer', 'revise', 'decline'})


def is_synthetic_owner_session(session_id: Any) -> bool:
    """Return True for synthetic daemon/owner sessions that never hold user-facing asks in Aurora."""
    sid = str(session_id or '').strip()
    return sid.startswith('kanban_owner_') and sid != 'kanban_owner_needs_you'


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
    """Read ``<HERMES_HOME>/aurora-cp.env`` if present (cached by mtime), including parent home for named profiles."""
    h = _hermes_home(home, env)
    candidates = [h / 'aurora-cp.env']
    if h.parent.name == 'profiles':
        candidates.append(h.parent.parent / 'aurora-cp.env')
    merged: dict[str, str] = {}
    guard = _aurora_guard()
    pytest_blocked = guard['pytest_live_aurora_blocked']()
    # Parent home defaults first, profile-local overrides second.
    for env_path in reversed(candidates):
        if pytest_blocked and not guard['env_files_allowed_under_pytest'](env_path.parent, filenames=('aurora-cp.env',)):
            continue
        merged.update(guard['read_env_file_cached'](env_path))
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
    url = _env_lookup(('HERMES_AURORA_CP_URL', 'HERMES_CONTROL_PLANE_URL'), env=env, home=home)
    if url:
        return True
    tok = _env_lookup(_aurora_guard()['TOKEN_KEYS'], env=env, home=home)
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
    url = _env_lookup(('HERMES_AURORA_CP_URL', 'HERMES_CONTROL_PLANE_URL'), env=env, home=home) or _aurora_guard()['DEFAULT_CP_URL']
    return url.rstrip('/')


def control_plane_token(
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> Optional[str]:
    """Resolve optional Bearer token for Aurora Control Plane calls."""
    tok = _env_lookup(_aurora_guard()['TOKEN_KEYS'], env=env, home=home)
    return tok or None


_STRUCTURAL_ASK_KINDS = frozenset({
    'decision',
    'approval',
    'physical_step',
    'user_terminal',
    'pr_approval',
    'free_text',
})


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
    try:
        from .brief import render_structured_brief_markdown
    except ImportError:
        import importlib.util as _ilu
        import sys as _sys

        _mod = _sys.modules.get('session_panel_brief_shared')
        if _mod is None or not hasattr(_mod, 'render_structured_brief_markdown'):
            _bp = Path(__file__).resolve().with_name('brief.py')
            _spec = _ilu.spec_from_file_location('session_panel_brief_shared', _bp)
            assert _spec is not None and _spec.loader is not None
            _mod = _ilu.module_from_spec(_spec)
            _sys.modules[_spec.name] = _mod
            _spec.loader.exec_module(_mod)
        render_structured_brief_markdown = _mod.render_structured_brief_markdown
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


def _extract_asks_from_state(payload: Any, session_id: str) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, dict[str, Any]]]:
    """Extract normalized raw asks, counts, and cards-by-id from a CP response."""
    if not isinstance(payload, dict):
        return [], {'needs_you': 0}, {}
    cards_raw = payload.get('cards') if isinstance(payload.get('cards'), list) else []
    cards_by_id: dict[str, dict[str, Any]] = {}
    for c in cards_raw:
        if isinstance(c, dict) and c.get('id'):
            cards_by_id[str(c['id'])] = c

    asks_raw = payload.get('asks')
    if not isinstance(asks_raw, list):
        asks_raw = payload.get('items') if isinstance(payload.get('items'), list) else []

    asks: list[dict[str, Any]] = []
    seen_card_ids: set[str] = set()
    for item in asks_raw:
        if not isinstance(item, dict):
            continue
        state = str(item.get('state') or 'open').strip().lower()
        if state not in ('open', 'needs_context'):
            continue
        ask_dict = dict(item)
        ask_dict.setdefault('session_id', session_id)
        ask_dict['choices'] = normalize_choices(ask_dict.get('choices'))
        cid = ask_dict.get('card_id')
        card_for_ask = cards_by_id.get(str(cid)) if cid else None
        ws_id, wip_branch, wip_sha = _working_session_fields(ask_dict, card_for_ask)
        if ws_id:
            ask_dict['worker_session_id'] = ws_id
            avail = list(ask_dict.get('available_actions') or [])
            if 'open_working_session' not in avail:
                avail.append('open_working_session')
            ask_dict['available_actions'] = avail
        if wip_branch:
            ask_dict['wip_branch'] = wip_branch
        if wip_sha:
            ask_dict['wip_commit_sha'] = wip_sha
        if cid:
            seen_card_ids.add(str(cid))
        asks.append(ask_dict)

    for cid, card in cards_by_id.items():
        if cid in seen_card_ids:
            continue
        holds = card.get('holds')
        active_holds = [
            h for h in holds
            if isinstance(h, Mapping) and str(h.get('state') or 'active').strip().lower() == 'active'
        ] if isinstance(holds, list) else []
        if active_holds:
            has_human_hold = any(
                str(h.get('clear_authority') or '').strip().lower() == 'human'
                for h in active_holds
            )
            is_red = str(card.get('status') or '').strip().lower() == 'blocked' and has_human_hold
        else:
            is_red = bool(card.get('red')) or (
                str(card.get('status') or '').strip().lower() == 'blocked'
                and str(card.get('block_kind') or '').strip().lower() in ('human', 'needs_input')
            )
        if not is_red:
            continue
        question = (
            card.get('blocking_question')
            or card.get('last_error')
            or card.get('title')
            or f'Card {cid} requires human action'
        )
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
        meta_hr = card.get('metadata', {}).get('human_request') if isinstance(card.get('metadata'), Mapping) else None
        hr_src = meta_hr if isinstance(meta_hr, Mapping) else {}
        for k in (
            'ask_kind',
            'situation',
            'tried',
            'why_human',
            'if_skipped',
            'recommended_choice_id',
            'recommendation_reason',
            'what_changes',
            'why_extend_over_alternatives',
            'unblock_effect',
            'archive_effect',
        ):
            val = card.get(k) if card.get(k) is not None else hr_src.get(k)
            if isinstance(val, str) and val.strip():
                synth[k] = val.strip()
        if card.get('worker_session_id'):
            synth['worker_session_id'] = str(card['worker_session_id']).strip()
        if card.get('unblocks_count') is not None:
            synth['unblocks_count'] = card.get('unblocks_count')
        ctx_val = card.get('context') if isinstance(card.get('context'), Mapping) else hr_src.get('context')
        if isinstance(ctx_val, Mapping) and ctx_val:
            synth['context'] = dict(ctx_val)
        ws_id, wip_branch, wip_sha = _working_session_fields(synth, card)
        if ws_id:
            synth['worker_session_id'] = ws_id
            if 'open_working_session' not in synth['available_actions']:
                synth['available_actions'].append('open_working_session')
        if wip_branch:
            synth['wip_branch'] = wip_branch
        if wip_sha:
            synth['wip_commit_sha'] = wip_sha
        asks.append(synth)

    header = payload.get('header') if isinstance(payload.get('header'), dict) else {}
    counts = header.get('counts') if isinstance(header.get('counts'), dict) else None
    if counts is None:
        counts = {'needs_you': len(asks)}
    else:
        counts = dict(counts)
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


_PANEL_BOILERPLATE_RE = re.compile(
    r"^(?:"
    r"hold\s*\([^)]+\)\s*requires human action"
    r"|required human step to unblock waiting work"
    r"|complete this hands-on step so the worker can resume"
    r"|needs your short direction or override to unblock waiting work"
    r"|recommended (?:default action|option) to unblock waiting work"
    r"|card\s+\S+\s+requires human action"
    r"|circuit\s+breaker\s+tripped\b[\s\S]*?(?:only\s+you\s+can|review\s+(?:prior\s+runs|thread|card\s+state)|approve\s+a\s+(?:budget|token))\b[\s\S]*"
    r"|only\s+(?:you|a\s+human(?:\s+actor)?|david|the\s+owner)\s+can\s+(?:(?:extend|raise|bump)\s+(?:caps|max_runs|max_comments|budget|tokens)|clear\s+(?:a\s+)?[^\n]*?(?:circuit[- ]breaker|hold)|override\s+caps)[^\n]*"
    r"|card\s+(?:exhausted\s+automatic\s+retries|reached\s+max\s+(?:runs|comments|budget|tokens))[^\n]*"
    r"|deadline\s+elapsed\s+\d+/\d+\s+consecutive\s+times[^\n]*"
    r")\.?$",
    re.IGNORECASE,
)


def _clean_panel_ask_text(val: Any, *, title: str = '') -> str:
    s = str(val or '').strip()
    if not s or _PANEL_BOILERPLATE_RE.match(s):
        return ''
    if title and s.lower() == title.strip().lower():
        return ''
    return s


def _is_extension_choice_dict(ch: Optional[Mapping[str, Any]]) -> bool:
    if not isinstance(ch, Mapping):
        return False
    act = str(ch.get('choice_action') or ch.get('action') or '').strip().lower()
    if act in ('retry', 'raise_caps'):
        return True
    cid = str(ch.get('id') or ch.get('value') or '').strip().lower()
    return cid in ('retry', 'extend', 'extend_caps', 'raise_caps', 'bump_caps')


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
    what_changes = _clean_panel_ask_text(
        structural_fields.get('what_changes')
        or (raw_ctx.get('what_changes') if isinstance(raw_ctx, Mapping) else ''),
        title=title,
    )
    why_extend = _clean_panel_ask_text(
        structural_fields.get('why_extend_over_alternatives')
        or (raw_ctx.get('why_extend_over_alternatives') if isinstance(raw_ctx, Mapping) else ''),
        title=title,
    )

    existing = ask.get('recommendation')
    if isinstance(existing, Mapping):
        ex_label = _clean_panel_ask_text(existing.get('label'), title=title)
        ex_why = _clean_panel_ask_text(existing.get('why'), title=title)
        ex_what = _clean_panel_ask_text(existing.get('what_changes'), title=title) or what_changes
        ex_why_ext = _clean_panel_ask_text(existing.get('why_extend_over_alternatives'), title=title) or why_extend
        if ex_label and ex_why:
            ex_cid = str(existing.get('choice_id') or '').strip() or None
            ex_act = str(existing.get('action') or '').strip()
            if not ex_act:
                if ex_cid:
                    hit = next((c for c in choices if c['id'] == ex_cid), None)
                    ex_act = str((hit or {}).get('choice_action') or (hit or {}).get('action') or 'decide')
                else:
                    ex_act = 'release' if card_id else 'answer'
            rec_dict: dict[str, Any] = {
                'choice_id': ex_cid,
                'label': ex_label,
                'why': ex_why_ext if (ex_why_ext and ex_act in ('retry', 'raise_caps')) else ex_why,
                'action': ex_act,
            }
            if ex_what:
                rec_dict['what_changes'] = ex_what
            if ex_why_ext:
                rec_dict['why_extend_over_alternatives'] = ex_why_ext
            return rec_dict

    ctx_reason = (
        str(raw_ctx.get('recommendation_reason') or raw_ctx.get('reason') or '').strip()
        if isinstance(raw_ctx, Mapping)
        else ''
    )
    eff_reason = _clean_panel_ask_text(recommendation_reason or ctx_reason, title=title)
    unblock_effect = _clean_panel_ask_text(structural_fields.get('unblock_effect'), title=title)
    why_human = _clean_panel_ask_text(structural_fields.get('why_human'), title=title)
    situation = _clean_panel_ask_text(structural_fields.get('situation'), title=title)
    clean_question = _clean_panel_ask_text(question, title=title)

    if choices:
        rec_cid = str(
            structural_fields.get('recommended_choice_id')
            or (raw_ctx.get('recommended_choice_id') if isinstance(raw_ctx, Mapping) else '')
            or ''
        ).strip()
        picked: Optional[dict[str, Any]] = None
        if rec_cid:
            picked = next(
                (c for c in choices if c['id'] == rec_cid or c.get('value') == rec_cid),
                None,
            )
        if picked is None:
            picked = next((c for c in choices if c.get('recommended') is True), None)
        if picked is None:
            picked = next((c for c in choices if '(recommended)' in c['label'].lower()), None)
        if picked is None:
            if (
                _is_extension_choice_dict(choices[0])
                and not why_extend
                and not what_changes
                and not eff_reason
            ):
                release_alt = next(
                    (
                        c for c in choices
                        if c['id'].lower() in ('release', 'release_guidance')
                        or str(c.get('choice_action') or c.get('action') or '').lower() == 'release'
                    ),
                    None,
                )
                if release_alt is not None:
                    picked = release_alt
                    if not eff_reason:
                        eff_reason = 'No change since the last run was recorded — release with guidance rather than restarting unchanged.'
            if picked is None:
                picked = choices[0]

        is_ext = _is_extension_choice_dict(picked)
        why = (
            (why_extend if is_ext else '')
            or eff_reason
            or why_extend
            or _clean_panel_ask_text(picked.get('reason'), title=title)
            or _clean_panel_ask_text(picked.get('consequence'), title=title)
            or _clean_panel_ask_text(picked.get('explain'), title=title)
            or unblock_effect
            or why_human
            or situation
            or clean_question
            or 'Recommended option to unblock waiting work.'
        )
        act = str(picked.get('choice_action') or picked.get('action') or 'decide').strip() or 'decide'
        out_rec: dict[str, Any] = {
            'choice_id': picked['id'],
            'label': picked['label'],
            'why': str(why).strip(),
            'action': act,
        }
        if what_changes:
            out_rec['what_changes'] = what_changes
        if why_extend:
            out_rec['why_extend_over_alternatives'] = why_extend
        return out_rec

    ask_kind_norm = str(structural_fields.get('ask_kind') or '').strip().lower()
    is_handson = ask_kind_norm in ('physical_step', 'user_terminal')
    concise_unblock = unblock_effect if unblock_effect and len(unblock_effect) <= 64 else ''
    clean_why = eff_reason or why_human or situation or clean_question
    if is_handson:
        return {
            'choice_id': None,
            'label': concise_unblock or 'Mark step done & unblock',
            'why': clean_why or 'Complete this hands-on step so the worker can resume.',
            'action': 'release',
        }
    if concise_unblock:
        return {
            'choice_id': None,
            'label': concise_unblock,
            'why': clean_why or 'Unblocks the waiting worker so execution can resume.',
            'action': 'release' if (card_id and ask_kind_norm == 'approval') else 'answer',
        }
    return {
        'choice_id': None,
        'label': 'Reply with guidance',
        'why': clean_why or 'Needs your short direction or override to unblock waiting work.',
        'action': 'open_nuance',
    }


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
    if isinstance(ask.get('brief'), Mapping):
        structural_fields['brief'] = dict(ask['brief'])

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
        if guard['is_real_urlopen'](urllib.request.urlopen):
            refusal = guard['live_cp_refusal_message'](self.base_url)
            if refusal:
                raise AuroraAsksError(None, refusal)
        url = f'{self.base_url}{path}'
        if query:
            params = {
                k: str(v).lower() if isinstance(v, bool) else str(v)
                for k, v in query.items()
                if v is not None
            }
            if params:
                url = f'{url}?{urllib.parse.urlencode(params)}'
        headers = {'Accept': 'application/json'}
        if self.api_token:
            headers['Authorization'] = f'Bearer {self.api_token}'
        data = None
        if body is not None:
            data = json.dumps(body, separators=(',', ':')).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read()
                if not raw:
                    return {}
                return json.loads(raw.decode('utf-8'))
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
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise AuroraAsksError(None, f'Aurora CP {method.upper()} {path} failed: {exc}') from exc

    def get_session_state(self, session_id: str, *, include_lineage: bool = True) -> Optional[dict[str, Any]]:
        """Fetch session state from Aurora CP with clean endpoint fallback and negative 404 caching."""
        sid = str(session_id or '').strip()
        if not sid or is_synthetic_owner_session(sid):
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

        def _append(req: dict[str, Any]) -> None:
            dedup = str(req.get('ask_id') or req.get('card_id') or req.get('requestId') or '')
            if dedup and dedup in seen:
                return
            if dedup:
                seen.add(dedup)
            out.append(req)

        try:
            data = self._request('GET', '/v1/asks', query={'limit': limit})
            if isinstance(data, list):
                raw_asks = data
            elif isinstance(data, Mapping) and isinstance(data.get('asks'), list):
                raw_asks = data['asks']
            elif isinstance(data, Mapping) and isinstance(data.get('items'), list):
                raw_asks = data['items']
            else:
                raw_asks = []
            for ask in raw_asks:
                if not isinstance(ask, Mapping):
                    continue
                st = str(ask.get('state') or 'open').strip().lower()
                if st not in ('open', 'needs_context'):
                    continue
                card_obj = ask.get('card') if isinstance(ask.get('card'), Mapping) else None
                req = to_panel_request(
                    ask,
                    session_id=ask.get('session_id'),
                    card=card_obj,
                    profile=profile,
                    gateway=gateway,
                )
                _append(req)
            return out[: max(1, int(limit))]
        except AuroraAsksError as exc:
            if exc.status not in (404, 405, 501):
                raise

        snap = self.get_all_state(limit=limit)
        seen_card_ids: set[str] = set()
        sessions_list = snap.get('sessions') if isinstance(snap.get('sessions'), list) else []
        for entry in sessions_list:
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
                req = to_panel_request(
                    ask_item,
                    session_id=ask_item.get('session_id') or sid,
                    card=cards_by_id.get(cid),
                    profile=profile,
                    gateway=gateway,
                )
                _append(req)

        open_cards = snap.get('open_cards') if isinstance(snap.get('open_cards'), list) else []
        unseen_cards = [
            c for c in open_cards
            if isinstance(c, dict) and str(c.get('id') or '').strip() not in seen_card_ids
        ]
        if unseen_cards:
            card_asks, _, open_cards_by_id = _extract_asks_from_state({'cards': unseen_cards, 'asks': []}, '')
            for ask_item in card_asks:
                cid = str(ask_item.get('card_id') or '').strip()
                req = to_panel_request(
                    ask_item,
                    session_id=ask_item.get('session_id'),
                    card=open_cards_by_id.get(cid),
                    profile=profile,
                    gateway=gateway,
                )
                _append(req)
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
            req = to_panel_request(
                ask,
                session_id=session_id,
                card=cards_by_id.get(str(ask.get('card_id') or '')),
                profile=profile,
                gateway=gateway,
            )
            dedup = str(req.get('ask_id') or req.get('card_id') or req.get('requestId') or '')
            if dedup and dedup in seen:
                continue
            if dedup:
                seen.add(dedup)
            out.append(req)
        return out

    def panel_requests_many(
        self,
        lineages: Mapping[str, Iterable[str]],
        *,
        profile: str = 'default',
        gateway: Optional[str] = None,
    ) -> dict[str, list[dict[str, Any]]]:
        """Batch-fetch active asks for many sessions using a single ``GET /v1/state`` call with fallback."""
        if not lineages:
            return {}
        by_sid: dict[str, dict[str, Any]] = {}
        snapshot_ok = False
        try:
            snap = self.get_all_state()
            sessions_list = snap.get('sessions') if isinstance(snap.get('sessions'), list) else []
            for entry in sessions_list:
                if not isinstance(entry, dict):
                    continue
                ident = entry.get('identity') if isinstance(entry.get('identity'), dict) else {}
                sid = str(ident.get('id') or entry.get('session_id') or entry.get('id') or '').strip()
                if sid:
                    by_sid[sid] = entry
            snapshot_ok = True
        except AuroraAsksError as exc:
            if exc.status not in (404, 405, 501):
                raise

        missing_sids = [
            sid for sid in lineages
            if not (snapshot_ok and sid in by_sid) and not is_synthetic_owner_session(sid)
        ]
        asks_by_sid: Optional[dict[str, list[dict[str, Any]]]] = None
        asks_exhaustive = False
        if snapshot_ok and missing_sids:
            try:
                asks_data = self._request('GET', '/v1/asks', query={'limit': 500})
                if isinstance(asks_data, list):
                    raw_asks = asks_data
                elif isinstance(asks_data, Mapping) and isinstance(asks_data.get('asks'), list):
                    raw_asks = asks_data['asks']
                elif isinstance(asks_data, Mapping) and isinstance(asks_data.get('items'), list):
                    raw_asks = asks_data['items']
                else:
                    raw_asks = []
                asks_by_sid = {}
                for ask in raw_asks:
                    if not isinstance(ask, Mapping):
                        continue
                    st = str(ask.get('state') or 'open').strip().lower()
                    if st not in ('open', 'needs_context'):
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
            seen: set[str] = set()
            collected: list[dict[str, Any]] = []
            if snapshot_ok and session_id in by_sid:
                for member_id in ids:
                    entry = by_sid.get(member_id)
                    if entry is None:
                        continue
                    asks, _, cards_by_id = _extract_asks_from_state(entry, member_id)
                    for ask in asks:
                        req = to_panel_request(
                            ask,
                            session_id=member_id,
                            card=cards_by_id.get(str(ask.get('card_id') or '')),
                            profile=profile,
                            gateway=gateway,
                        )
                        dedup = str(req.get('ask_id') or req.get('card_id') or req.get('requestId') or '')
                        if dedup and dedup in seen:
                            continue
                        if dedup:
                            seen.add(dedup)
                        collected.append(req)
                result[session_id] = collected
            elif is_synthetic_owner_session(session_id):
                result[session_id] = []
            elif asks_by_sid is not None and asks_exhaustive:
                for member_id in ids:
                    for ask in asks_by_sid.get(member_id, ()):
                        card_obj = ask.get('card') if isinstance(ask.get('card'), Mapping) else None
                        req = to_panel_request(
                            ask,
                            session_id=member_id,
                            card=card_obj,
                            profile=profile,
                            gateway=gateway,
                        )
                        dedup = str(req.get('ask_id') or req.get('card_id') or req.get('requestId') or '')
                        if dedup and dedup in seen:
                            continue
                        if dedup:
                            seen.add(dedup)
                        collected.append(req)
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
        """Execute a direct human card action (release/retry/archive/undefer) via Aurora CP."""
        act = str(action or '').strip().lower()
        if act not in ('release', 'retry', 'archive', 'undefer'):
            raise AuroraAsksError(400, f'Unsupported card action: {action}')
        cid = str(card_id or '').strip()
        if not cid:
            raise AuroraAsksError(400, 'card_action requires card_id')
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
