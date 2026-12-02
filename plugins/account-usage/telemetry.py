"""Loopback quota exporter using the SAME weekly projection as the account-usage panel.

Run through the Hermes managed runtime (inventory needs core). No routing decisions or
credential mutations are made here. Inventory refreshes its normal per-account usage cache.
Unknown/stale usage is omitted, never treated as zero. Only closed-set provider labels leave
this process; account identifiers exist only as inputs to the existing forecast module.
"""
from __future__ import annotations

import argparse
import importlib.util
import math
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PROVIDERS = ("anthropic", "openai-codex", "xai-oauth")
INTERVAL = 60
MAX_AGE = 180
REMAINING = "hermes_llm_quota_remaining_ratio"
RUNWAY = "hermes_llm_quota_runway_seconds"


def forecast_module():
    spec = importlib.util.spec_from_file_location("quota_forecast", Path(__file__).with_name("forecast.py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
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
        accounts = forecast_accounts(row.get("usage", {}).get("accounts", []))
        enabled = [a for a in accounts if not a["disabled"] and a["state"] != "unavailable"]
        # Partial/unknown usage must not look like full headroom or a depleted pool.
        if not enabled or any(a["week_used"] is None or not math.isfinite(float(a["week_used"])) for a in enabled):
            continue
        fc = mod.forecast(home, provider, accounts, now)
        left = float(fc["left"]) / (100 * len(enabled))
        out.append(f'{REMAINING}{{provider="{provider}"}} {max(0, min(1, left)):.17g}')
        out.append(f'hermes_llm_quota_observed_timestamp_seconds{{provider="{provider}"}} {now:.17g}')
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
    from hermes_cli.inventory import _apply_usage
    rows = [{"slug": p, "authenticated": True} for p in PROVIDERS]
    _apply_usage(rows)  # cache-only read + the same async refresh the picker requests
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
