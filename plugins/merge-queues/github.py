"""Minimal GitHub client: one GraphQL POST per poll and conditional (ETag) REST GETs.

Organization requests use broker ``org/github`` installation tokens (refresh before expiry,
cached at most ten minutes). Other owners use ``HERMES_MERGE_QUEUES_TOKEN``, ``GH_TOKEN``,
``GITHUB_TOKEN`` or ``gh auth token`` (cached ten minutes, in memory only). It is never logged or returned. ``transport`` is injectable for tests:
``transport(method, url, headers, body) -> (status, headers_dict, body_bytes)``.
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from typing import Callable, Dict, Optional, Tuple

API = 'https://api.github.com'
TIMEOUT_S = 20
ETAG_CACHE_MAX = 512
_TOKEN_TTL_S = 600


class GitHubError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def _urllib_transport(method, url, headers, body):
    last_exc = None
    for attempt in range(2):
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:  # noqa: S310 -- fixed https API host
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, e.read() or b''
        except (http.client.HTTPException, urllib.error.URLError, OSError, TimeoutError) as e:
            last_exc = e
            if attempt == 0 and isinstance(e, http.client.HTTPException):
                continue
            break
    raise GitHubError(f'network: {type(last_exc).__name__}') from None


def is_org(owner):
    return owner.casefold() == 'softmax-universe'


class TokenSource:
    def __init__(self, env=None, run=subprocess.run, clock=time.monotonic, wall_clock=time.time):
        self.env, self.run, self.clock = env if env is not None else os.environ, run, clock
        self.wall_clock = wall_clock
        self._cached: Optional[Tuple[str, float]] = None
        self._org_cached: Optional[Tuple[str, float, float]] = None
        self._lock = threading.Lock()

    def _org_token(self):
        with self._lock:
            if (self._org_cached and self.clock() - self._org_cached[1] < _TOKEN_TTL_S
                    and self.wall_clock() < self._org_cached[2] - 60):
                return self._org_cached[0]
            broker = shutil.which('token-broker')
            if not broker:
                raise GitHubError('org_token_unavailable')
            # Only an installation token crosses this pipe, never the App signing key.
            code = ('import json,os; from datetime import datetime; '
                    'print(json.dumps({"token":os.environ["GH_TOKEN"],'
                    '"expires_at":datetime.fromisoformat(os.environ["GITHUB_TOKEN_EXPIRES_AT"].replace("Z","+00:00")).timestamp()}))')
            try:
                import sys
                out = self.run([broker, 'exec', '--scope', 'org/github', '--reason',
                                'merge-queues: organization polling', '--', sys.executable, '-c', code],
                               capture_output=True, text=True, timeout=20)
                doc = json.loads(out.stdout or '{}')
                token, expiry = doc['token'], float(doc['expires_at'])
                if (out.returncode or not isinstance(token, str) or not token
                        or any(c.isspace() for c in token) or not expiry > self.wall_clock() + 60):
                    raise ValueError('invalid lease')
            except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
                raise GitHubError('org_token_unavailable') from None
            self._org_cached = (token, self.clock(), expiry)
            return token

    def __call__(self, owner='') -> str:
        if is_org(owner):
            return self._org_token()
        for key in ('HERMES_MERGE_QUEUES_TOKEN', 'GH_TOKEN', 'GITHUB_TOKEN'):
            v = (self.env.get(key) or '').strip()
            if v:
                return v
        with self._lock:
            if self._cached and self.clock() - self._cached[1] < _TOKEN_TTL_S:
                return self._cached[0]
            gh = shutil.which('gh')
            if not gh:
                raise GitHubError('no_token')
            try:
                out = self.run([gh, 'auth', 'token'], capture_output=True, text=True, timeout=10)
            except (OSError, subprocess.SubprocessError):
                raise GitHubError('no_token') from None
            token = (out.stdout or '').strip()
            if out.returncode != 0 or not token or any(c.isspace() for c in token):
                raise GitHubError('no_token')
            self._cached = (token, self.clock())
            return token


class RateLimit:
    def __init__(self):
        self.remaining: Optional[int] = None
        self.limit: Optional[int] = None
        self.reset_at: Optional[float] = None  # epoch seconds
        self.graphql_remaining: Optional[int] = None
        self.graphql_reset_at: Optional[float] = None
        self.last_cost: Optional[int] = None

    def from_headers(self, headers, *, graphql=False):
        try:
            rem = int(headers.get('x-ratelimit-remaining'))
            reset = float(headers.get('x-ratelimit-reset'))
        except (TypeError, ValueError):
            return
        if graphql:
            self.graphql_remaining, self.graphql_reset_at = rem, reset
        else:
            self.remaining, self.reset_at = rem, reset
            try:
                self.limit = int(headers.get('x-ratelimit-limit'))
            except (TypeError, ValueError):
                pass

    def lowest(self, now: Optional[float] = None) -> Optional[int]:
        t = time.time() if now is None else now
        vals = [v for v, reset in ((self.remaining, self.reset_at),
                                   (self.graphql_remaining, self.graphql_reset_at))
                if v is not None and (reset is None or t <= reset)]
        return min(vals) if vals else None

    def as_dict(self):
        return dict(remaining=self.lowest(), rest_remaining=self.remaining, rest_limit=self.limit,
                    rest_reset_at=self.reset_at, graphql_remaining=self.graphql_remaining,
                    graphql_reset_at=self.graphql_reset_at, last_graphql_cost=self.last_cost)


class GitHub:
    def __init__(self, token: Optional[Callable[[], str]] = None, transport=None, api=API):
        self.token = token or TokenSource()
        self.transport = transport or _urllib_transport
        self.api = api
        self._rates = {}
        self._etags: 'OrderedDict[str, Tuple[str, object]]' = OrderedDict()
        self.calls = {'graphql': 0, 'rest': 0, 'rest_304': 0}

    def rate_for(self, owner=""):
        # Match _headers routing without fetching or retaining a credential. Legacy
        # zero-argument callbacks provide one credential, regardless of owner.
        scope = ('org/github' if is_org(owner) else 'user/github') if isinstance(self.token, TokenSource) else 'callback'
        if scope not in self._rates:
            self._rates[scope] = RateLimit()
        return self._rates[scope]

    @property
    def rate(self):
        if not isinstance(self.token, TokenSource):
            return self.rate_for()
        # Global pacing/status is conservative; admission must use rate_for(owner).
        aggregate = RateLimit()
        now = time.time()
        for remaining, reset in (('remaining', 'reset_at'), ('graphql_remaining', 'graphql_reset_at')):
            active = [r for r in self._rates.values() if getattr(r, remaining) is not None
                      and (getattr(r, reset) is None or now <= getattr(r, reset))]
            if active:
                lowest = min(active, key=lambda r: getattr(r, remaining))
                setattr(aggregate, remaining, getattr(lowest, remaining))
                setattr(aggregate, reset, getattr(lowest, reset))
                if remaining == 'remaining':
                    aggregate.limit = lowest.limit
                else:
                    aggregate.last_cost = lowest.last_cost
        return aggregate

    def _headers(self, extra=None, owner=""):
        token = self.token(owner) if isinstance(self.token, TokenSource) else self.token()
        h = {'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json',
             'User-Agent': 'hermes-merge-queues', 'X-GitHub-Api-Version': '2022-11-28'}
        h.update(extra or {})
        return h

    def graphql(self, query: str, variables: Optional[Dict] = None, *, owner=""):
        body = json.dumps({'query': query, 'variables': variables or {}}).encode()
        status, headers, raw = self.transport('POST', f'{self.api}/graphql',
                                              self._headers({'Content-Type': 'application/json'}, owner=owner), body)
        self.calls['graphql'] += 1
        rate = self.rate_for(owner)
        rate.from_headers(headers, graphql=True)
        if status != 200:
            raise GitHubError(f'graphql_http_{status}', status)
        try:
            doc = json.loads(raw or b'{}')
        except ValueError:
            raise GitHubError('graphql_malformed') from None
        data = doc.get('data') or {}
        rl = data.get('rateLimit') if isinstance(data, dict) else None
        if isinstance(rl, dict):
            if isinstance(rl.get('remaining'), int):
                rate.graphql_remaining = rl['remaining']
            if isinstance(rl.get('cost'), int):
                rate.last_cost = rl['cost']
        errors = [e for e in (doc.get('errors') or []) if isinstance(e, dict)]
        if not data and errors:
            raise GitHubError('graphql_error: ' + str(errors[0].get('type') or errors[0].get('message', ''))[:120])
        return data, errors

    def rest(self, path: str, params: Optional[Dict] = None):
        """GET with If-None-Match. Returns (body, changed). A 304 returns the cached body (free on GitHub's limit)."""
        url = f'{self.api}{path}'
        if params:
            url += '?' + urllib.parse.urlencode(sorted(params.items()))
        cached = self._etags.get(url)
        extra = {'If-None-Match': cached[0]} if cached else {}
        owner = path.split('/')[2] if path.startswith('/repos/') else ''
        status, headers, raw = self.transport('GET', url, self._headers(extra, owner=owner), None)
        self.calls['rest'] += 1
        self.rate_for(owner).from_headers(headers)
        if status == 304 and cached:
            self.calls['rest_304'] += 1
            self._etags.move_to_end(url)
            return cached[1], False
        if status != 200:
            raise GitHubError(f'rest_http_{status}', status)
        try:
            body = json.loads(raw or b'null')
        except ValueError:
            raise GitHubError('rest_malformed') from None
        etag = headers.get('etag')
        if etag:
            self._etags[url] = (etag, body)
            self._etags.move_to_end(url)
            while len(self._etags) > ETAG_CACHE_MAX:
                self._etags.popitem(last=False)
        return body, True
