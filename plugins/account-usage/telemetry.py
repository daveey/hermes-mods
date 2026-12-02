"""Loopback quota exporter using the SAME weekly projection as the account-usage panel.

Run through the Hermes managed runtime (the usage reader needs core). No routing decisions
or credential mutations are made here: direct read-only usage fetches never run recovery.
Unknown/stale usage is omitted, never treated as zero. Only closed-set provider labels leave
this process; account identifiers exist only as inputs to the existing forecast module.
"""
from __future__ import annotations

import argparse
import importlib.util
import math
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Desktop marks xAI/Gemini status-only: access checks are NOT quota forecasts.
PROVIDERS = ("anthropic", "openai-codex")
INTERVAL = 60
MAX_AGE = 180
SOURCE_MAX_AGE = 300
REMAINING = "hermes_llm_quota_remaining_ratio"
RUNWAY = "hermes_llm_quota_runway_seconds"


def forecast_module():
    key = "quota_forecast"
    mod = sys.modules.get(key)
    if mod is None or getattr(mod, "_hermes_loading", False):
        with sys.__dict__.setdefault("_hermes_mods_load_lock", threading.RLock()):
            mod = sys.modules.get(key)
            if mod is None or getattr(mod, "_hermes_loading", False):
                spec = importlib.util.spec_from_file_location(key, Path(__file__).with_name("forecast.py"))
                assert spec is not None and spec.loader is not None
                mod = importlib.util.module_from_spec(spec)
                mod._hermes_loading = True
                _prev_mod = sys.modules.get(spec.name)
                sys.modules[spec.name] = mod
                try:
                    spec.loader.exec_module(mod)
                except BaseException:
                    if _prev_mod is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = _prev_mod
                    raise
                finally:
                    mod.__dict__.pop("_hermes_loading", None)
    return mod


def forecast_accounts(accounts):
    """Mirror Desktop forecastRequest: weekly account windows, no model-scoped windows."""
    result = []
    for a in accounts:
        windows = [w for w in a.get("windows", []) if w.get("scope") != "model"
                   and "fable" not in str(w.get("label", "")).lower()
                   and "week" in str(w.get("label", "")).lower()]
        w = windows[0] if windows else {}
        result.append({"id": a.get("id", ""), "label": a.get("label", ""),
                       "state": a.get("state", "unknown"), "disabled": bool(a.get("disabled")),
                       "week_used": w.get("used_percent"), "week_resets_at": w.get("resets_at"),
                       "resets_at": a.get("resets_at")})
    return result


def collect(home, rows, mod, now):
    out = [f"# TYPE {REMAINING} gauge", f"# TYPE {RUNWAY} gauge"]
    for row in rows:
        provider = row.get("slug")
        if provider not in PROVIDERS:
            continue
        usage = row.get("usage", {})
        source_accounts = usage.get("accounts")
        if source_accounts is None and isinstance(usage.get("windows"), list):
            windows = usage["windows"]
            limited = any(w.get("scope") != "model" and 'fable' not in str(w.get('label', '')).lower()
                          and float(w.get('used_percent') or 0) >= 100 for w in windows)
            source_accounts = [{"id": provider, "label": row.get("name") or provider,
                                "state": "limited" if limited else "ready", "windows": windows,
                                "observed_at": usage.get("observed_at")}]
        accounts = forecast_accounts(source_accounts or [])
        enabled = [a for a in accounts if not a["disabled"] and a["state"] != "unavailable"]
        # Partial/unknown usage must not look like full headroom or a depleted pool.
        if not enabled or any(a["week_used"] is None or not math.isfinite(float(a["week_used"])) for a in enabled):
            continue
        # Use real snapshot time, never collection time. Retained cache after a
        # failed refresh must neither pass source freshness nor add fake history.
        stamps = [a.get("observed_at") for a in source_accounts
                  if not a.get("disabled") and a.get("state") != "unavailable"]
        if any(not isinstance(t, (int, float)) or not math.isfinite(t)
               or not 0 <= now - t <= SOURCE_MAX_AGE for t in stamps):
            continue
        observed = min(stamps)
        fc = mod.forecast(home, provider, accounts, observed)
        left = float(fc["left"]) / (100 * len(enabled))
        out.append(f'{REMAINING}{{provider="{provider}"}} {max(0, min(1, left)):.17g}')
        out.append(f'hermes_llm_quota_observed_timestamp_seconds{{provider="{provider}"}} {observed:.17g}')
        # None runout on a learned projection means no exhaustion in the 168h horizon,
        # not zero runway and not a claim of unlimited quota. Export the lower bound plus
        # an explicit censor flag. Learning has NO runway sample.
        if fc.get("burn_per_h") is not None:
            censored = fc.get("runout_h") is None
            runway = (mod.HORIZON_H if censored else fc["runout_h"]) * 3600
            out.append(f'{RUNWAY}{{provider="{provider}"}} {runway:.17g}')
            # Temporary parity reference: raw account-usage forecast output in its native
            # hours. No new forecast/history model. Censored values use the same horizon.
            reference_h = mod.HORIZON_H if censored else fc["runout_h"]
            out.append(f'hermes_llm_quota_forecast_runout_hours{{provider="{provider}"}} {reference_h:.17g}')
            out.append(f'hermes_llm_quota_runway_censored{{provider="{provider}"}} {int(censored)}')
    return "\n".join(out) + "\n"


def inventory_rows():
    """Observe persisted pool entries WITHOUT load_pool or the recovery refresh worker.

    Those convenience paths can heal/save auth.json or clear quota benches. Fetch the
    read_only usage variant directly instead; only its in-memory usage cache is updated.
    State/dedupe rules mirror inventory and the panel's disable overlay.
    """
    from concurrent.futures import ThreadPoolExecutor
    from agent.account_usage import fetch_account_usage
    from agent.account_usage_cache import _identity_id_for, cached_account_usage, snapshot_is_stale
    from agent.credential_pool import PooledCredential, STATUS_DEAD, _exhausted_until
    try:
        from agent.credential_pool_disabled import is_credential_disabled
    except ImportError:
        def is_credential_disabled(*_args, **_kwargs):
            return False
    from hermes_cli.auth import read_credential_pool
    from hermes_cli.inventory import _pool_entry_route_base_url, _pool_entry_host
    try:
        from hermes_cli.inventory import _cooldown_cause
    except ImportError:
        _quota_reasons = frozenset({
            "usage_limit_reached", "usage_limit", "insufficient_quota", "quota_exceeded",
            "quota_exhausted", "rate_limit_exceeded_quota", "billing_hard_limit_reached",
        })

        def _cooldown_cause(entry):
            code = getattr(entry, "last_error_code", None)
            failure_reason = str(getattr(entry, "failure_reason", "") or "").strip().lower()
            error_reason = str(getattr(entry, "last_error_reason", "") or "").strip().lower()
            if code == 402 or failure_reason == "billing":
                return "quota", "billing"
            if error_reason in _quota_reasons:
                return "quota", "usage_limit"
            return "cooldown", "cooldown"
    now = time.time()
    pools = {p: [PooledCredential.from_dict(p, r) for r in (read_credential_pool(p) or []) if isinstance(r, dict)]
             for p in PROVIDERS}

    def refresh(item):
        p, e = item
        # An empty explicit key lets some fetchers fall back to ambient credentials.
        # Never cross account identity or trigger ambient token recovery from telemetry.
        token = str(e.runtime_api_key or '').strip()
        if not token:
            return
        identity = _identity_id_for(p, e)
        snap = cached_account_usage(p, identity_id=identity)
        if e.last_status != STATUS_DEAD and not is_credential_disabled(p, e) and (
                snapshot_is_stale(snap) or now - snap.fetched_at.timestamp() >= 120):
            fetch_account_usage(p, base_url=_pool_entry_route_base_url(p, e), api_key=token,
                                read_only=True, identity_id=identity)

    # Bound concurrency; no refresh/rotation/recovery function is called on a credential.
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(refresh, [(p, e) for p, entries in pools.items() for e in entries]))
    rows = []
    for p, entries in pools.items():
        seen = {}
        sole = sum(e.last_status != STATUS_DEAD for e in entries) <= 1
        for e in entries:
            identity = _identity_id_for(p, e)
            snap = cached_account_usage(p, identity_id=identity)
            dead = e.last_status == STATUS_DEAD
            windows = [] if dead or snapshot_is_stale(snap) else [
                {"label": w.label, "scope": w.scope, "used_percent": w.used_percent,
                 "resets_at": w.reset_at.isoformat() if w.reset_at else None} for w in snap.windows
                if w.used_percent is not None]
            until = None if dead else _exhausted_until(e, sole_credential=sole)
            cooldown = until is not None and until > now
            exhausted = any(w['scope'] == 'account' and float(w['used_percent']) >= 100 for w in windows)
            state = 'unavailable' if dead else 'limited' if cooldown or exhausted else 'ready' if windows else 'unknown'
            kind = 'quota' if exhausted else _cooldown_cause(e)[0] if cooldown else None
            resets = [w['resets_at'] for w in windows if w['scope'] == 'account'
                      and float(w['used_percent']) >= 100 and w['resets_at']]
            if cooldown:
                from datetime import datetime, timezone
                resets.append(datetime.fromtimestamp(until, timezone.utc).isoformat())
            a = {'id': identity, 'label': str(e.label or ''), 'state': state, 'windows': windows,
                 'resets_at': max(resets) if resets else None, 'limit_kind': kind,
                 'disabled': is_credential_disabled(p, e),
                 'observed_at': snap.fetched_at.timestamp() if snap is not None else None}
            key = (_pool_entry_host(p, e), identity)
            rank = lambda a: ({'ready': 3, 'limited': 2, 'unknown': 1, 'unavailable': 0}[a['state']],
                              int(a['limit_kind'] == 'quota'))
            if key in seen:
                old = seen[key]
                disabled = old['disabled'] and a['disabled']
                if rank(a) > rank(old):
                    seen[key] = a
                seen[key]['disabled'] = disabled
            else:
                seen[key] = a
        rows.append({'slug': p, 'usage': {'accounts': list(seen.values())}})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=9465)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    from hermes_constants import get_hermes_home
    home, mod = Path(get_hermes_home()), forecast_module()
    if args.once:
        print(collect(home, inventory_rows(), mod, time.time()), end="")
        return
    state = {"text": "", "at": float("-inf")}
    lock = threading.Lock()

    def refresh():
        while True:
            try:
                text = collect(home, inventory_rows(), mod, time.time())
                with lock:
                    state.update(text=text, at=time.monotonic())
            except Exception:
                # No identifiers, raw provider errors or credentials in logs/output.
                pass  # prior snapshot expires after MAX_AGE, including hung refreshes
            time.sleep(INTERVAL)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Origin") or self.headers.get("Host") not in (f"127.0.0.1:{args.port}", f"localhost:{args.port}"):
                self.send_error(403)
                return
            if self.path != "/metrics":
                self.send_error(404)
                return
            with lock:
                ok = time.monotonic() - state["at"] <= MAX_AGE
                text = state["text"] if ok else ""
            body = (text + f"hermes_llm_quota_collector_up {int(ok)}\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    threading.Thread(target=refresh, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
