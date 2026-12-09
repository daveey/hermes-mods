from __future__ import annotations

import json
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import store as store_mod


class _InMemoryThroughputCP:
    def __init__(self):
        self.minutes: dict[tuple[str, str, str, int], float | None] = {}
        self.counters: dict[tuple[str, str, str], tuple[int, float, float | None]] = {}
        self.meta: dict[tuple[str, str], str] = {}

    def handle(self, method: str, full_path: str, body: dict | None) -> tuple[int, dict]:
        parsed = urllib.parse.urlsplit(full_path)
        path = parsed.path
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        if method == "POST" and path == "/v1/stores/throughput/put":
            ns = body["namespace"]
            for m, v in body["rows"]:
                k = (ns, body["gateway"], body["metric"], int(m))
                if body.get("replace", True) or self.minutes.get(k) is None:
                    self.minutes[k] = v
            return 200, {"written": len(body["rows"])}
        if method == "POST" and path == "/v1/stores/throughput/observe-counter":
            ns = body["namespace"]
            ck = (ns, body["gateway"], body["metric"])
            prev = self.counters.get(ck)
            if prev is not None and body["minute"] > prev[0]:
                for m, v in store_mod.spread(prev[0], int(body["minute"]), store_mod.counter_delta(prev[1], float(body["value"]))):
                    self.minutes[(ns, body["gateway"], body["metric"], m)] = v
            self.counters[ck] = (int(body["minute"]), float(body["value"]), body.get("at"))
            return 200, {"status": "ok"}
        if method == "PUT" and path.startswith("/v1/stores/throughput/meta/"):
            key = urllib.parse.unquote(path.split("/v1/stores/throughput/meta/", 1)[1])
            self.meta[(body["namespace"], key)] = body["value"]
            return 200, {"ok": True}
        if method == "GET" and path.startswith("/v1/stores/throughput/meta/"):
            key = urllib.parse.unquote(path.split("/v1/stores/throughput/meta/", 1)[1])
            return 200, {"value": self.meta.get((qs["namespace"], key))}
        if method == "GET" and path == "/v1/stores/throughput/reporters":
            ns = qs["namespace"]
            cutoff = int(qs["cutoff"])
            reps = sorted({(g, m) for (n, g, m, minute) in self.minutes if n == ns and minute >= cutoff})
            return 200, {"reporters": [list(x) for x in reps]}
        if method == "GET" and path == "/v1/stores/throughput/bucketed-sampled":
            ns = qs["namespace"]
            since, until, bucket_s = int(qs["since"]), int(qs["until"]), int(qs["bucket_s"])
            acc: dict[tuple[str, str, int], list[float]] = {}
            for (n, g, m, minute), v in self.minutes.items():
                if n == ns and since <= minute < until and ":" not in m and v is not None:
                    b = (minute - since) // bucket_s
                    acc.setdefault((g, m, b), []).append(v)
            rows = [[g, m, b, sum(vals), len(vals)] for (g, m, b), vals in acc.items()]
            return 200, {"rows": rows}
        if method == "GET" and path == "/v1/stores/throughput/model-minutes":
            return 200, {"kinds": {"tokens_io": {}, "tokens_cache": {}}}
        if method == "POST" and path == "/v1/stores/throughput/prune":
            ns = body["namespace"]
            cutoff = int(body["cutoff"])
            drop = [k for k in self.minutes if k[0] == ns and k[3] < cutoff]
            for k in drop:
                del self.minutes[k]
            return 200, {"deleted": len(drop)}
        return 404, {"detail": "not found"}


def test_aurora_throughput_store_never_creates_sqlite(tmp_path: Path, monkeypatch):
    cp = _InMemoryThroughputCP()

    class Handler(BaseHTTPRequestHandler):
        def _dispatch(self, method: str):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else None
            status, payload = cp.handle(method, self.path, body)
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_PUT(self):
            self._dispatch("PUT")

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv("HERMES_AURORA_THROUGHPUT", "1")
        monkeypatch.setenv("HERMES_AURORA_CP_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("HERMES_AURORA_STORE_NAMESPACE", "tp_unit")

        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        monkeypatch.setenv("HERMES_AURORA_CP_TOKEN", "fixture")
        sqlite_path = tmp_path / "cache" / "throughput" / "series.sqlite"
        st = store_mod.Store(sqlite_path)
        st.observe_counter("hub", "messages", 6000, 10.0, at=6010.0)
        st.observe_counter("hub", "messages", 6120, 30.0, at=6130.0)
        sums, sampled = st.bucketed_sampled(6000, 6240, 120)
        assert sums[("hub", "messages")] == [20.0, None]
        assert sampled[("hub", "messages")] == [2, 0]
        st.set_meta("schema", "pg1")
        assert st.get_meta("schema") == "pg1"
        assert ("hub", "messages") in st.reporters(6200)
        st.prune(6060 + store_mod.RETENTION_S)
        assert not sqlite_path.exists()
        assert not sqlite_path.parent.exists()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize('flag', ['HERMES_AURORA_THROUGHPUT', 'HERMES_AURORA_STORES_FORCE'])
def test_force_cannot_enroll_arbitrary_series_path(tmp_path, monkeypatch, flag):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv(flag, '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    with pytest.raises(RuntimeError, match='exact default/profile path'):
        store_mod._aurora_throughput_config(tmp_path / 'fixture-series.sqlite')


def test_sampler_skips_sqlite_state_db_under_aurora_primary(tmp_path: Path, monkeypatch):
    import sqlite3
    from throughput_under_test import sampler as sampler_mod

    state_db = tmp_path / "state.db"
    c = sqlite3.connect(str(state_db))
    c.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY)")
    c.commit()
    c.close()

    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    monkeypatch.setenv("HERMES_AURORA_STORES_FORCE", "1")
    assert sampler_mod.state_dbs(tmp_path) == []
    with pytest.raises(RuntimeError, match="retired"):
        sampler_mod.ro_connect(state_db)
