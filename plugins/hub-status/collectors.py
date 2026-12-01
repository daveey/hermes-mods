"""Collector health for the Hub popover: what only the hub can see, reported to the Aurora control plane, and the
merged read the Desktop shows.

Reported every ``REPORT_S`` by whichever process owns the hub-status sampler lock (the always-on
``hub-status-sampler.service`` on the hub), as ``POST /v1/collector-health/report``:

* ``hub_status_sampler``: this sampler's own heartbeat (the control plane marks it stale once reports stop, so a
  dead sampler shows even though it can no longer say so);
* ``hub_sync``: the hermes-hub link's replica lag (``hub.db`` meta ``last_ok``; the fleet throttle level and the
  legacy views read that replica), with its last error;
* ``oauth_usage``: the newest account-usage reading per pool and each pool's burn / runway (``account-usage``
  ``forecast.pool_burn``; non-critical: the control plane's ``usage_headroom`` is the routing-critical one).

``health()`` is ``GET /api/plugins/hub-status/collector-health``: the control plane's ``/v1/collector-health`` (every
Aurora-derived collector plus these), or, when it cannot be reached, these local rows plus an ``aurora`` error row.
"""
from __future__ import annotations

import importlib.util
import json
import os
import socket
import sqlite3
import sys
import threading
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Optional

OK, STALE, ERROR = "ok", "stale", "error"
RANK = {OK: 0, STALE: 1, ERROR: 2}
REPORT_S = 60
STALE_AFTER_S = 600
SAMPLER_FRESH_S = 60
HUB_SYNC_STALE_S = 600
CP_TIMEOUT_S = 4.0
_PLUGINS = Path(__file__).resolve().parents[1]
_mods: dict[str, Any] = {}
_mu = threading.Lock()


def _load(name: str, path: Path):
    with _mu:
        mod = _mods.get(name)
        if mod is None and path.is_file():
            spec = importlib.util.spec_from_file_location(name, path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _mods[name] = mod
        return mod


def aurora():
    return _load("_hub_status_aurora_cp", _PLUGINS / "aurora_cp.py")


def forecast(home: Path):
    for base in (_PLUGINS / "account-usage", Path(home) / "plugins" / "account-usage"):
        mod = _load("_hub_status_au_forecast", base / "forecast.py")
        if mod is not None:
            return mod
    return None


def cp_config(home: Path) -> Optional[tuple[str, str]]:
    mod = aurora()
    return mod.config(Path(home)) if mod is not None else None


def fmt_age(seconds: Optional[float]) -> str:
    if seconds is None:
        return "never"
    s = max(0, int(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    if s < 48 * 3600:
        return f"{s // 3600}h {s % 3600 // 60}m"
    return f"{s // 86400}d {s % 86400 // 3600}h"


def row(name: str, label: str, status: str, last_good_at: Optional[float], detail: str, now: float, *,
        critical: bool = True, metrics: Optional[dict] = None, stale_after_s: int = STALE_AFTER_S) -> dict[str, Any]:
    return {"name": name, "label": label, "status": status, "last_good_at": last_good_at,
            "age_s": None if last_good_at is None else round(max(0.0, now - last_good_at), 1), "detail": detail,
            "critical": critical, "source": "hub", "stale_after_s": stale_after_s, "metrics": metrics or {}}


# ── the hub-only collectors ────────────────────────────────────────────────

def sampler_row(last_beat: Optional[float], now: float) -> dict[str, Any]:
    age = None if last_beat is None else now - last_beat
    ok = age is not None and age <= SAMPLER_FRESH_S
    return row("hub_status_sampler", "Hub status sampler", OK if ok else STALE, last_beat,
               f"heartbeat {fmt_age(age)} ago" if age is not None else "no heartbeat yet", now)


def hub_db_path() -> Path:
    raw = os.environ.get("HERMES_HUB_STATE")
    if raw:
        p = Path(raw).expanduser()
        return p / "hub.db" if p.is_dir() else p
    return Path.home() / ".local" / "state" / "hermes-hub" / "hub.db"


def hub_sync_row(now: float, path: Optional[Path] = None) -> dict[str, Any]:
    path = path or hub_db_path()
    label = "hub-sync replica"
    if not path.is_file():
        return row("hub_sync", label, OK, None, "hermes-hub link not installed here", now, critical=False)
    try:
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)) as c:
            meta = {k: v for k, v in c.execute("SELECT k, v FROM meta WHERE k IN ('last_ok', 'last_error', 'offline_since')")}
    except sqlite3.Error as exc:
        return row("hub_sync", label, ERROR, None, f"hub.db unreadable: {exc}", now)
    try:
        last_ok = float(meta.get("last_ok")) if meta.get("last_ok") else None
    except ValueError:
        last_ok = None
    lag = None if last_ok is None else now - last_ok
    err = (meta.get("last_error") or "").strip()
    if lag is not None and lag <= HUB_SYNC_STALE_S:
        status = OK
    else:
        status = ERROR if err else STALE
    detail = f"lag {fmt_age(lag)}" + (f" · last error: {err[:160]}" if err else "")
    if meta.get("offline_since"):
        detail += " · hub offline"
    return row("hub_sync", label, status, last_ok, detail, now, metrics={"lag_s": None if lag is None else round(lag, 1)})


def oauth_row(home: Path, now: float) -> dict[str, Any]:
    label = "OAuth usage refresh"
    fc = forecast(home)
    if fc is None or not hasattr(fc, "pool_burn"):
        return row("oauth_usage", label, STALE, None, "account-usage plugin not installed", now, critical=False)
    burn = fc.pool_burn(Path(home), now=now)
    pools = burn.get("pools") or {}
    if not pools:
        return row("oauth_usage", label, STALE, None, "no usage readings in 24 h", now, critical=False)
    stale = [p for p, v in pools.items() if v.get("stale")]
    parts = []
    for p, v in pools.items():
        bits = [f"read {fmt_age(v.get('read_age_s'))} ago"]
        if v.get("burn_pct_per_h") is not None:
            bits.append(f"{v['burn_pct_per_h']:.2f}%/h")
        if v.get("runway_h") is not None:
            bits.append(f"{v['runway_h']:.0f}h runway")
        parts.append(f"{p} " + ", ".join(bits))
    keep = ("accounts", "exhausted", "left_pct", "burn_pct_per_h", "runway_h", "next_reset_at", "read_age_s", "learning")
    return row("oauth_usage", label, STALE if stale else OK, min(v["read_at"] for v in pools.values()),
               ("stale: " if stale else "") + " · ".join(parts), now, critical=False,
               metrics={"pools": {p: {k: v.get(k) for k in keep} for p, v in pools.items()}, "fleet": burn.get("fleet")})


def local_rows(home: Path, now: float, last_beat: Optional[float]) -> list[dict[str, Any]]:
    out = [sampler_row(last_beat, now), hub_sync_row(now)]
    try:
        out.append(oauth_row(home, now))
    except Exception as exc:  # never let usage history break the report
        out.append(row("oauth_usage", "OAuth usage refresh", ERROR, None, f"read failed: {exc}"[:200], now, critical=False))
    return out


# ── report + read ──────────────────────────────────────────────────────────

def report(home: Path, now: Optional[float] = None, last_beat: Optional[float] = None,
           poster: Optional[Callable[..., Any]] = None) -> bool:
    """POST the hub-only rows to the control plane. False when it is not configured here."""
    now = time.time() if now is None else now
    cfg = cp_config(home)
    if not cfg:
        return False
    rows = local_rows(home, now, last_beat)
    body = {"reported_by": socket.gethostname(), "collectors": [
        {"name": r["name"], "label": r["label"], "status": r["status"], "last_good_at": r["last_good_at"],
         "detail": r["detail"], "critical": r["critical"], "stale_after_s": r["stale_after_s"], "metrics": r["metrics"]}
        for r in rows]}
    (poster or aurora().post)(cfg[0], cfg[1], "/v1/collector-health/report", body, timeout=CP_TIMEOUT_S)
    return True


def summarize(collectors: list[dict[str, Any]], now: float, source: str) -> dict[str, Any]:
    crit = [c for c in collectors if c.get("critical")]
    worst = max((RANK.get(c.get("status"), 2) for c in crit), default=0)
    attention = [c["name"] for c in crit if c.get("status") != OK]
    return {"api": 1, "now": now, "status": (OK, STALE, ERROR)[worst], "warn": bool(attention),
            "attention": attention, "stale_after_s": STALE_AFTER_S, "collectors": collectors, "source": source}


def health(home: Path, now: Optional[float] = None, last_beat: Optional[float] = None,
           getter: Optional[Callable[..., Any]] = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    cfg = cp_config(home)
    if cfg:
        try:
            data = (getter or aurora().get)(cfg[0], cfg[1], "/v1/collector-health", timeout=CP_TIMEOUT_S)
            if isinstance(data, dict) and isinstance(data.get("collectors"), list):
                data["source"] = "aurora"
                return data
            reason = "control plane answered without collectors"
        except Exception as exc:
            reason = f"control plane unreachable: {type(exc).__name__}: {exc}"[:240]
        lead = [row("aurora", "Aurora control plane", ERROR, None, reason, now)]
    else:
        lead = [row("aurora", "Aurora control plane", STALE, None, "not configured on this host", now, critical=False)]
    return summarize(lead + local_rows(home, now, last_beat), now, "local")


class Reporter:
    """At most one report in flight; a slow control plane never delays sampling."""

    def __init__(self, home: Path, every: float = REPORT_S):
        self.home, self.every = Path(home), every
        self.last = 0.0
        self.busy = threading.Lock()
        self.last_error: Optional[str] = None

    def maybe(self, now: float, last_beat: Optional[float]) -> bool:
        if now - self.last < self.every or not self.busy.acquire(blocking=False):
            return False
        self.last = now

        def run() -> None:
            try:
                report(self.home, now, last_beat)
                self.last_error = None
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
            finally:
                self.busy.release()

        threading.Thread(target=run, name="hub-status-collector-report", daemon=True).start()
        return True


if __name__ == "__main__":  # manual check: python3 collectors.py [--report]
    home = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")
    try:
        beat = float((home / "hub-status" / "heartbeat").read_text().strip())
    except (OSError, ValueError):
        beat = None
    if "--report" in sys.argv:
        print(report(home, last_beat=beat))
    print(json.dumps(health(home, last_beat=beat), indent=1, default=str))
