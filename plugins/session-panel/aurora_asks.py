"""Zero-LLM direct Aurora Control Plane client and ask adapter for session-panel.

Reads active asks directly from Aurora CP (``/v1/state/sessions/{id}``,
``/v1/sessions/{id}/asks``, ``/v1/state``) and submits human decisions and
withdrawals directly to ``POST /v1/state/actions``.

Stdlib-only (optional YAML loader for ``config.yaml``) so both ``session-panel``
and ``orchestrator`` can operate cleanly when ``plugins/user-steps`` is disabled
or deleted.
"""
from __future__ import annotations

import json
import logging
import os
import runpy
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

log = logging.getLogger('session-panel')

_AURORA_GUARD: Optional[dict[str, Any]] = None


def _aurora_guard() -> dict[str, Any]:
    global _AURORA_GUARD
    if _AURORA_GUARD is None:
        _AURORA_GUARD = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'aurora_cp.py'))
    return _AURORA_GUARD

DEFAULT_CP_URL = 'http://127.0.0.1:8780'
DEFAULT_TIMEOUT_S = 5.0
_TRUE_VALUES = frozenset({'1', 'true', 'yes', 'on'})
_ENV_FILE_CACHE: dict[str, tuple[int, dict[str, str]]] = {}
_CONFIG_DISABLED_CACHE: dict[str, tuple[int, frozenset[str]]] = {}
_VALID_EFFECTS = frozenset({'approve', 'answer', 'revise', 'decline'})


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


def _read_env_file_cached(env_path: Path) -> dict[str, str]:
    key = str(env_path)
    try:
        st = env_path.stat()
    except OSError:
        _ENV_FILE_CACHE.pop(key, None)
        return {}
    cached = _ENV_FILE_CACHE.get(key)
    if cached is not None and cached[0] == st.st_mtime_ns:
        return cached[1]
    parsed: dict[str, str] = {}
    try:
        for raw_line in env_path.read_text(encoding='utf-8-sig').splitlines():
            line = raw_line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            k, v = line.split('=', 1)
            k = k.strip()
            v = v.strip().strip('\'"')
            if k:
                parsed[k] = v
    except OSError:
        return {}
    _ENV_FILE_CACHE[key] = (st.st_mtime_ns, parsed)
    return parsed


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
        merged.update(_read_env_file_cached(env_path))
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
    src = os.environ if env is None else env
    raw = src.get('HERMES_AURORA_PRIMARY')
    if raw is not None and str(raw).strip() != '':
        return str(raw).strip().lower() in _TRUE_VALUES
    if env is not None:
        return False
    file_env = _load_aurora_env_file(home=home)
    raw_file = str(file_env.get('HERMES_AURORA_PRIMARY') or '').strip().lower()
    return raw_file in _TRUE_VALUES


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
    tok = _env_lookup(('HERMES_CONTROL_PLANE_TOKEN', 'HERMES_AURORA_CP_TOKEN', 'HERMES_CP_API_TOKEN'), env=env, home=home)
    return bool(tok)


def control_plane_url(
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> str:
    """Resolve Aurora Control Plane base URL."""
    url = _env_lookup(('HERMES_AURORA_CP_URL', 'HERMES_CONTROL_PLANE_URL'), env=env, home=home) or DEFAULT_CP_URL
    return url.rstrip('/')


def control_plane_token(
    *,
    env: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> Optional[str]:
    """Resolve optional Bearer token for Aurora Control Plane calls."""
    tok = _env_lookup(
        ('HERMES_CONTROL_PLANE_TOKEN', 'HERMES_AURORA_CP_TOKEN', 'HERMES_CP_API_TOKEN'),
        env=env,
        home=home,
    )
    return tok or None


def _disabled_plugins_from_config(config_path: Path) -> frozenset[str]:
    key = str(config_path)
    try:
        st = config_path.stat()
    except OSError:
        _CONFIG_DISABLED_CACHE.pop(key, None)
        return frozenset()
    cached = _CONFIG_DISABLED_CACHE.get(key)
    if cached is not None and cached[0] == st.st_mtime_ns:
        return cached[1]
    disabled: set[str] = set()
    try:
        raw_text = config_path.read_text(encoding='utf-8-sig')
        data = None
        try:
            import hermes_yaml as yaml  # type: ignore[import-not-found]
            data = yaml.safe_load(raw_text)
        except ImportError:
            try:
                import yaml  # type: ignore[import-not-found]
                data = yaml.safe_load(raw_text)
            except ImportError:
                try:
                    from ruamel.yaml import YAML
                    data = YAML(typ='safe').load(raw_text)
                except ImportError:
                    data = None
        if isinstance(data, dict):
            plugins = data.get('plugins')
            if isinstance(plugins, dict):
                items = plugins.get('disabled')
                if isinstance(items, list):
                    disabled = {str(x).strip() for x in items if str(x).strip()}
        elif data is None and raw_text:
            # Minimal fallback parser for `plugins:\n  disabled:\n    - user-steps`
            in_plugins = False
            in_disabled = False
            plugins_indent = -1
            disabled_indent = -1
            for line in raw_text.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith('#'):
                    continue
                indent = len(line) - len(line.lstrip(' '))
                if stripped.startswith('plugins:'):
                    in_plugins = True
                    in_disabled = False
                    plugins_indent = indent
                    continue
                if in_plugins and indent <= plugins_indent:
                    in_plugins = False
                    in_disabled = False
                if in_plugins and stripped.startswith('disabled:'):
                    rest = stripped[len('disabled:'):].strip()
                    if rest.startswith('[') and rest.endswith(']'):
                        for part in rest[1:-1].split(','):
                            name = part.strip().strip('\'"')
                            if name:
                                disabled.add(name)
                        in_disabled = False
                    else:
                        in_disabled = True
                        disabled_indent = indent
                    continue
                if in_disabled:
                    if indent <= disabled_indent and not stripped.startswith('-'):
                        in_disabled = False
                    elif stripped.startswith('-'):
                        name = stripped[1:].strip().strip('\'"')
                        if name:
                            disabled.add(name)
    except Exception:
        disabled = set()
    result = frozenset(disabled)
    _CONFIG_DISABLED_CACHE[key] = (st.st_mtime_ns, result)
    return result


def user_steps_disabled(
    *,
    home: Optional[Path] = None,
    plugins_root: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
) -> bool:
    """Return True when ``user-steps`` should not be imported or called.

    True when:
    - ``HERMES_AURORA_PRIMARY=1``, OR
    - ``plugins/user-steps/dashboard/plugin_api.py`` is absent on disk, OR
    - ``user-steps`` is listed under ``plugins.disabled`` in config.yaml.
    """
    if is_aurora_primary(env=env, home=home):
        return True
    root = Path(plugins_root) if plugins_root is not None else Path(__file__).resolve().parents[1]
    if not (root / 'user-steps' / 'dashboard' / 'plugin_api.py').is_file():
        return True
    h = _hermes_home(home, env)
    candidates = [h / 'config.yaml']
    if h.parent.name == 'profiles':
        candidates.append(h.parent.parent / 'config.yaml')
    for cfg in candidates:
        if 'user-steps' in _disabled_plugins_from_config(cfg):
            return True
    return False


def _normalize_choice(raw: Any, index: int) -> Optional[dict[str, Any]]:
    if isinstance(raw, str):
        label = raw.strip()
        if not label:
            return None
        return {'id': f'choice_{index}', 'label': label, 'effect': 'answer'}
    if not isinstance(raw, dict):
        return None
    cid = str(raw.get('id') or raw.get('choice_id') or f'choice_{index}').strip()
    label = str(raw.get('label') or raw.get('name') or raw.get('text') or cid).strip()
    if not cid or not label:
        return None
    raw_effect = str(raw.get('effect') or '').strip().lower()
    effect = raw_effect if raw_effect in _VALID_EFFECTS else 'answer'
    out: dict[str, Any] = {'id': cid, 'label': label, 'effect': effect}
    explain = str(raw.get('explain') or raw.get('detail') or raw.get('consequence') or '').strip()
    if explain:
        out['explain'] = explain
    action = str(raw.get('action') or raw.get('choice_action') or '').strip()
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
        if cid:
            seen_card_ids.add(str(cid))
        asks.append(ask_dict)

    for cid, card in cards_by_id.items():
        if cid in seen_card_ids:
            continue
        is_red = bool(card.get('red')) or (
            str(card.get('status') or '').lower() == 'blocked'
            and str(card.get('block_kind') or '').lower() in ('human', 'needs_input')
        )
        if not is_red:
            continue
        question = (
            card.get('blocking_question')
            or card.get('last_error')
            or card.get('title')
            or f'Card {cid} requires human action'
        )
        asks.append({
            'id': f'card:{cid}',
            'session_id': str(card.get('owning_session_id') or session_id),
            'card_id': cid,
            'title': card.get('title') or question,
            'question': question,
            'choices': normalize_choices(card.get('blocking_choices')),
            'state': 'open',
            'available_actions': list(card.get('available_actions') or ['answer', 'release', 'archive']),
            'created_at': card.get('blocked_at') or card.get('updated_at'),
        })

    header = payload.get('header') if isinstance(payload.get('header'), dict) else {}
    counts = header.get('counts') if isinstance(header.get('counts'), dict) else None
    if counts is None:
        counts = {'needs_you': len(asks)}
    else:
        counts = dict(counts)
        counts.setdefault('needs_you', len(asks))
    return asks, counts, cards_by_id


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
    raw_title = str(ask.get('title') or card_dict.get('title') or '').strip()
    if not raw_title and question:
        raw_title = question.splitlines()[0].strip()
    title = raw_title or (f'Card {card_id}' if card_id else 'Needs your decision')

    raw_scope = ask.get('scope')
    if isinstance(raw_scope, Mapping):
        scope_md = str(raw_scope.get('markdown') or '').strip()
    else:
        scope_md = str(ask.get('scope_markdown') or '').strip()
    if not scope_md and isinstance(card_dict.get('metadata'), Mapping):
        meta = card_dict['metadata']
        hr = meta.get('human_request')
        cb = meta.get('circuit_breaker')
        hr_scope = str(hr.get('scope') or '').strip() if isinstance(hr, Mapping) else ''
        if hr_scope:
            scope_md = hr_scope
        elif isinstance(cb, Mapping) and isinstance(cb.get('digest'), list) and cb['digest']:
            lines = [str(line).strip() for line in cb['digest'] if str(line).strip()]
            if lines:
                scope_md = '\n'.join(f'- {line}' for line in lines)
    if not scope_md:
        scope_md = question or title

    choices = normalize_choices(ask.get('choices'))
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

    return {
        'source': 'aurora',
        'target': 'aurora',
        'requestId': request_id,
        'ask_id': ask_id,
        'card_id': card_id,
        'session_id': resolved_session,
        'revision': revision,
        'state': state,
        'resolution': resolution,
        'title': title,
        'question': question or title,
        'choices': choices,
        'available_actions': list(ask.get('available_actions') or []),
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
            'sourceRefs': list(aliases),
        },
    }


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
        """Fetch session state from Aurora CP with clean endpoint fallback."""
        quoted = urllib.parse.quote(str(session_id), safe='')
        if include_lineage:
            try:
                data = self._request('GET', f'/v1/state/sessions/{quoted}', query={'include_lineage': True})
                return data if isinstance(data, dict) else {}
            except AuroraAsksError as exc:
                if exc.status not in (400, 404, 405, 422, 501):
                    raise
        try:
            data = self._request('GET', f'/v1/sessions/{quoted}/asks')
            if isinstance(data, dict):
                return data
            if isinstance(data, list):
                return {'asks': data}
        except AuroraAsksError as exc:
            if exc.status not in (404, 405, 501):
                raise
        try:
            data = self._request('GET', f'/v1/state/sessions/{quoted}')
            return data if isinstance(data, dict) else {}
        except AuroraAsksError as exc:
            if exc.status == 404:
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

    def get_all_state(self, *, include_archived: bool = False, limit: int = 200) -> dict[str, Any]:
        data = self._request(
            'GET',
            '/v1/state',
            query={'include_archived': include_archived, 'limit': limit},
        )
        return data if isinstance(data, dict) else {}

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
            else:
                result[session_id] = self.panel_requests(
                    session_id, ids, profile=profile, gateway=gateway
                )
        return result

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
        """Submit a human decision directly to Aurora CP ``POST /v1/state/actions``."""
        wire_ask_id, wire_card_id = normalize_decide_ids(ask_id, card_id)
        if not wire_ask_id and not wire_card_id:
            raise AuroraAsksError(400, 'decide requires ask_id or card_id')
        payload: dict[str, Any] = {
            'action': 'answer',
            'session_id': session_id,
            'ask_id': wire_ask_id,
            'card_id': wire_card_id,
            'choice_id': choice_id,
            'choice_action': choice_action,
            'answer_text': answer_text,
            'idempotency_key': idempotency_key,
            'actor': actor,
        }
        res = self._request('POST', '/v1/state/actions', body=payload)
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
        return res if isinstance(res, dict) else {'ok': True, 'raw': res}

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
                undefer_payload['reason'] = str(note).strip()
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
        return res if isinstance(res, dict) else {'ok': True, 'raw': res}


def default_client(*, env: Optional[Mapping[str, str]] = None, home: Optional[Path] = None) -> AuroraAsksClient:
    return AuroraAsksClient(env=env, home=home)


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
