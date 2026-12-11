"""GET /api/plugins/account-usage/last -> {provider: {entry_id, label, at}} (no secrets)."""
from __future__ import annotations

import json
import os
from types import SimpleNamespace
from typing import Any, Dict

from fastapi import APIRouter

router = APIRouter()


def _path() -> str:
    try:
        from hermes_constants import get_hermes_home
        return os.path.join(str(get_hermes_home()), "account_usage_last.json")
    except Exception:
        return os.path.expanduser("~/.hermes/account_usage_last.json")


@router.get("/last")
async def last() -> Dict[str, Any]:
    try:
        with open(_path()) as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


# A single module identity is shared by REST and future execution integration.
# Importing defines primitives only; it installs no client factory or middleware.
import importlib.util
from pathlib import Path
import sys
import functools
from fastapi import Body, Depends, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool


# Thread lanes (core ``hermes_cli.web_thread_lanes``): the bar's forecast and selection reads get their own thread
# budget and a queue deadline (503 + Retry-After, never started) instead of the shared AnyIO pool, which slow
# reads filled for ~2 h on 2026-11-21. A core without lanes keeps the shared pool, as before. [daveey]
try:
    from hermes_cli.web_thread_lanes import run_in_lane as _run_in_lane
except ImportError:  # core before thread lanes
    _run_in_lane = None


async def _on_lane(lane, fn, *args, request=None, deadline=None, **kwargs):
    if _run_in_lane is None:
        return await run_in_threadpool(functools.partial(fn, *args, **kwargs))
    return await _run_in_lane(lane, fn, *args, request=request, deadline=deadline, **kwargs)


# The selection store is its own sqlite file with a 10 s lock timeout: the short-deadline probe lane, never
# the control lane (which must not wait on a lock). A busy lane answers 503; the bar keeps its last value.
_SELECTION_DEADLINE_S = 5.0
from pydantic import BaseModel, ConfigDict, Field, StrictInt


def load_selection_module():
    name = 'account_usage_selection'
    mod = sys.modules.get(name)
    if mod is None or getattr(mod, "_hermes_loading", False):
        import threading as _hermes_threading
        with sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
            mod = sys.modules.get(name)
            if mod is None or getattr(mod, "_hermes_loading", False):
                spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / 'selection.py')
                module = importlib.util.module_from_spec(spec)
                module._hermes_loading = True
                _prev_mod = sys.modules.get(spec.name)
                sys.modules[spec.name] = module
                try:
                    spec.loader.exec_module(module)
                except BaseException:
                    if _prev_mod is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = _prev_mod
                    raise
                finally:
                    module.__dict__.pop('_hermes_loading', None)
                mod = module
    return mod


_selection = load_selection_module()


class SelectionBody(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    session_id: str = Field(min_length=1, max_length=256)
    provider: str = Field(min_length=1, max_length=64)
    account_id: str = Field(min_length=1, max_length=512)
    expected_revision: StrictInt = Field(ge=0)


def selection_service():
    # Core plugin mounting binds _plugin_route_secret_scope (?profile=).
    # No body/query filesystem path, durable session id, or credential id is trusted.
    from hermes_constants import get_hermes_home
    return _selection.SelectionService(get_hermes_home())


def _call(service, method, *args, **kwargs):
    try:
        return getattr(service, method)(*args, **kwargs)
    except _selection.SelectionConflict as exc:
        raise HTTPException(409, detail=str(exc)) from None
    except _selection.SelectionRejected as exc:
        raise HTTPException(400, detail=str(exc)) from None
    except Exception:
        # Never echo raw loader/SQL/credential exceptions through HTTP.
        raise HTTPException(503, detail='Account selection is unavailable; reconnect the chat or retry') from None


@router.get('/selection')
async def get_selection(request: Request, session_id: str = Query(min_length=1, max_length=256),
                        service=Depends(selection_service)):
    return await _on_lane('probe', _call, service, 'get', session_id, request=request,
                          deadline=_SELECTION_DEADLINE_S)


@router.put('/selection')
def put_selection(body: SelectionBody, service=Depends(selection_service)):
    return _call(service, 'put', body.session_id, provider=body.provider,
                 account_id=body.account_id, expected_revision=body.expected_revision)


@router.delete('/selection')
def delete_selection(session_id: str = Query(min_length=1, max_length=256),
                     expected_revision: int = Query(ge=0), service=Depends(selection_service)):
    return _call(service, 'delete', session_id, expected_revision=expected_revision)


# ── Reconnect: renew a disconnected account's OAuth grant in place ─────────────

RECONNECT_PROVIDERS = frozenset({'anthropic', 'openai-codex'})
# Core dashboard OAuth: openai-codex is device_code; anthropic is external (no in-app PKCE).
AUTH_FLOWS = {'anthropic': 'external', 'openai-codex': 'device_code'}
_DEAD_MARKERS = ('invalid_grant', 'revoked', 'unauthorized', 'invalid_token', 'expired_token')
_QUOTA_MARKERS = ('quota', 'rate_limit', 'usage_limit', 'billing', 'exhausted')


@router.get('/ping')
def ping() -> Dict[str, Any]:
    return {'api': 2, 'features': ['reconnect_status', 'auth_launch', 'reconnect_removed', 'sign_in_route',
                                   'credential_health', 'vault_proxy']}


class ReconnectBody(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    provider: str = Field(min_length=1, max_length=64)
    account_id: str = Field(min_length=1, max_length=512)


def _pool_tools():
    """(load_pool, identity_for, STATUS_DEAD, is_disabled|None) from core; tests stub it."""
    from agent.account_usage_cache import _identity_id_for
    from agent.credential_pool import STATUS_DEAD, load_pool
    try:
        from agent.credential_pool_disabled import is_credential_disabled
    except ImportError:
        is_credential_disabled = None
    return load_pool, _identity_id_for, STATUS_DEAD, is_credential_disabled


def _unpack_pool_tools(tools):
    """Accept the 3-tuple tests pass, or an optional 4th ``is_disabled(provider, entry)``."""
    load_pool, identity_for, status_dead, *rest = tools or _pool_tools()
    return load_pool, identity_for, status_dead, rest[0] if rest else None


def _blob(*parts: Any) -> str:
    return ' '.join(str(p or '').lower() for p in parts)


def _looks_dead(text: str) -> bool:
    return any(m in text for m in _DEAD_MARKERS)


def _looks_quota(text: str) -> bool:
    return any(m in text for m in _QUOTA_MARKERS) and not _looks_dead(text)


def classify_refresh(*, refreshed: Any, entry: Any, status_dead: Any, exc: BaseException | None = None,
                     removed: bool = False) -> str:
    """Map one credential refresh to a reconnect status. Never echoes secrets.

    ``removed``: the row left the pool during the refresh. Core quarantines a singleton-seeded row
    (Codex ``device_code``) whose refresh token was terminally rejected by dropping it and returning
    None, so no DEAD row survives to read: that is a dead grant, not a transient error."""
    if removed and refreshed is None:
        return 'needs_sign_in'
    if exc is not None:
        text = _blob(type(exc).__name__, exc)
        if _looks_dead(text):
            return 'needs_sign_in'
        if _looks_quota(text):
            return 'quota'
        return 'transient'
    src = refreshed if refreshed is not None else entry
    status = getattr(src, 'last_status', None)
    extra = getattr(src, 'extra', None)
    reason = _blob(
        getattr(src, 'last_error_reason', None),
        getattr(src, 'last_error_code', None),
        extra.get('failure_reason') if isinstance(extra, dict) else None,
    )
    code = getattr(src, 'last_error_code', None)
    if status == status_dead or _looks_dead(reason):
        return 'needs_sign_in'
    if refreshed is not None and status != 'exhausted':
        return 'renewed'
    if status == 'exhausted':
        if code in (401, 403):
            return 'needs_sign_in'
        if _looks_quota(reason) or code in (429,):
            return 'quota'
        return 'transient'
    if refreshed is None:
        return 'transient'
    return 'renewed'


def _pick_status(renewed: int, statuses: list[str]) -> str:
    if renewed:
        return 'renewed'
    for name in ('needs_sign_in', 'transient', 'quota', 'disabled'):
        if name in statuses:
            return name
    return 'unsupported'


def sign_in_route(dead: list[tuple[Any, bool]], provider: str = 'openai-codex') -> Dict[str, Any]:
    """Where a fresh sign-in for this account's dead rows must be written.

    ``dead``: ``(pool row, left the pool)`` for each row whose grant is dead. The wire account id
    is not a pool row id, so the row is named here, by the backend that just matched it:
    - ``target``: one ``manual:*`` row this profile owns. Core replaces that exact row
      (``/start`` with ``credential_id``); an ordinary login would add a second row beside it.
    - ``singleton``: the row was seeded from the provider's own sign-in state (``device_code``),
      or core already dropped it. The ordinary login rewrites that state and reseeds the row.
    - ``unsupported``: any other owner (env, borrowed, relayed), or several manual rows: no
      sign-in started from this panel can be bound to the right place.

    Anthropic has no ordinary in-app login to fall back on (core: flow ``external``), so it is
    ``target`` or ``unsupported``, never ``singleton``.
    """
    if not dead:
        return {'mode': 'unsupported'}
    manual = [e for e, gone in dead if not gone and str(getattr(e, 'source', '') or '').startswith('manual:')]
    seeded = [e for e, gone in dead if gone or str(getattr(e, 'source', '') or '') == 'device_code']
    if len(manual) == 1 and len(dead) == 1 and getattr(manual[0], 'id', None):
        return {'mode': 'target', 'credential_id': str(manual[0].id)}
    if len(seeded) == len(dead) and AUTH_FLOWS.get(provider) == 'device_code':
        return {'mode': 'singleton'}
    return {'mode': 'unsupported'}


def reconnect_account(provider: str, account_id: str, tools=None) -> Dict[str, Any]:
    """Force-refresh every pooled OAuth credential of one account (the wire ``accounts[].id``).

    Same effect as ``hermes auth refresh <provider> <entry>``: a live refresh token mints new
    tokens and clears the entry's local block. Distinguishes a dead/revoked grant
    (``needs_sign_in``), a transient refresh error, quota exhaustion, and a disabled row.
    Never returns tokens, raw errors, CLI commands or entry secrets."""
    if provider not in RECONNECT_PROVIDERS:
        raise HTTPException(400, detail=f'Reconnect is not supported for {provider}')
    try:
        load_pool, identity_for, status_dead, is_disabled = _unpack_pool_tools(tools)
        pool = load_pool(provider)
        matches = [e for e in pool.entries() if identity_for(provider, e) == account_id]
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, detail='Credential pool is unavailable; retry') from None
    if not matches:
        raise HTTPException(404, detail='Account not found; refresh the panel')
    renewed = removed = 0
    statuses: list[str] = []
    dead: list[tuple[Any, bool]] = []
    for item in matches:
        if getattr(item, 'auth_type', None) != 'oauth' or not getattr(item, 'refresh_token', None):
            continue
        if is_disabled and is_disabled(provider, item):
            statuses.append('disabled')
            continue
        exc: BaseException | None = None
        try:
            refreshed = pool.try_refresh_matching(credential_id=item.id)
        except Exception as err:  # noqa: BLE001 - classified, never echoed
            refreshed, exc = None, err
        # Re-read: core swallows refresh errors and records the outcome on the pool row (or drops it).
        try:
            current = next((e for e in pool.entries() if getattr(e, 'id', None) == item.id), None)
            gone = current is None
        except Exception:  # noqa: BLE001 - an unreadable pool proves nothing about the grant
            current, gone = item, False
        status = classify_refresh(refreshed=refreshed, entry=current if current is not None else item,
                                  status_dead=status_dead, exc=exc, removed=gone)
        removed += 1 if gone and status == 'needs_sign_in' else 0
        if status == 'needs_sign_in':
            dead.append((current if current is not None else item, gone))
        statuses.append(status)
        if status == 'renewed':
            renewed += 1
    overall = _pick_status(renewed, statuses)
    return {
        'ok': overall == 'renewed',
        'status': overall,
        'renewed': renewed,
        'needs_sign_in': overall == 'needs_sign_in',
        # Rows core dropped for a dead grant: the account may vanish from the panel's next read.
        'removed': removed,
        'account_id': account_id,
        'provider': provider,
        'label': str(getattr(matches[0], 'label', '') or ''),
        'auth_flow': AUTH_FLOWS.get(provider),
        # Only for a dead grant: which stored row a new sign-in must repair.
        **({'sign_in': sign_in_route(dead, provider)} if overall == 'needs_sign_in' else {}),
    }


@router.post('/reconnect')
def post_reconnect(body: ReconnectBody):
    return reconnect_account(body.provider, body.account_id)


class CredentialHealthBody(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    provider: str = Field(min_length=1, max_length=64)
    credential_id: str = Field(min_length=1, max_length=128, pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]*$')


def _health_tools():
    """Read-only (load_pool, identity_for, STATUS_DEAD, is_disabled|None) for a health readback.

    Rows come from the persisted pool, never core's ``load_pool``: that loader can seed, heal
    (Anthropic single-use grant forks) and save auth.json, and a readback must change nothing."""
    from agent.account_usage_cache import _identity_id_for
    from agent.credential_pool import STATUS_DEAD, PooledCredential
    from hermes_cli.auth import read_credential_pool
    try:
        from agent.credential_pool_disabled import is_credential_disabled
    except ImportError:
        is_credential_disabled = None

    def load_pool(provider):
        rows = read_credential_pool(provider)
        entries = [PooledCredential.from_dict(provider, r) for r in (rows if isinstance(rows, list) else [])
                   if isinstance(r, dict)]
        return SimpleNamespace(entries=lambda: entries)
    return load_pool, _identity_id_for, STATUS_DEAD, is_credential_disabled


def credential_health(provider: str, credential_id: str, tools=None) -> Dict[str, Any]:
    """What one stored pool row looks like now, by its row id. No refresh, no network, no write.

    A sign-in that replaced a row in place keeps the row id but can change the wire account id
    (an Anthropic id is a token fingerprint). The panel asks by row id after such a sign-in and
    gets the account id that row has now, so it follows the row instead of guessing by label.
    ``status``: ``ok`` | ``needs_sign_in`` | ``quota`` | ``disabled`` | ``unknown``.
    Never returns tokens, raw errors or entry secrets."""
    if provider not in RECONNECT_PROVIDERS:
        raise HTTPException(400, detail=f'Reconnect is not supported for {provider}')
    try:
        load_pool, identity_for, status_dead, is_disabled = _unpack_pool_tools(tools or _health_tools())
        row = next((e for e in load_pool(provider).entries() if str(getattr(e, 'id', '') or '') == credential_id), None)
        account_id = identity_for(provider, row) if row is not None else None
        disabled = bool(row is not None and is_disabled and is_disabled(provider, row))
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, detail='Credential pool is unavailable; retry') from None
    if row is None:
        return {'found': False, 'provider': provider, 'credential_id': credential_id, 'account_id': None,
                'status': 'unknown'}
    if disabled:
        status = 'disabled'
    else:
        seen = classify_refresh(refreshed=row, entry=row, status_dead=status_dead)
        status = {'renewed': 'ok', 'needs_sign_in': 'needs_sign_in', 'quota': 'quota'}.get(seen, 'unknown')
    return {'found': True, 'provider': provider, 'credential_id': credential_id,
            'account_id': str(account_id) if account_id else None, 'status': status}


@router.post('/credential-health')
def post_credential_health(body: CredentialHealthBody):
    return credential_health(body.provider, body.credential_id)


# ── Disable: keep an account out of use without removing it (``hermes auth disable``) ──

DISABLE_PROVIDERS = frozenset({'anthropic', 'openai-codex', 'xai-oauth'})


class DisableBody(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    provider: str = Field(min_length=1, max_length=64)
    account_id: str = Field(min_length=1, max_length=512)
    disabled: bool


def _disable_tools(read_only: bool = False):
    """(load_pool, identity_for, is_disabled, set_disabled) from core, or None on a core without the feature.

    ``read_only`` (the 30 s panel poll): rows come from the persisted pool, never ``load_pool`` (which can
    seed, heal and save auth.json), and nothing is read for a provider with no disable record."""
    try:
        from agent.credential_pool_disabled import disabled_keys, is_credential_disabled, set_credential_disabled
    except ImportError:
        return None
    from agent.account_usage_cache import _identity_id_for
    from agent.credential_pool import PooledCredential, load_pool
    if read_only:
        from hermes_cli.auth import read_credential_pool

        def load_pool(provider):  # noqa: F811 - read-only stand-in with the same .entries() shape
            ids, labels = disabled_keys(provider)[:2]
            rows = read_credential_pool(provider) if ids or labels else []
            entries = [PooledCredential.from_dict(provider, r) for r in (rows if isinstance(rows, list) else [])
                       if isinstance(r, dict)]
            return SimpleNamespace(entries=lambda: entries)
    return load_pool, _identity_id_for, is_credential_disabled, set_credential_disabled


def disabled_accounts(tools=None) -> Dict[str, Any]:
    """``{supported, accounts: {provider: [account_id, ...]}}``: account ids with every row disabled."""
    tools = tools if tools is not None else _disable_tools(read_only=True)
    if tools is None:
        return {'supported': False, 'accounts': {}}
    load_pool, identity_for, is_disabled, _set = tools
    out: Dict[str, list] = {}
    for provider in sorted(DISABLE_PROVIDERS):
        try:
            entries = load_pool(provider).entries()
        except Exception:
            continue  # one unreadable pool must not hide the others' state
        by_id: Dict[str, list] = {}
        for e in entries:
            by_id.setdefault(identity_for(provider, e), []).append(bool(is_disabled(provider, e)))
        ids = sorted(i for i, flags in by_id.items() if i and flags and all(flags))
        if ids:
            out[provider] = ids
    return {'supported': True, 'accounts': out}


def set_account_disabled(provider: str, account_id: str, disabled: bool, tools=None) -> Dict[str, Any]:
    """Disable/enable every pooled row of one account (the wire ``accounts[].id``). No secrets returned."""
    if provider not in DISABLE_PROVIDERS:
        raise HTTPException(400, detail=f'Disabling is not supported for {provider}')
    tools = tools if tools is not None else _disable_tools()
    if tools is None:
        raise HTTPException(501, detail='This Hermes core has no account disabling; update Hermes')
    load_pool, identity_for, is_disabled, set_disabled = tools
    try:
        matches = [e for e in load_pool(provider).entries() if identity_for(provider, e) == account_id]
    except Exception:
        raise HTTPException(503, detail='Credential pool is unavailable; retry') from None
    if not matches:
        raise HTTPException(404, detail='Account not found; refresh the panel')
    changed = sum(1 for e in matches if set_disabled(provider, e, disabled))
    still = [bool(is_disabled(provider, e)) for e in matches]
    # A global-root record can keep a row disabled after a profile-level enable.
    ok = all(still) if disabled else not any(still)
    return {'ok': ok, 'changed': changed, 'disabled': all(still)}


@router.get('/disabled')
def get_disabled():
    return disabled_accounts()


@router.post('/disabled')
def post_disabled(body: DisableBody):
    return set_account_disabled(body.provider, body.account_id, body.disabled)


# ── forecast (weekly quota left + whether it lasts to the resets) ─────────────

def _forecast_module():
    name = 'account_usage_forecast'
    mod = sys.modules.get(name)
    if mod is None or getattr(mod, "_hermes_loading", False):
        import threading as _hermes_threading
        with sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
            mod = sys.modules.get(name)
            if mod is None or getattr(mod, "_hermes_loading", False):
                spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / 'forecast.py')
                module = importlib.util.module_from_spec(spec)
                module._hermes_loading = True
                _prev_mod = sys.modules.get(spec.name)
                sys.modules[spec.name] = module
                try:
                    spec.loader.exec_module(module)
                except BaseException:
                    if _prev_mod is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = _prev_mod
                    raise
                finally:
                    module.__dict__.pop('_hermes_loading', None)
                mod = module
    return mod


def _home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(str(get_hermes_home()))
    except Exception:
        return Path(os.path.expanduser('~/.hermes'))


class ForecastAccount(BaseModel):
    model_config = ConfigDict(extra='ignore')
    label: str = Field(default='', max_length=512)
    id: str = Field(default='', max_length=512)
    state: str = Field(default='unknown', max_length=32)
    disabled: bool = False
    week_used: float | None = None
    week_resets_at: str | None = Field(default=None, max_length=64)
    resets_at: str | None = Field(default=None, max_length=64)


class ForecastProvider(BaseModel):
    model_config = ConfigDict(extra='ignore')
    slug: str = Field(min_length=1, max_length=64)
    accounts: list[ForecastAccount] = Field(default_factory=list, max_length=64)


class ForecastBody(BaseModel):
    model_config = ConfigDict(extra='ignore')
    providers: list[ForecastProvider] = Field(default_factory=list, max_length=16)


# ``from __future__ import annotations`` + a by-path load (no sys.modules entry): resolve the nested models here.
ForecastProvider.model_rebuild()
ForecastBody.model_rebuild()


def forecasts(body: ForecastBody, home: Path | None = None, now: float | None = None) -> Dict[str, Any]:
    """``{slug: forecast}`` for every posted provider; one failing provider never hides the others."""
    mod, home = _forecast_module(), home or _home()
    out: Dict[str, Any] = {}
    for p in body.providers:
        try:
            out[p.slug] = mod.forecast(home, p.slug, [a.model_dump() for a in p.accounts], now)
        except Exception as exc:  # noqa: BLE001 - surfaced per provider, never a 500 for the whole bar
            out[p.slug] = {'verdict': 'error', 'error': type(exc).__name__}
    return out


@router.post('/forecast')
async def post_forecast(body: ForecastBody, request: Request):
    # Small reads (the weekly windows + a 0.5 s-bounded pacing history): the control lane, so the bar's
    # sparklines keep loading while slow session/kanban reads fill the shared pool.
    return await _on_lane('control', forecasts, body, request=request)


# ── hermes-llm vault & call introspection proxy (/vault/*) ───────────────────

import re  # noqa: E402
import urllib.error  # noqa: E402
import urllib.parse  # noqa: E402
import urllib.request  # noqa: E402

_VAULT_SECRET_KEYS = frozenset({
    'credentials', 'credentials_ciphertext', 'access_token', 'refresh_token', 'api_key', 'token',
    'client_secret', 'authorization', 'secret', 'password', 'id_token',
})
_VAULT_ID_RE = re.compile(r'^[A-Za-z0-9._:@-]{1,256}$')
_FORBIDDEN_VAULT_IDS = frozenset({'.', '..', 'import-hermes'})
_SECRET_TEXT_RE = re.compile(
    r'(?i)\bBearer\s+\S+|\bsk-(?:ant-)?[A-Za-z0-9_-]+|\bhllm_\S+|\bhlm_\S+|\bAIza[A-Za-z0-9_-]+'
)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_VAULT_NO_REDIRECT_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    _NoRedirectHandler(),
)


def _normalize_hermes_llm_url(raw: str) -> str:
    s = str(raw or '').strip()
    u = urllib.parse.urlsplit(s)
    if u.scheme not in ('http', 'https') or not u.hostname or u.username or u.password or u.query or u.fragment:
        raise ValueError('Invalid HERMES_LLM_URL')
    try:
        _ = u.port
    except ValueError as exc:
        raise ValueError('Invalid HERMES_LLM_URL port') from exc
    path = u.path.rstrip('/')
    if path == '/v1' or path.endswith('/v1'):
        path = path[:-3]
    return urllib.parse.urlunsplit((u.scheme, u.netloc, path, '', '')).rstrip('/')


def _hermes_llm_url() -> str:
    raw = os.environ.get('HERMES_LLM_URL', '').strip()
    return _normalize_hermes_llm_url(raw) if raw else 'http://127.0.0.1:8765'


def _hermes_llm_token() -> str:
    tok = os.environ.get('HERMES_LLM_TOKEN', '').strip()
    if tok:
        return tok
    try:
        return (Path.home() / '.config' / 'hermes-llm' / 'token').read_text(encoding='utf-8').strip()
    except OSError:
        return ''


def _scrub_secret_text(text: str) -> str:
    return _SECRET_TEXT_RE.sub('[REDACTED]', str(text or ''))


def _scrub_vault(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _scrub_vault(v) for k, v in value.items() if str(k).lower() not in _VAULT_SECRET_KEYS}
    if isinstance(value, list):
        return [_scrub_vault(item) for item in value]
    return value


def _open_vault_url(req: urllib.request.Request, timeout: float):
    if getattr(urllib.request.urlopen, '__module__', '') == 'urllib.request':
        return _VAULT_NO_REDIRECT_OPENER.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _vault_request(method: str, endpoint: str, *, payload: Dict[str, Any] | None = None,
                   params: Dict[str, Any] | None = None, timeout: float = 10.0) -> Dict[str, Any]:
    try:
        base_url = _hermes_llm_url()
    except ValueError:
        raise HTTPException(status_code=503, detail='Invalid HERMES_LLM_URL configuration') from None
    url = f"{base_url}{endpoint}"
    clean_params = {k: v for k, v in (params or {}).items() if v not in (None, '')}
    if clean_params:
        url = f"{url}?{urllib.parse.urlencode(clean_params)}"
    headers = {'Accept': 'application/json'}
    tok = _hermes_llm_token()
    if tok:
        headers['Authorization'] = f'Bearer {tok}'
    raw_body = None
    if payload is not None:
        raw_body = json.dumps(payload).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=raw_body, headers=headers, method=method)
    try:
        with _open_vault_url(req, timeout=timeout) as resp:
            raw = resp.read()
        parsed = json.loads(raw.decode('utf-8')) if raw else {}
        return _scrub_vault(parsed) if isinstance(parsed, dict) else {'data': _scrub_vault(parsed)}
    except urllib.error.HTTPError as exc:
        detail = f'Vault request failed ({exc.code})'
        try:
            err_body = json.loads(exc.read().decode('utf-8', errors='replace'))
            if isinstance(err_body, dict):
                msg = err_body.get('error') or err_body.get('detail')
                if isinstance(msg, str) and msg.strip():
                    detail = _scrub_secret_text(msg.strip())[:240]
        except Exception:
            pass
        raise HTTPException(status_code=exc.code if 400 <= exc.code < 600 else 502, detail=detail) from None
    except Exception:
        raise HTTPException(status_code=503, detail='hermes-llm vault is unavailable') from None


def _validate_vault_account_id(account_id: str) -> str:
    aid = str(account_id or '').strip()
    if not _VAULT_ID_RE.fullmatch(aid) or aid in _FORBIDDEN_VAULT_IDS:
        raise HTTPException(status_code=400, detail='Invalid account_id')
    return aid


def _vault_account_path(account_id: str, action: str = '') -> str:
    aid = _validate_vault_account_id(account_id)
    encoded = urllib.parse.quote(aid, safe='')
    return f'/admin/v1/accounts/{encoded}/{action}' if action else f'/admin/v1/accounts/{encoded}'


class VaultAddAccountBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(min_length=1, max_length=256, pattern=r'^[A-Za-z0-9._:@-]+$')
    provider: str = Field(min_length=1, max_length=64, pattern=r'^[A-Za-z0-9._-]+$')
    auth_kind: str = Field(pattern=r'^(oauth|api_key)$')
    label: str = Field(default='', max_length=256)
    credentials: Dict[str, str] = Field(min_length=1, max_length=8)


class VaultPauseBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    duration_sec: float | None = Field(default=None, gt=0.0, le=365 * 86400.0)
    reason: str = Field(default='', max_length=256)


VaultAddAccountBody.model_rebuild()
VaultPauseBody.model_rebuild()


@router.get('/vault/accounts')
async def get_vault_accounts(request: Request, include_archived: bool = Query(False)) -> Dict[str, Any]:
    params = {'include_archived': '1'} if include_archived else None
    return await _on_lane('control', _vault_request, 'GET', '/admin/v1/accounts', params=params, request=request)


@router.post('/vault/accounts')
async def post_vault_account(request: Request, body: VaultAddAccountBody) -> Dict[str, Any]:
    _validate_vault_account_id(body.id)
    return await _on_lane('control', _vault_request, 'POST', '/admin/v1/accounts', payload=body.model_dump(),
                          request=request)


@router.post('/vault/accounts/{account_id}/pause')
async def post_vault_account_pause(account_id: str, request: Request,
                                   body: VaultPauseBody = Body(default_factory=VaultPauseBody)) -> Dict[str, Any]:
    path = _vault_account_path(account_id, 'pause')
    return await _on_lane('control', _vault_request, 'POST', path, payload=body.model_dump(exclude_none=True),
                          request=request)


@router.post('/vault/accounts/{account_id}/resume')
async def post_vault_account_resume(account_id: str, request: Request) -> Dict[str, Any]:
    path = _vault_account_path(account_id, 'resume')
    return await _on_lane('control', _vault_request, 'POST', path, payload={}, request=request)


@router.post('/vault/accounts/{account_id}/ping')
async def post_vault_account_ping(account_id: str, request: Request) -> Dict[str, Any]:
    path = _vault_account_path(account_id, 'ping')
    return await _on_lane('control', _vault_request, 'POST', path, payload={}, timeout=15.0, request=request)


@router.delete('/vault/accounts/{account_id}')
async def delete_vault_account(account_id: str, request: Request) -> Dict[str, Any]:
    path = _vault_account_path(account_id)
    return await _on_lane('control', _vault_request, 'DELETE', path, request=request)


@router.get('/vault/calls')
async def get_vault_calls(request: Request, limit: int = Query(30, ge=1, le=200),
                          provider: str = Query('', max_length=64), account: str = Query('', max_length=256),
                          outcome: str = Query('', max_length=64), lane: str = Query('', max_length=128),
                          workload: str = Query('', max_length=64)) -> Dict[str, Any]:
    params = {'limit': limit, 'provider': provider, 'account': account, 'outcome': outcome, 'lane': lane,
              'workload': workload}
    return await _on_lane('control', _vault_request, 'GET', '/v1/introspect/calls', params=params, request=request)
