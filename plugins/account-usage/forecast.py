"""Weekly-quota forecast per subscription pool: how much is left and whether it lasts to the next resets.

Stdlib only; no usage request is made here. Inputs:

* the accounts the Desktop panel already holds (``model.options`` ``usage.accounts``), posted to ``POST /forecast``;
* a usage history: this plugin's own ``<home>/state/account-usage-history.jsonl`` (one weekly reading per account,
  at most every ``RECORD_EVERY_S`` per provider, ``KEEP_S`` retained) plus, read-only when present, core's Kanban
  pacing store ``<home>/llm_pacing_history.sqlite`` (same quantity, same account hash, so the two simply merge).

Model (weekly windows only; the 5-hour session window is ignored):

* ``left``: sum over ready accounts of ``100 - weekly used`` (in %-points; 100 = one untouched account-week).
* ``burn``: %-points/hour spent across the pool over the last ``RATE_WINDOW_S``: per account, the sum of increases
  between consecutive readings of the same weekly window (a reset starts a new window from 0). Fewer than
  ``MIN_SPAN_S`` of history -> ``learning`` (no forecast is guessed).
* projection, hourly for ``HORIZON_H``: fuel starts at ``left``, loses ``burn`` each hour, and gains each account
  back at its reset (a spent account +100 at its ``resets_at``; a ready one its used share at its weekly reset).
* ``verdict``: ``short`` when fuel reaches 0 inside the horizon (``gaps`` say when), ``tight`` when the burn is over
  90% of what the week refills or fuel dips under ``TIGHT_MARGIN_H`` hours of burn before a reset, else ``ok``.

Account labels (e-mail addresses) are hashed on arrival and never stored or returned.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

HORIZON_H = 168
RATE_WINDOW_S = 24 * 3600
MIN_SPAN_S = 2 * 3600
RECORD_EVERY_S = 300
KEEP_S = 8 * 24 * 3600
SAME_RESET_S = 600
TIGHT_PACE = 0.9
TIGHT_MARGIN_H = 3
FILE_NAME = "account-usage-history.jsonl"
PACING_DB = "llm_pacing_history.sqlite"
WEEK_KIND = "seven_day"

_lock = threading.Lock()
_last_record: dict[tuple[str, str], float] = {}
_last_prune: dict[str, float] = {}


def account_hash(label: Any) -> str:
    """Same id core's pacing history uses (``kanban_llm_pacing.account_id``), so both histories merge."""
    return hashlib.sha256(str(label).encode("utf-8")).hexdigest()[:16]


def _ts(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def normalize(accounts: Iterable[dict]) -> list[dict]:
    """Wire accounts -> ``{h, state, used, week_reset, back}``; labels are dropped here."""
    out = []
    for a in accounts or ():
        if not isinstance(a, dict) or a.get("disabled"):
            continue
        used = a.get("week_used")
        out.append({
            "h": account_hash(a.get("label") or a.get("id") or ""),
            "state": str(a.get("state") or "unknown"),
            "used": None if used is None else max(0.0, min(100.0, float(used))),
            "week_reset": _ts(a.get("week_resets_at")),
            "back": _ts(a.get("resets_at")),
        })
    return out


# ── history ──────────────────────────────────────────────────────────────────

def history_path(home: Path) -> Path:
    return Path(home) / "state" / FILE_NAME


def record(home: Path, provider: str, accounts: list[dict], now: float) -> bool:
    """Append one weekly reading per account (throttled per provider). Returns whether it wrote."""
    rows = [a for a in accounts if a["used"] is not None]
    if not rows:
        return False
    path = history_path(home)
    key = (str(path), provider)
    with _lock:
        if now - _last_record.get(key, 0.0) < RECORD_EVERY_S:
            return False
        _last_record[key] = now
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a") as fh:
            for a in rows:
                fh.write(json.dumps({"ts": round(now, 1), "p": provider, "a": a["h"], "u": a["used"],
                                     "r": a["week_reset"]}) + "\n")
        if now - _last_prune.get(str(path), 0.0) > 3600:
            _last_prune[str(path)] = now
            _prune(path, now)
    return True


def _prune(path: Path, now: float) -> None:
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return
    keep = []
    for line in lines:
        try:
            if now - float(json.loads(line)["ts"]) <= KEEP_S:
                keep.append(line)
        except (ValueError, KeyError, TypeError):
            continue
    if len(keep) != len(lines):
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text("".join(f"{l}\n" for l in keep))
        os.replace(tmp, path)


def _ro_connect(db: Path) -> sqlite3.Connection:
    """Read existing history even when a WAL database's sidecars are absent."""
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=0.5)  # noqa: kanban-lockguard (read-only history)
    except sqlite3.OperationalError:
        conn = sqlite3.connect(f"file:{db}?mode=rw", uri=True, timeout=0.5)  # noqa: kanban-lockguard (query-only history)
    try:
        conn.execute("PRAGMA query_only=ON")
    except sqlite3.Error:
        conn.close()
        raise
    return conn


# Power-of-two scales tried for a REAL (see _batch_rows). A double with 2**e <= |x| < 2**(e+1) times 2**K is an
# integer below 2**63 for every K in [52 - e, 62 - e]: steps of 10 always hit one for 2**-38 <= |x| < 2**63.
_REAL_SCALES = tuple(range(0, 100, 10))


def _scaled(col: str, k: int) -> str:
    return f"({col} * {2 ** min(k, 60)}" + (f" * {2 ** (k - 60)})" if k > 60 else ")")


def _batch_query(sql: str, width: int) -> str:
    cols = [f'c{i}' for i in range(width)]
    # Per column: '1' REAL (sent as 'K:m'), '2' BLOB (never handed to a JSON function: SQLite 3.45+ reads some BLOBs
    # as JSONB, x'00' would come back as null; any BLOB sends the whole result row by row), '0' other.
    flags = "''||" + '||'.join(f"(CASE typeof({c}) WHEN 'real' THEN '1' WHEN 'blob' THEN '2' ELSE '0' END)"
                               for c in cols)

    def real(c):  # 'K:m' with c == m * 2**-K exactly, or NULL
        return 'COALESCE(' + ', '.join(f"CASE WHEN {_scaled(c, k)} = CAST({_scaled(c, k)} AS INTEGER) "
                                       f"THEN '{k}:' || CAST({_scaled(c, k)} AS INTEGER) END"
                                       for k in _REAL_SCALES) + ')'
    values = ','.join(f"CASE typeof({c}) WHEN 'real' THEN {real(c)} WHEN 'blob' THEN NULL ELSE {c} END" for c in cols)
    vs = ','.join(f'v{i}' for i in range(width))
    unsent = ' OR '.join(f"substr(f, {i + 1}, 1) = '2' OR (substr(f, {i + 1}, 1) = '1' AND v{i} IS NULL)"
                         for i in range(width))
    return (f"WITH data({','.join(cols)}) AS ({sql}), enc(f, {vs}) AS (SELECT {flags}, {values} FROM data) "
            f"SELECT CASE WHEN MAX({unsent}) THEN NULL ELSE json_group_array(json_array(f, {vs})) END FROM enc")


def _real(text: str) -> float:
    k, m = text.split(':')
    return math.ldexp(float(int(m)), -int(k))  # m has at most 53 significant bits: both steps are exact


def _batch_rows(conn: sqlite3.Connection, sql: str, width: int, parameters=()) -> list:
    """``conn.execute(sql, parameters).fetchall()``'s values, transferred as ONE SQLite row (the throughput plugin's
    ``store.batch_rows``; this module stays stdlib-only and standalone).

    Each SQLite row a cursor returns releases and re-takes the GIL; inside the busy Desktop backend (~190 threads)
    a re-take can wait a whole 5 ms switch interval, so the ~5k weekly readings of a day took seconds there. The
    SELECT runs unchanged inside ``json_group_array``; INTEGER, TEXT and NULL keep their JSON values. No decimal
    text carries a REAL (JSON keeps 15 digits; SQLite 3.50.4's printf misrenders ~10 % of doubles): it travels as
    integers ``K:m`` with ``x == m * 2**-K``, found with exact operations only. A REAL that fits no K (|x| >= 2**63,
    infinities, bits below 2**-90), any BLOB, SQLite without JSON functions, or a batch that cannot be read back
    (an encoding or decode error) sends the whole result row by row, which then answers (or fails) exactly as a
    plain fetchall; other SQLite errors propagate without a retry. A REAL -0.0 reads as 0.0 (REAL-affinity columns
    already store it as 0; the forecast only compares and subtracts these values)."""
    try:
        encoded = conn.execute(_batch_query(sql, width), parameters).fetchone()[0]
        if encoded is not None:
            out = []
            for flags, *values in json.loads(encoded):
                if '1' in flags:
                    values = [v if f != '1' else _real(v) for f, v in zip(flags, values)]
                out.append(values)
            return out
    except sqlite3.OperationalError as exc:
        message = str(exc).lower()
        if not (message.startswith('no such function: json_') or 'json cannot hold blob values' in message
                or 'could not decode to utf-8' in message or 'malformed json' in message):
            raise
    except (ValueError, TypeError):  # json.loads / decode of an unexpected batch value
        pass
    return conn.execute(sql, parameters).fetchall()


def read_samples(home: Path, provider: str, since: float) -> list[tuple[float, str, float, Optional[float]]]:
    """``(ts, account_hash, used, reset_at)`` weekly readings since ``since``, from both histories."""
    out = []
    try:
        with open(history_path(home)) as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                    if r["p"] == provider and float(r["ts"]) >= since:
                        out.append((float(r["ts"]), r["a"], float(r["u"]), r.get("r")))
                except (ValueError, KeyError, TypeError):
                    continue
    except OSError:
        pass
    db = Path(home) / PACING_DB
    if db.exists():
        try:
            with closing(_ro_connect(db)) as conn:
                out += [(float(t), a, float(u), r) for t, a, u, r in _batch_rows(
                    conn, "SELECT ts, account_hash, used, reset_at FROM samples WHERE provider=? AND kind=? AND ts>=?",
                    4, (provider, WEEK_KIND, since))]
        except sqlite3.Error:
            pass
    return out


# ── model ────────────────────────────────────────────────────────────────────

def burn_rate(samples: list[tuple], now: float) -> tuple[Optional[float], float]:
    """(%-points per hour across the pool, observed span in seconds); rate None below ``MIN_SPAN_S``."""
    if not samples:
        return None, 0.0
    span = now - min(s[0] for s in samples)
    if span < MIN_SPAN_S:
        return None, span
    spent = 0.0
    by_acct: dict[str, list] = {}
    for s in samples:
        by_acct.setdefault(s[1], []).append(s)
    for series in by_acct.values():
        series.sort(key=lambda s: s[0])
        for (_, _, u0, r0), (_, _, u1, r1) in zip(series, series[1:]):
            same = (r0 is None and r1 is None) or (r0 is not None and r1 is not None and abs(r1 - r0) < SAME_RESET_S)
            if same:
                spent += max(0.0, u1 - u0)
            elif r0 is not None and r1 is not None and r1 > r0:
                spent += u1  # a new weekly window started at 0
    return spent / (span / 3600.0), span


def project(accounts: list[dict], burn: float, now: float, horizon_h: int = HORIZON_H) -> dict:
    """Hourly fuel curve from now; refills at each account's reset."""
    ready = [a for a in accounts if a["state"] == "ready"]
    fuel = sum(100.0 - (a["used"] or 0.0) for a in ready)
    start = fuel
    events = []  # (hour, add)
    for a in accounts:
        if a["state"] == "ready":
            if a["week_reset"] is not None and a["used"]:
                events.append(((a["week_reset"] - now) / 3600.0, a["used"]))
        elif a["back"] is not None:
            wk, used = a["week_reset"], a["used"]
            if used is not None and used < 100 and wk is not None and a["back"] < wk - SAME_RESET_S:
                # Out on its 5-hour window only: back with its weekly remainder, the rest at the weekly reset.
                events += [((a["back"] - now) / 3600.0, 100.0 - used), ((wk - now) / 3600.0, used)]
            else:
                events.append(((a["back"] - now) / 3600.0, 100.0))
    events = sorted(e for e in events if e[0] <= horizon_h)
    curve, gaps, gap, ei = [], [], None, 0
    for h in range(horizon_h + 1):
        while ei < len(events) and events[ei][0] <= h:
            fuel += events[ei][1]
            ei += 1
        curve.append(round(fuel, 1))
        if fuel <= 0.01 and burn > 0:
            gap = gap or {"start_h": h}
        elif gap:
            gaps.append({**gap, "end_h": h})
            gap = None
        fuel = max(0.0, fuel - burn)
    if gap:
        gaps.append({**gap, "end_h": horizon_h})
    refills = sum(add for _, add in events)
    supply = start + refills
    pace = (burn * horizon_h / supply) if supply > 0 else (math.inf if burn > 0 else 0.0)
    return {"left": round(start, 1), "curve": curve, "gaps": gaps, "pace": None if math.isinf(pace) else round(pace, 3),
            "resets_h": [round(h, 2) for h, _ in events]}


def forecast(home: Path, provider: str, accounts: list[dict], now: Optional[float] = None) -> dict:
    now = time.time() if now is None else now
    norm = normalize(accounts)
    record(home, provider, norm, now)
    burn, span = burn_rate(read_samples(home, provider, now - RATE_WINDOW_S), now)
    if burn is None:
        p = project(norm, 0.0, now)
        return {"verdict": "learning", "left": p["left"], "burn_per_h": None, "history_h": round(span / 3600, 2),
                "curve": p["curve"], "gaps": [], "runout_h": None, "pace": None, "resets_h": p["resets_h"]}
    p = project(norm, burn, now)
    # tight: over 90% of the week's supply, or the curve comes within TIGHT_MARGIN_H hours of empty before a reset.
    near = burn > 0 and min(p["curve"]) < burn * TIGHT_MARGIN_H
    verdict = "short" if p["gaps"] else ("tight" if near or (p["pace"] or 0) > TIGHT_PACE else "ok")
    return {"verdict": verdict, "left": p["left"], "burn_per_h": round(burn, 3), "history_h": round(span / 3600, 2),
            "curve": p["curve"], "gaps": p["gaps"], "runout_h": p["gaps"][0]["start_h"] if p["gaps"] else None,
            "pace": p["pace"], "resets_h": p["resets_h"]}


# ── pool burn (read-only, for the scaler / LLM pool / collector-health panels) ──

POOLS = ("anthropic", "openai-codex", "xai-oauth")
USAGE_STALE_S = 1800  # a pool not read for 30 minutes: its burn and runway describe the past
_BURN_CACHE: dict = {}
BURN_CACHE_S = 30


def pool_burn(home: Path, providers: Iterable[str] = POOLS, now: Optional[float] = None) -> dict:
    """Per pool, from the usage history alone (no request, nothing recorded): what is left, the burn and the runway.

    ``burn_pct_per_h`` is the share of the whole pool's weekly capacity (100 %-points per account) spent per hour,
    measured like ``forecast`` over ``RATE_WINDOW_S``; ``runway_h`` = left / burn, ignoring resets (compare it with
    ``next_reset_at``): None while learning or when nothing burns, 0 when the pool is spent. ``fleet`` sums the burn
    over every pool's capacity and names the tightest burning pool. Account ids never leave this function. Cached
    ``BURN_CACHE_S`` per (home, providers) while neither history file changes (the history file is megabytes).
    """
    providers = tuple(providers)
    t = time.time() if now is None else now
    sig = []
    for f in (history_path(home), Path(home) / PACING_DB):
        try:
            st = f.stat()
            sig.append((st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append(None)
    key = (str(home), providers)
    hit = _BURN_CACHE.get(key)
    if hit and hit[1] == sig and abs(t - hit[0]) < BURN_CACHE_S:
        return hit[2]
    pools: dict[str, dict] = {}
    for provider in providers:
        samples = read_samples(home, provider, t - RATE_WINDOW_S)
        if not samples:
            continue
        latest: dict[str, tuple] = {}
        for s in samples:
            if s[1] not in latest or s[0] >= latest[s[1]][0]:
                latest[s[1]] = s
        n = len(latest)
        left = sum(max(0.0, 100.0 - (s[2] or 0.0)) for s in latest.values())
        burn, span = burn_rate(samples, t)
        resets = [float(s[3]) for s in latest.values() if s[3] is not None and float(s[3]) > t]
        read_at = max(s[0] for s in latest.values())
        runway = None if burn is None else (0.0 if left <= 0 else (round(left / burn, 1) if burn > 0 else None))
        pools[provider] = {
            "accounts": n,
            "exhausted": sum(1 for s in latest.values() if (s[2] or 0.0) >= 100.0),
            "left_pct": round(left / n, 1),
            "burn_pct_per_h": None if burn is None else round(burn / n, 3),
            "burn_pts_per_h": None if burn is None else round(burn, 3),
            "runway_h": runway,
            "next_reset_at": min(resets) if resets else None,
            "read_at": read_at,
            "read_age_s": round(t - read_at, 1),
            "stale": t - read_at > USAGE_STALE_S,
            "history_h": round(span / 3600.0, 2),
            "learning": burn is None,
        }
    burning = [(p, v) for p, v in pools.items() if v["runway_h"] is not None and (v["burn_pts_per_h"] or 0) > 0]
    tight = min(burning, key=lambda pv: pv[1]["runway_h"], default=None)
    capacity = sum(v["accounts"] for v in pools.values())
    fleet = {
        "burn_pct_per_h": round(sum(v["burn_pts_per_h"] or 0.0 for v in pools.values()) / capacity, 3) if capacity else None,
        "tightest": tight[0] if tight else None,
        "runway_h": tight[1]["runway_h"] if tight else None,
    }
    out = {"now": t, "window_h": RATE_WINDOW_S / 3600, "pools": pools, "fleet": fleet}
    _BURN_CACHE[key] = (t, sig, out)
    return out
