"""Load the plugin package under a fixed name (its directory is not on sys.path as a package)."""
from __future__ import annotations

import importlib
import importlib.util
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
NAME = "throughput_under_test"

if NAME not in sys.modules:
    spec = importlib.util.spec_from_file_location(NAME, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[NAME] = mod
    spec.loader.exec_module(mod)


import pytest  # noqa: E402


class FixtureHermesLLM:
    """In-memory hermes-llm reference service for consumer tests (production Store runs unmodified)."""

    def __init__(self) -> None:
        self.online = True
        self.pacing: dict[str, Any] = {"mode": "auto_budget", "manual_tok_per_min": 0}
        self.accounts: list[dict[str, Any]] = []
        self.providers: dict[str, dict[str, Any]] = {}
        self.rate_tok_per_min: float | None = None
        # store_key -> {(gw, metric, minute): float}
        self.ledgers: dict[str, dict[tuple[str, str, int], float]] = {}
        # store_key -> {kind: {model: {minute: float}}}
        self.model_ledgers: dict[str, dict[str, dict[str, dict[int, float]]]] = {}

    def put_rows(self, store_key: str, gateway: str, metric: str, rows) -> None:
        if metric in ("tokens_io", "tokens_cache"):
            ledger = self.ledgers.setdefault(store_key, {})
            for minute, val in rows:
                m_i = int(minute)
                if val is None:
                    ledger.pop((gateway, metric, m_i), None)
                else:
                    ledger[(gateway, metric, m_i)] = float(val)
        elif metric.startswith(("tokens_io:", "tokens_cache:")):
            kind, model = metric.split(":", 1)
            m_ledger = self.model_ledgers.setdefault(store_key, {}).setdefault(kind, {}).setdefault(model, {})
            for minute, val in rows:
                m_i = int(minute)
                if val is None:
                    m_ledger.pop(m_i, None)
                else:
                    m_ledger[m_i] = m_ledger.get(m_i, 0.0) + float(val)

    def handle(self, base_url: str, method: str, endpoint: str, *, payload=None, params=None) -> Any:
        if not self.online:
            raise OSError("fixture hermes-llm offline")
        store_key = base_url.split("http://fixture.invalid/", 1)[1] if base_url.startswith("http://fixture.invalid/") else "default"
        qs = params or {}
        if method == "GET" and endpoint == "/healthz":
            tot = len(self.accounts)
            act = sum(1 for a in self.accounts if a.get("status", "active") == "active")
            return {"ok": True, "postgres_connected": True, "total_accounts": tot, "active_accounts": act}
        if method == "GET" and endpoint == "/admin/v1/pacing":
            return dict(self.pacing)
        if method == "PUT" and endpoint == "/admin/v1/pacing":
            body = dict(payload or {})
            now = time.time()
            nxt: dict[str, Any] = {
                "mode": body.get("mode", self.pacing.get("mode", "auto_budget")),
                "manual_tok_per_min": int(body.get("manual_tok_per_min") or 0),
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
            }
            if nxt["mode"] == "burst":
                dur = float(body.get("burst_duration_sec") or 3600.0)
                nxt["burst_multiplier"] = float(body.get("burst_multiplier") or 2.0)
                nxt["burst_until"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + dur))
            self.pacing = nxt
            return dict(nxt)
        if method == "GET" and endpoint == "/v1/router/status":
            rates = {}
            if self.rate_tok_per_min is not None:
                rates["io_tok_per_min_1m"] = float(self.rate_tok_per_min)
            return {
                "ok": True,
                "service": "hermes-llm",
                "providers": dict(self.providers),
                "pacing": dict(self.pacing),
                "summary": {"rates": rates},
            }
        if method == "GET" and endpoint == "/admin/v1/accounts":
            return {"accounts": list(self.accounts)}
        if method == "GET" and endpoint == "/v1/stats/throughput-store/reporters":
            cutoff = int(qs.get("cutoff", 0))
            ledger = self.ledgers.get(store_key, {})
            reps = sorted({(g, m) for (g, m, minute), v in ledger.items() if minute >= cutoff and v >= 0})
            return {"reporters": [list(r) for r in reps]}
        if method == "GET" and endpoint == "/v1/stats/throughput-store/bucketed-sampled":
            since, until, bucket_s = int(qs["since"]), int(qs["until"]), int(qs["bucket_s"])
            ledger = self.ledgers.get(store_key, {})
            buckets: dict[tuple[str, str, int], tuple[float, set[int]]] = {}
            for (g, m, minute), val in ledger.items():
                if since <= minute < until and val >= 0:
                    b = (minute - since) // bucket_s
                    tot, mins = buckets.get((g, m, b), (0.0, set()))
                    mins.add(minute)
                    buckets[(g, m, b)] = (tot + val, mins)
            rows = [[g, m, b, tot, len(mins)] for (g, m, b), (tot, mins) in sorted(buckets.items())]
            return {"rows": rows}
        if method == "GET" and endpoint == "/v1/stats/throughput-store/model-minutes":
            since, until = int(qs["since"]), int(qs["until"])
            m_ledger = self.model_ledgers.get(store_key, {})
            kinds: dict[str, dict[str, dict[str, float]]] = {"tokens_io": {}, "tokens_cache": {}}
            for kind in ("tokens_io", "tokens_cache"):
                for model, per_min in m_ledger.get(kind, {}).items():
                    filt = {str(m): v for m, v in per_min.items() if since <= m < until and v >= 0}
                    if filt:
                        kinds[kind][model] = filt
            return {"kinds": kinds}
        raise AssertionError(f"unknown fixture hermes-llm route: {method} {endpoint}")


@pytest.fixture(autouse=True)
def _no_real_hub_link(tmp_path, monkeypatch):
    """Isolate tests from live host env / hub state / hermes-llm caches."""
    monkeypatch.setenv("HERMES_HUB_STATE", str(tmp_path / "no-hub-link"))
    monkeypatch.setenv("HERMES_AURORA_VALUE", "0")
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_WORKER_TASK", raising=False)
    monkeypatch.delenv("HERMES_LLM_URL", raising=False)
    monkeypatch.delenv("HERMES_LLM_TOKEN", raising=False)
    monkeypatch.delenv("HERMES_THROUGHPUT_USE_HERMES_LLM", raising=False)
    from throughput_under_test import store as store_mod
    store_mod._clear_llm_caches()


@pytest.fixture
def local_api_stores(monkeypatch, sqlite_stores):
    """UI/business tests use explicit nonlive paths, never a live backend opt-out."""
    def install(package):
        sqlite_stores(package)
        store_mod = importlib.import_module(package.__name__ + ".store")
        values = importlib.import_module(package.__name__ + ".value_store")
        monkeypatch.setattr(store_mod, "series_path", lambda root: Path(root) / "cache/throughput/fixture-series.sqlite")
        monkeypatch.setattr(values, "value_path", lambda root: Path(root) / "cache/throughput/fixture-value.sqlite")
        cards = importlib.import_module(package.__name__ + ".cards")

        def card_snapshot(_url, _token, method, path, **kwargs):
            assert method == "GET" and path == "/v1/cards/throughput"
            return {"created": [], "done": []}

        monkeypatch.setattr(cards, "_cp_request", card_snapshot)

    install(sys.modules[NAME])
    return install


@pytest.fixture
def sqlite_stores(monkeypatch, tmp_path):
    """Explicit test-only hermes-llm + value_store reference backend."""
    fixture_llm = FixtureHermesLLM()
    store_ids: dict[str, str] = {}

    def install(package):
        store = importlib.import_module(package.__name__ + ".store")
        values = importlib.import_module(package.__name__ + ".value_store")
        orig_request = store._hermes_llm_request

        def config(path):
            path = Path(path).resolve()
            if not path.is_relative_to(tmp_path):
                raise AssertionError("test backend refuses nonfixture path")
            return ("http://fixture.invalid", "fixture", str(path))

        def store_key_for(path: Path) -> str:
            resolved = str(Path(path).resolve())
            if resolved not in store_ids:
                store_ids[resolved] = f"s{len(store_ids)}"
            return store_ids[resolved]

        def store_llm_url(self) -> str | None:
            if self._explicit_base_url is not None:
                return self._explicit_base_url
            if os.environ.get("HERMES_THROUGHPUT_USE_HERMES_LLM", "").strip() == "0":
                return None
            raw = os.environ.get("HERMES_LLM_URL", "").strip()
            if raw:
                return store._normalize_hermes_llm_url(raw)
            config(self.path)
            return f"http://fixture.invalid/{store_key_for(self.path)}"

        def resolve_url() -> str:
            raw = os.environ.get("HERMES_LLM_URL", "").strip()
            return store._normalize_hermes_llm_url(raw) if raw else "http://fixture.invalid"

        def active_url() -> str | None:
            if os.environ.get("HERMES_THROUGHPUT_USE_HERMES_LLM", "").strip() == "0":
                return None
            raw = os.environ.get("HERMES_LLM_URL", "").strip()
            if raw:
                return store._normalize_hermes_llm_url(raw)
            return "http://fixture.invalid" if fixture_llm.online else None

        def dispatch_llm(base_url: str, method: str, endpoint: str, *, payload=None, params=None, timeout: float = 5.0):
            if base_url == "http://fixture.invalid" or base_url.startswith("http://fixture.invalid/"):
                return fixture_llm.handle(base_url, method, endpoint, payload=payload, params=params)
            return orig_request(base_url, method, endpoint, payload=payload, params=params, timeout=timeout)

        def fixture_put(self, gateway: str, metric: str, rows, *, replace: bool = True):
            _ = replace
            config(self.path)
            key = store_key_for(self.path)
            fixture_llm.put_rows(key, gateway, metric, rows)
            store._clear_llm_caches(f"http://fixture.invalid/{key}")

        def open_value(path, *args, **kwargs):
            path = Path(path).resolve()
            config(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(path, timeout=10, isolation_level=None)
            c.row_factory = sqlite3.Row

            class Connection:
                def __getattr__(self, name):
                    return getattr(c, name)

                def execute(self, sql, params=(), **ignored):
                    return c.execute(sql, params)

                def __enter__(self):
                    c.execute("BEGIN IMMEDIATE")
                    return self

                def __exit__(self, typ, exc, tb):
                    c.rollback() if typ else c.commit()

            return Connection()

        cards = importlib.import_module(package.__name__ + ".cards")
        monkeypatch.setattr(cards, "_aurora_throughput_config", config)
        monkeypatch.setattr(store, "_aurora_throughput_config", config)
        monkeypatch.setattr(store, "_fixture_llm", fixture_llm, raising=False)
        monkeypatch.setattr(store, "resolve_hermes_llm_url", resolve_url)
        monkeypatch.setattr(store, "active_hermes_llm_url", active_url)
        monkeypatch.setattr(store, "_hermes_llm_request", dispatch_llm)
        monkeypatch.setattr(store.Store, "_hermes_llm_url", store_llm_url)
        monkeypatch.setattr(store.Store, "put", fixture_put, raising=False)
        monkeypatch.setitem(values._PG, "open_store", open_value)
        scorer = importlib.import_module(package.__name__ + ".value_scorer")
        monkeypatch.setattr(scorer, "aurora_config", lambda root=None: ("http://fixture.invalid", "fixture"))

    install(sys.modules[NAME])
    return install
