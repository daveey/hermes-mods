"""Thin hermes-llm Account Vault & call introspection REST proxy (/api/plugins/account-usage/*)."""
from __future__ import annotations

import functools
import json
import os
from pathlib import Path
import re
from typing import Any, Dict
import urllib.error
import urllib.parse
import urllib.request

from fastapi import APIRouter, Body, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

router = APIRouter()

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


@router.get('/')
@router.get('/ping')
def get_root() -> Dict[str, Any]:
    return {'ok': True, 'api': 3, 'features': ['vault_proxy', 'vault_only']}


@router.get('/vault/accounts')
async def get_vault_accounts(include_archived: bool = Query(False)) -> Dict[str, Any]:
    params = {'include_archived': '1'} if include_archived else None
    return await run_in_threadpool(functools.partial(_vault_request, 'GET', '/admin/v1/accounts', params=params))


@router.post('/vault/accounts')
async def post_vault_account(body: VaultAddAccountBody) -> Dict[str, Any]:
    _validate_vault_account_id(body.id)
    return await run_in_threadpool(
        functools.partial(_vault_request, 'POST', '/admin/v1/accounts', payload=body.model_dump())
    )


@router.post('/vault/accounts/{account_id}/pause')
async def post_vault_account_pause(account_id: str,
                                   body: VaultPauseBody = Body(default_factory=VaultPauseBody)) -> Dict[str, Any]:
    path = _vault_account_path(account_id, 'pause')
    return await run_in_threadpool(
        functools.partial(_vault_request, 'POST', path, payload=body.model_dump(exclude_none=True))
    )


@router.post('/vault/accounts/{account_id}/resume')
async def post_vault_account_resume(account_id: str) -> Dict[str, Any]:
    path = _vault_account_path(account_id, 'resume')
    return await run_in_threadpool(functools.partial(_vault_request, 'POST', path, payload={}))


@router.post('/vault/accounts/{account_id}/ping')
async def post_vault_account_ping(account_id: str) -> Dict[str, Any]:
    path = _vault_account_path(account_id, 'ping')
    return await run_in_threadpool(functools.partial(_vault_request, 'POST', path, payload={}, timeout=15.0))


@router.delete('/vault/accounts/{account_id}')
async def delete_vault_account(account_id: str) -> Dict[str, Any]:
    path = _vault_account_path(account_id)
    return await run_in_threadpool(functools.partial(_vault_request, 'DELETE', path))


@router.get('/vault/calls')
async def get_vault_calls(limit: int = Query(30, ge=1, le=200),
                          provider: str = Query('', max_length=64), account: str = Query('', max_length=256),
                          outcome: str = Query('', max_length=64), lane: str = Query('', max_length=128),
                          workload: str = Query('', max_length=64)) -> Dict[str, Any]:
    params = {'limit': limit, 'provider': provider, 'account': account, 'outcome': outcome, 'lane': lane,
              'workload': workload}
    return await run_in_threadpool(functools.partial(_vault_request, 'GET', '/v1/introspect/calls', params=params))
