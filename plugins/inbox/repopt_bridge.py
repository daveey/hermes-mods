"""Bridge between Hermes Inbox dashboard API, repoptimizer, and Aurora Control Plane.

Provides:
- Dynamic loading of `repoptimizer` (no hard packaging dependency on core).
- Thread-safe 15s TTL single-flight caching for unified loop lists and RepoLoopView v2 payloads.
- Safe repo discovery, bootstrap preview/apply, idea creation, doctor runs,
  proposed-spec approval/rejection, lane governor updates, and best-effort
  Inbox-to-Aurora card discussion comment mirroring.

Zero unconditional `import yaml` or removed core module imports (complies with
`tests/test_core_api_boundary.py`).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import importlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable, Optional
import urllib.error
import urllib.parse

log = logging.getLogger("inbox.repopt_bridge")

_TTL_S = 35.0
_STALE_TTL_S = 600.0
_PORTFOLIO_ENRICH_MAX_WORKERS = 4
_CP_VIEW_GET_TIMEOUT_S = 15.0
_AURORA_CP_PATH = Path(__file__).resolve().parents[1] / "aurora_cp.py"

_HELPER_LOCK = threading.Lock()
_HELPER_CACHE: dict[str, tuple[tuple[int, int], Any]] = {}

_REPOPT_LOCK = threading.Lock()
_REPOPT_STAMP: Optional[tuple[str, int]] = None

_CACHE_LOCK = threading.Lock()
_CACHE_GEN = 0
_LIST_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_VIEW_CACHE: dict[tuple[str, str, Optional[str]], tuple[float, dict[str, Any]]] = {}
_LIST_REFRESHING: set[str] = set()
_VIEW_REFRESHING: set[tuple[str, str, Optional[str]]] = set()
_ROLE_MIX_STALE_TTL_S = 300.0
_ROLE_MIX_LAST_GOOD: dict[tuple[str, str, str], tuple[float, dict[str, Any]]] = {}
_INFLIGHT_GUARD = threading.Lock()
_LIST_INFLIGHT_LOCKS: dict[str, threading.Lock] = {}
_VIEW_INFLIGHT_LOCKS: dict[tuple[str, str, Optional[str]], threading.Lock] = {}
_GATEWAY_HEALTH_TTL_S = 30.0
_GATEWAY_HEALTH_CACHE: Optional[tuple[float, Optional[dict[str, Any]]]] = None


def _key_lock(table: dict[Any, threading.Lock], key: Any) -> threading.Lock:
    with _INFLIGHT_GUARD:
        lk = table.get(key)
        if lk is None:
            lk = threading.Lock()
            table[key] = lk
        return lk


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


def _aurora_cp():
    key = str(_AURORA_CP_PATH)
    with _HELPER_LOCK:
        st = _AURORA_CP_PATH.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        hit = _HELPER_CACHE.get(key)
        if hit is not None and hit[0] == stamp:
            return hit[1]
        mod = SimpleNamespace(**_load_helper_vars(_AURORA_CP_PATH))
        _HELPER_CACHE[key] = (stamp, mod)
        return mod


def _has_repopt_submodules(mod: Any) -> bool:
    if mod is None:
        return False
    try:
        lv = getattr(mod, "loop_view", None) or importlib.import_module("repoptimizer.loop_view")
        tl = getattr(mod, "telemetry", None) or importlib.import_module("repoptimizer.telemetry")
        return hasattr(lv, "build_unified_view") and hasattr(tl, "collect_snapshot")
    except Exception:
        return False


def _max_py_mtime_ns(pkg_dir: Path) -> int:
    """Return the newest `st_mtime_ns` across `*.py` files under `pkg_dir` (0 if unreadable)."""
    max_ns = 0
    try:
        for root, dirs, files in os.walk(pkg_dir):
            dirs[:] = [d for d in dirs if d != "__pycache__" and not d.startswith(".")]
            for fname in files:
                if not fname.endswith(".py"):
                    continue
                try:
                    ns = os.stat(os.path.join(root, fname)).st_mtime_ns
                    if ns > max_ns:
                        max_ns = ns
                except OSError:
                    continue
    except OSError:
        pass
    return max_ns


def _load_repoptimizer_from_pkg(pkg_dir: Path, init_py: Path) -> Optional[Any]:
    """Purge `repoptimizer*` from `sys.modules` and load fresh from `pkg_dir`, restoring on failure."""
    spec = importlib.util.spec_from_file_location(
        "repoptimizer",
        str(init_py),
        submodule_search_locations=[str(pkg_dir)],
    )
    if spec is None or spec.loader is None:
        return None
    saved = {
        k: v
        for k, v in list(sys.modules.items())
        if k == "repoptimizer" or k.startswith("repoptimizer.")
    }
    for k in saved:
        sys.modules.pop(k, None)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["repoptimizer"] = mod
    try:
        spec.loader.exec_module(mod)
        if _has_repopt_submodules(mod):
            return mod
    except Exception:
        log.debug("repopt_bridge: failed loading repoptimizer from %s", init_py, exc_info=True)
    for k in [k for k in list(sys.modules) if k == "repoptimizer" or k.startswith("repoptimizer.")]:
        sys.modules.pop(k, None)
    sys.modules.update(saved)
    return None


def _load_repoptimizer():
    """Dynamically load `repoptimizer` from sys.path or local checkouts, hot-reloading on `.py` mtime advance."""
    global _REPOPT_STAMP
    with _REPOPT_LOCK:
        existing = sys.modules.get("repoptimizer")
        if existing is None and "repoptimizer" not in sys.modules:
            try:
                import repoptimizer as imported  # type: ignore[import-not-found]
                existing = imported
            except Exception:
                existing = None

        configured_env_pkg: Optional[Path] = None
        env_override_pkg: Optional[Path] = None
        raw_env_src = os.environ.get("REPOPT_SRC")
        if raw_env_src:
            configured_env_pkg = Path(raw_env_src).expanduser() / "repoptimizer"
            try:
                if (configured_env_pkg / "__init__.py").is_file():
                    env_override_pkg = configured_env_pkg
            except OSError:
                env_override_pkg = None

        if existing is not None:
            existing_file = getattr(existing, "__file__", None)
            if not existing_file:
                if env_override_pkg is None and _has_repopt_submodules(existing):
                    return existing
            else:
                existing_pkg = Path(existing_file).parent
                is_configured_env_pkg = (
                    configured_env_pkg is not None and existing_pkg == configured_env_pkg
                )
                same_as_env = (
                    is_configured_env_pkg
                    or env_override_pkg is None
                    or existing_pkg == env_override_pkg
                )
                if same_as_env:
                    cur_mtime = _max_py_mtime_ns(existing_pkg)
                    if _REPOPT_STAMP is None and _has_repopt_submodules(existing):
                        _REPOPT_STAMP = (str(existing_pkg), cur_mtime)
                        return existing
                    if _REPOPT_STAMP is not None:
                        prev_dir, prev_mtime = _REPOPT_STAMP
                        if (
                            str(existing_pkg) == prev_dir
                            and cur_mtime <= prev_mtime
                            and _has_repopt_submodules(existing)
                        ):
                            return existing
                        init_py = existing_pkg / "__init__.py"
                        can_reload = False
                        try:
                            can_reload = init_py.is_file()
                        except OSError:
                            can_reload = False
                        if can_reload:
                            reloaded = _load_repoptimizer_from_pkg(existing_pkg, init_py)
                            if reloaded is not None:
                                _REPOPT_STAMP = (str(existing_pkg), cur_mtime)
                                invalidate_cache()
                                return reloaded
                            if _has_repopt_submodules(existing):
                                return existing
                            if is_configured_env_pkg:
                                return None
                        elif is_configured_env_pkg:
                            return existing if _has_repopt_submodules(existing) else None

        candidates = [
            raw_env_src,
            str(Path.home() / "code" / "repoptimizer" / "src"),
            "/home/ubuntu/code/repoptimizer/src",
            "/Users/daveey/code/repoptimizer/src",
        ]
        seen: set[str] = set()
        for raw in candidates:
            if not raw:
                continue
            src_str = str(Path(raw).expanduser())
            if src_str in seen:
                continue
            seen.add(src_str)
            pkg_dir = Path(src_str) / "repoptimizer"
            init_py = pkg_dir / "__init__.py"
            try:
                if not init_py.is_file():
                    continue
            except OSError:
                # These are optional discovery candidates, not owned state.
                # Older pathlib versions propagate EACCES instead of False.
                log.debug("repopt_bridge: cannot inspect candidate %s", init_py, exc_info=True)
                continue
            cur_mtime = _max_py_mtime_ns(pkg_dir)
            had_prior = _REPOPT_STAMP is not None or existing is not None
            mod = _load_repoptimizer_from_pkg(pkg_dir, init_py)
            if mod is not None:
                stamp_changed = _REPOPT_STAMP != (str(pkg_dir), cur_mtime)
                _REPOPT_STAMP = (str(pkg_dir), cur_mtime)
                if had_prior and stamp_changed:
                    invalidate_cache()
                return mod
        if existing is not None:
            existing_file = getattr(existing, "__file__", None)
            matches_env = env_override_pkg is None or (
                bool(existing_file) and Path(existing_file).parent == env_override_pkg
            )
            if matches_env and _has_repopt_submodules(existing):
                return existing
        return None


def _code_root() -> Path:
    return Path.home() / "code"


def _cp_config(hermes_home: Path) -> Optional[tuple[str, str]]:
    cp = _aurora_cp()
    home = Path(hermes_home).expanduser()
    cfg = cp.config(home)
    if cfg is not None:
        return cfg
    if home.parent.name == "profiles":
        return cp.config(home.parent.parent)
    return None


def _cp_getter(base_url: str, token: str):
    cp = _aurora_cp()

    def _get(path: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        return cp.get(base_url, token, path, params=params, timeout=_CP_VIEW_GET_TIMEOUT_S)

    return _get


def _cp_request(
    base_url: str,
    token: str,
    method: str,
    path: str,
    *,
    params: Optional[dict[str, Any]] = None,
    body: Any = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    cp = _aurora_cp()
    return cp.request_json(base_url, token, method, path, params=params, body=body, timeout=timeout)


def _cp_put_or_create_lane(
    base_url: str,
    token: str,
    lane_name: str,
    body: dict[str, Any],
    *,
    method: str = "PUT",
    subpath: str = "",
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Write `/v1/lanes/{lane_name}{subpath}`, auto-bootstrapping via `POST /v1/lanes` on HTTP 404."""
    target_path = f"/v1/lanes/{urllib.parse.quote(lane_name, safe='')}{subpath}"
    try:
        return _cp_request(base_url, token, method, target_path, body=body, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        exc.close()
    actor = str(body.get("actor") or "operator:desktop").strip() or "operator:desktop"
    try:
        _cp_request(
            base_url,
            token,
            "POST",
            "/v1/lanes",
            body={"name": lane_name, "actor": actor},
            timeout=timeout,
        )
    except urllib.error.HTTPError as post_exc:
        if post_exc.code != 409:
            raise
        post_exc.close()
    return _cp_request(base_url, token, method, target_path, body=body, timeout=timeout)


def invalidate_cache(lane: Optional[str] = None) -> None:
    """Clear TTL cache entries (all entries if `lane` is None, else list + matching lane views)."""
    global _GATEWAY_HEALTH_CACHE, _CACHE_GEN
    with _CACHE_LOCK:
        _CACHE_GEN += 1
        _LIST_CACHE.clear()
        _UNCONF_SCAN_CACHE.clear()
        if lane is None:
            _VIEW_CACHE.clear()
            _ROLE_MIX_LAST_GOOD.clear()
            _GATEWAY_HEALTH_CACHE = None
        else:
            for k in [k for k in _VIEW_CACHE if k[1] == lane]:
                _VIEW_CACHE.pop(k, None)
            for rk in [k for k in _ROLE_MIX_LAST_GOOD if k[2] == lane]:
                _ROLE_MIX_LAST_GOOD.pop(rk, None)


_ROLE_POLICY_FIELDS: tuple[str, ...] = (
    "role_policy",
    "effective_role_policy",
    "role_policy_set_by",
    "role_policy_set_at",
    "role_policy_expires_at",
)

_GUARDIAN_FIELDS: tuple[str, ...] = (
    "guardian_mode",
    "guardian_mode_set_by",
    "guardian_mode_set_at",
    "guardian_state",
    "guardian_updated_at",
)
GUARDIAN_MODES: frozenset[str] = frozenset({"off", "advise", "auto"})
GUARDIAN_TRIGGER_KINDS: frozenset[str] = frozenset({"accelerate", "retro"})

ROLE_ORDER: tuple[str, ...] = (
    "builder",
    "vetter",
    "judge",
    "retro",
    "accelerate",
    "manager",
    "scout",
    "critic",
    "promoter",
    "shepherd",
)
_ROLE_RANK: dict[str, int] = {r: idx for idx, r in enumerate(ROLE_ORDER)}

ROLE_META: dict[str, dict[str, str]] = {
    "builder": {"label": "Builder", "color": "#3b82f6"},
    "vetter": {"label": "Vetter", "color": "#a855f7"},
    "judge": {"label": "Judge", "color": "#f59e0b"},
    "retro": {"label": "Retro", "color": "#10b981"},
    "accelerate": {"label": "Accelerate", "color": "#f97316"},
    "manager": {"label": "Manager", "color": "#6366f1"},
    "scout": {"label": "Scout", "color": "#22c55e"},
    "critic": {"label": "Critic", "color": "#ec4899"},
    "promoter": {"label": "Promoter", "color": "#14b8a6"},
    "shepherd": {"label": "Shepherd", "color": "#06b6d4"},
}

ROLE_POLICY_PRESETS: frozenset[str] = frozenset({
    "blitz_build",
    "balanced",
    "harden_simplify",
    "explore_ideate",
    "custom",
})
ROLE_POLICY_DIAL_KEYS: tuple[str, ...] = (
    "build",
    "accelerate",
    "retro_hygiene",
    "judge",
    "discover",
)
ROLE_POLICY_DIAL_LEVELS: frozenset[str] = frozenset({"off", "low", "med", "high"})


def _extract_role_policy(ln: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(ln, dict):
        return {k: None for k in _ROLE_POLICY_FIELDS}
    return {k: ln.get(k) for k in _ROLE_POLICY_FIELDS}


def _extract_guardian(ln: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(ln, dict):
        return {
            "guardian_mode": "advise",
            "guardian_mode_set_by": None,
            "guardian_mode_set_at": None,
            "guardian_state": {},
            "guardian_updated_at": None,
        }
    raw_mode = ln.get("guardian_mode")
    mode = str(raw_mode).strip().lower() if raw_mode is not None and str(raw_mode).strip() else "advise"
    if mode not in GUARDIAN_MODES:
        mode = "advise"
    raw_state = ln.get("guardian_state")
    state = dict(raw_state) if isinstance(raw_state, dict) else {}
    return {
        "guardian_mode": mode,
        "guardian_mode_set_by": ln.get("guardian_mode_set_by"),
        "guardian_mode_set_at": ln.get("guardian_mode_set_at"),
        "guardian_state": state,
        "guardian_updated_at": ln.get("guardian_updated_at"),
    }


def _lane_summary(ln: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(ln, dict):
        return {
            "status": "missing_lane",
            "running": 0,
            "ready": 0,
            "scheduled": 0,
            "blocked": 0,
            "remaining": 0,
            "max_concurrent_runs": None,
            "max_concurrent_runs_reason": None,
            "max_concurrent_runs_set_by": None,
            "max_concurrent_runs_expires_at": None,
            "concurrency_capped": False,
            "paused": False,
            "settled": 0,
            "total": 0,
            "settled_pct": 0.0,
            "in_ci_mq": 0,
            "closed_today": 0,
            "daily_cards_used": 0,
            "next_gate": None,
            "title": None,
            **_extract_role_policy(None),
            **_extract_guardian(None),
        }
    counts = ln.get("counts") if isinstance(ln.get("counts"), dict) else {}

    def _int_field(*keys: str, default: int = 0) -> int:
        for k in keys:
            v = ln.get(k)
            if v is None:
                v = counts.get(k)
            if v is not None:
                try:
                    return int(v)
                except (TypeError, ValueError):
                    continue
        return default

    running = _int_field("running")
    ready = _int_field("ready")
    scheduled = _int_field("scheduled")
    blocked = _int_field("blocked")
    in_ci_mq = _int_field("in_ci_mq", "ci_mq", "review")
    settled = _int_field("settled", "done")
    total = _int_field("total", default=running + ready + scheduled + blocked + in_ci_mq + settled)
    remaining = _int_field("remaining", default=max(0, total - settled))
    if ln.get("settled_pct") is not None:
        try:
            settled_pct = round(float(ln["settled_pct"]), 1)
        except (TypeError, ValueError):
            settled_pct = round((settled / total) * 100.0, 1) if total > 0 else 0.0
    else:
        settled_pct = round((settled / total) * 100.0, 1) if total > 0 else 0.0
    closed_today = _int_field("closed_today", "done_24h")
    daily_cards_used = _int_field("daily_cards_used")
    paused = bool(ln.get("paused"))
    return {
        "status": "paused" if paused else "active",
        "running": running,
        "ready": ready,
        "scheduled": scheduled,
        "blocked": blocked,
        "remaining": remaining,
        "max_concurrent_runs": ln.get("max_concurrent_runs"),
        "max_concurrent_runs_reason": ln.get("max_concurrent_runs_reason"),
        "max_concurrent_runs_set_by": ln.get("max_concurrent_runs_set_by"),
        "max_concurrent_runs_expires_at": ln.get("max_concurrent_runs_expires_at"),
        "concurrency_capped": bool(ln.get("concurrency_capped")),
        "paused": paused,
        "settled": settled,
        "total": total,
        "settled_pct": settled_pct,
        "in_ci_mq": in_ci_mq,
        "closed_today": closed_today,
        "daily_cards_used": daily_cards_used,
        "next_gate": ln.get("next_gate"),
        "title": ln.get("title") or ln.get("display_name") or ln.get("name"),
        **_extract_role_policy(ln),
        **_extract_guardian(ln),
    }


def _extract_portfolio_telemetry(
    view: dict[str, Any],
    base: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Project rich RepoLoopView v2 telemetry onto a compact portfolio loop card dict."""
    out: dict[str, Any] = {}
    if not isinstance(view, dict):
        return out, []

    tel = view.get("telemetry") if isinstance(view.get("telemetry"), dict) else {}
    metrics = tel.get("metrics") if isinstance(tel.get("metrics"), dict) else {}
    header = view.get("header") if isinstance(view.get("header"), dict) else {}
    queue = view.get("queue") if isinstance(view.get("queue"), dict) else {}

    def _opt_int(d: dict[str, Any], key: str) -> Optional[int]:
        v = d.get(key)
        if v is not None:
            try:
                return int(v)
            except (TypeError, ValueError):
                return None
        return None

    def _opt_float(d: dict[str, Any], key: str) -> Optional[float]:
        v = d.get(key)
        if v is not None:
            try:
                return float(v)
            except (TypeError, ValueError):
                return None
        return None

    m_total = _opt_int(metrics, "total")
    m_done = _opt_int(metrics, "done")
    base_total = int(base.get("total") or 0)
    if m_total is not None and (m_total > 0 or base_total == 0):
        done_val = m_done if m_done is not None else 0
        total_val = max(done_val, m_total)
        m_pct = _opt_float(metrics, "settledPct")
        settled_pct = round(m_pct, 1) if m_pct is not None else (round((done_val / total_val) * 100.0, 1) if total_val > 0 else 0.0)
        out["settled"] = done_val
        out["done"] = done_val
        out["total"] = total_val
        out["settled_pct"] = settled_pct
        out["pct"] = settled_pct
        m_built = _opt_float(metrics, "builtPct")
        if m_built is not None:
            out["built_pct"] = round(m_built, 1)
        header_pipeline = header.get("pipeline") if isinstance(header.get("pipeline"), dict) else {}
        header_conc = header.get("concurrency") if isinstance(header.get("concurrency"), dict) else {}
        header_counts = header.get("counts") if isinstance(header.get("counts"), dict) else {}
        m_run = next(
            (
                v
                for v in (
                    _opt_int(header_pipeline, "running"),
                    _opt_int(header_conc, "running"),
                    _opt_int(header_conc, "active"),
                    _opt_int(header_counts, "running"),
                    _opt_int(metrics, "running"),
                )
                if v is not None
            ),
            None,
        )
        if m_run is not None:
            out["running"] = m_run
        p_ci = _opt_int(header_pipeline, "pr_ci")
        p_mq = _opt_int(header_pipeline, "merge_queue")
        if p_ci is not None or p_mq is not None:
            out["in_ci_mq"] = (p_ci or 0) + (p_mq or 0)
        m_sched = _opt_int(metrics, "scheduled")
        if m_sched is not None:
            out["scheduled"] = m_sched
        m_blk = _opt_int(metrics, "blocked")
        if m_blk is not None:
            out["blocked"] = m_blk
        m_rem = _opt_int(metrics, "remaining")
        out["remaining"] = m_rem if m_rem is not None else max(0, total_val - done_val)

    for src_key, dst_key, cast in (
        ("closedToday", "closed_today", int),
        ("closed24h", "closed_24h", int),
        ("closed72h", "closed_72h", int),
        ("cbTrippedCount", "cb_tripped", int),
        ("soakDays", "soak_days", int),
        ("rollingRatePerDay", "rolling_rate_per_day", float),
        ("burstRatePerDay", "burst_rate_per_day", float),
        ("rollingEtaDays", "rolling_eta_days", float),
        ("burstEtaDays", "burst_eta_days", float),
    ):
        val = _opt_int(metrics, src_key) if cast is int else _opt_float(metrics, src_key)
        if val is not None:
            out[dst_key] = round(val, 2) if cast is float else val

    next_gate = tel.get("nextFanoutGate")
    if isinstance(next_gate, dict):
        out["next_gate"] = next_gate

    root_blockers = tel.get("rootBlockers")
    if isinstance(root_blockers, list):
        out["root_blockers_count"] = len(root_blockers)
        out["top_blockers"] = [b for b in root_blockers[:5] if isinstance(b, dict)]

    burn_series = tel.get("burnSeries")
    if isinstance(burn_series, list) and burn_series:
        out["burn_series"] = [
            {
                **({"t": p.get("t")} if p.get("t") is not None else {}),
                "label": p.get("label"),
                "scope": p.get("scope"),
                "done": p.get("done"),
                "rem": p.get("rem"),
                "closedWindow": p.get("closedWindow"),
            }
            for p in burn_series[-60:]
            if isinstance(p, dict)
        ]

    active_list = view.get("active")
    if isinstance(active_list, list):
        out["active_count"] = len(active_list)

    groups = tel.get("groups")
    cards = tel.get("cards") if isinstance(tel.get("cards"), list) else []
    if isinstance(groups, list) and groups:
        done_groups = 0
        for g in groups:
            if not isinstance(g, dict):
                continue
            gid = str(g.get("id") or g.get("name") or "")
            g_cards = [c for c in cards if isinstance(c, dict) and str(c.get("ms") or c.get("group") or "") == gid]
            if g_cards:
                if all(str(c.get("st") or c.get("status") or "").lower() in ("done", "settled", "completed") for c in g_cards):
                    done_groups += 1
            else:
                gt = _opt_int(g, "total") or 0
                gd = _opt_int(g, "done") or _opt_int(g, "settled") or 0
                if gt > 0 and gd >= gt:
                    done_groups += 1
        out["groups_total"] = len(groups)
        out["groups_done"] = done_groups

    outcomes = header.get("outcomes") if isinstance(header.get("outcomes"), dict) else {}
    r4_ratio = _opt_float(outcomes, "r4_fail_timeout_ratio")
    if r4_ratio is not None:
        out["r4_fail_timeout_ratio"] = round(r4_ratio, 3)
    if header.get("r4_health"):
        out["r4_health"] = str(header["r4_health"])
    elif r4_ratio is not None:
        out["r4_health"] = "R4 OK" if r4_ratio <= 0.1 else f"R4 {max(0, round((1.0 - r4_ratio) * 100))}%"

    conc = header.get("concurrency") if isinstance(header.get("concurrency"), dict) else {}
    if isinstance(conc.get("limiter"), dict):
        out["limiter"] = conc["limiter"]

    probes = header.get("probes") if isinstance(header.get("probes"), list) else []
    if probes:
        passing = 0
        failing = 0
        for pr in probes:
            if not isinstance(pr, dict):
                continue
            pts = pr.get("points") if isinstance(pr.get("points"), list) else []
            if pts and isinstance(pts[-1], dict):
                if pts[-1].get("passed") is True:
                    passing += 1
                elif pts[-1].get("passed") is False:
                    failing += 1
        out["probes_summary"] = {"total": len(probes), "passing": passing, "failing": failing}

    proposed_specs = queue.get("proposed_specs") if isinstance(queue.get("proposed_specs"), list) else []
    out["pending_specs"] = len(proposed_specs)

    roles_roi = tel.get("rolesAndRoi") if isinstance(tel.get("rolesAndRoi"), dict) else {}
    if isinstance(roles_roi.get("funnel"), dict):
        out["roles_funnel"] = roles_roi["funnel"]

    spine = tel.get("spineServices")
    if isinstance(spine, list) and spine:
        out["spine_services"] = spine

    workers = tel.get("workers") if isinstance(tel.get("workers"), list) else []
    return out, [w for w in workers if isinstance(w, dict)]


def _finalize_role_mix(
    agg: dict[str, dict[str, Any]],
    series_by_role: dict[str, list[dict[str, Any]]],
    window_days: int,
) -> Optional[dict[str, Any]]:
    if not agg:
        return None
    tot_min = sum(r["active_minutes"] for r in agg.values())
    tot_tok = sum(r["tokens"] for r in agg.values())
    tot_cost = sum(r["cost_usd"] for r in agg.values())
    tot_runs = sum(r["runs"] for r in agg.values())
    if tot_runs <= 0 and tot_min <= 0 and tot_tok <= 0 and tot_cost <= 0:
        return None

    by_role = [
        {
            "role": rname,
            "runs": r["runs"],
            "completed_runs": r["completed_runs"],
            "active_minutes": round(r["active_minutes"], 1),
            "input_tokens": r["input_tokens"],
            "output_tokens": r["output_tokens"],
            "tokens": r["tokens"],
            "cost_usd": round(r["cost_usd"], 2),
            "time_pct": round((r["active_minutes"] / tot_min) * 100.0, 1) if tot_min > 0 else 0.0,
            "tokens_pct": round((tokens := r["tokens"]) / tot_tok * 100.0, 1) if tot_tok > 0 else 0.0,
            "cost_pct": round((r["cost_usd"] / tot_cost) * 100.0, 1) if tot_cost > 0 else 0.0,
            "series": series_by_role.get(rname, []),
        }
        for rname, r in agg.items()
    ]
    by_role.sort(
        key=lambda x: (
            -x["active_minutes"],
            -x["tokens"],
            -x["cost_usd"],
            -x["runs"],
            _ROLE_RANK.get(x["role"], len(ROLE_ORDER)),
            x["role"],
        )
    )

    max_buckets = max((len(r["series"]) for r in by_role if r.get("series")), default=0)
    project_series: list[dict[str, Any]] = []
    if max_buckets > 0:
        project_series = [
            {"bucket": i, "runs": 0, "active_minutes": 0.0, "tokens": 0, "cost_usd": 0.0}
            for i in range(max_buckets)
        ]
        for r in by_role:
            for i, pt in enumerate(r.get("series") or ()):
                if i >= max_buckets or not isinstance(pt, dict):
                    continue
                if "bucket" in pt:
                    project_series[i]["bucket"] = int(pt["bucket"])
                project_series[i]["runs"] += int(pt.get("runs") or 0)
                project_series[i]["active_minutes"] = round(
                    project_series[i]["active_minutes"] + float(pt.get("active_minutes") or 0.0), 2
                )
                project_series[i]["tokens"] += int(pt.get("tokens") or 0)
                project_series[i]["cost_usd"] = round(
                    project_series[i]["cost_usd"] + float(pt.get("cost_usd") or 0.0), 4
                )

    return {
        "window_days": window_days,
        "totals": {
            "runs": tot_runs,
            "active_minutes": round(tot_min, 1),
            "tokens": tot_tok,
            "cost_usd": round(tot_cost, 2),
        },
        "by_role": by_role,
        "series": project_series,
    }


def _normalize_role_mix(raw_rt: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Normalize Aurora CP `/v1/lanes/{lane}/role-telemetry` into per-role time/tokens/cost + sparkline series."""
    if not isinstance(raw_rt, dict):
        return None
    raw_by_role = raw_rt.get("by_role")
    if not isinstance(raw_by_role, list) or not raw_by_role:
        return None
    raw_series = raw_rt.get("role_series") if isinstance(raw_rt.get("role_series"), dict) else {}

    agg: dict[str, dict[str, Any]] = {}
    for row in raw_by_role:
        if not isinstance(row, dict):
            continue
        rname = str(row.get("role") or "").strip()
        if not rname:
            continue
        in_tok = int(row.get("input_tokens") or 0)
        out_tok = int(row.get("output_tokens") or 0)
        cur = agg.setdefault(
            rname,
            {"runs": 0, "completed_runs": 0, "active_minutes": 0.0, "input_tokens": 0, "output_tokens": 0, "tokens": 0, "cost_usd": 0.0},
        )
        cur["runs"] += int(row.get("runs") or 0)
        cur["completed_runs"] += int(row.get("completed_runs") or 0)
        cur["active_minutes"] += float(row.get("active_work_seconds") or 0.0) / 60.0
        cur["input_tokens"] += in_tok
        cur["output_tokens"] += out_tok
        cur["tokens"] += in_tok + out_tok
        cur["cost_usd"] += float(row.get("cost_usd") or 0.0)

    series_by_role: dict[str, list[dict[str, Any]]] = {}
    for rname in agg:
        pts_raw = raw_series.get(rname) if isinstance(raw_series.get(rname), list) else []
        series_by_role[rname] = [
            {
                "bucket": int(p.get("bucket", idx)),
                "runs": int(p.get("runs") or 0),
                "active_minutes": round(float(p.get("active_work_seconds") or 0.0) / 60.0, 2),
                "tokens": int(p.get("tokens") or 0),
                "cost_usd": round(float(p.get("cost_usd") or 0.0), 4),
            }
            for idx, p in enumerate(pts_raw)
            if isinstance(p, dict)
        ]
    res = _finalize_role_mix(agg, series_by_role, int(raw_rt.get("window_days") or 7))
    if res is None:
        return None
    raw_roi = raw_rt.get("role_roi")
    res["role_roi"] = dict(raw_roi) if isinstance(raw_roi, dict) else None
    return res


def _aggregate_role_mix(mixes: list[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """Aggregate per-lane `role_mix` dicts into a portfolio-wide role breakdown with summed sparklines."""
    valid = [m for m in mixes if isinstance(m, dict) and isinstance(m.get("by_role"), list) and m["by_role"]]
    if not valid:
        return None
    agg: dict[str, dict[str, Any]] = {}
    series_agg: dict[str, list[dict[str, Any]]] = {}
    for mix in valid:
        for row in mix["by_role"]:
            if not isinstance(row, dict):
                continue
            rname = str(row.get("role") or "").strip()
            if not rname:
                continue
            cur = agg.setdefault(
                rname,
                {"runs": 0, "completed_runs": 0, "active_minutes": 0.0, "input_tokens": 0, "output_tokens": 0, "tokens": 0, "cost_usd": 0.0},
            )
            cur["runs"] += int(row.get("runs") or 0)
            cur["completed_runs"] += int(row.get("completed_runs") or 0)
            cur["active_minutes"] += float(row.get("active_minutes") or 0.0)
            cur["input_tokens"] += int(row.get("input_tokens") or 0)
            cur["output_tokens"] += int(row.get("output_tokens") or 0)
            cur["tokens"] += int(row.get("tokens") or 0)
            cur["cost_usd"] += float(row.get("cost_usd") or 0.0)

            pts = row.get("series") if isinstance(row.get("series"), list) else []
            if pts:
                s_list = series_agg.setdefault(
                    rname,
                    [{"bucket": i, "runs": 0, "active_minutes": 0.0, "tokens": 0, "cost_usd": 0.0} for i in range(len(pts))],
                )
                for i, p in enumerate(pts):
                    if i >= len(s_list) or not isinstance(p, dict):
                        continue
                    s_list[i]["runs"] += int(p.get("runs") or 0)
                    s_list[i]["active_minutes"] = round(s_list[i]["active_minutes"] + float(p.get("active_minutes") or 0.0), 2)
                    s_list[i]["tokens"] += int(p.get("tokens") or 0)
                    s_list[i]["cost_usd"] = round(s_list[i]["cost_usd"] + float(p.get("cost_usd") or 0.0), 4)

    return _finalize_role_mix(agg, series_agg, int(valid[0].get("window_days") or 7))


_LOOP_WINDOWS: dict[str, int] = {
    "1h": 1,
    "1d": 24,
    "7d": 168,
    "30d": 720,
}


def _normalize_window(window: Optional[str]) -> tuple[str, int]:
    key = str(window or "7d").strip().lower()
    if key in _LOOP_WINDOWS:
        return key, _LOOP_WINDOWS[key]
    return "7d", 168


def _fetch_lane_role_mix(base_url: str, token: str, lane: str, *, window: str = "7d") -> Optional[dict[str, Any]]:
    win, hours = _normalize_window(window)
    params: dict[str, Any] = {"window_hours": hours}
    if hours >= 24 and hours % 24 == 0:
        params["window_days"] = hours // 24
    try:
        raw = _aurora_cp().get(
            base_url,
            token,
            f"/v1/lanes/{urllib.parse.quote(lane, safe='')}/role-telemetry",
            params=params,
            timeout=12.0,
        )
        res = _normalize_role_mix(raw)
        if isinstance(res, dict):
            res["window"] = win
            res["window_hours"] = hours
        return res
    except Exception:
        log.debug("repopt_bridge: role-telemetry fetch failed for %s (window=%s)", lane, win, exc_info=True)
        return None


def _detect_subsystems_fallback(repo_dir: Path) -> list[str]:
    found: list[str] = []
    if (repo_dir / "Cargo.toml").exists():
        found.append("rust")
    if (repo_dir / "pyproject.toml").exists() or (repo_dir / "setup.py").exists():
        found.append("python")
    if (repo_dir / "package.json").exists():
        found.append("web")
    if (repo_dir / "Package.swift").exists():
        found.append("swift")
    if (repo_dir / "go.mod").exists():
        found.append("go")
    return sorted(found)


_GIT_REMOTE_URL_RE = re.compile(r"^\s*url\s*=\s*(.+?)\s*$")
_GITHUB_SLUG_RE = re.compile(r"github\.com[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$")
_UNCONF_SCAN_TTL_S = 120.0
_UNCONF_SCAN_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _read_git_origin_url(repo_dir: Path) -> str:
    """Read `[remote "origin"]` URL directly from `.git/config` without spawning git."""
    try:
        git_entry = repo_dir / ".git"
        cfg_path = git_entry / "config" if git_entry.is_dir() else None
        if cfg_path is None or not cfg_path.is_file():
            return ""
        in_origin = False
        for line in cfg_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            stripped = line.strip()
            if stripped.startswith("["):
                in_origin = stripped.lower() == '[remote "origin"]'
                continue
            if in_origin and (m := _GIT_REMOTE_URL_RE.match(line)):
                return m.group(1).strip()
    except OSError:
        pass
    return ""


def _read_git_origin_slug(repo_dir: Path) -> Optional[str]:
    """Read GitHub owner/repo directly from `.git/config` without spawning a git subprocess."""
    sm = _GITHUB_SLUG_RE.search(_read_git_origin_url(repo_dir))
    return sm.group(1) if sm else None


def _scan_unconfigured_repos(
    code_dir: Path,
    configured_paths: set[Path],
    configured_slugs: Optional[set[str]] = None,
) -> list[dict[str, Any]]:
    if not code_dir.is_dir():
        return []
    slug_set = {s.lower() for s in (configured_slugs or set()) if s}
    now = time.monotonic()
    key = str(code_dir)
    with _CACHE_LOCK:
        hit = _UNCONF_SCAN_CACHE.get(key)
        if hit is not None and (now - hit[0]) < _UNCONF_SCAN_TTL_S:
            return [
                r
                for r in hit[1]
                if Path(r["path"]) not in configured_paths
                and (not r.get("repo_slug") or str(r["repo_slug"]).lower() not in slug_set)
            ]

    scanned: list[dict[str, Any]] = []
    for child in sorted(code_dir.iterdir(), key=lambda p: p.name):
        if not child.is_dir() or child.name.startswith((".", "_")):
            continue
        if not (child / ".git").is_dir():
            continue
        try:
            resolved = child.resolve()
        except OSError:
            continue
        if (resolved / ".repopt" / "repo-loop.yaml").is_file() or (resolved / ".hermes" / "repo-loop.yaml").is_file():
            continue
        scanned.append({
            "name": child.name,
            "path": str(resolved),
            "repo_slug": _read_git_origin_slug(resolved),
            "has_non_loop_hermes_dir": (resolved / ".hermes").is_dir(),
            "detected_subsystems": _detect_subsystems_fallback(resolved),
        })
    with _CACHE_LOCK:
        _UNCONF_SCAN_CACHE[key] = (now, scanned)
    return [
        r
        for r in scanned
        if Path(r["path"]) not in configured_paths
        and (not r.get("repo_slug") or str(r["repo_slug"]).lower() not in slug_set)
    ]


def _repopt_submod(repopt: Any, name: str) -> Any:
    sub = getattr(repopt, name, None)
    if sub is not None:
        return sub
    return importlib.import_module(f"repoptimizer.{name}")


def _discover_loops(hermes_home: Path, repopt: Any) -> list[dict[str, Any]]:
    if repopt is None:
        return []
    loop_registry = _repopt_submod(repopt, "loop_registry")
    code_dir = _code_root()
    search_dirs = [code_dir] if code_dir.is_dir() else []
    return list(loop_registry.discover(Path(hermes_home).expanduser(), search_dirs=search_dirs))


_FACTORY_LANES = frozenset({"hermes", "hermes-cp", "hermes-mods", "hermes-state", "control-plane", "infra", "ops"})
_EPHEMERAL_PROBE_LANE_RE = re.compile(
    r"^(?:noop-release-canary-[0-9a-f]{6,}|[a-z0-9]+-probe(?:-[0-9a-f]{6,})?|probe-[a-z0-9-]+|rv-[0-9a-f]{4,}-[0-9a-f]{6,})$",
    re.IGNORECASE,
)


def _is_idle_ephemeral_probe_lane(
    lane_name: str,
    raw_ln: Any,
    *,
    configured_lanes: set[str],
    needs_you: int,
) -> bool:
    if lane_name in configured_lanes or needs_you > 0 or not _EPHEMERAL_PROBE_LANE_RE.fullmatch(lane_name):
        return False
    summary = _lane_summary(raw_ln if isinstance(raw_ln, dict) else None)
    ng = summary.get("next_gate")
    if isinstance(ng, dict) and ng.get("hasHumanHold"):
        return False
    return (
        int(summary.get("running") or 0) == 0
        and int(summary.get("ready") or 0) == 0
        and int(summary.get("scheduled") or 0) == 0
        and int(summary.get("blocked") or 0) == 0
    )


def _compute_factory_share(
    project_role_mixes: list[dict[str, Any]],
    *,
    window: str = "7d",
    window_hours: int = 168,
) -> Optional[dict[str, Any]]:
    """Compute Hermes (factory self-work) vs. product vs. unclassified (default) share."""
    hermes_min = 0.0
    product_min = 0.0
    default_min = 0.0
    hermes_runs = 0
    product_runs = 0
    default_runs = 0

    for item in project_role_mixes:
        if not isinstance(item, dict):
            continue
        lane = str(item.get("lane") or "").strip().lower()
        totals = item.get("totals") if isinstance(item.get("totals"), dict) else {}
        mins = float(totals.get("active_minutes") or 0.0)
        runs = int(totals.get("runs") or 0)
        if mins <= 0.0 and runs <= 0:
            continue
        if lane in _FACTORY_LANES:
            hermes_min += mins
            hermes_runs += runs
        elif lane in ("default", "", "<none>"):
            default_min += mins
            default_runs += runs
        else:
            product_min += mins
            product_runs += runs

    total_min = hermes_min + product_min + default_min
    total_runs = hermes_runs + product_runs + default_runs
    if total_min <= 0.0 and total_runs <= 0:
        return None

    denom = total_min if total_min > 0.0 else float(total_runs)
    h_num = hermes_min if total_min > 0.0 else float(hermes_runs)
    p_num = product_min if total_min > 0.0 else float(product_runs)
    d_num = default_min if total_min > 0.0 else float(default_runs)

    return {
        "window": window,
        "window_hours": window_hours,
        "hermes_minutes": round(hermes_min, 2),
        "product_minutes": round(product_min, 2),
        "default_minutes": round(default_min, 2),
        "total_minutes": round(total_min, 2),
        "hermes_runs": hermes_runs,
        "product_runs": product_runs,
        "default_runs": default_runs,
        "total_runs": total_runs,
        "hermes_pct": round((h_num / denom) * 100.0, 1) if denom > 0 else 0.0,
        "product_pct": round((p_num / denom) * 100.0, 1) if denom > 0 else 0.0,
        "default_pct": round((d_num / denom) * 100.0, 1) if denom > 0 else 0.0,
    }


_WATCH_MAIN_STALE_S = 600.0
_CRON_DEFAULT_INTERVAL_MIN = 120
_CRON_STALE_MULTIPLIER = 2.5
_GATEWAY_CRASH_UPTIME_S = 120.0
_GATEWAY_CRASH_RESTARTS = 5
_GATEWAY_DEGRADED_RESTARTS = 10
_SYSTEMD_WDAY_RE = re.compile(r"^[A-Za-z]{3}\s+")


def _parse_timestamp_epoch(val: Any) -> Optional[float]:
    """Parse an ISO8601 string, systemd timestamp string, or numeric epoch into UTC epoch seconds."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        fval = float(val)
        return fval if fval > 0 else None
    raw = str(val).strip()
    if not raw:
        return None
    # Fast path: ISO8601
    try:
        iso = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        pass
    # Systemd timestamp e.g. "Sun 2026-12-06 16:10:00 UTC" or "2026-12-06 16:10:00 +0000"
    cleaned = _SYSTEMD_WDAY_RE.sub("", raw)
    for suffix, tz in ((" UTC", timezone.utc), (" GMT", timezone.utc)):
        if cleaned.endswith(suffix):
            try:
                dt = datetime.strptime(cleaned[: -len(suffix)].strip(), "%Y-%m-%d %H:%M:%S")
                return dt.replace(tzinfo=tz).timestamp()
            except ValueError:
                pass
    for fmt in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(cleaned, fmt)
            if dt.tzinfo is None:
                return dt.timestamp()
            return dt.timestamp()
        except ValueError:
            pass
    # Strip trailing non-UTC tz abbreviation (e.g. PST/PDT) as local wall-clock fallback
    parts = cleaned.rsplit(" ", 1)
    if len(parts) == 2 and parts[1].isalpha() and 2 <= len(parts[1]) <= 5:
        try:
            return datetime.strptime(parts[0].strip(), "%Y-%m-%d %H:%M:%S").timestamp()
        except ValueError:
            pass
    return None


def _fmt_age_short(age_s: Optional[float]) -> str:
    if age_s is None or age_s < 0:
        return ""
    if age_s < 60:
        return f"{int(age_s)}s"
    if age_s < 3600:
        return f"{int(age_s // 60)}m"
    if age_s < 86400:
        return f"{int(age_s // 3600)}h"
    return f"{int(age_s // 86400)}d"


def _collect_watch_main_health(hermes_home: Path, now_ts: float) -> dict[str, Any]:
    empty: dict[str, Any] = {
        "present": False,
        "updated_at": None,
        "age_s": None,
        "stale": False,
        "error": None,
        "lanes": {},
    }
    status_path = hermes_home / "state" / "repopt-watch-main-status.json"
    try:
        if not status_path.is_file():
            return empty
        raw = json.loads(status_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return empty
    except Exception:
        log.debug("repopt_bridge: failed reading %s", status_path, exc_info=True)
        return empty

    updated_at_raw = raw.get("updated_at") or raw.get("last_run_at") or raw.get("timestamp")
    top_ts = _parse_timestamp_epoch(updated_at_raw)
    if top_ts is None:
        try:
            top_ts = status_path.stat().st_mtime
        except OSError:
            top_ts = None
    updated_at_str = str(updated_at_raw).strip() if updated_at_raw is not None and str(updated_at_raw).strip() else None
    age_s = round(max(0.0, now_ts - top_ts), 1) if top_ts is not None else None
    top_stale = bool(age_s is not None and age_s > _WATCH_MAIN_STALE_S)
    top_error = str(raw["error"]).strip() if raw.get("error") else None

    raw_lanes = raw.get("repos")
    if raw_lanes is None:
        raw_lanes = raw.get("lanes")
    lane_items: list[tuple[str, dict[str, Any]]] = []
    if isinstance(raw_lanes, dict):
        for lname, entry in raw_lanes.items():
            if isinstance(entry, dict) and str(lname or "").strip():
                lane_items.append((str(lname).strip(), entry))
    elif isinstance(raw_lanes, list):
        for entry in raw_lanes:
            if isinstance(entry, dict):
                lname = str(entry.get("lane") or "").strip()
                if lname:
                    lane_items.append((lname, entry))

    lanes_out: dict[str, dict[str, Any]] = {}
    for lname, entry in lane_items:
        err_raw = entry.get("error")
        err_str = str(err_raw).strip() if err_raw else None
        raw_ok = entry.get("ok")
        ok = bool(raw_ok) if raw_ok is not None else (not bool(err_str))
        last_run_raw = entry.get("last_run_at") or entry.get("updated_at") or updated_at_str
        last_run_at = str(last_run_raw).strip() if last_run_raw is not None and str(last_run_raw).strip() else None
        last_ok_raw = entry.get("last_ok_at") or entry.get("last_success_at")
        if last_ok_raw is not None and str(last_ok_raw).strip():
            last_ok_at: Optional[str] = str(last_ok_raw).strip()
        elif ok:
            last_ok_at = last_run_at
        else:
            last_ok_at = None
        lane_ts = _parse_timestamp_epoch(last_run_at)
        lane_age_s = round(max(0.0, now_ts - lane_ts), 1) if lane_ts is not None else age_s
        lane_stale = bool(top_stale or (lane_age_s is not None and lane_age_s > _WATCH_MAIN_STALE_S))
        try:
            consec = int(entry.get("consecutive_errors") or 0)
        except (TypeError, ValueError):
            consec = 0
        if (not ok or err_str) and consec == 0:
            consec = 1
        raw_sat = entry.get("saturation")
        lanes_out[lname] = {
            "ok": ok,
            "action": str(entry["action"]).strip() if entry.get("action") else None,
            "main_state": str(entry["main_state"]).strip() if entry.get("main_state") else None,
            "sha": str(entry["sha"]).strip() if entry.get("sha") else None,
            "red_since": str(entry["red_since"]).strip() if entry.get("red_since") else None,
            "error": err_str,
            "consecutive_errors": max(0, consec),
            "last_run_at": last_run_at,
            "last_ok_at": last_ok_at,
            "age_s": lane_age_s,
            "stale": lane_stale,
            "saturation": dict(raw_sat) if isinstance(raw_sat, dict) else None,
        }

    return {
        "present": True,
        "updated_at": updated_at_str,
        "age_s": age_s,
        "stale": top_stale,
        "error": top_error,
        "lanes": lanes_out,
    }


def _is_cron_status_ok(status: Any) -> bool:
    return str(status or "").strip().lower() in ("ok", "success", "succeeded", "completed", "passed")


def _is_cron_delivery_warning(status: Any) -> bool:
    low = str(status or "").strip().lower()
    return (
        low == "delivery_failed"
        or low.startswith("ran, but")
        or low.startswith("finished; delivery")
    )


def _collect_cron_manager_health(hermes_home: Path, now_ts: float) -> dict[str, dict[str, Any]]:
    cron_dir = hermes_home / "cron"
    jobs_path = cron_dir / "jobs.json"
    if not jobs_path.is_file():
        return {}
    try:
        raw = json.loads(jobs_path.read_text(encoding="utf-8"))
    except Exception:
        log.debug("repopt_bridge: failed reading %s", jobs_path, exc_info=True)
        return {}

    if isinstance(raw, dict):
        jobs_list = raw.get("jobs") if isinstance(raw.get("jobs"), list) else []
    elif isinstance(raw, list):
        jobs_list = raw
    else:
        jobs_list = []

    out: dict[str, dict[str, Any]] = {}

    for job in jobs_list:
        if not isinstance(job, dict):
            continue
        job_name = str(job.get("name") or "").strip()
        job_id = str(job.get("id") or job.get("job_id") or job_name).strip()
        prefix = "repo-manager-"
        lane = ""
        if job_name.lower().startswith(prefix):
            lane = job_name[len(prefix):].strip()
        elif job_id.lower().startswith(prefix):
            lane = job_id[len(prefix):].strip()
        if not lane:
            continue

        enabled = bool(job.get("enabled", True))
        if "enabled" not in job and str(job.get("state") or "").strip().lower() in ("paused", "disabled", "completed"):
            enabled = False

        sched = job.get("schedule") if isinstance(job.get("schedule"), dict) else {}
        interval_min: float = float(_CRON_DEFAULT_INTERVAL_MIN)
        raw_min = sched.get("minutes") if sched.get("minutes") is not None else sched.get("interval_minutes")
        if raw_min is not None:
            try:
                parsed_min = float(raw_min)
                if parsed_min > 0:
                    interval_min = parsed_min
            except (TypeError, ValueError):
                pass
        elif sched.get("seconds") is not None:
            try:
                parsed_sec = float(sched["seconds"])
                if parsed_sec > 0:
                    interval_min = parsed_sec / 60.0
            except (TypeError, ValueError):
                pass

        last_status_raw = job.get("last_status")
        last_status = str(last_status_raw).strip().lower() if last_status_raw is not None and str(last_status_raw).strip() else None
        last_run_raw = job.get("last_run_at")
        last_run_at = str(last_run_raw).strip() if last_run_raw is not None and str(last_run_raw).strip() else None
        last_success_raw = job.get("last_success_at") or job.get("last_ok_at")
        last_success_at: Optional[str] = (
            str(last_success_raw).strip()
            if last_success_raw is not None and str(last_success_raw).strip()
            else None
        )
        last_error_raw = job.get("last_error")
        if not last_error_raw and isinstance(job.get("last_failure"), dict) and last_status not in ("ok", "success"):
            last_error_raw = job["last_failure"].get("detail") or job["last_failure"].get("error")
        last_error = str(last_error_raw).strip() if last_error_raw else None

        try:
            consec_failures = int(
                job.get("consecutive_failures")
                if job.get("consecutive_failures") is not None
                else (job.get("failure_streak") or 0)
            )
        except (TypeError, ValueError):
            consec_failures = 0
        consec_failures = max(0, consec_failures)

        delivery_warn = _is_cron_delivery_warning(last_status)
        if last_success_at is None and last_run_at and (_is_cron_status_ok(last_status) or delivery_warn):
            last_success_at = last_run_at

        if last_status is not None and not _is_cron_status_ok(last_status) and not delivery_warn and consec_failures == 0:
            consec_failures = 1
        if delivery_warn and consec_failures == 0:
            last_error = str(last_status_raw).strip() if last_status_raw else "delivery_failed"

        last_run_ts = _parse_timestamp_epoch(last_run_at)
        last_success_ts = _parse_timestamp_epoch(last_success_at)
        last_run_age_s = round(max(0.0, now_ts - last_run_ts), 1) if last_run_ts is not None else None
        if last_success_ts is not None:
            last_success_age_s: Optional[float] = round(max(0.0, now_ts - last_success_ts), 1)
        else:
            last_success_age_s = last_run_age_s

        stale_threshold_s = interval_min * 60.0 * _CRON_STALE_MULTIPLIER
        stale = bool(
            enabled
            and (
                consec_failures >= 1
                or (last_success_age_s is not None and last_success_age_s > stale_threshold_s)
            )
        )

        out[lane] = {
            "job_id": job_id,
            "job_name": job_name or f"repo-manager-{lane}",
            "enabled": enabled,
            "interval_minutes": int(interval_min) if float(interval_min).is_integer() else round(interval_min, 1),
            "last_status": last_status,
            "last_run_at": last_run_at,
            "last_success_at": last_success_at,
            "last_run_age_s": last_run_age_s,
            "last_success_age_s": last_success_age_s,
            "last_error": last_error,
            "consecutive_failures": consec_failures,
            "stale": stale,
            "delivery_warning": delivery_warn,
        }

    return out


def _collect_gateway_health(*, now: Optional[float] = None) -> Optional[dict[str, Any]]:
    """Lightweight 30s-cached systemd health probe for `hermes-gateway.service` (Linux only)."""
    global _GATEWAY_HEALTH_CACHE
    if not sys.platform.startswith("linux"):
        return None
    mono_now = time.monotonic()
    if now is None:
        with _CACHE_LOCK:
            if _GATEWAY_HEALTH_CACHE is not None and (mono_now - _GATEWAY_HEALTH_CACHE[0]) < _GATEWAY_HEALTH_TTL_S:
                return _GATEWAY_HEALTH_CACHE[1]

    now_ts = time.time() if now is None else float(now)
    result: Optional[dict[str, Any]] = None
    try:
        proc = subprocess.run(
            [
                "systemctl",
                "--user",
                "show",
                "hermes-gateway.service",
                "-p",
                "ActiveState",
                "-p",
                "SubState",
                "-p",
                "NRestarts",
                "-p",
                "ActiveEnterTimestamp",
            ],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            props: dict[str, str] = {}
            for line in proc.stdout.splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    props[k.strip()] = v.strip()
            active_state = props.get("ActiveState") or "unknown"
            sub_state = props.get("SubState") or "unknown"
            try:
                n_restarts = int(props.get("NRestarts") or 0)
            except (TypeError, ValueError):
                n_restarts = 0
            enter_raw = props.get("ActiveEnterTimestamp") or ""
            enter_ts = _parse_timestamp_epoch(enter_raw)
            uptime_s = round(max(0.0, now_ts - enter_ts), 1) if enter_ts is not None else None
            crash_looping = bool(
                (uptime_s is not None and uptime_s < _GATEWAY_CRASH_UPTIME_S and n_restarts >= _GATEWAY_CRASH_RESTARTS)
                or (sub_state == "auto-restart" and n_restarts >= _GATEWAY_CRASH_RESTARTS)
            )
            degraded = bool(
                active_state != "active"
                or crash_looping
                or n_restarts >= _GATEWAY_DEGRADED_RESTARTS
            )
            result = {
                "service": "hermes-gateway.service",
                "active_state": active_state,
                "sub_state": sub_state,
                "n_restarts": n_restarts,
                "active_enter_timestamp": enter_raw or None,
                "uptime_s": uptime_s,
                "crash_looping": crash_looping,
                "degraded": degraded,
            }
    except Exception:
        log.debug("repopt_bridge: systemctl gateway health probe failed", exc_info=True)
        result = None

    if now is None:
        with _CACHE_LOCK:
            _GATEWAY_HEALTH_CACHE = (mono_now, result)
    return result


def _collect_loop_heartbeats(
    hermes_home: Path,
    lanes: Any = (),
    *,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """Collect watch-main heartbeat, repo-manager cron health, and gateway health (exception-isolated)."""
    try:
        home = Path(hermes_home).expanduser()
        now_ts = time.time() if now is None else float(now)

        watch_main = _collect_watch_main_health(home, now_ts)
        manager_by_lane = _collect_cron_manager_health(home, now_ts)
        gateway = _collect_gateway_health(now=now)

        wm_lanes = watch_main.get("lanes") if isinstance(watch_main.get("lanes"), dict) else {}
        all_lanes: set[str] = set()
        for ln in lanes or ():
            s = str(ln or "").strip()
            if s:
                all_lanes.add(s)
        all_lanes.update(wm_lanes.keys())
        all_lanes.update(manager_by_lane.keys())

        alerts: list[dict[str, Any]] = []
        if isinstance(gateway, dict) and gateway.get("degraded"):
            is_crash = bool(gateway.get("crash_looping"))
            sev = "error" if (is_crash or gateway.get("active_state") != "active") else "warn"
            uptime_part = f", uptime={int(gateway['uptime_s'])}s" if gateway.get("uptime_s") is not None else ""
            alerts.append({
                "id": "gateway",
                "severity": sev,
                "source": "gateway",
                "lane": None,
                "title": "hermes-gateway.service crash-looping" if is_crash else "hermes-gateway.service degraded",
                "detail": f"state={gateway.get('active_state')}/{gateway.get('sub_state')}, restarts={gateway.get('n_restarts', 0)}{uptime_part}",
            })

        if watch_main.get("present"):
            if watch_main.get("stale"):
                alerts.append({
                    "id": "watch-main:global",
                    "severity": "warn",
                    "source": "watch_main",
                    "lane": None,
                    "title": "watch-main heartbeat stale",
                    "detail": f"last updated {_fmt_age_short(watch_main.get('age_s'))} ago (>10m)",
                })
            if watch_main.get("error"):
                alerts.append({
                    "id": "watch-main:error",
                    "severity": "error",
                    "source": "watch_main",
                    "lane": None,
                    "title": "watch-main error",
                    "detail": str(watch_main["error"]),
                })

        per_lane: dict[str, dict[str, Any]] = {}
        for lname in sorted(all_lanes):
            mgr = manager_by_lane.get(lname)
            wm = wm_lanes.get(lname)

            mgr_err = bool(mgr and mgr.get("enabled") and (mgr.get("consecutive_failures") or 0) >= 1)
            mgr_stale = bool(mgr and mgr.get("enabled") and mgr.get("stale"))
            wm_err = bool(wm and (wm.get("ok") is False or wm.get("error") or (wm.get("consecutive_errors") or 0) >= 1))
            wm_stale = bool(wm and wm.get("stale"))

            stalled = mgr_err or mgr_stale or wm_err or wm_stale
            if mgr_err or wm_err:
                lane_status = "error"
            elif mgr_stale or wm_stale:
                lane_status = "warn"
            else:
                lane_status = "ok"

            per_lane[lname] = {
                "manager": mgr,
                "watch_main": wm,
                "stalled": stalled,
                "status": lane_status,
            }

            if mgr_err and mgr is not None:
                age_part = f" · {_fmt_age_short(mgr.get('last_success_age_s'))} stale" if mgr.get("last_success_age_s") is not None else ""
                alerts.append({
                    "id": f"manager:{lname}",
                    "severity": "error",
                    "source": "manager",
                    "lane": lname,
                    "title": f"repo-manager-{lname} failing (x{mgr['consecutive_failures']}){age_part}",
                    "detail": mgr.get("last_error") or f"last_status={mgr.get('last_status') or 'error'}",
                })
            elif mgr_stale and mgr is not None:
                age_str = _fmt_age_short(mgr.get("last_success_age_s"))
                alerts.append({
                    "id": f"manager:{lname}",
                    "severity": "warn",
                    "source": "manager",
                    "lane": lname,
                    "title": f"repo-manager-{lname} stale",
                    "detail": f"last success {age_str} ago (interval {mgr.get('interval_minutes')}m)",
                })
            elif mgr is not None and mgr.get("enabled") and mgr.get("delivery_warning"):
                alerts.append({
                    "id": f"manager:{lname}",
                    "severity": "warn",
                    "source": "manager",
                    "lane": lname,
                    "title": f"repo-manager-{lname} delivery warning",
                    "detail": mgr.get("last_error") or "delivery not confirmed",
                })

            if wm_err and wm is not None:
                alerts.append({
                    "id": f"watch-main:{lname}",
                    "severity": "error",
                    "source": "watch_main",
                    "lane": lname,
                    "title": f"watch-main error on {lname}",
                    "detail": wm.get("error") or f"action={wm.get('action') or 'error'}",
                })
            elif wm_stale and wm is not None and not watch_main.get("stale"):
                alerts.append({
                    "id": f"watch-main:{lname}",
                    "severity": "warn",
                    "source": "watch_main",
                    "lane": lname,
                    "title": f"watch-main stale on {lname}",
                    "detail": f"last run {_fmt_age_short(wm.get('age_s'))} ago (>10m)",
                })

        system_health = {
            "gateway": gateway,
            "watch_main": watch_main,
            "degraded_count": len(alerts),
            "alerts": alerts,
        }
        return {"system_health": system_health, "per_lane": per_lane}
    except Exception:
        log.debug("repopt_bridge: _collect_loop_heartbeats failed", exc_info=True)
        return {
            "system_health": {
                "gateway": None,
                "watch_main": {"present": False, "updated_at": None, "age_s": None, "stale": False, "error": None, "lanes": {}},
                "degraded_count": 0,
                "alerts": [],
            },
            "per_lane": {},
        }


_RESTORE_CAP_RE = re.compile(r"\[restore_cap=(\d+)\]")
_LANE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}")
_SATURATE_TIMEOUT_S = 45.0


def _opt_nonneg_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        iv = int(val)
        return iv if iv >= 0 else None
    except (TypeError, ValueError):
        return None


def _extract_restore_cap(reason: Any) -> Optional[int]:
    if not isinstance(reason, str) or not reason:
        return None
    m = _RESTORE_CAP_RE.search(reason)
    if m is None:
        return None
    return _opt_nonneg_int(m.group(1))


def _count_md_backlog_dir(directory: Path) -> int:
    if not directory.is_dir():
        return 0
    try:
        return sum(1 for p in directory.glob("*.md") if p.is_file() and p.name.lower() != "readme.md")
    except OSError:
        return 0


_EMPTY_BACKLOG: dict[str, Optional[int]] = {
    "ideas_count": None,
    "proposed_count": None,
    "active_specs_count": None,
}


def _count_local_repo_backlog(repo_dir: Optional[Path]) -> dict[str, Optional[int]]:
    if repo_dir is None:
        return dict(_EMPTY_BACKLOG)
    try:
        docs_dir = repo_dir / "docs"
        if not docs_dir.is_dir():
            return dict(_EMPTY_BACKLOG)
        return {
            "ideas_count": _count_md_backlog_dir(docs_dir / "ideas"),
            "proposed_count": _count_md_backlog_dir(docs_dir / "specs" / "proposed"),
            "active_specs_count": _count_md_backlog_dir(docs_dir / "specs" / "active"),
        }
    except OSError:
        return dict(_EMPTY_BACKLOG)


def _parse_manifest_concurrency_yaml(path: Path) -> dict[str, int]:
    """Minimal indentation-aware parser for top-level `concurrency:` scalar fields (no PyYAML)."""
    out: dict[str, int] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return out
    in_conc = False
    conc_indent: Optional[int] = None
    for raw_line in text.splitlines():
        stripped = raw_line.split("#", 1)[0].rstrip()
        if not stripped.strip():
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        s = stripped.strip()
        if not in_conc:
            if indent == 0 and s == "concurrency:":
                in_conc = True
                conc_indent = None
            continue
        if indent == 0:
            break
        if conc_indent is None:
            conc_indent = indent
        if indent < conc_indent:
            break
        if indent == conc_indent and ":" in s:
            k, v = s.split(":", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k in ("min_active_runs", "research_cap") and v:
                parsed = _opt_nonneg_int(v)
                if parsed is not None:
                    out[k] = parsed
    return out


def _read_manifest_concurrency(loop_entry: Optional[dict[str, Any]], repopt: Any) -> dict[str, Any]:
    if not isinstance(loop_entry, dict):
        return {}
    if isinstance(loop_entry.get("concurrency"), dict):
        return loop_entry["concurrency"]
    manifest_inline = loop_entry.get("manifest")
    if isinstance(manifest_inline, dict) and isinstance(manifest_inline.get("concurrency"), dict):
        return manifest_inline["concurrency"]
    raw_rp = loop_entry.get("repo_path")
    if not raw_rp:
        return {}
    repo_dir = Path(str(raw_rp)).expanduser()
    if repopt is not None:
        try:
            lr = _repopt_submod(repopt, "loop_registry")
            read_fn = getattr(lr, "read_manifest", None)
            if callable(read_fn):
                manifest, _ = read_fn(str(repo_dir))
                if isinstance(manifest, dict) and isinstance(manifest.get("concurrency"), dict):
                    return manifest["concurrency"]
        except Exception:
            pass
    for rel in (".repopt/repo-loop.yaml", ".hermes/repo-loop.yaml"):
        candidate = repo_dir / rel
        if candidate.is_file():
            parsed = _parse_manifest_concurrency_yaml(candidate)
            if parsed:
                return parsed
    return {}


def _compute_lane_saturation(
    *,
    running: int,
    ready: int,
    cap: Optional[int],
    paused: bool,
    missing_lane: bool,
    set_by: Optional[str],
    set_reason: Optional[str] = None,
    wm_entry: Optional[dict[str, Any]],
    manifest_conc: Optional[dict[str, Any]],
    repo_dir: Optional[Path] = None,
    has_loop: bool = True,
) -> dict[str, Any]:
    wm = wm_entry if isinstance(wm_entry, dict) else {}
    wm_sat = wm.get("saturation") if isinstance(wm.get("saturation"), dict) else {}
    m_conc = manifest_conc if isinstance(manifest_conc, dict) else {}

    min_active_runs = _opt_nonneg_int(wm_sat.get("min_active_runs"))
    if min_active_runs is None:
        min_active_runs = _opt_nonneg_int(m_conc.get("min_active_runs"))
    if min_active_runs is None:
        min_active_runs = 2

    research_cap = _opt_nonneg_int(wm_sat.get("research_cap"))
    if research_cap is None:
        research_cap = _opt_nonneg_int(m_conc.get("research_cap"))
    if research_cap is None:
        research_cap = 2

    starved = bool(not paused and not missing_lane and (running + ready) < min_active_runs)
    floor_met = bool(not paused and not missing_lane and (running + ready) >= min_active_runs)

    raw_main_state = str(wm.get("main_state") or "").strip().lower()
    reason_str = str(set_reason or "").strip()
    if raw_main_state:
        main_state: Optional[str] = raw_main_state
    elif "red_main_cap" in reason_str.lower():
        main_state = "red"
    else:
        main_state = None

    raw_tier = wm_sat.get("tier")
    if raw_tier is not None and str(raw_tier).strip():
        tier = str(raw_tier).strip()
    elif main_state == "red":
        tier = "fix_main"
    elif paused:
        tier = "paused"
    elif starved:
        tier = "ideate"
    else:
        tier = "build"

    set_by_str = str(set_by or "").strip()
    restore_cap = _extract_restore_cap(reason_str)
    burst_by_actor = set_by_str == "repopt:saturate" and (
        restore_cap is None or (cap is not None and cap > restore_cap)
    )
    wm_burst_fallback = (
        bool(wm_sat.get("burst_active"))
        and not set_by_str
        and "red_main_cap" not in reason_str.lower()
        and (restore_cap is None or cap is None or cap > restore_cap)
    )
    burst_active = burst_by_actor or wm_burst_fallback

    ideas_count = _opt_nonneg_int(wm_sat.get("ideas_count"))
    proposed_count = _opt_nonneg_int(wm_sat.get("proposed_count"))
    active_specs_count = _opt_nonneg_int(wm_sat.get("active_specs_count"))
    if (
        has_loop
        and repo_dir is not None
        and ideas_count is None
        and proposed_count is None
        and active_specs_count is None
    ):
        local_backlog = _count_local_repo_backlog(repo_dir)
        ideas_count = local_backlog["ideas_count"]
        proposed_count = local_backlog["proposed_count"]
        active_specs_count = local_backlog["active_specs_count"]

    utilization_pct = round((running / cap) * 100.0, 1) if (cap is not None and cap > 0) else None
    red_main_research_active = bool(has_loop and (main_state == "red" or tier == "fix_main") and research_cap > 0)

    return {
        "has_loop": bool(has_loop),
        "running": running,
        "ready": ready,
        "cap": cap,
        "utilization_pct": utilization_pct,
        "min_active_runs": min_active_runs,
        "research_cap": research_cap,
        "starved": starved,
        "floor_met": floor_met,
        "tier": tier,
        "main_state": main_state,
        "red_main_research_active": red_main_research_active,
        "burst_active": burst_active,
        "restore_cap": restore_cap,
        "set_by": set_by_str or None,
        "set_reason": reason_str or None,
        "ideas_count": ideas_count,
        "proposed_count": proposed_count,
        "active_specs_count": active_specs_count,
    }


def _ask_lane(ask: dict[str, Any]) -> str:
    ctx_obj = ask.get("context") if isinstance(ask.get("context"), dict) else {}
    card_obj = ask.get("card") if isinstance(ask.get("card"), dict) else {}
    sid = str(ask.get("session_id") or "").strip()
    m = re.search(r"(?:^|:)project_inbox_(.+)$", sid)
    inbox_ln = m.group(1) if m else ""
    return str(ask.get("lane") or ctx_obj.get("lane") or card_obj.get("lane") or inbox_ln).strip()


def _schedule_list_refresh(home: Path, repopt: Any, win: str, win_hours: int, cache_key: str) -> None:
    with _CACHE_LOCK:
        if cache_key in _LIST_REFRESHING:
            return
        _LIST_REFRESHING.add(cache_key)

    def _worker() -> None:
        try:
            with _key_lock(_LIST_INFLIGHT_LOCKS, cache_key):
                _compute_loops_and_repos(home, repopt, win, win_hours, cache_key)
        except Exception:
            log.debug("repopt_bridge: background list refresh failed for %s", cache_key, exc_info=True)
        finally:
            with _CACHE_LOCK:
                _LIST_REFRESHING.discard(cache_key)

    threading.Thread(target=_worker, name=f"repopt-list-{win}", daemon=True).start()


def list_loops_and_repos(
    hermes_home: Path,
    *,
    window: str = "7d",
    force_refresh: bool = False,
) -> dict[str, Any]:
    """List configured `.repopt/` loops joined with Aurora lanes, Aurora-only lanes, and unconfigured repos."""
    global _CACHE_GEN
    home = Path(hermes_home).expanduser()
    repopt = _load_repoptimizer()
    win, win_hours = _normalize_window(window)
    cache_key = f"{home}|{win}"
    now = time.monotonic()
    if force_refresh:
        home_key = str(home)
        with _CACHE_LOCK:
            _CACHE_GEN += 1
            _LIST_CACHE.pop(cache_key, None)
            for vk in [k for k in _VIEW_CACHE if k[0] == home_key]:
                _VIEW_CACHE.pop(vk, None)
    else:
        stale_hit: Optional[dict[str, Any]] = None
        with _CACHE_LOCK:
            hit = _LIST_CACHE.get(cache_key)
            if hit is not None:
                age = now - hit[0]
                if age < _TTL_S:
                    return hit[1]
                if age < _STALE_TTL_S:
                    stale_hit = hit[1]
        if stale_hit is not None:
            _schedule_list_refresh(home, repopt, win, win_hours, cache_key)
            return stale_hit

    with _key_lock(_LIST_INFLIGHT_LOCKS, cache_key):
        if not force_refresh:
            now = time.monotonic()
            with _CACHE_LOCK:
                hit = _LIST_CACHE.get(cache_key)
                if hit is not None and (now - hit[0]) < _TTL_S:
                    return hit[1]
        return _compute_loops_and_repos(home, repopt, win, win_hours, cache_key)


def _compute_loops_and_repos(
    home: Path,
    repopt: Any,
    win: str,
    win_hours: int,
    cache_key: str,
) -> dict[str, Any]:
    with _CACHE_LOCK:
        start_gen = _CACHE_GEN
    discovered = _discover_loops(home, repopt)

    cp_cfg = _cp_config(home)
    cp_available = False
    raw_aurora_lanes: dict[str, dict[str, Any]] = {}
    role_policy_presets: Optional[Any] = None
    shared_cp_responses: dict[str, dict[str, Any]] = {}
    needs_you_by_lane: dict[str, int] = {}
    if cp_cfg is not None:
        base_url, token = cp_cfg
        try:
            resp = _aurora_cp().get(base_url, token, "/v1/lanes", timeout=6.0)
            if isinstance(resp, dict):
                shared_cp_responses["/v1/lanes"] = resp
            lanes_list = resp.get("lanes") if isinstance(resp, dict) else None
            if isinstance(resp, dict):
                raw_presets = resp.get("role_policy_presets")
                if isinstance(raw_presets, (dict, list)) and raw_presets:
                    role_policy_presets = raw_presets
            if isinstance(lanes_list, list):
                cp_available = True
                for ln in lanes_list:
                    if not isinstance(ln, dict):
                        continue
                    name = str(ln.get("name") or "").strip()
                    if name:
                        raw_aurora_lanes[name] = ln
        except Exception:
            log.debug("repopt_bridge: GET /v1/lanes failed", exc_info=True)
        try:
            asks_resp = _aurora_cp().get(base_url, token, "/v1/asks", timeout=4.0)
            if isinstance(asks_resp, dict):
                shared_cp_responses["/v1/asks"] = asks_resp
                asks_list = asks_resp.get("asks")
                if isinstance(asks_list, list):
                    for ask in asks_list:
                        if isinstance(ask, dict) and (ask_lane := _ask_lane(ask)):
                            needs_you_by_lane[ask_lane] = needs_you_by_lane.get(ask_lane, 0) + 1
        except Exception:
            log.debug("repopt_bridge: GET /v1/asks failed", exc_info=True)

    configured_lanes: set[str] = set()
    configured_paths: set[Path] = set()
    configured_slugs: set[str] = set()
    loops: list[dict[str, Any]] = []
    for lp in discovered:
        lane_name = str(lp.get("lane") or "").strip()
        if not lane_name:
            continue
        configured_lanes.add(lane_name)
        raw_slug = str(lp.get("repo") or "").strip()
        if "/" in raw_slug:
            configured_slugs.add(raw_slug.lower())
        rp = lp.get("repo_path")
        if rp:
            try:
                configured_paths.add(Path(rp).expanduser().resolve())
            except OSError:
                pass
        summary = _lane_summary(raw_aurora_lanes.get(lane_name))
        repo_short = raw_slug.rsplit("/", 1)[-1]
        loops.append({
            **lp,
            **summary,
            "title": summary.get("title") or repo_short or lane_name,
        })

    for lname in [
        k
        for k, v in raw_aurora_lanes.items()
        if _is_idle_ephemeral_probe_lane(
            k,
            v,
            configured_lanes=configured_lanes,
            needs_you=needs_you_by_lane.get(k, 0),
        )
    ]:
        raw_aurora_lanes.pop(lname, None)

    fleet_workers: list[dict[str, Any]] = []
    enrich_loops = repopt is not None and bool(loops)
    enriched_lanes: set[str] = set()
    if enrich_loops:
        for entry in loops:
            lname = str(entry.get("lane") or "").strip()
            if lname:
                enriched_lanes.add(lname)

    extra_rm_lanes: list[str] = []
    seen_extra: set[str] = set()
    if not enrich_loops:
        for entry in loops:
            lname = str(entry.get("lane") or "").strip()
            if lname and entry.get("status") != "missing_lane" and lname not in seen_extra:
                seen_extra.add(lname)
                extra_rm_lanes.append(lname)
    for lname in sorted(raw_aurora_lanes):
        if lname and lname not in enriched_lanes and lname not in seen_extra:
            seen_extra.add(lname)
            extra_rm_lanes.append(lname)

    fetch_extra_rmixes = cp_cfg is not None and bool(extra_rm_lanes)
    role_mix_by_lane: dict[str, dict[str, Any]] = {}

    if enrich_loops or fetch_extra_rmixes:
        if enrich_loops and cp_cfg is not None:
            try:
                workers_resp = _aurora_cp().get(cp_cfg[0], cp_cfg[1], "/v1/workers", timeout=6.0)
                if isinstance(workers_resp, dict):
                    shared_cp_responses["/v1/workers"] = workers_resp
            except Exception:
                log.debug("repopt_bridge: shared GET /v1/workers failed", exc_info=True)

        def _enrich_one(entry: dict[str, Any]) -> tuple[str, dict[str, Any], list[dict[str, Any]], Optional[dict[str, Any]]]:
            lname = str(entry.get("lane") or "").strip()
            patch: dict[str, Any] = {}
            workers: list[dict[str, Any]] = []
            role_mix: Optional[dict[str, Any]] = None
            view_attempted_7d_role_mix = False
            try:
                view = get_loop_view(
                    home,
                    lname,
                    _discovered=discovered,
                    _raw_lane=raw_aurora_lanes.get(lname),
                    _shared_responses=shared_cp_responses or None,
                )
                patch, workers = _extract_portfolio_telemetry(view, entry)
                tel = view.get("telemetry") if isinstance(view, dict) else None
                if win == "7d" and isinstance(tel, dict):
                    view_attempted_7d_role_mix = True
                    if isinstance(tel.get("roleMix"), dict):
                        role_mix = tel["roleMix"]
            except Exception:
                log.warning("repopt_bridge: portfolio telemetry enrichment failed for %s", lname, exc_info=True)
            if (
                role_mix is None
                and not (win == "7d" and view_attempted_7d_role_mix)
                and cp_cfg is not None
                and entry.get("status") != "missing_lane"
            ):
                role_mix = _fetch_lane_role_mix(cp_cfg[0], cp_cfg[1], lname, window=win)
            if isinstance(role_mix, dict) and role_mix.get("by_role"):
                patch["role_mix"] = role_mix
            else:
                role_mix = None
            return lname, patch, workers, role_mix

        def _fetch_one_rmix(lname: str) -> tuple[str, Optional[dict[str, Any]]]:
            assert cp_cfg is not None
            return lname, _fetch_lane_role_mix(cp_cfg[0], cp_cfg[1], lname, window=win)

        total_tasks = (len(loops) if enrich_loops else 0) + (len(extra_rm_lanes) if fetch_extra_rmixes else 0)
        with ThreadPoolExecutor(max_workers=min(_PORTFOLIO_ENRICH_MAX_WORKERS, max(1, total_tasks))) as pool:
            enrich_futs = [pool.submit(_enrich_one, entry) for entry in loops] if enrich_loops else []
            rmix_futs = [pool.submit(_fetch_one_rmix, lname) for lname in extra_rm_lanes] if fetch_extra_rmixes else []
            enriched_results = [f.result() for f in enrich_futs]
            rmix_results = [f.result() for f in rmix_futs]

        if enriched_results:
            by_lane_patch = {lname: patch for lname, patch, _, _ in enriched_results if patch}
            for lname, _, workers, rmix in enriched_results:
                if workers and not fleet_workers:
                    fleet_workers = workers
                if lname and isinstance(rmix, dict) and rmix.get("by_role"):
                    role_mix_by_lane[lname] = rmix
            for entry in loops:
                patch = by_lane_patch.get(str(entry.get("lane") or "").strip())
                if patch:
                    entry.update(patch)

        for lname, rmix in rmix_results:
            if isinstance(rmix, dict) and rmix.get("by_role"):
                role_mix_by_lane[lname] = rmix

        if cp_available:
            mono_now = time.monotonic()
            home_str = str(home)
            candidate_lanes = (
                {str(lp.get("lane") or "").strip() for lp in loops if lp.get("status") != "missing_lane"}
                | set(extra_rm_lanes)
            )
            candidate_lanes.discard("")
            with _CACHE_LOCK:
                for lname, rmix in role_mix_by_lane.items():
                    _ROLE_MIX_LAST_GOOD[(home_str, win, lname)] = (mono_now, rmix)
                for lname in candidate_lanes:
                    if lname not in role_mix_by_lane:
                        prev = _ROLE_MIX_LAST_GOOD.get((home_str, win, lname))
                        if prev is not None and (mono_now - prev[0]) < _ROLE_MIX_STALE_TTL_S:
                            role_mix_by_lane[lname] = prev[1]

    tokens_per_sec_by_lane: dict[str, float] = {}
    tokens_per_min_by_lane: dict[str, float] = {}
    for lname, rmix in role_mix_by_lane.items():
        pts = rmix.get("series") if isinstance(rmix.get("series"), list) else []
        if pts and isinstance(pts[-1], dict):
            bucket_s = max(1.0, (float(win_hours) * 3600.0) / float(len(pts)))
            last_tok = int(pts[-1].get("tokens") or 0)
            if last_tok > 0:
                raw_tps = last_tok / bucket_s
                tokens_per_sec_by_lane[lname] = round(raw_tps, 1)
                tokens_per_min_by_lane[lname] = round(raw_tps * 60.0, 1)
        else:
            tot_tok = int((rmix.get("totals") or {}).get("tokens") or 0)
            if tot_tok > 0 and win_hours > 0:
                raw_tps = tot_tok / (float(win_hours) * 3600.0)
                tokens_per_sec_by_lane[lname] = round(raw_tps, 1)
                tokens_per_min_by_lane[lname] = round(raw_tps * 60.0, 1)

    loops_by_lane: dict[str, dict[str, Any]] = {}
    for entry in loops:
        lname = str(entry.get("lane") or "").strip()
        if lname:
            ng = entry.get("next_gate")
            has_hold = bool(isinstance(ng, dict) and ng.get("hasHumanHold"))
            entry["tokens_per_sec"] = tokens_per_sec_by_lane.get(lname, 0.0)
            entry["tokens_per_min"] = tokens_per_min_by_lane.get(lname, 0.0)
            entry["needs_you"] = max(needs_you_by_lane.get(lname, 0), 1 if has_hold else 0)
            loops_by_lane[lname] = entry
            if lname in role_mix_by_lane:
                entry["role_mix"] = role_mix_by_lane[lname]

    aurora_lanes: dict[str, dict[str, Any]] = {}
    for name in sorted(raw_aurora_lanes):
        raw_ln = raw_aurora_lanes[name]
        summary = _lane_summary(raw_ln)
        ng = summary.get("next_gate")
        has_hold = bool(isinstance(ng, dict) and ng.get("hasHumanHold"))
        aurora_entry: dict[str, Any] = {
            **raw_ln,
            **summary,
            "name": name,
            "lane": name,
            "has_loop": name in configured_lanes,
            "tokens_per_sec": tokens_per_sec_by_lane.get(name, 0.0),
            "tokens_per_min": tokens_per_min_by_lane.get(name, 0.0),
            "needs_you": max(needs_you_by_lane.get(name, 0), int((loops_by_lane.get(name) or {}).get("needs_you") or 0), 1 if has_hold else 0),
        }
        if name in role_mix_by_lane:
            aurora_entry["role_mix"] = role_mix_by_lane[name]
        aurora_lanes[name] = aurora_entry

    project_role_mixes: list[dict[str, Any]] = []
    for lname, rmix in role_mix_by_lane.items():
        loop_entry = loops_by_lane.get(lname)
        aurora_entry = aurora_lanes.get(lname)
        title = str(
            (loop_entry or {}).get("title")
            or (aurora_entry or {}).get("title")
            or lname
        )
        raw_status = str(
            (loop_entry or {}).get("status")
            or (aurora_entry or {}).get("status")
            or "active"
        )
        entry_status = "paused" if raw_status == "paused" else "active"
        raw_ln = raw_aurora_lanes.get(lname)
        raw_ln_dict = raw_ln if isinstance(raw_ln, dict) else {}
        policy_fields = _extract_role_policy(raw_ln)
        src_counts = loop_entry or aurora_entry or {}
        guardian_fields = _extract_guardian(raw_ln)
        project_role_mixes.append({
            "lane": lname,
            "title": title,
            "has_loop": lname in configured_lanes,
            "status": entry_status,
            "running": int(src_counts.get("running") or 0),
            "ready": int(src_counts.get("ready") or 0),
            "scheduled": int(src_counts.get("scheduled") or 0),
            "blocked": int(src_counts.get("blocked") or 0),
            "cb_tripped": int((loop_entry or {}).get("cb_tripped") or 0),
            "concurrency_capped": bool((loop_entry or aurora_entry or raw_ln_dict).get("concurrency_capped")),
            "tokens_per_sec": tokens_per_sec_by_lane.get(lname, 0.0),
            "tokens_per_min": tokens_per_min_by_lane.get(lname, 0.0),
            "needs_you": max(needs_you_by_lane.get(lname, 0), int((loop_entry or {}).get("needs_you") or 0), int((aurora_entry or {}).get("needs_you") or 0)),
            "paused": bool(src_counts.get("paused")),
            "max_concurrent_runs": raw_ln_dict.get("max_concurrent_runs"),
            "max_concurrent_runs_set_by": raw_ln_dict.get("max_concurrent_runs_set_by"),
            "max_concurrent_runs_reason": raw_ln_dict.get("max_concurrent_runs_reason"),
            "max_concurrent_runs_expires_at": raw_ln_dict.get("max_concurrent_runs_expires_at"),
            **policy_fields,
            **guardian_fields,
            **rmix,
            "role_roi": rmix.get("role_roi") if isinstance(rmix.get("role_roi"), dict) else None,
        })

    project_role_mixes.sort(
        key=lambda p: (
            -float((p.get("totals") or {}).get("active_minutes") or 0.0),
            -int((p.get("totals") or {}).get("tokens") or 0),
            -float((p.get("totals") or {}).get("cost_usd") or 0.0),
            -int((p.get("totals") or {}).get("runs") or 0),
            str(p.get("lane") or ""),
        )
    )
    portfolio_role_mix = _aggregate_role_mix(list(role_mix_by_lane.values()))
    if isinstance(portfolio_role_mix, dict):
        portfolio_role_mix["window"] = win
        portfolio_role_mix["window_hours"] = win_hours

    factory_share = _compute_factory_share(project_role_mixes, window=win, window_hours=win_hours)

    code_dir = _code_root()
    unconfigured_repos = _scan_unconfigured_repos(code_dir, configured_paths, configured_slugs)

    all_heartbeat_lanes = (
        {str(lp.get("lane") or "").strip() for lp in loops}
        | {str(pm.get("lane") or "").strip() for pm in project_role_mixes}
        | set(aurora_lanes.keys())
    )
    all_heartbeat_lanes.discard("")
    hb_bundle = _collect_loop_heartbeats(home, sorted(all_heartbeat_lanes))
    system_health = hb_bundle["system_health"]
    per_lane_health = hb_bundle["per_lane"]

    def _lane_health(lname: str) -> dict[str, Any]:
        h = per_lane_health.get(lname)
        if isinstance(h, dict):
            return h
        return {"manager": None, "watch_main": None, "stalled": False, "status": "ok"}

    saturation_by_lane: dict[str, dict[str, Any]] = {}
    for entry in loops:
        lname = str(entry.get("lane") or "").strip()
        if not lname:
            continue
        health = _lane_health(lname)
        entry["health"] = health
        wm_entry = health.get("watch_main") if isinstance(health.get("watch_main"), dict) else None
        manifest_conc = _read_manifest_concurrency(entry, repopt)
        raw_rp = entry.get("repo_path")
        repo_dir_cand = Path(str(raw_rp)).expanduser() if raw_rp else None
        sat = _compute_lane_saturation(
            running=int(entry.get("running") or 0),
            ready=int(entry.get("ready") or 0),
            cap=_opt_nonneg_int(entry.get("max_concurrent_runs")),
            paused=bool(entry.get("paused")) or str(entry.get("status") or "") == "paused",
            missing_lane=str(entry.get("status") or "") == "missing_lane",
            set_by=entry.get("max_concurrent_runs_set_by"),
            set_reason=entry.get("max_concurrent_runs_reason"),
            wm_entry=wm_entry,
            manifest_conc=manifest_conc,
            repo_dir=repo_dir_cand,
            has_loop=True,
        )
        entry["saturation"] = sat
        saturation_by_lane[lname] = sat

    for name, a_entry in aurora_lanes.items():
        if not name:
            continue
        health = _lane_health(name)
        a_entry["health"] = health
        if name in saturation_by_lane:
            a_entry["saturation"] = saturation_by_lane[name]
        else:
            wm_entry = health.get("watch_main") if isinstance(health.get("watch_main"), dict) else None
            sat = _compute_lane_saturation(
                running=int(a_entry.get("running") or 0),
                ready=int(a_entry.get("ready") or 0),
                cap=_opt_nonneg_int(a_entry.get("max_concurrent_runs")),
                paused=bool(a_entry.get("paused")) or str(a_entry.get("status") or "") == "paused",
                missing_lane=False,
                set_by=a_entry.get("max_concurrent_runs_set_by"),
                set_reason=a_entry.get("max_concurrent_runs_reason"),
                wm_entry=wm_entry,
                manifest_conc=None,
                repo_dir=None,
                has_loop=False,
            )
            a_entry["saturation"] = sat
            saturation_by_lane[name] = sat

    lanes_without_loop = [aurora_lanes[name] for name in sorted(aurora_lanes) if name not in configured_lanes]

    for pm in project_role_mixes:
        lname = str(pm.get("lane") or "").strip()
        if lname:
            pm["health"] = _lane_health(lname)
            if lname in saturation_by_lane:
                pm["saturation"] = saturation_by_lane[lname]

    fleet_active_runs = 0
    fleet_ready_cards = 0
    fleet_total_cap = 0
    for name, a_entry in aurora_lanes.items():
        if bool(a_entry.get("paused")) or str(a_entry.get("status") or "") == "paused":
            continue
        lp_entry = loops_by_lane.get(name)
        lane_running = (
            int(lp_entry.get("running") or 0)
            if lp_entry is not None
            else int(a_entry.get("running") or 0)
        )
        fleet_active_runs += lane_running
        fleet_ready_cards += int(a_entry.get("ready") or 0)
        if (cap_int := _opt_nonneg_int(a_entry.get("max_concurrent_runs"))):
            fleet_total_cap += cap_int

    starved_lanes: list[str] = []
    throttled_lanes: list[str] = []
    seen_loop_lanes: set[str] = set()
    for entry in loops:
        lname = str(entry.get("lane") or "").strip()
        if not lname or lname in seen_loop_lanes:
            continue
        seen_loop_lanes.add(lname)
        sat = entry.get("saturation") if isinstance(entry.get("saturation"), dict) else {}
        if sat.get("starved"):
            starved_lanes.append(lname)
        wm = (entry.get("health") or {}).get("watch_main") if isinstance(entry.get("health"), dict) else None
        if isinstance(wm, dict) and str(wm.get("main_state") or "").strip().lower() == "red":
            throttled_lanes.append(lname)

    starved_lanes.sort()
    throttled_lanes.sort()

    if isinstance(system_health, dict) and isinstance(system_health.get("alerts"), list):
        for lname in starved_lanes:
            sat = saturation_by_lane.get(lname) or {}
            s_run = int(sat.get("running") or 0)
            s_ready = int(sat.get("ready") or 0)
            s_floor = int(sat["min_active_runs"]) if sat.get("min_active_runs") is not None else 2
            system_health["alerts"].append({
                "id": f"saturation:{lname}",
                "severity": "warn",
                "source": "saturation",
                "lane": lname,
                "title": f"{lname} starved ({s_run}+{s_ready} < floor {s_floor})",
                "detail": f"running={s_run}, ready={s_ready}, floor={s_floor}",
            })
        system_health["degraded_count"] = len(system_health["alerts"])

    fleet_saturation = {
        "active_runs": fleet_active_runs,
        "ready_cards": fleet_ready_cards,
        "total_cap": fleet_total_cap,
        "utilization_pct": round((fleet_active_runs / fleet_total_cap) * 100.0, 1) if fleet_total_cap > 0 else None,
        "starved_lanes": starved_lanes,
        "throttled_lanes": throttled_lanes,
    }

    result = {
        "available": repopt is not None,
        "cp_available": cp_available,
        "window": win,
        "window_hours": win_hours,
        "loops": loops,
        "workers": fleet_workers,
        "role_mix": portfolio_role_mix,
        "factory_share": factory_share,
        "project_role_mixes": project_role_mixes,
        "role_policy_presets": role_policy_presets,
        "lanes_without_loop": lanes_without_loop,
        "aurora_lanes": aurora_lanes,
        "unconfigured_repos": unconfigured_repos,
        "system_health": system_health,
        "fleet_saturation": fleet_saturation,
    }
    with _CACHE_LOCK:
        if _CACHE_GEN == start_gen:
            _LIST_CACHE[cache_key] = (time.monotonic(), result)
    return result


def _schedule_view_refresh(
    home: Path,
    repopt: Any,
    lane_name: str,
    camp: Optional[str],
    cache_key: tuple[str, str, Optional[str]],
) -> None:
    with _CACHE_LOCK:
        if cache_key in _VIEW_REFRESHING:
            return
        _VIEW_REFRESHING.add(cache_key)

    def _worker() -> None:
        try:
            with _key_lock(_VIEW_INFLIGHT_LOCKS, cache_key):
                _compute_loop_view(home, repopt, lane_name, camp, cache_key)
        except Exception:
            log.debug("repopt_bridge: background view refresh failed for %s", lane_name, exc_info=True)
        finally:
            with _CACHE_LOCK:
                _VIEW_REFRESHING.discard(cache_key)

    threading.Thread(target=_worker, name=f"repopt-view-{lane_name}", daemon=True).start()


def get_loop_view(
    hermes_home: Path,
    lane: str,
    campaign_id: Optional[str] = None,
    *,
    _discovered: Optional[list[dict[str, Any]]] = None,
    _raw_lane: Optional[dict[str, Any]] = None,
    _shared_responses: Optional[dict[str, dict[str, Any]]] = None,
) -> dict[str, Any]:
    """Build or return cached RepoLoopView v2 for a lane (supports `missing_lane` fallback)."""
    lane_name = str(lane or "").strip()
    if not lane_name:
        raise ValueError("lane is required")
    camp = str(campaign_id).strip() if campaign_id is not None and str(campaign_id).strip() else None

    home = Path(hermes_home).expanduser()
    repopt = _load_repoptimizer()
    cache_key = (str(home), lane_name, camp)
    # Only serve stale-while-revalidate for direct view reads; portfolio enrichment
    # passes _discovered/_raw_lane/_shared_responses and computes fresh inside its bounded pool.
    allow_stale = _discovered is None and _raw_lane is None and _shared_responses is None
    now = time.monotonic()
    stale_hit: Optional[dict[str, Any]] = None
    with _CACHE_LOCK:
        hit = _VIEW_CACHE.get(cache_key)
        if hit is not None:
            age = now - hit[0]
            if age < _TTL_S:
                return hit[1]
            if allow_stale and age < _STALE_TTL_S:
                stale_hit = hit[1]

    if repopt is None:
        if stale_hit is not None:
            return stale_hit
        raise RuntimeError("repoptimizer is not available")

    if stale_hit is not None:
        _schedule_view_refresh(home, repopt, lane_name, camp, cache_key)
        return stale_hit

    with _key_lock(_VIEW_INFLIGHT_LOCKS, cache_key):
        now = time.monotonic()
        with _CACHE_LOCK:
            hit = _VIEW_CACHE.get(cache_key)
            if hit is not None and (now - hit[0]) < _TTL_S:
                return hit[1]
        return _compute_loop_view(
            home,
            repopt,
            lane_name,
            camp,
            cache_key,
            _discovered=_discovered,
            _raw_lane=_raw_lane,
            _shared_responses=_shared_responses,
        )


def _compute_loop_view(
    home: Path,
    repopt: Any,
    lane_name: str,
    camp: Optional[str],
    cache_key: tuple[str, str, Optional[str]],
    *,
    _discovered: Optional[list[dict[str, Any]]] = None,
    _raw_lane: Optional[dict[str, Any]] = None,
    _shared_responses: Optional[dict[str, dict[str, Any]]] = None,
) -> dict[str, Any]:
    with _CACHE_LOCK:
        start_gen = _CACHE_GEN
    discovered = _discovered if _discovered is not None else _discover_loops(home, repopt)
    matched_loop = next((lp for lp in discovered if lp.get("lane") == lane_name), None)
    matched_path: Optional[Path] = None
    if matched_loop and matched_loop.get("repo_path"):
        cand = Path(str(matched_loop["repo_path"])).expanduser().resolve()
        if cand.is_dir():
            matched_path = cand

    cp_cfg = _cp_config(home)
    base_url = cp_cfg[0] if cp_cfg else None
    token = cp_cfg[1] if cp_cfg else None
    getter = _cp_getter(base_url, token) if base_url and token is not None else None
    rt_path = f"/v1/lanes/{urllib.parse.quote(lane_name, safe='')}/role-telemetry"

    captured_lane: dict[str, Any] = {}
    if isinstance(_raw_lane, dict):
        captured_lane["lane"] = _raw_lane
    if getter is not None:
        _orig_getter = getter

        def _capturing_getter(path: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
            if _shared_responses and path in _shared_responses:
                if not params:
                    res = _shared_responses[path]
                elif path == "/v1/asks" and isinstance(_shared_responses[path], dict):
                    shared_asks = _shared_responses[path]
                    raw_list = shared_asks.get("asks") if isinstance(shared_asks.get("asks"), list) else []
                    want_lane = str(params.get("lane") or "").strip()
                    filtered = (
                        [a for a in raw_list if isinstance(a, dict) and _ask_lane(a) == want_lane]
                        if want_lane
                        else list(raw_list)
                    )
                    lim = _opt_nonneg_int(params.get("limit"))
                    if lim is not None and lim > 0:
                        filtered = filtered[:lim]
                    res = {**shared_asks, "asks": filtered, **({"lane": want_lane} if want_lane else {})}
                else:
                    res = _orig_getter(path, params=params)
            else:
                res = _orig_getter(path, params=params)
            if path == "/v1/lanes" and isinstance(res, dict) and "lane" not in captured_lane:
                for item in res.get("lanes") or ():
                    if isinstance(item, dict) and str(item.get("name") or "").strip() == lane_name:
                        captured_lane["lane"] = item
                        break
            elif path == rt_path and isinstance(res, dict) and (not params or params.get("window_hours") in (None, 168)):
                captured_lane["role_telemetry"] = res
            return res

        getter = _capturing_getter

    loop_view = _repopt_submod(repopt, "loop_view")
    try:
        view = loop_view.build_unified_view(
            getter,
            lane_name,
            loop=matched_loop,
            repo_dir=matched_path,
            cp_url=base_url,
            cp_token=token,
            campaign_id=camp,
        )
    except loop_view.LaneNotFound as exc:
        raise KeyError(f"unknown lane: {lane_name}") from exc

    if base_url and token is not None and isinstance(view, dict) and view.get("lane_status") != "missing_lane":
        if "lane" not in captured_lane:
            try:
                lanes_resp = _aurora_cp().get(base_url, token, "/v1/lanes", timeout=6.0)
                if isinstance(lanes_resp, dict):
                    for item in lanes_resp.get("lanes") or ():
                        if isinstance(item, dict) and str(item.get("name") or "").strip() == lane_name:
                            captured_lane["lane"] = item
                            break
            except Exception:
                log.debug("repopt_bridge: GET /v1/lanes fallback failed for %s", lane_name, exc_info=True)

        tel = view.setdefault("telemetry", {})
        if isinstance(tel, dict):
            policy_fields = _extract_role_policy(captured_lane.get("lane"))
            rr_obj = tel.get("rolesAndRoi")
            if not isinstance(rr_obj, dict):
                rr_obj = {}
                tel["rolesAndRoi"] = rr_obj
            rr_obj.update(policy_fields)

            if "role_telemetry" in captured_lane:
                role_mix = _normalize_role_mix(captured_lane["role_telemetry"])
                if isinstance(role_mix, dict):
                    role_mix["window"] = "7d"
                    role_mix["window_hours"] = 168
            else:
                role_mix = _fetch_lane_role_mix(base_url, token, lane_name)
            if role_mix is not None:
                tel["roleMix"] = role_mix
                if isinstance(role_mix.get("role_roi"), dict):
                    rr_obj["role_roi"] = role_mix["role_roi"]
                else:
                    rr_obj.setdefault("role_roi", None)
                raw_list = rr_obj.get("byRole")
                if isinstance(raw_list, list):
                    by_name = {r["role"]: r for r in role_mix.get("by_role", [])}
                    seen_roles: set[str] = set()
                    for row in raw_list:
                        if isinstance(row, dict) and row.get("role") in by_name:
                            seen_roles.add(str(row["role"]))
                            src = by_name[row["role"]]
                            row.setdefault("tokens", src["tokens"])
                            row.setdefault("active_minutes", src["active_minutes"])
                            row.setdefault("completed", src["completed_runs"])
                            row.setdefault("time_pct", src["time_pct"])
                            row.setdefault("tokens_pct", src["tokens_pct"])
                            row.setdefault("cost_pct", src["cost_pct"])
                            row.setdefault("series", src["series"])
                    for rname, src in by_name.items():
                        if rname not in seen_roles:
                            raw_list.append({
                                "role": rname,
                                "runs": src["runs"],
                                "completed": src["completed_runs"],
                                "active_minutes": src["active_minutes"],
                                "tokens": src["tokens"],
                                "cost_usd": src["cost_usd"],
                                "time_pct": src["time_pct"],
                                "tokens_pct": src["tokens_pct"],
                                "cost_pct": src["cost_pct"],
                                "series": src["series"],
                            })
            else:
                rr_obj.setdefault("role_roi", None)

    if isinstance(view, dict):
        raw_ln_obj = captured_lane.get("lane") if isinstance(captured_lane.get("lane"), dict) else {}
        ln_summary = _lane_summary(raw_ln_obj if raw_ln_obj else None)
        wm_health = _collect_watch_main_health(home, time.time())
        wm_lanes = wm_health.get("lanes") if isinstance(wm_health.get("lanes"), dict) else {}
        wm_entry = wm_lanes.get(lane_name) if isinstance(wm_lanes.get(lane_name), dict) else None
        manifest_conc = _read_manifest_concurrency(matched_loop, repopt)
        is_missing = str(view.get("lane_status") or "") == "missing_lane"
        header_obj = view.get("header") if isinstance(view.get("header"), dict) else {}
        conc_obj = header_obj.get("concurrency") if isinstance(header_obj.get("concurrency"), dict) else None
        tel_obj = view.get("telemetry") if isinstance(view.get("telemetry"), dict) else {}
        metrics_obj = tel_obj.get("metrics") if isinstance(tel_obj.get("metrics"), dict) else {}

        eff_running = (
            ln_summary["running"]
            if raw_ln_obj
            else int(
                (conc_obj or {}).get("running")
                or (conc_obj or {}).get("active")
                or metrics_obj.get("running")
                or 0
            )
        )
        eff_ready = (
            ln_summary["ready"]
            if raw_ln_obj
            else int((header_obj.get("pipeline") or {}).get("next_up") or 0)
        )
        eff_cap = _opt_nonneg_int(
            raw_ln_obj.get("max_concurrent_runs")
            if raw_ln_obj
            else (conc_obj or {}).get("max")
        )
        eff_paused = bool(
            raw_ln_obj.get("paused")
            if raw_ln_obj
            else header_obj.get("lane_paused")
        )
        eff_set_by = raw_ln_obj.get("max_concurrent_runs_set_by") or (conc_obj or {}).get("set_by")
        eff_set_reason = raw_ln_obj.get("max_concurrent_runs_reason") or (conc_obj or {}).get("reason")
        eff_expires_at = raw_ln_obj.get("max_concurrent_runs_expires_at") or (conc_obj or {}).get("expires_at")

        sat_obj = _compute_lane_saturation(
            running=eff_running,
            ready=eff_ready,
            cap=eff_cap,
            paused=eff_paused,
            missing_lane=is_missing,
            set_by=eff_set_by,
            set_reason=eff_set_reason,
            wm_entry=wm_entry,
            manifest_conc=manifest_conc,
            repo_dir=matched_path,
            has_loop=bool(matched_loop),
        )
        view["saturation"] = sat_obj
        if not isinstance(conc_obj, dict) and not is_missing and isinstance(view.get("header"), dict) and raw_ln_obj:
            conc_obj = {"running": eff_running, "max": eff_cap}
            view["header"]["concurrency"] = conc_obj
        if isinstance(conc_obj, dict):
            if eff_set_by is not None:
                conc_obj.setdefault("set_by", eff_set_by)
            if eff_set_reason is not None:
                conc_obj["reason"] = eff_set_reason
            if eff_expires_at is not None:
                conc_obj["expires_at"] = eff_expires_at
            conc_obj["restore_cap"] = sat_obj.get("restore_cap")
            conc_obj["burst_active"] = sat_obj.get("burst_active")

        raw_lane_obj = captured_lane.get("lane")
        guardian_fields = _extract_guardian(raw_lane_obj)
        view["guardian"] = dict(guardian_fields)
        if isinstance(view.get("lane_summary"), dict):
            view["lane_summary"].update(guardian_fields)
        else:
            view["lane_summary"] = _lane_summary(raw_lane_obj)

    if isinstance(view, dict):
        _enrich_pending_idea_approvals(view, matched_path)
        _lane_controls().enrich_view(view, captured_lane.get("lane") or {}, wm_entry=wm_entry)
    with _CACHE_LOCK:
        if _CACHE_GEN == start_gen:
            _VIEW_CACHE[cache_key] = (time.monotonic(), view)
    return view


_FRONTMATTER_BLOCK_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)", flags=re.S)
_FRONTMATTER_KV_RE = re.compile(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$")


def _parse_idea_markdown_details(raw_text: str) -> dict[str, Any]:
    """Extract frontmatter scalar metadata, 1-line summary, and structured H2/H3 sections from an idea/spec doc."""
    meta: dict[str, str] = {}
    body = raw_text
    m = _FRONTMATTER_BLOCK_RE.match(raw_text)
    if m:
        for line in m.group(1).splitlines():
            km = _FRONTMATTER_KV_RE.match(line)
            if km:
                val = km.group(2).strip().strip('"').strip("'")
                if val and val.lower() not in ("null", "none", "~"):
                    meta[km.group(1)] = val
        body = raw_text[m.end():]

    # Strip leading `# Title` line so expanded body does not repeat the card header
    body_stripped = re.sub(r"\A\s*#\s+[^\r\n]+(?:\r?\n)+", "", body).strip()

    sections: list[dict[str, str]] = []
    preamble_lines: list[str] = []
    cur_heading: str | None = None
    cur_lines: list[str] = []
    for line in body_stripped.splitlines():
        hm = re.match(r"^(#{2,3})\s+(.+?)\s*$", line)
        if hm:
            if cur_heading is not None:
                sec_body = "\n".join(cur_lines).strip()
                if sec_body:
                    sections.append({"heading": cur_heading, "body": sec_body[:2400]})
            cur_heading = hm.group(2).strip()
            cur_lines = []
        else:
            if cur_heading is None:
                preamble_lines.append(line)
            else:
                cur_lines.append(line)
    if cur_heading is not None:
        sec_body = "\n".join(cur_lines).strip()
        if sec_body:
            sections.append({"heading": cur_heading, "body": sec_body[:2400]})

    preamble = "\n".join(preamble_lines).strip()
    if preamble and sections:
        sections.insert(0, {"heading": "Context", "body": preamble[:1200]})
    elif preamble and not sections:
        sections.append({"heading": "Details", "body": preamble[:3600]})

    summary_src = preamble or (sections[0]["body"] if sections else "")
    first_para = ""
    for para in re.split(r"\n\s*\n", summary_src):
        clean = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", para).strip()
        clean = re.sub(r"\*\*([^*]+)\*\*", r"\1", clean)
        clean = re.sub(r"`([^`]+)`", r"\1", clean)
        clean = re.sub(r"(?:^|\n)\s*-\s+", " · ", clean).lstrip(" ·")
        clean = re.sub(r"\s+", " ", clean).strip()
        if clean:
            first_para = clean[:220]
            break

    out: dict[str, Any] = {
        "summary": first_para,
        "body_markdown": body_stripped[:6000],
        "sections": sections[:10],
    }
    for k in ("priority", "issue", "source", "created"):
        if k in meta:
            out[k] = meta[k]
    return out


def _enrich_pending_idea_approvals(view: dict[str, Any], repo_dir: Path | None) -> None:
    """Attach markdown sections, summary, and frontmatter metadata to pending_idea_approvals items."""
    if repo_dir is None or not repo_dir.is_dir():
        return
    items = view.get("pending_idea_approvals")
    if not isinstance(items, list) or not items:
        return
    try:
        resolved_root = repo_dir.resolve()
    except OSError:
        return
    allowed_parents = {
        (resolved_root / "docs" / "ideas").resolve(),
        (resolved_root / "docs" / "specs" / "proposed").resolve(),
    }
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("body_markdown") or item.get("sections"):
            continue
        rel = str(item.get("file") or item.get("path") or item.get("spec_file") or "").strip().replace("\\", "/").lstrip("/")
        if not rel or ".." in rel.split("/") or not rel.endswith(".md") or rel.rsplit("/", 1)[-1].lower() == "readme.md":
            continue
        cand = resolved_root / rel
        if "/" not in rel:
            for par in allowed_parents:
                alt = par / rel
                if not alt.is_symlink() and alt.is_file():
                    cand = alt
                    break
        try:
            if cand.is_symlink() or not cand.is_file() or cand.resolve().parent not in allowed_parents:
                continue
            raw_txt = cand.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        details = _parse_idea_markdown_details(raw_txt)
        for k, v in details.items():
            if v and not item.get(k):
                item[k] = v


def _lane_controls():
    path = Path(__file__).with_name("lane_controls.py")
    key = str(path)
    with _HELPER_LOCK:
        st = path.stat()
        stamp = (st.st_mtime_ns, st.st_size)
        hit = _HELPER_CACHE.get(key)
        if hit is None or hit[0] != stamp:
            hit = (stamp, SimpleNamespace(**_load_helper_vars(path)))
            _HELPER_CACHE[key] = hit
        return hit[1]


def _find_lane_repo_path(home: Path, lane: str) -> str:
    repopt = _load_repopt()
    if repopt is None:
        return ""
    for item in _discover_loops(home, repopt):
        if str(item.get("lane") or "").strip() == lane:
            return str(item.get("repo_path") or "").strip()
    return ""


def _controls_bridge():
    return SimpleNamespace(_cp_config=_cp_config, _cp_request=_cp_request,
                           _cp_put_or_create_lane=_cp_put_or_create_lane,
                           _find_lane_repo_path=_find_lane_repo_path,
                           invalidate_cache=invalidate_cache)


_LANE_CONTROL_LOCKS: dict[str, threading.Lock] = {}


def update_role_frequency(home, lane, payload):
    with _key_lock(_LANE_CONTROL_LOCKS, str(home) + ":" + lane):
        return _lane_controls().role_frequency(_controls_bridge(), home, lane, payload)


def update_throttle(home, lane, payload):
    return _lane_controls().throttle(_controls_bridge(), home, lane, payload)


def trigger_role(home, lane, payload):
    return _lane_controls().trigger_role(_controls_bridge(), home, lane, payload)


def get_role_logs(home, lane, role, session_id=None, limit=80):
    return _lane_controls().role_logs(_controls_bridge(), home, lane, role, session_id, limit)


def ensure_lane_session(home, lane, payload=None):
    with _key_lock(_LANE_CONTROL_LOCKS, str(home) + ":ensure-session:" + str(lane or "").strip()):
        return _lane_controls().ensure_lane_session(_controls_bridge(), home, lane, payload or {})


def update_lane_governor(hermes_home: Path, lane: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Update an Aurora CP lane governor (`max_concurrent_runs`, `paused`, `reason`)."""
    lane_name = str(lane or "").strip()
    if not lane_name:
        raise ValueError("lane is required")
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")

    cp_cfg = _cp_config(Path(hermes_home).expanduser())
    if cp_cfg is None:
        raise RuntimeError("Aurora Control Plane is not configured")
    base_url, token = cp_cfg

    body: dict[str, Any] = {
        "actor": str(payload.get("actor") or "operator:desktop").strip() or "operator:desktop",
    }
    if "max_concurrent_runs" in payload and payload["max_concurrent_runs"] is not None:
        try:
            val = int(payload["max_concurrent_runs"])
        except (TypeError, ValueError) as exc:
            raise ValueError("max_concurrent_runs must be an integer") from exc
        if val < 0:
            raise ValueError("max_concurrent_runs must be >= 0")
        body["max_concurrent_runs"] = val
    if "paused" in payload and payload["paused"] is not None:
        body["paused"] = bool(payload["paused"])
    if "reason" in payload and payload["reason"] is not None:
        body["reason"] = str(payload["reason"]).strip()

    invalidate_cache(lane_name)
    res = _cp_put_or_create_lane(
        base_url,
        token,
        lane_name,
        body,
        timeout=8.0,
    )
    if isinstance(res, dict):
        return {"ok": True, "lane": lane_name, **res}
    return {"ok": True, "lane": lane_name, "result": res}


def update_lane_role_policy(hermes_home: Path, lane: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and forward a lane role policy update to Aurora CP `PUT /v1/lanes/{lane}`."""
    lane_name = str(lane or "").strip()
    if not lane_name:
        raise ValueError("lane is required")
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")

    cp_cfg = _cp_config(Path(hermes_home).expanduser())
    if cp_cfg is None:
        raise RuntimeError("Aurora Control Plane is not configured")
    base_url, token = cp_cfg

    actor = str(payload.get("actor") or "david:inbox-ui").strip() or "david:inbox-ui"
    body: dict[str, Any] = {"actor": actor}

    if bool(payload.get("clear")):
        body["clear_role_policy"] = True
    else:
        raw_preset = payload.get("preset")
        preset: Optional[str] = None
        if raw_preset is not None and str(raw_preset).strip():
            preset = str(raw_preset).strip().lower()
            if preset not in ROLE_POLICY_PRESETS:
                allowed = ", ".join(sorted(ROLE_POLICY_PRESETS))
                raise ValueError(f"invalid preset '{preset}'; expected one of: {allowed}")

        raw_dials = payload.get("dials")
        dials: Optional[dict[str, str]] = None
        if raw_dials is not None:
            if not isinstance(raw_dials, dict):
                raise ValueError("dials must be an object")
            validated_dials: dict[str, str] = {}
            valid_keys = set(ROLE_POLICY_DIAL_KEYS)
            for k, v in raw_dials.items():
                dk = str(k or "").strip().lower()
                if dk not in valid_keys:
                    raise ValueError(f"unknown dial '{k}'; expected one of: {', '.join(ROLE_POLICY_DIAL_KEYS)}")
                lv = str(v or "").strip().lower()
                if lv not in ROLE_POLICY_DIAL_LEVELS:
                    raise ValueError(f"invalid level '{v}' for dial '{dk}'; expected one of: off, low, med, high")
                validated_dials[dk] = lv
            if validated_dials:
                dials = validated_dials

        if preset is None and dials is None:
            raise ValueError("preset, dials, or clear is required")

        role_policy: dict[str, Any] = {}
        if preset is not None:
            role_policy["preset"] = preset
        if dials is not None:
            role_policy["dials"] = dials
        body["role_policy"] = role_policy

        raw_ttl = payload.get("ttl_seconds")
        if raw_ttl is not None and raw_ttl != "":
            if isinstance(raw_ttl, bool):
                raise ValueError("ttl_seconds must be a positive integer")
            try:
                ttl_val = int(raw_ttl)
            except (TypeError, ValueError) as exc:
                raise ValueError("ttl_seconds must be a positive integer") from exc
            if ttl_val <= 0:
                raise ValueError("ttl_seconds must be a positive integer")
            body["role_policy_ttl_seconds"] = ttl_val

    invalidate_cache(lane_name)
    res = _cp_put_or_create_lane(
        base_url,
        token,
        lane_name,
        body,
        timeout=8.0,
    )
    if isinstance(res, dict):
        return {"ok": True, **res} if "lane" in res else {"ok": True, "lane": lane_name, **res}
    return {"ok": True, "lane": lane_name, "result": res}


def update_lane_guardian(hermes_home: Path, lane: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and forward a lane guardian update to Aurora CP `PUT /v1/lanes/{lane}/guardian`."""
    lane_name = str(lane or "").strip()
    if not lane_name:
        raise ValueError("lane is required")
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")

    cp_cfg = _cp_config(Path(hermes_home).expanduser())
    if cp_cfg is None:
        raise RuntimeError("Aurora Control Plane is not configured")
    base_url, token = cp_cfg

    actor = str(payload.get("actor") or "david:inbox-ui").strip() or "david:inbox-ui"
    body: dict[str, Any] = {"actor": actor}

    if "guardian_mode" in payload and payload["guardian_mode"] is not None:
        mode = str(payload["guardian_mode"]).strip().lower()
        if mode not in GUARDIAN_MODES:
            allowed = ", ".join(sorted(GUARDIAN_MODES))
            raise ValueError(f"invalid guardian_mode '{mode}'; expected one of: {allowed}")
        body["guardian_mode"] = mode

    if "guardian_state" in payload and payload["guardian_state"] is not None:
        if not isinstance(payload["guardian_state"], dict):
            raise ValueError("guardian_state must be an object")
        body["guardian_state"] = payload["guardian_state"]

    for opt_key in ("reason", "note"):
        if opt_key in payload and payload[opt_key] is not None:
            body[opt_key] = str(payload[opt_key]).strip()

    invalidate_cache(lane_name)
    res = _cp_put_or_create_lane(
        base_url,
        token,
        lane_name,
        body,
        subpath="/guardian",
        timeout=8.0,
    )
    if isinstance(res, dict):
        return {"ok": True, **res} if "lane" in res else {"ok": True, "lane": lane_name, **res}
    return {"ok": True, "lane": lane_name, "result": res}


def trigger_lane_guardian(hermes_home: Path, lane: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Trigger an immediate guardian action (`accelerate` or `retro`) via `POST /v1/lanes/{lane}/guardian/trigger`."""
    lane_name = str(lane or "").strip()
    if not lane_name:
        raise ValueError("lane is required")
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")

    raw_kind = payload.get("kind")
    kind = str(raw_kind or "").strip().lower()
    if kind not in GUARDIAN_TRIGGER_KINDS:
        allowed = ", ".join(sorted(GUARDIAN_TRIGGER_KINDS))
        raise ValueError(f"invalid kind '{raw_kind}'; expected one of: {allowed}")

    cp_cfg = _cp_config(Path(hermes_home).expanduser())
    if cp_cfg is None:
        raise RuntimeError("Aurora Control Plane is not configured")
    base_url, token = cp_cfg

    actor = str(payload.get("actor") or "david:inbox-ui").strip() or "david:inbox-ui"
    body: dict[str, Any] = {"kind": kind, "actor": actor}
    for opt_key in ("reason", "note"):
        if opt_key in payload and payload[opt_key] is not None:
            body[opt_key] = str(payload[opt_key]).strip()

    invalidate_cache(lane_name)
    res = _cp_put_or_create_lane(
        base_url,
        token,
        lane_name,
        body,
        method="POST",
        subpath="/guardian/trigger",
        timeout=12.0,
    )
    if isinstance(res, dict):
        return {"ok": True, **res} if "lane" in res else {"ok": True, "lane": lane_name, **res}
    return {"ok": True, "lane": lane_name, "result": res}


def apply_lane_guardian_suggestion(
    hermes_home: Path,
    lane: str,
    suggestion_id: str,
    payload: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Apply a pending lane guardian suggestion via `POST /v1/lanes/{lane}/guardian/suggestions/{suggestion_id}/apply`."""
    lane_name = str(lane or "").strip()
    if not lane_name:
        raise ValueError("lane is required")
    sid = str(suggestion_id or "").strip()
    if not sid:
        raise ValueError("suggestion_id is required")
    if payload is not None and not isinstance(payload, dict):
        raise ValueError("payload must be an object")

    cp_cfg = _cp_config(Path(hermes_home).expanduser())
    if cp_cfg is None:
        raise RuntimeError("Aurora Control Plane is not configured")
    base_url, token = cp_cfg

    body: dict[str, Any] = dict(payload or {})
    body["actor"] = str(body.get("actor") or "david:inbox-ui").strip() or "david:inbox-ui"

    invalidate_cache(lane_name)
    res = _cp_request(
        base_url,
        token,
        "POST",
        f"/v1/lanes/{urllib.parse.quote(lane_name, safe='')}/guardian/suggestions/{urllib.parse.quote(sid, safe='')}/apply",
        body=body,
        timeout=12.0,
    )
    if isinstance(res, dict):
        return {"ok": True, **res} if "lane" in res else {"ok": True, "lane": lane_name, **res}
    return {"ok": True, "lane": lane_name, "result": res}


def dismiss_lane_guardian_suggestion(
    hermes_home: Path,
    lane: str,
    suggestion_id: str,
    payload: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Dismiss a pending lane guardian suggestion via `POST /v1/lanes/{lane}/guardian/suggestions/{suggestion_id}/dismiss`."""
    lane_name = str(lane or "").strip()
    if not lane_name:
        raise ValueError("lane is required")
    sid = str(suggestion_id or "").strip()
    if not sid:
        raise ValueError("suggestion_id is required")
    if payload is not None and not isinstance(payload, dict):
        raise ValueError("payload must be an object")

    cp_cfg = _cp_config(Path(hermes_home).expanduser())
    if cp_cfg is None:
        raise RuntimeError("Aurora Control Plane is not configured")
    base_url, token = cp_cfg

    body: dict[str, Any] = dict(payload or {})
    body["actor"] = str(body.get("actor") or "david:inbox-ui").strip() or "david:inbox-ui"

    invalidate_cache(lane_name)
    res = _cp_request(
        base_url,
        token,
        "POST",
        f"/v1/lanes/{urllib.parse.quote(lane_name, safe='')}/guardian/suggestions/{urllib.parse.quote(sid, safe='')}/dismiss",
        body=body,
        timeout=12.0,
    )
    if isinstance(res, dict):
        return {"ok": True, **res} if "lane" in res else {"ok": True, "lane": lane_name, **res}
    return {"ok": True, "lane": lane_name, "result": res}


def _validate_code_repo_dir(repo_path: str) -> Path:
    raw = str(repo_path or "").strip()
    if not raw:
        raise ValueError("repo_path is required")
    if "\x00" in raw or raw.startswith("-"):
        raise ValueError("invalid repo_path")
    if ".." in Path(raw).parts:
        raise ValueError("repo_path must not contain '..'")
    code_root = _code_root().expanduser().resolve()
    target = Path(raw).expanduser().resolve()
    if target == code_root or not target.is_relative_to(code_root):
        raise ValueError(f"repo_path must be inside {code_root}")
    if not target.is_dir():
        raise ValueError(f"repo_path is not an existing directory: {target}")
    return target


def _validate_repopt_repo_dir(repo_path: str) -> Path:
    target = _validate_code_repo_dir(repo_path)
    if not (
        (target / ".repopt" / "repo-loop.yaml").is_file()
        or (target / ".hermes" / "repo-loop.yaml").is_file()
    ):
        raise ValueError(f"repository has no .repopt/repo-loop.yaml manifest: {target}")
    return target


def _count_newly_posted_lane_cards(rinfo: dict[str, Any]) -> int:
    added = 0
    for act in rinfo.get("actions") or ():
        if not isinstance(act, dict) or not act.get("executed"):
            continue
        kind = act.get("kind")
        if kind == "spawn_card":
            added += 1
        elif kind == "in_process_decompose":
            raw_posted = act.get("posted_count")
            if isinstance(raw_posted, int) and not isinstance(raw_posted, bool) and raw_posted > 0:
                added += raw_posted
    return added


def _format_saturate_error_detail(
    parsed: Optional[dict[str, Any]],
    stderr_str: str,
    stdout_str: str,
    rc: Any,
) -> str:
    if isinstance(parsed, dict):
        err_val = parsed.get("error")
        if isinstance(err_val, str) and err_val.strip():
            return err_val.strip()[:500]
    raw = (stderr_str or stdout_str or f"exit {rc}").strip()
    if len(raw) <= 500:
        return raw
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    if lines:
        tail = " | ".join(lines[-4:])
        if tail:
            return tail[-500:]
    return raw[-500:]


def _merge_saturation_into_watch_status(
    hermes_home: Path,
    repos_map: dict[str, Any],
    *,
    fleet: Optional[dict[str, Any]] = None,
) -> None:
    """Best-effort atomic update of per-lane `saturation` in an existing `repopt-watch-main-status.json`."""
    if not isinstance(repos_map, dict) or not repos_map:
        return
    status_path = Path(hermes_home).expanduser() / "state" / "repopt-watch-main-status.json"
    try:
        if not status_path.is_file():
            return
        existing = json.loads(status_path.read_text(encoding="utf-8"))
        if not isinstance(existing, dict):
            return
        container_key = "repos" if isinstance(existing.get("repos"), dict) else ("lanes" if isinstance(existing.get("lanes"), dict) else None)
        if container_key is None:
            return
        container = dict(existing[container_key])
        changed = False
        unstarved_lanes: set[str] = set()
        now_iso = datetime.now(timezone.utc).isoformat()
        for lname, rinfo in repos_map.items():
            if not isinstance(rinfo, dict):
                continue
            prev_entry = container.get(lname)
            if isinstance(prev_entry, dict):
                next_entry = dict(prev_entry)
            else:
                next_entry = {
                    "lane": lname,
                    "repo": str(rinfo.get("repo") or ""),
                    "ok": True,
                    "action": "saturate",
                    "main_state": rinfo.get("main_state"),
                    "last_run_at": now_iso,
                }
            prev_sat = dict(next_entry["saturation"]) if isinstance(next_entry.get("saturation"), dict) else {}
            for k in (
                "min_active_runs",
                "research_cap",
                "starved",
                "tier",
                "burst_active",
                "ideas_count",
                "proposed_count",
                "active_specs_count",
            ):
                if k in rinfo and rinfo[k] is not None:
                    prev_sat[k] = rinfo[k]
            newly_added = _count_newly_posted_lane_cards(rinfo)
            if newly_added > 0 and prev_sat.get("starved"):
                run_n = int(rinfo.get("running") or 0)
                ready_n = int(rinfo.get("ready") or 0)
                floor_n = int(rinfo.get("min_active_runs") or prev_sat.get("min_active_runs") or 2)
                if (run_n + ready_n + newly_added) >= floor_n:
                    prev_sat["starved"] = False
                    unstarved_lanes.add(lname)
            elif prev_sat.get("starved") is False:
                unstarved_lanes.add(lname)
            next_entry["saturation"] = prev_sat
            container[lname] = next_entry
            changed = True
        if not changed:
            return
        updated_payload: dict[str, Any] = {**existing, container_key: container}
        if isinstance(fleet, dict):
            next_fleet = dict(fleet)
            if isinstance(next_fleet.get("starved_lanes"), list) and unstarved_lanes:
                next_fleet["starved_lanes"] = [
                    x for x in next_fleet["starved_lanes"] if str(x) not in unstarved_lanes
                ]
            updated_payload["fleet"] = next_fleet
        tmp_path: Optional[str] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(status_path.parent),
                prefix=f".{status_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tf:
                tmp_path = tf.name
                tf.write(json.dumps(updated_payload, indent=2) + "\n")
                tf.flush()
                os.fsync(tf.fileno())
            os.replace(tmp_path, status_path)
        except Exception:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
    except Exception:
        log.debug("repopt_bridge: failed merging saturation into %s", status_path, exc_info=True)


def run_loops_saturate(
    hermes_home: Path,
    payload: Optional[dict[str, Any]] = None,
    *,
    runner: Optional[Callable[[list[str], dict[str, str], float], Any]] = None,
) -> dict[str, Any]:
    """Run `repopt saturate <repo_paths...> --execute --json` for one lane or all watched repos."""
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")

    raw_lane = payload.get("lane")
    lane_filter: Optional[str] = None
    if raw_lane is not None:
        if isinstance(raw_lane, bool) or not isinstance(raw_lane, str):
            raise ValueError("lane must be a string")
        cleaned_lane = raw_lane.strip()
        if cleaned_lane:
            if not _LANE_NAME_RE.fullmatch(cleaned_lane):
                raise ValueError(f"invalid lane '{cleaned_lane}'")
            lane_filter = cleaned_lane

    if "repo_path" in payload and payload["repo_path"] is not None:
        if not isinstance(payload["repo_path"], str):
            raise ValueError("repo_path must be a string")
    if "repo_paths" in payload and payload["repo_paths"] is not None:
        if not isinstance(payload["repo_paths"], list) or any(not isinstance(x, str) for x in payload["repo_paths"]):
            raise ValueError("repo_paths must be a list of strings")

    home = Path(hermes_home).expanduser()
    repopt = _load_repoptimizer()
    if repopt is None:
        raise RuntimeError("repoptimizer is not available")

    discovered = _discover_loops(home, repopt)
    watched_by_lane: dict[str, Path] = {}
    watched_lane_by_path: dict[Path, str] = {}
    watched_ordered: list[tuple[str, Path]] = []
    for lp in discovered:
        if not isinstance(lp, dict):
            continue
        lname = str(lp.get("lane") or "").strip()
        raw_rp = str(lp.get("repo_path") or "").strip()
        if not lname or not raw_rp:
            continue
        try:
            valid_dir = _validate_repopt_repo_dir(raw_rp)
        except ValueError:
            log.warning("repopt_bridge: skipping invalid discovered loop repo_path=%r for lane=%r", raw_rp, lname)
            continue
        if valid_dir not in watched_lane_by_path:
            watched_by_lane[lname] = valid_dir
            watched_lane_by_path[valid_dir] = lname
            watched_ordered.append((lname, valid_dir))

    repo_dirs: list[Path] = []
    target_lanes: list[str] = []

    raw_single_path = str(payload.get("repo_path") or "").strip() if isinstance(payload.get("repo_path"), str) else ""
    raw_multi_paths = payload.get("repo_paths") if isinstance(payload.get("repo_paths"), list) else None

    if raw_single_path or raw_multi_paths is not None:
        explicit_inputs = ([raw_single_path] if raw_single_path else []) + [
            str(x).strip() for x in (raw_multi_paths or []) if str(x).strip()
        ]
        if not explicit_inputs:
            raise ValueError("repo_paths must not be empty")
        for candidate in explicit_inputs:
            validated = _validate_repopt_repo_dir(candidate)
            matched_lname = watched_lane_by_path.get(validated)
            if matched_lname is None:
                raise ValueError(f"repository is not a registered watched loop: {validated}")
            if lane_filter and matched_lname != lane_filter:
                raise ValueError(f"repo_path {validated} belongs to lane '{matched_lname}', expected '{lane_filter}'")
            if validated not in repo_dirs:
                repo_dirs.append(validated)
                target_lanes.append(matched_lname)
    elif lane_filter is not None:
        matched_dir = watched_by_lane.get(lane_filter)
        if matched_dir is None:
            raise KeyError(f"unknown lane: {lane_filter}")
        repo_dirs.append(matched_dir)
        target_lanes.append(lane_filter)
    else:
        for lname, vdir in watched_ordered:
            repo_dirs.append(vdir)
            target_lanes.append(lname)

    if not repo_dirs:
        raise ValueError("no configured repopt repositories found")

    cmd: list[str] = [
        _find_repopt_bin(),
        "saturate",
        *[str(p) for p in repo_dirs],
        "--execute",
        "--json",
    ]

    env = os.environ.copy()
    env["HERMES_HOME"] = str(home)
    cp_cfg = _cp_config(home)
    if cp_cfg is not None:
        cp_url, cp_token = cp_cfg
        cp_mod = _aurora_cp()
        if cp_url:
            env[cp_mod.URL_KEYS[0]] = cp_url
        if cp_token:
            env[cp_mod.TOKEN_KEYS[0]] = cp_token

    try:
        if runner is not None:
            proc = runner(cmd, env, _SATURATE_TIMEOUT_S)
        else:
            proc = subprocess.run(
                cmd,
                env=env,
                capture_output=True,
                text=True,
                timeout=_SATURATE_TIMEOUT_S,
                check=False,
            )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"repopt saturate timed out after {int(_SATURATE_TIMEOUT_S)}s") from exc
    except FileNotFoundError as exc:
        raise RuntimeError("repopt CLI binary not found") from exc

    rc = getattr(proc, "returncode", 0)
    stdout_str = str(getattr(proc, "stdout", "") or "").strip()
    stderr_str = str(getattr(proc, "stderr", "") or "").strip()

    parsed: Optional[dict[str, Any]] = None
    if stdout_str:
        try:
            loaded = json.loads(stdout_str)
            if isinstance(loaded, dict):
                parsed = loaded
        except ValueError:
            parsed = None

    repos_map = parsed.get("repos") if isinstance(parsed, dict) and isinstance(parsed.get("repos"), dict) else {}
    fleet_obj = parsed.get("fleet") if isinstance(parsed, dict) and isinstance(parsed.get("fleet"), dict) else None
    if repos_map:
        _merge_saturation_into_watch_status(home, repos_map, fleet=fleet_obj)
        invalidate_cache()

    if isinstance(rc, int) and rc != 0:
        detail = _format_saturate_error_detail(parsed, stderr_str, stdout_str, rc)
        raise RuntimeError(f"repopt saturate failed: {detail}")

    if parsed is None:
        raise RuntimeError("repopt saturate returned invalid JSON output")

    if parsed.get("ok") is False:
        detail = _format_saturate_error_detail(parsed, stderr_str, stdout_str, rc)
        raise RuntimeError(f"repopt saturate failed: {detail}")

    if not repos_map:
        invalidate_cache()

    actions: list[dict[str, Any]] = []
    spawned_cards: list[dict[str, Any]] = []
    decomposed_specs: list[dict[str, Any]] = []
    decomposed_count = 0
    burst_actions: list[dict[str, Any]] = []
    for lname, rinfo in repos_map.items():
        if not isinstance(rinfo, dict):
            continue
        for act in rinfo.get("actions") or ():
            if not isinstance(act, dict):
                continue
            act_rec = {"lane": lname, **act}
            actions.append(act_rec)
            kind = act.get("kind")
            if kind == "spawn_card":
                spawned_cards.append(act_rec)
            elif kind == "in_process_decompose":
                decomposed_specs.append(act_rec)
                raw_posted = act.get("posted_count")
                if isinstance(raw_posted, int) and not isinstance(raw_posted, bool) and raw_posted > 0:
                    decomposed_count += raw_posted
            elif kind == "cap_burst":
                burst_actions.append(act_rec)

    return {
        "ok": True,
        "lane": lane_filter,
        "lanes": target_lanes,
        "repo_paths": [str(p) for p in repo_dirs],
        "spawned_cards": spawned_cards,
        "spawned_count": len(spawned_cards),
        "decomposed_specs": decomposed_specs,
        "decomposed_count": decomposed_count,
        "burst_actions": burst_actions,
        "actions": actions,
        "fleet": parsed.get("fleet"),
        "repos": repos_map,
        "plan": parsed,
    }


def _resolve_repo_dir(hermes_home: Path, payload: dict[str, Any]) -> tuple[Path, Optional[str]]:
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    raw_path = str(payload.get("repo_path") or "").strip()
    lane = str(payload.get("lane") or "").strip() or None
    if raw_path:
        return _validate_code_repo_dir(raw_path), lane
    if lane:
        repopt = _load_repoptimizer()
        if repopt is None:
            raise RuntimeError("repoptimizer is not available")
        discovered = _discover_loops(Path(hermes_home).expanduser(), repopt)
        matched = next((lp for lp in discovered if lp.get("lane") == lane), None)
        if not matched or not matched.get("repo_path"):
            raise ValueError(f"no local repository found for lane '{lane}'")
        return _validate_code_repo_dir(str(matched["repo_path"])), lane
    raise ValueError("repo_path or lane is required")


def preview_bootstrap(repo_path: str) -> dict[str, Any]:
    """Inspect a repo under `~/code` and preview `.repopt/` bootstrap settings."""
    repo_dir = _validate_code_repo_dir(repo_path)
    repopt = _load_repoptimizer()
    if repopt is None:
        raise RuntimeError("repoptimizer is not available")
    init_cmd = _repopt_submod(repopt, "init_cmd")

    remote_url = init_cmd.sanitize_remote_url(_read_git_origin_url(repo_dir))
    repo_slug = init_cmd.detect_github_slug(repo_dir) or f"softmax-universe/{repo_dir.name}"
    repo_name = repo_slug.split("/", 1)[-1]
    lane = re.sub(r"[^a-z0-9_-]", "-", repo_name.lower()).strip("-_") or "default"
    wf_info = init_cmd.scan_workflows(repo_dir)
    merge_mode = "merge_queue" if wf_info.get("uses_merge_queue") else "squash"
    subsystems, fast_check = init_cmd.detect_subsystems_and_check(repo_dir)

    has_repopt_dir = (repo_dir / ".repopt" / "repo-loop.yaml").is_file()
    has_legacy_loop = (repo_dir / ".hermes" / "repo-loop.yaml").is_file()
    has_non_loop_hermes_dir = (repo_dir / ".hermes").is_dir() and not has_legacy_loop

    probes = [
        {
            "id": f"{sname}_tests",
            "command": str(sdef.get("fast_check") or fast_check),
            "direction": "pass_required",
        }
        for sname, sdef in subsystems.items()
    ]

    return {
        "ok": True,
        "name": repo_dir.name,
        "repo_path": str(repo_dir),
        "remote_url": remote_url,
        "repo_slug": repo_slug,
        "lane": lane,
        "merge_mode": merge_mode,
        "uses_merge_queue": bool(wf_info.get("uses_merge_queue")),
        "workflows": list(wf_info.get("files") or []),
        "subsystems": subsystems,
        "detected_subsystems": sorted(subsystems.keys()),
        "fast_check": fast_check,
        "probes": probes,
        "has_repopt_dir": has_repopt_dir,
        "has_legacy_loop": has_legacy_loop,
        "has_non_loop_hermes_dir": has_non_loop_hermes_dir,
        "protected_live_checkout": repo_dir.name == "hermes-mods",
    }


def apply_bootstrap(hermes_home: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Initialize or migrate `.repopt/` in a repo under `~/code`, run doctor, and ensure Aurora lane."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    repo_dir = _validate_code_repo_dir(str(payload.get("repo_path") or ""))
    preview = preview_bootstrap(str(repo_dir))

    if repo_dir.name == "hermes-mods":
        return {
            "ok": False,
            "dry_run": True,
            "error": "Refusing to mutate live ~/code/hermes-mods checkout; run bootstrap in a detached worktree.",
            "preview": preview,
        }
    if bool(payload.get("dry_run")):
        return {
            "ok": True,
            "dry_run": True,
            "preview": preview,
        }

    repopt = _load_repoptimizer()
    if repopt is None:
        raise RuntimeError("repoptimizer is not available")
    init_cmd = _repopt_submod(repopt, "init_cmd")
    doctor = _repopt_submod(repopt, "doctor")
    loop_registry = _repopt_submod(repopt, "loop_registry")

    if (repo_dir / ".hermes" / "repo-loop.yaml").is_file() and not (repo_dir / ".repopt" / "repo-loop.yaml").is_file():
        action = "migrate"
        init_res = init_cmd.migrate_repo(repo_dir)
        manifest, _ = loop_registry.read_manifest(str(repo_dir))
        eff_lane = str((manifest or {}).get("lane") or payload.get("lane") or preview["lane"])
    else:
        action = "init"
        init_res = init_cmd.init_repo(
            repo_dir,
            repo_slug=payload.get("repo_slug") or None,
            lane=payload.get("lane") or None,
            merge_mode=payload.get("merge_mode") or None,
            merge_command=payload.get("merge_command") or None,
            force=bool(payload.get("force")),
            v2=bool(payload.get("v2", True)),
        )
        eff_lane = str(init_res.get("lane") or payload.get("lane") or preview["lane"])

    has_quiz = (repo_dir / ".repopt" / "pop-quiz.jsonl").is_file()
    doctor_res = doctor.run_doctor(repo_dir, run_probes=False, quiz=has_quiz)

    cp_lane: Optional[dict[str, Any]] = None
    cp_lane_error: Optional[str] = None
    cp_cfg = _cp_config(Path(hermes_home).expanduser())
    if cp_cfg is not None:
        base_url, token = cp_cfg
        lane_body: dict[str, Any] = {
            "actor": str(payload.get("actor") or "operator:desktop").strip() or "operator:desktop",
            "max_concurrent_runs": int(payload.get("max_concurrent_runs") or 1),
            "paused": bool(payload.get("paused", False)),
        }
        try:
            cp_lane = _cp_request(
                base_url,
                token,
                "PUT",
                f"/v1/lanes/{urllib.parse.quote(eff_lane, safe='')}",
                body=lane_body,
                timeout=8.0,
            )
        except Exception as exc:
            cp_lane_error = str(exc)

    invalidate_cache(eff_lane)
    return {
        "ok": True,
        "action": action,
        "lane": eff_lane,
        "repo_path": str(repo_dir),
        "init": init_res,
        "doctor": doctor_res,
        "cp_lane": cp_lane,
        "cp_lane_error": cp_lane_error,
    }


def create_repo_idea(hermes_home: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Create a 1-page optimization idea under `<repo>/docs/ideas/`."""
    repo_dir, lane = _resolve_repo_dir(hermes_home, payload)
    if repo_dir.name == "hermes-mods":
        raise ValueError("Refusing to mutate live ~/code/hermes-mods checkout")
    title = str(payload.get("title") or "").strip()
    if not title:
        raise ValueError("title is required")

    slug_val: Optional[str] = None
    raw_slug = payload.get("slug")
    if raw_slug is not None:
        cand_slug = str(raw_slug).strip()
        if cand_slug:
            if (
                "/" in cand_slug
                or "\\" in cand_slug
                or ".." in cand_slug
                or Path(cand_slug).name != cand_slug
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,80}", cand_slug)
            ):
                raise ValueError("invalid idea slug")
            ideas_dir = (repo_dir / "docs" / "ideas").resolve()
            if (ideas_dir / f"{cand_slug}.md").resolve().parent != ideas_dir:
                raise ValueError("invalid idea slug")
            slug_val = cand_slug

    repopt = _load_repoptimizer()
    if repopt is None:
        raise RuntimeError("repoptimizer is not available")
    idea_mod = _repopt_submod(repopt, "idea")

    res = idea_mod.create_idea(
        repo_dir,
        title=title,
        slug=slug_val,
        priority=str(payload.get("priority") or "medium").strip() or "medium",
        source=str(payload.get("source") or "desktop").strip() or "desktop",
        summary=str(payload.get("summary") or "").strip(),
        create_github_issue=bool(payload.get("create_github_issue")),
    )
    invalidate_cache(lane)
    return {"ok": True, **res}


def run_repo_doctor(hermes_home: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Run `repoptimizer.doctor.run_doctor` for a repo and invalidate its cache."""
    repo_dir, lane = _resolve_repo_dir(hermes_home, payload)
    repopt = _load_repoptimizer()
    if repopt is None:
        raise RuntimeError("repoptimizer is not available")
    doctor_mod = _repopt_submod(repopt, "doctor")

    has_quiz = (
        bool(payload["run_quiz"])
        if "run_quiz" in payload and payload["run_quiz"] is not None
        else (repo_dir / ".repopt" / "pop-quiz.jsonl").is_file()
    )
    res = doctor_mod.run_doctor(
        repo_dir,
        run_probes=bool(payload.get("run_probes")),
        quiz=has_quiz,
    )
    invalidate_cache(res.get("lane") or lane)
    return res


def _update_markdown_frontmatter(raw_doc: str, updates: dict[str, Any], *, drop_keys: tuple[str, ...] = ()) -> str:
    """Update top-level scalar YAML frontmatter keys in a markdown document while preserving body and unknown keys."""
    m = _FRONTMATTER_BLOCK_RE.match(raw_doc)
    fmt_val = lambda v: "null" if v is None else ("true" if v is True else ("false" if v is False else str(v)))
    if not m:
        lines = [f"{k}: {fmt_val(v)}" for k, v in updates.items() if k not in drop_keys]
        return "---\n" + "\n".join(lines) + "\n---\n\n" + raw_doc.lstrip("\r\n")

    fm_block = m.group(1)
    rest = raw_doc[m.end():]
    seen: set[str] = set()
    out_lines: list[str] = []
    for line in fm_block.splitlines():
        km = _FRONTMATTER_KV_RE.match(line)
        if km:
            key = km.group(1)
            if key in drop_keys:
                seen.add(key)
                continue
            if key in updates:
                out_lines.append(f"{key}: {fmt_val(updates[key])}")
                seen.add(key)
                continue
        out_lines.append(line)
    for k, v in updates.items():
        if k not in seen and k not in drop_keys:
            out_lines.append(f"{k}: {fmt_val(v)}")
    return "---\n" + "\n".join(out_lines) + "\n---\n" + rest


def _sync_ideas_readme_status(repo_dir: Path, *, slug: str, title: str, status: str, priority: str = "medium", issue: Any = None, source: str = "spec-review") -> None:
    repopt = _load_repoptimizer()
    if repopt is not None:
        try:
            issue_int = int(issue) if issue not in (None, "", "null") and str(issue).isdigit() else None
            _repopt_submod(repopt, "idea").sync_ideas_readme_row(
                repo_dir,
                slug=slug,
                title=title,
                status=status,
                priority=priority,
                issue=issue_int,
                source=source,
            )
            return
        except Exception:
            pass
    readme_path = repo_dir / "docs" / "ideas" / "README.md"
    if not readme_path.is_file() or readme_path.is_symlink():
        return
    txt = readme_path.read_text(encoding="utf-8", errors="replace")
    link_tok = f"({slug}.md)"
    if link_tok in txt:
        new_lines = []
        for line in txt.splitlines():
            if link_tok in line and line.lstrip().startswith("|"):
                cells = line.split("|")
                if len(cells) >= 4:
                    cells[2] = f" `{status}` "
                    line = "|".join(cells)
            new_lines.append(line)
        readme_path.write_text("\n".join(new_lines) + ("\n" if txt.endswith("\n") else ""), encoding="utf-8")
        return
    row = f"| [{title}]({slug}.md) | `{status}` | {priority} | — | `{source}` |\n"
    if not txt.endswith("\n"):
        txt += "\n"
    readme_path.write_text(txt + row, encoding="utf-8")


_SPEC_DECISION_LOCK = threading.Lock()


def decide_proposed_spec(hermes_home: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Approve, defer (backlog), or reject a proposed spec (`docs/specs/proposed/`) or pending idea (`docs/ideas/`)."""
    with _SPEC_DECISION_LOCK:
        return _decide_proposed_spec_locked(hermes_home, payload)


def _decide_proposed_spec_locked(hermes_home: Path, payload: dict[str, Any]) -> dict[str, Any]:
    repo_dir, lane = _resolve_repo_dir(hermes_home, payload)
    if repo_dir.name == "hermes-mods":
        raise ValueError("Refusing to mutate live ~/code/hermes-mods checkout")

    raw_spec_ref = str(payload.get("spec_file") or payload.get("file") or "").strip().replace("\\", "/").lstrip("/")
    if not raw_spec_ref or ".." in raw_spec_ref.split("/"):
        raise ValueError("spec_file must reference a .md file inside docs/specs/proposed/ or docs/ideas/")

    spec_file = Path(raw_spec_ref).name
    if (
        not spec_file
        or spec_file == "README.md"
        or not spec_file.endswith(".md")
        or "/" in spec_file
        or "\\" in spec_file
        or ".." in spec_file
    ):
        raise ValueError("spec_file must be a non-README .md filename inside docs/specs/proposed/ or docs/ideas/")

    raw_decision = str(payload.get("decision") or "").strip().lower()
    if raw_decision == "backlog":
        raw_decision = "defer"
    if raw_decision not in ("approve", "defer", "reject"):
        raise ValueError("decision must be 'approve', 'defer' ('backlog'), or 'reject'")
    decision = raw_decision

    proposed_dir = (repo_dir / "docs" / "specs" / "proposed").resolve()
    ideas_dir = (repo_dir / "docs" / "ideas").resolve()

    src: Path | None = None
    source_kind = "spec"
    if raw_spec_ref.startswith("docs/ideas/"):
        if raw_spec_ref != f"docs/ideas/{spec_file}":
            raise ValueError("spec_file inside docs/ideas/ must not contain nested subdirectories")
        cand = ideas_dir / spec_file
        if not cand.is_symlink() and cand.is_file() and cand.resolve().parent == ideas_dir:
            src = cand
            source_kind = "idea"
    elif raw_spec_ref.startswith("docs/specs/proposed/"):
        if raw_spec_ref != f"docs/specs/proposed/{spec_file}":
            raise ValueError("spec_file inside docs/specs/proposed/ must not contain nested subdirectories")
        cand = proposed_dir / spec_file
        if not cand.is_symlink() and cand.is_file() and cand.resolve().parent == proposed_dir:
            src = cand
            source_kind = "spec"
    elif "/" not in raw_spec_ref:
        cand_spec = proposed_dir / spec_file
        cand_idea = ideas_dir / spec_file
        if not cand_spec.is_symlink() and cand_spec.is_file() and cand_spec.resolve().parent == proposed_dir:
            src = cand_spec
            source_kind = "spec"
        elif not cand_idea.is_symlink() and cand_idea.is_file() and cand_idea.resolve().parent == ideas_dir:
            src = cand_idea
            source_kind = "idea"
    else:
        raise ValueError("spec_file must live inside docs/specs/proposed/ or docs/ideas/")

    if src is None:
        raise FileNotFoundError(f"Pending spec or idea not found: {raw_spec_ref}")

    if source_kind == "idea":
        raw_idea = src.read_text(encoding="utf-8", errors="replace")
        title_match = re.search(r"^#\s+(.+)$", raw_idea, re.M)
        title = title_match.group(1).strip() if title_match else Path(spec_file).stem
        prio_match = re.search(r"^priority:\s*(\S+)", raw_idea, re.M)
        priority = prio_match.group(1).strip() if prio_match else "medium"
        issue_match = re.search(r"^issue:\s*(\S+)", raw_idea, re.M)
        issue_val = issue_match.group(1).strip() if issue_match else None
        slug = Path(spec_file).stem

        if decision == "approve":
            next_status = "ready"
            updated = _update_markdown_frontmatter(
                raw_idea,
                {"status": next_status, "approved_by": "david"},
                drop_keys=("requires_human_choice",),
            )
        elif decision == "defer":
            next_status = "idea"
            updated = _update_markdown_frontmatter(
                raw_idea,
                {"status": next_status},
                drop_keys=("requires_human_choice", "approved_by"),
            )
        else:
            next_status = "rejected"
            updated = _update_markdown_frontmatter(
                raw_idea,
                {"status": next_status},
                drop_keys=("requires_human_choice", "approved_by"),
            )
            reason_txt = str(payload.get("reason") or "").strip()
            if reason_txt and "## Rejection Note" not in updated:
                if not updated.endswith("\n"):
                    updated += "\n"
                updated += f"\n## Rejection Note\n\n{reason_txt}\n"

        src.write_text(updated, encoding="utf-8")
        _sync_ideas_readme_status(
            repo_dir,
            slug=slug,
            title=title,
            status=next_status,
            priority=priority,
            issue=issue_val,
            source="idea-review",
        )
        invalidate_cache(lane)
        return {
            "ok": True,
            "decision": decision,
            "source_kind": "idea",
            "status": next_status,
            "spec_file": spec_file,
            "dest": f"docs/ideas/{spec_file}",
        }

    if decision == "approve":
        active_dir = repo_dir / "docs" / "specs" / "active"
        active_dir.mkdir(parents=True, exist_ok=True)
        dst = active_dir / spec_file
        if dst.exists():
            raise FileExistsError(f"Active spec already exists: docs/specs/active/{spec_file}")
        shutil.move(str(src), str(dst))
        invalidate_cache(lane)
        return {
            "ok": True,
            "decision": "approve",
            "source_kind": "spec",
            "spec_file": spec_file,
            "dest": f"docs/specs/active/{spec_file}",
        }

    # Defer or Reject on docs/specs/proposed/<spec_file>: record in docs/ideas/<slug>.md with status 'idea' or 'rejected'
    target_idea_status = "idea" if decision == "defer" else "rejected"
    raw_spec = src.read_text(encoding="utf-8", errors="replace")
    title_match = re.search(r"^#\s+(.+)$", raw_spec, re.M)
    title = title_match.group(1).strip() if title_match else Path(spec_file).stem
    default_note = "Deferred to idea backlog during proposed spec review." if decision == "defer" else "Rejected during proposed spec review."
    reason = str(payload.get("reason") or "").strip() or default_note

    stem = Path(spec_file).stem
    repopt = _load_repoptimizer()
    base_slug = (
        _repopt_submod(repopt, "idea").slugify(stem)
        if repopt is not None
        else (re.sub(r"[^a-z0-9]+", "-", stem.strip().lower()).strip("-")[:64] or "reviewed-spec")
    )

    ideas_dir_out = repo_dir / "docs" / "ideas"
    ideas_dir_out.mkdir(parents=True, exist_ok=True)
    eff_slug = base_slug
    idx = 2
    while (ideas_dir_out / f"{eff_slug}.md").exists():
        eff_slug = f"{base_slug}-{idx}"
        idx += 1

    today_str = date.today().isoformat()
    doc_path = ideas_dir_out / f"{eff_slug}.md"
    prio_match = re.search(r"^priority:\s*(\S+)", raw_spec, re.M)
    spec_priority = prio_match.group(1).strip() if prio_match else "medium"
    issue_match = re.search(r"^issue:\s*(\S+)", raw_spec, re.M)
    spec_issue = issue_match.group(1).strip() if issue_match else None
    if decision == "defer":
        fm_updates: dict[str, Any] = {
            "status": "idea",
            "deferred_from": f"docs/specs/proposed/{spec_file}",
        }
        if not prio_match:
            fm_updates["priority"] = "medium"
        if not re.search(r"^created:\s*\S+", raw_spec, re.M):
            fm_updates["created"] = today_str
        doc_content = _update_markdown_frontmatter(
            raw_spec,
            fm_updates,
            drop_keys=("requires_human_choice", "approved_by"),
        )
        explicit_reason = str(payload.get("reason") or "").strip()
        if explicit_reason and "## Deferral Note" not in doc_content:
            if not doc_content.endswith("\n"):
                doc_content += "\n"
            doc_content += f"\n## Deferral Note\n\n{explicit_reason}\n"
    else:
        doc_content = f"""---
status: {target_idea_status}
priority: {spec_priority}
issue: {spec_issue or 'null'}
source: spec-review
created: {today_str}
---

# {title}

## Rejected Spec

Originally proposed as `docs/specs/proposed/{spec_file}`.

## Evidence & Outcome

{reason}
"""
    doc_path.write_text(doc_content, encoding="utf-8")
    _sync_ideas_readme_status(
        repo_dir,
        slug=eff_slug,
        title=title,
        status=target_idea_status,
        priority=spec_priority,
        issue=spec_issue,
        source="spec-review",
    )

    src.unlink()
    invalidate_cache(lane)
    return {
        "ok": True,
        "decision": decision,
        "source_kind": "spec",
        "status": target_idea_status,
        "spec_file": spec_file,
        "slug": eff_slug,
        "idea_path": f"docs/ideas/{eff_slug}.md",
    }


def mirror_discuss_comment(
    hermes_home: Path,
    card_id: str,
    text: str,
    author: str = "operator:inbox-discuss",
) -> bool:
    """Best-effort mirror of an Inbox discussion note onto an Aurora CP card."""
    cid = str(card_id or "").strip()
    body_text = str(text or "").strip()[:1500]
    if not cid or not body_text:
        return False
    try:
        cp_cfg = _cp_config(Path(hermes_home).expanduser())
        if cp_cfg is None:
            return False
        base_url, token = cp_cfg
        _cp_request(
            base_url,
            token,
            "POST",
            f"/v1/cards/{urllib.parse.quote(cid, safe='')}/comments",
            body={
                "author": str(author or "operator:inbox-discuss").strip() or "operator:inbox-discuss",
                "body": body_text,
                "cb_exempt": True,
            },
            timeout=5.0,
        )
        return True
    except Exception:
        log.debug("repopt_bridge: mirror_discuss_comment failed for %s", cid, exc_info=True)
        return False


_APPROVAL_EXACT_CHOICES: frozenset[str] = frozenset({
    "approve",
    "approve_build",
    "approve_backlog",
    "accept",
    "yes",
})
_NON_APPROVAL_PREFIXES: tuple[str, ...] = ("reject", "deny", "defer", "cancel", "archive", "dismiss", "skip")
_DECOMPOSE_SLICE_COUNT_RE = re.compile(r"->\s*(\d+)\s+builder\s+slice", re.IGNORECASE)


def is_proposal_approval_choice(
    choice_id: Optional[str],
    choice_action: Optional[str] = None,
) -> bool:
    """Return True when a decision choice represents an explicit approval."""
    cid = str(choice_id or "").strip().lower()
    act = str(choice_action or "").strip().lower()
    if cid:
        if cid in _APPROVAL_EXACT_CHOICES or cid.startswith(("approve_", "approve-")):
            return True
        if cid == "no" or any(cid == p or cid.startswith((f"{p}_", f"{p}-")) for p in _NON_APPROVAL_PREFIXES):
            return False
    return act == "approve"


def _iter_proposal_context_dicts(ask_context: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect candidate metadata dicts from an Inbox ask/decision context."""
    dicts: list[dict[str, Any]] = []
    seen: set[int] = set()

    def _visit(obj: Any, depth: int = 0) -> None:
        if not isinstance(obj, dict) or id(obj) in seen or depth > 3:
            return
        seen.add(id(obj))
        dicts.append(obj)
        for key in ("metadata", "context", "ask", "card", "result", "repopt_proposal", "fields"):
            sub = obj.get(key)
            if isinstance(sub, dict):
                _visit(sub, depth + 1)

    _visit(ask_context)
    return dicts


def _extract_proposal_fields(ask_context: dict[str, Any]) -> tuple[str, str, str]:
    """Return `(spec_path, repo_path, lane)` extracted from `ask_context` and nested metadata."""
    spec_path = ""
    repo_path = ""
    lane = ""
    for d in _iter_proposal_context_dicts(ask_context):
        if not spec_path:
            for k in ("spec_path", "proposal_path"):
                v = d.get(k)
                if isinstance(v, str) and v.strip():
                    spec_path = v.strip()
                    break
        if not repo_path:
            v = d.get("repo_path")
            if isinstance(v, str) and v.strip():
                repo_path = v.strip()
        if not lane:
            v = d.get("lane")
            if isinstance(v, str) and v.strip():
                lane = v.strip()
        if spec_path and (repo_path or lane):
            break
    return spec_path, repo_path, lane


def has_proposal_spec_path(ask_context: Optional[dict[str, Any]]) -> bool:
    """Return True if `ask_context` already carries a `proposal_path` or `spec_path`."""
    if not isinstance(ask_context, dict):
        return False
    spec_path, _, _ = _extract_proposal_fields(ask_context)
    return bool(spec_path)


def _find_repopt_bin() -> str:
    found = shutil.which("repopt")
    if found:
        return found
    for cand in (
        Path(sys.executable).parent / "repopt",
        Path.home() / ".local" / "bin" / "repopt",
    ):
        try:
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
        except OSError:
            continue
    return "repopt"


def _parse_spawned_card_count(result: Any) -> Optional[int]:
    """Extract spawned builder card count from a decompose runner result or CompletedProcess."""
    if isinstance(result, dict):
        created = result.get("created_card_ids")
        if isinstance(created, list):
            return len(created)
        if result.get("slice_count") is not None:
            try:
                return int(result["slice_count"])
            except (TypeError, ValueError):
                pass
        slices = result.get("slices")
        if isinstance(slices, list):
            return len(slices)
        return None

    raw_text = ""
    if isinstance(result, str):
        raw_text = result
    elif hasattr(result, "stdout") and isinstance(result.stdout, str):
        raw_text = result.stdout
    raw_text = raw_text.strip()
    if not raw_text:
        return None
    try:
        parsed = json.loads(raw_text)
        if isinstance(parsed, dict):
            return _parse_spawned_card_count(parsed)
    except Exception:
        pass
    m = _DECOMPOSE_SLICE_COUNT_RE.search(raw_text)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    return None


def maybe_trigger_proposal_decompose(
    ask_context: Optional[dict[str, Any]],
    *,
    hermes_home: Path,
    runner: Optional[Callable[[list[str], Path], Any]] = None,
) -> Optional[threading.Thread]:
    """If an approved Inbox ask identifies a Repoptimizer proposal, decompose it in a daemon thread.

    Strictly validates that `spec_path` resolves inside the target repo root (rejecting `..`
    traversal and symlink escapes), never raises on decompose errors, and logs the spawned card
    count. Returns the started daemon `Thread` when triggered, or `None` on no-op/rejection.
    """
    if not isinstance(ask_context, dict):
        return None

    raw_choice = (
        ask_context.get("choice_id")
        or ask_context.get("choiceId")
        or ask_context.get("decision")
        or ask_context.get("action")
    )
    raw_choice_action = ask_context.get("choice_action") or ask_context.get("choiceAction")
    if (raw_choice is not None and str(raw_choice).strip()) or (
        raw_choice_action is not None and str(raw_choice_action).strip()
    ):
        if not is_proposal_approval_choice(
            str(raw_choice) if raw_choice is not None else None,
            str(raw_choice_action) if raw_choice_action is not None else None,
        ):
            return None

    raw_spec, raw_repo, raw_lane = _extract_proposal_fields(ask_context)
    if not raw_spec:
        return None

    if "\x00" in raw_spec or ".." in Path(raw_spec).parts:
        log.warning("repopt_bridge: rejecting unsafe proposal spec_path=%r", raw_spec)
        return None

    home = Path(hermes_home).expanduser()
    try:
        repo_dir, eff_lane = _resolve_repo_dir(home, {"repo_path": raw_repo, "lane": raw_lane})
    except Exception as exc:
        log.warning(
            "repopt_bridge: cannot resolve repo for proposal %r (repo_path=%r, lane=%r): %s",
            raw_spec,
            raw_repo,
            raw_lane,
            exc,
        )
        return None

    try:
        spec_cand = Path(raw_spec).expanduser()
        resolved_spec = (spec_cand if spec_cand.is_absolute() else (repo_dir / spec_cand)).resolve()
    except OSError as exc:
        log.warning("repopt_bridge: failed resolving proposal spec_path=%r: %s", raw_spec, exc)
        return None

    if resolved_spec == repo_dir or not resolved_spec.is_relative_to(repo_dir):
        log.warning(
            "repopt_bridge: rejecting proposal spec_path outside repo root (%s not in %s)",
            resolved_spec,
            repo_dir,
        )
        return None

    rel_spec = resolved_spec.relative_to(repo_dir).as_posix()
    cp_cfg = _cp_config(home)
    if cp_cfg:
        cp_url, cp_token = cp_cfg
    else:
        cp = _aurora_cp()
        # Keep the fallback process-env-only; do not enable file or alias lookup.
        cp_url = str(ask_context.get("cp_url") or cp.env_value(cp.URL_KEYS[0]) or "").strip()
        cp_token = cp.env_value(cp.TOKEN_KEYS[0])

    cmd: list[str] = [_find_repopt_bin(), "decompose", rel_spec]
    if cp_url:
        cmd.extend(["--cp-url", cp_url])
    cmd.extend(["--post-cards", "--json"])

    def _run_decompose() -> None:
        try:
            if runner is not None:
                res = runner(cmd, repo_dir)
            else:
                env = os.environ.copy()
                cp = _aurora_cp()
                if cp_url:
                    env[cp.URL_KEYS[0]] = cp_url
                if cp_token:
                    env[cp.TOKEN_KEYS[0]] = cp_token
                res = subprocess.run(
                    cmd,
                    cwd=str(repo_dir),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
            rc = getattr(res, "returncode", 0)
            if isinstance(rc, int) and rc != 0:
                err_txt = str(getattr(res, "stderr", "") or getattr(res, "stdout", "")).strip()[:500]
                log.warning(
                    "repopt_bridge: repopt decompose failed for %s (lane=%s, rc=%s): %s",
                    rel_spec,
                    eff_lane or repo_dir.name,
                    rc,
                    err_txt,
                )
                return
            card_count = _parse_spawned_card_count(res)
            log.info(
                "repopt_bridge: instant proposal decompose succeeded for %s (lane=%s, spawned_cards=%s)",
                rel_spec,
                eff_lane or repo_dir.name,
                card_count if card_count is not None else "unknown",
            )
            invalidate_cache(eff_lane)
        except Exception:
            log.warning(
                "repopt_bridge: instant proposal decompose errored for %s (lane=%s)",
                rel_spec,
                eff_lane or repo_dir.name,
                exc_info=True,
            )

    t = threading.Thread(target=_run_decompose, name="inbox-proposal-decompose", daemon=True)
    t.start()
    return t


def maybe_trigger_card_proposal_decompose(
    card_id: str,
    ask_context: Optional[dict[str, Any]],
    *,
    hermes_home: Path,
    runner: Optional[Callable[[list[str], Path], Any]] = None,
) -> Optional[threading.Thread]:
    """Fetch Aurora CP card metadata for `card_id` and delegate to `maybe_trigger_proposal_decompose`."""
    cid = str(card_id or "").strip()
    if not cid:
        return None
    home = Path(hermes_home).expanduser()
    cp_cfg = _cp_config(home)
    if cp_cfg is None:
        return None
    base_url, token = cp_cfg
    try:
        resp = _aurora_cp().get(
            base_url,
            token,
            f"/v1/cards/{urllib.parse.quote(cid, safe='')}",
            timeout=5.0,
        )
    except Exception:
        log.debug("repopt_bridge: card metadata fetch failed for %s", cid, exc_info=True)
        return None
    if not isinstance(resp, dict):
        return None
    card_obj = resp.get("card") if isinstance(resp.get("card"), dict) else resp
    merged: dict[str, Any] = dict(ask_context or {})
    merged["card"] = card_obj
    return maybe_trigger_proposal_decompose(merged, hermes_home=home, runner=runner)
