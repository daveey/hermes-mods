from __future__ import annotations

import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from plugins.runners.health import State
from plugins.runners.store import Store, StoreError


class _InMemoryRunnersCP:
    def __init__(self):
        self.records: dict[tuple[str, str, str], dict] = {}
        self.tombstones: dict[tuple[str, str], dict] = {}
        self.health: dict[tuple[str, str], dict] = {}
        self.cache: dict[tuple[str, str], tuple[str, str]] = {}
        self.refresh: dict[tuple[str, str], dict] = {}

    def handle(self, method: str, full_path: str, body: dict | None) -> tuple[int, dict]:
        parsed = urllib.parse.urlsplit(full_path)
        path = parsed.path
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}

        if method == "POST" and path == "/v1/stores/runners/records/put":
            ns, kind, key = body["namespace"], body["kind"], body["key"]
            if kind == "Runner" and (ns, key) in self.tombstones:
                return 409, {"detail": "retired_identity"}
            self.records[(ns, kind, key)] = dict(body)
            return 200, {"ok": True}

        if method == "POST" and path == "/v1/stores/runners/records/batch-commit":
            ns = body["namespace"]
            for rec in body.get("records", []):
                if rec["kind"] == "Runner" and (ns, rec["key"]) in self.tombstones:
                    return 409, {"detail": "retired_identity"}
            for rec in body.get("records", []):
                self.records[(ns, rec["kind"], rec["key"])] = dict(rec, namespace=ns)
            for h in body.get("health", []):
                self.health[(ns, h["runner_id"])] = h["payload"]
            for c in body.get("cache", []):
                self.cache[(ns, c["key"])] = (c["payload"], f"etag-{len(c['payload'])}")
            return 200, {"ok": True}

        if method == "GET" and path == "/v1/stores/runners/records/get":
            rec = self.records.get((qs["namespace"], qs["kind"], qs["key"]))
            return 200, {"payload": rec["payload"] if rec else None}

        if method == "GET" and path == "/v1/stores/runners/records/active":
            ns, kind = qs["namespace"], qs["kind"]
            rows = [r for (n, k, _), r in self.records.items() if n == ns and k == kind and r["active"]]
            rows.sort(key=lambda r: (r["updated_at"], r["key"]))
            return 200, {"records": [r["payload"] for r in rows]}

        if method == "GET" and path == "/v1/stores/runners/records/put-times":
            ns, kind = qs["namespace"], qs["kind"]
            return 200, {"times": {r["key"]: r["updated_at"] for (n, k, _), r in self.records.items() if n == ns and k == kind}}

        if method == "GET" and path.startswith("/v1/stores/runners/tombstones/"):
            rid = urllib.parse.unquote(path.split("/v1/stores/runners/tombstones/", 1)[1])
            return 200, {"payload": self.tombstones.get((qs["namespace"], rid))}

        if method == "POST" and path == "/v1/stores/runners/retire":
            ns, rid, stamp = body["namespace"], body["runner_id"], body["at"]
            rec = self.records.get((ns, "Runner", rid))
            if rec is None:
                if (ns, rid) in self.tombstones:
                    return 200, {"marker": self.tombstones[(ns, rid)]}
                return 404, {"detail": "not_found"}
            runner = rec["payload"]
            marker = {k: runner[k] for k in ("id", "provider", "endpoint", "scope_id", "provider_runner_id", "lifecycle", "replacement_of")}
            marker["retired_at"] = stamp
            self.tombstones[(ns, rid)] = marker
            del self.records[(ns, "Runner", rid)]
            return 200, {"marker": marker}

        if method == "PUT" and path.startswith("/v1/stores/runners/health/"):
            rid = urllib.parse.unquote(path.split("/v1/stores/runners/health/", 1)[1])
            self.health[(body["namespace"], rid)] = body["payload"]
            return 200, {"ok": True}

        if method == "GET" and path.startswith("/v1/stores/runners/health/"):
            rid = urllib.parse.unquote(path.split("/v1/stores/runners/health/", 1)[1])
            return 200, {"payload": self.health.get((qs["namespace"], rid))}

        if method == "POST" and path == "/v1/stores/runners/health/batch-get":
            ns = body["namespace"]
            return 200, {"states": {rid: self.health[(ns, rid)] for rid in body["runner_ids"] if (ns, rid) in self.health}}

        if method == "POST" and path == "/v1/stores/runners/prune":
            return 200, {"removed": 0}

        return 404, {"detail": "not found"}


FIXTURES = json.loads((Path(__file__).parents[1] / "contracts/fixtures.json").read_text())


def _sample_runner(rid: str = "runner_1") -> dict:
    r = dict(FIXTURES["Runner"])
    r["id"] = rid
    return r


def test_aurora_runners_store_batch_tx_savepoint_and_zero_sqlite(tmp_path: Path, monkeypatch):
    cp = _InMemoryRunnersCP()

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
        monkeypatch.setenv("HERMES_AURORA_RUNNERS", "1")
        monkeypatch.setenv("HERMES_AURORA_CP_URL", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("HERMES_AURORA_STORE_NAMESPACE", "runners_unit")

        sqlite_path = tmp_path / "never_created" / "state.sqlite"
        with Store(sqlite_path) as store:
            assert store.is_aurora is True
            assert store.connection is None

            # Transaction buffers + inner savepoint rollback
            rid1 = FIXTURES["Runner"]["id"]
            rid2 = "runner_" + "b" * 32
            with store.transaction():
                store.put("Runner", _sample_runner(rid1), at=1000.0)
                store.save_health(rid1, State(registration="online", activity="idle", at=1000.0))
                try:
                    with store.transaction():
                        store.put("Runner", _sample_runner(rid2), at=1001.0)
                        raise RuntimeError("abort inner")
                except RuntimeError:
                    pass
                # Outer tx sees rid1, NOT rolled back runner
                assert store.get("Runner", rid1)["id"] == rid1
                assert store.get("Runner", rid2) is None

            assert [r["id"] for r in store.active("Runner")] == [rid1]
            assert store.load_health(rid1).registration == "online"

            # Retire + retired_identity guard
            marker = store.retire_runner(rid1, at=2000.0)
            assert marker["id"] == rid1
            with pytest.raises(StoreError, match="retired_identity"):
                store.put("Runner", _sample_runner(rid1), at=2001.0)

        # ZERO sqlite file or parent directory was created
        assert not sqlite_path.exists()
        assert not sqlite_path.parent.exists()
    finally:
        server.shutdown()
        server.server_close()
