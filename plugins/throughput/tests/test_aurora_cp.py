"""Unit tests for the shared sibling helper ``plugins/aurora_cp.py``."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

AURORA_CP_PATH = Path(__file__).resolve().parents[2] / "aurora_cp.py"


def _load_aurora_cp():
    from throughput_under_test import store

    return store._load_helper_vars(AURORA_CP_PATH)


def test_read_env_file_parses_exports_quotes_and_comments(tmp_path):
    mod = _load_aurora_cp()
    env_file = tmp_path / "aurora-cp.env"
    env_file.write_text(
        "# comment line\n"
        "\n"
        "HERMES_AURORA_KANBAN=1\n"
        "export HERMES_AURORA_CP_TOKEN='tok-quoted'\n"
        'HERMES_AURORA_CP_URL="http://127.0.0.1:9999/"\n'
        "MALFORMED_LINE_WITHOUT_EQ\n",
        encoding="utf-8",
    )
    parsed = mod["read_env_file"](env_file)
    assert parsed == {
        "HERMES_AURORA_KANBAN": "1",
        "HERMES_AURORA_CP_TOKEN": "tok-quoted",
        "HERMES_AURORA_CP_URL": "http://127.0.0.1:9999/",
    }
    assert mod["read_env_file"](tmp_path / "missing.env") == {}


def test_config_resolution_and_opt_out(tmp_path, monkeypatch):
    mod = _load_aurora_cp()
    for k in (
        "HERMES_AURORA_KANBAN",
        "HERMES_AURORA_THROUGHPUT",
        "HERMES_AURORA_SESSIONS",
        "HERMES_AURORA_CP_TOKEN",
        "HERMES_CP_API_TOKEN",
        "HERMES_CONTROL_PLANE_TOKEN",
        "HERMES_AURORA_CP_URL",
        "HERMES_AURORA_VALUE",
    ):
        monkeypatch.delenv(k, raising=False)

    # Disabled without env file or env vars.
    assert mod["config"](tmp_path) is None

    # Reads aurora-cp.env when enabled + token present.
    (tmp_path / "aurora-cp.env").write_text(
        "HERMES_AURORA_KANBAN=true\n"
        "HERMES_CP_API_TOKEN=file-token\n"
        "HERMES_AURORA_CP_URL=http://127.0.0.1:8899/\n",
        encoding="utf-8",
    )
    assert mod["config"](tmp_path) == ("http://127.0.0.1:8899", "file-token")

    # Process env overrides env file.
    monkeypatch.setenv("HERMES_AURORA_CP_TOKEN", "env-token")
    assert mod["config"](tmp_path) == ("http://127.0.0.1:8899", "env-token")

    # Explicit opt-out disables even when enabled in env file.
    monkeypatch.setenv("HERMES_AURORA_VALUE", "0")
    assert mod["config"](tmp_path, opt_out_env="HERMES_AURORA_VALUE") is None


def test_parse_ts_and_normalize_gateway():
    mod = _load_aurora_cp()
    parse_ts = mod["parse_ts"]
    assert parse_ts(None) is None
    assert parse_ts(True) is None
    assert parse_ts("") is None
    assert parse_ts("not-a-date") is None
    assert parse_ts(1700000000) == 1700000000.0
    assert parse_ts("1700000000.5") == 1700000000.5
    assert parse_ts("2026-01-01T00:00:00Z") == 1767225600.0
    assert parse_ts("2026-01-01T00:00:00") == 1767225600.0

    norm = mod["normalize_gateway"]
    assert norm(None) == "hub"
    assert norm("") == "hub"
    assert norm("hermes-worker-1") == "worker-1"
    assert norm("hermes-hub") == "hub"
    assert norm("edge-node") == "edge-node"


def test_http_get_and_resource_helpers():
    mod = _load_aurora_cp()
    seen: list[tuple[str, dict[str, list[str]], str]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def do_GET(self):
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            auth = self.headers.get("Authorization", "")
            seen.append((parsed.path, qs, auth))
            if parsed.path == "/v1/cards":
                payload = {"cards": [{"id": "t_1", "title": "Ship helper"}]}
            elif parsed.path == "/v1/cards/t_1":
                payload = {"card": {"id": "t_1"}, "runs": [{"id": "r_1"}], "comments": []}
            elif parsed.path == "/v1/sessions/s_1":
                payload = {"session": {"id": "s_1", "title": "Focus chat"}}
            elif parsed.path == "/v1/sessions/s_1/messages":
                payload = {"messages": [{"role": "user", "content": "Hello"}]}
            else:
                self.send_response(404)
                self.end_headers()
                return
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        tok = "test-secret-token"

        cards = mod["list_cards"](base, tok, status="done", include_terminal=True, limit=25)
        assert cards == [{"id": "t_1", "title": "Ship helper"}]

        open_cards = mod["list_cards"](base, tok, include_terminal=False, limit=10)
        assert open_cards == [{"id": "t_1", "title": "Ship helper"}]

        detail = mod["get_card"](base, tok, "t_1")
        assert detail["runs"] == [{"id": "r_1"}]

        sess = mod["get_session"](base, tok, "s_1")
        assert sess == {"id": "s_1", "title": "Focus chat"}

        msgs = mod["session_messages"](base, tok, "s_1", limit=5)
        assert msgs == [{"role": "user", "content": "Hello"}]
    finally:
        server.shutdown()
        server.server_close()

    assert len(seen) == 5
    assert all(auth == "Bearer test-secret-token" for _, _, auth in seen)
    assert seen[0][1] == {"limit": ["25"], "status": ["done"], "include_terminal": ["true"], "order": ["updated_desc"]}
    assert seen[1][1] == {"limit": ["10"], "include_terminal": ["false"]}


def test_value_scorer_aurora_primary_enables_aurora_config(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from throughput_under_test import value_scorer

    for k in (
        "HERMES_AURORA_PRIMARY",
        "HERMES_AURORA_KANBAN",
        "HERMES_AURORA_THROUGHPUT",
        "HERMES_AURORA_CP_TOKEN",
        "HERMES_CP_API_TOKEN",
        "HERMES_CONTROL_PLANE_TOKEN",
        "HERMES_AURORA_CP_URL",
        "HERMES_CONTROL_PLANE_URL",
        "HERMES_AURORA_VALUE",
    ):
        monkeypatch.delenv(k, raising=False)

    (tmp_path / "aurora-cp.env").write_text(
        "HERMES_AURORA_PRIMARY=1\n"
        "HERMES_CONTROL_PLANE_TOKEN=primary-tok\n"
        "HERMES_CONTROL_PLANE_URL=http://127.0.0.1:9876/\n",
        encoding="utf-8",
    )
    assert value_scorer.aurora_config(tmp_path) == ("http://127.0.0.1:9876", "primary-tok")

    (tmp_path / "aurora-cp.env").unlink()
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    monkeypatch.setenv("HERMES_CONTROL_PLANE_TOKEN", "env-tok")
    monkeypatch.setenv("HERMES_CONTROL_PLANE_URL", "http://127.0.0.1:9877")
    assert value_scorer.aurora_config(tmp_path) == ("http://127.0.0.1:9877", "env-tok")


def test_request_json_etag_304_roundtrip():
    import io
    from urllib.error import HTTPError

    mod = _load_aurora_cp()
    seen_headers = []

    class _Resp:
        def __init__(self, body, etag):
            self._body = body
            self.headers = {"ETag": etag}

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=5.0):
        inm = req.headers.get("If-none-match") or req.headers.get("If-None-Match")
        seen_headers.append(inm)
        if inm == '"etag-w1"':
            raise HTTPError(req.full_url, 304, "Not Modified", {"ETag": '"etag-w1"'}, io.BytesIO(b""))
        return _Resp(b'{"workers":[{"worker_id":"w1"}]}', '"etag-w1"')

    mod["urlopen"] = fake_urlopen
    r1 = mod["get"]("http://127.0.0.1:19999", "tok-etag", "/v1/workers")
    assert r1 == {"workers": [{"worker_id": "w1"}]}
    r1["workers"].append({"worker_id": "mutated"})

    r2 = mod["get"]("http://127.0.0.1:19999", "tok-etag", "/v1/workers")
    assert r2 == {"workers": [{"worker_id": "w1"}]}
    assert seen_headers == [None, '"etag-w1"']


def test_etag_cache_keeps_wire_json_without_recursive_python_copy(monkeypatch):
    """Large board replies must not contend on Python deepcopy per 200/304."""
    import copy
    import io
    from urllib.error import HTTPError

    mod = _load_aurora_cp()

    class Response:
        headers = {"ETag": '"board-v1"'}
        def read(self):
            return b'{"cards":[{"metadata":{"values":[1,2,3]}}]}'
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    calls = []
    def opener(req, timeout=5):
        calls.append(req)
        if len(calls) > 1:
            raise HTTPError(req.full_url, 304, "Not Modified", {}, io.BytesIO())
        return Response()

    def forbidden(*args, **kwargs):
        raise AssertionError("ETag responses must not recursively deepcopy JSON")

    monkeypatch.setattr(copy, "deepcopy", forbidden)
    first = mod["request_json"]("http://127.0.0.1:19999", "test", "GET",
                                "/v1/cards", urlopen_fn=opener)
    first["cards"][0]["metadata"]["values"].append(4)
    second = mod["request_json"]("http://127.0.0.1:19999", "test", "GET",
                                 "/v1/cards", urlopen_fn=opener)
    assert second["cards"][0]["metadata"]["values"] == [1, 2, 3]
    second["cards"].clear()
    third = mod["request_json"]("http://127.0.0.1:19999", "test", "GET",
                                "/v1/cards", urlopen_fn=opener)
    assert len(third["cards"]) == 1


def test_aurora_primary_value_scorer_skips_local_state_dbs_and_linked_cards_uses_summary_view(tmp_path, monkeypatch, sqlite_stores):
    import sqlite3
    from throughput_under_test import store, value_scorer, value_series, value_store

    monkeypatch.delenv("HERMES_AURORA_VALUE", raising=False)
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    monkeypatch.setenv("HERMES_AURORA_CP_URL", "http://127.0.0.1:8780")
    monkeypatch.setenv("HERMES_AURORA_CP_TOKEN", "tok")

    # Seed a local state.db to ensure Aurora-primary scoring ignores local files.
    (tmp_path / "state.db").touch()
    assert not hasattr(store, "ro_connect") and not hasattr(store, "state_dbs")

    seen_params: list[dict] = []

    def fake_get(_url, _tok, path, params=None, timeout=5.0):
        params = dict(params or {})
        if path == "/v1/cards":
            seen_params.append(params)
            return {"cards": [], "has_more": False}
        if path == "/v1/sessions":
            return {"sessions": []}
        return {}

    monkeypatch.setattr(value_scorer, "aurora_get", fake_get)
    vs = value_store.ValueStore(tmp_path / "isolated_value.sqlite")
    scorer = value_scorer.ValueScorer(tmp_path, store=vs, local_gateway=lambda: "hub")
    scorer.tick(lookback_s=3600, max_llm=0)
    assert scorer.score_session_now("s_missing") is False

    value_series.item_detail(vs, "s_focus", root=tmp_path)
    assert seen_params[-1].get("order") == "updated_desc"
    assert seen_params[-1].get("view") == "summary"
