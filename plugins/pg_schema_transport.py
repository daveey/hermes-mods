"""Shared stateless SQL transport for plugin DB-API adapters.

The deployed CP accepts single statements and atomic batches on /exec. Its
cumulative two-second deadline includes BEGIN, setup and COMMIT. No transaction
identifier, connection, savepoint or retry state survives an HTTP request here.
Only explicitly replay-safe callers may request transient retries.
"""
from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.request

_EXEC_PATH = re.compile(r"/v1/stores/pg-schema/[a-z_]+/exec\Z")
_RETRY_DELAYS = (0.2, 0.5, 1.0)
_TRANSIENT = (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError, TimeoutError)


def post(base_url, token, path, payload, *, timeout=30, urlopen=None,
         operational_error=RuntimeError, integrity_error=RuntimeError,
         retry_transient=False, refusal=None, sleep=None, expose_detail=True):
    """Send one stateless atomic request; never retry an ordinary write.

    Error classes and the opener belong to each adapter so its existing DB-API
    exception identity and test interception remain intact.
    """
    if not _EXEC_PATH.fullmatch(path):
        raise operational_error("only stateless pg-schema /exec requests are supported")
    if refusal:
        message = refusal(base_url)
        if message:
            raise operational_error(message)
    opener = urlopen or urllib.request.urlopen
    sleeper = sleep or time.sleep
    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    delays = _RETRY_DELAYS if retry_transient else ()
    attempt = 0
    while True:
        req = urllib.request.Request(base_url.rstrip('/') + path, data=data,
                                     headers=headers, method="POST")
        try:
            with opener(req, timeout=timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
            if not isinstance(result, dict):
                raise ValueError("expected CP response object")
            return result
        except urllib.error.HTTPError as exc:
            if exc.code in (502, 503, 504) and attempt < len(delays):
                exc.close()
                sleeper(delays[attempt])
                attempt += 1
                continue
            try:
                detail = json.loads(exc.read().decode("utf-8", errors="replace"))
            except (ValueError, OSError):
                detail = {}
            finally:
                exc.close()
            cls = integrity_error if exc.code == 409 or (isinstance(detail, dict) and detail.get('error_class') == 'IntegrityError') else operational_error
            error = cls(detail.get('detail') if expose_detail and isinstance(detail, dict) and detail.get('detail') else f'CP HTTP {exc.code}')
            setattr(error, "http_status", exc.code)
            raise error from None
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as exc:
            cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            if isinstance(cause, _TRANSIENT) and attempt < len(delays):
                sleeper(delays[attempt])
                attempt += 1
                continue
            raise operational_error(f'CP request failed ({type(exc).__name__})') from None
