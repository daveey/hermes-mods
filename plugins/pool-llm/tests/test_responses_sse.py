"""Tests for OpenAI /v1/responses SSE streaming through pool-llm router_v2."""
import json
import sys
from pathlib import Path
from unittest import mock

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[1]
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import pool_llm  # noqa: E402


def _parse_sse(raw: bytes) -> list[tuple[str, dict]]:
    events = []
    for block in raw.decode("utf-8").strip().split("\n\n"):
        if not block.strip():
            continue
        ev_name = None
        data = None
        for line in block.splitlines():
            if line.startswith("event: "):
                ev_name = line[len("event: "):]
            elif line.startswith("data: "):
                data = json.loads(line[len("data: "):])
        assert ev_name is not None and data is not None, f"Malformed SSE block: {block!r}"
        events.append((ev_name, data))
    return events


def test_responses_to_sse_events_emits_text_and_function_call_sequence():
    resp = {
        "id": "resp_123",
        "object": "response",
        "model": "gpt-6-astra",
        "status": "completed",
        "output": [
            {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "Hello world", "annotations": []}],
            },
            {
                "id": "fc_1",
                "type": "function_call",
                "call_id": "call_1",
                "name": "shell",
                "arguments": '{"cmd":"ls"}',
                "status": "completed",
            },
        ],
        "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
    }
    events = pool_llm._responses_to_sse_events(resp)
    types = [e["type"] for e in events]
    assert types[0] == "response.created"
    assert types[1] == "response.in_progress"
    assert "response.output_text.delta" in types
    assert "response.function_call_arguments.delta" in types
    assert types[-1] == "response.completed"
    # Monotonic sequence numbers
    assert [e["sequence_number"] for e in events] == list(range(len(events)))
    text_delta = next(e for e in events if e["type"] == "response.output_text.delta")
    assert text_delta["delta"] == "Hello world"
    fc_delta = next(e for e in events if e["type"] == "response.function_call_arguments.delta")
    assert fc_delta["delta"] == '{"cmd":"ls"}'
    assert events[-1]["response"]["id"] == "resp_123"


@pytest.mark.parametrize("status,terminal", [
    ("completed", "response.completed"), ("incomplete", "response.incomplete"),
    ("failed", "response.failed"), ("unknown", "response.failed"),
    (None, "response.failed"), ("in_progress", "response.failed"),
])
@pytest.mark.parametrize("output", [[], [{"type": "message", "role": "assistant",
    "content": [{"type": "output_text", "text": '{"issues":[]}'}]}]])
def test_terminal_status_is_not_promoted(status, terminal, output):
    response = {"id": "resp_synthetic", "object": "response", "status": status,
                "output": output, "incomplete_details": {"reason": "max_output_tokens"}}
    events = pool_llm._responses_to_sse_events(response)
    assert events[-1]["type"] == terminal
    assert events[-1]["response"]["status"] == terminal.removeprefix("response.")
    assert events[-1]["response"]["incomplete_details"] == response["incomplete_details"]
    assert [e["sequence_number"] for e in events] == list(range(len(events)))
    assert response["status"] == status  # caller object is not mutated
    if terminal == "response.failed":
        assert events[-1]["response"]["error"]


@pytest.mark.parametrize("finish,status,reason", [
    ("stop", "completed", None), ("tool_calls", "completed", None),
    ("length", "incomplete", "max_output_tokens"),
    ("content_filter", "incomplete", "content_filter"),
    ("failed", "failed", None), ("unknown", "failed", None), (None, "failed", None),
])
def test_chat_finish_reason_translation(finish, status, reason):
    reply = {"choices": [{"finish_reason": finish, "message": {"content": '{"issues":[]}'}}]}
    response = pool_llm._chat_reply_to_responses(reply, "auto")
    assert response["status"] == status
    if reason:
        assert response["incomplete_details"] == {"reason": reason}
    if status == "failed":
        assert response["error"]


@pytest.mark.parametrize("stop,status", [("end_turn", "completed"),
    ("stop_sequence", "completed"), ("tool_use", "completed"),
    ("max_tokens", "incomplete"), ("refusal", "incomplete"),
    ("pause_turn", "failed"), ("unknown", "failed"), (None, "failed")])
def test_anthropic_stop_reason_survives_responses_translation(stop, status):
    chat = pool_llm._anthropic_tool_chat_reply({"stop_reason": stop,
        "content": [{"type": "text", "text": '{"issues":[]}'}]}, "auto")
    response = pool_llm._chat_reply_to_responses(chat, "auto")
    assert response["status"] == status
    assert pool_llm._responses_to_sse_events(response)[-1]["type"] == "response." + status


def test_available_incomplete_details_and_failure_are_preserved():
    details = {"reason": "max_output_tokens", "extra": "synthetic"}
    response = pool_llm._chat_reply_to_responses({"incomplete_details": details,
        "choices": [{"finish_reason": "length", "message": {}}]}, "auto")
    assert response["incomplete_details"] == details
    error = {"code": "server_error", "message": "Synthetic failure"}
    events = pool_llm._responses_to_sse_events({"status": "failed", "error": error, "output": []})
    assert events[-1]["response"]["error"] == error


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("empty_output", [True, False])
@pytest.mark.parametrize("status,terminal", [("completed", "response.completed"),
    ("incomplete", "response.incomplete"), ("failed", "response.failed"),
    ("unknown", "response.failed"), (None, "response.failed")])
def test_http_responses_terminal_and_route_header(monkeypatch, tmp_path, status, terminal, stream, empty_output):
    import http.client
    import http.server
    import threading

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    ready = threading.Event()
    servers = []
    orig_srv = http.server.ThreadingHTTPServer

    def factory(address, handler):
        srv = orig_srv(("127.0.0.1", 0), handler)
        servers.append(srv)
        ready.set()
        return srv

    monkeypatch.setattr(http.server, "ThreadingHTTPServer", factory)

    fake_resp = {
        "id": "resp_stream_1",
        "object": "response",
        "model": "claude-opus-4-6",
        "status": status,
        "output": [
            {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "OK", "annotations": []}],
            }
        ],
        "usage": {"input_tokens": 8, "output_tokens": 2, "total_tokens": 10},
    }

    if empty_output:
        fake_resp["output"] = []
    if status == "incomplete":
        fake_resp["incomplete_details"] = {"reason": "max_output_tokens"}

    def fake_routed(body, route, *, headers=None):
        assert not body.get("stream")
        route.update(provider="anthropic", model="claude-opus-4-6", tier="standard")
        return fake_resp

    monkeypatch.setattr(pool_llm, "_responses_routed", fake_routed)
    t = threading.Thread(target=pool_llm.serve, daemon=True)
    t.start()
    assert ready.wait(5)
    try:
        port = servers[0].server_port
        token = (tmp_path / "pool-llm" / "serve.token").read_text().strip()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request(
            "POST",
            "/v1/responses",
            body=json.dumps({"model": "auto", "input": "Say OK", "stream": stream}),
            headers={"content-type": "application/json", "authorization": f"Bearer {token}"},
        )
        r = conn.getresponse()
        raw = r.read()
        headers = {k.lower(): v for k, v in r.getheaders()}
        assert r.status == 200
        route = json.loads(headers["x-hermes-pool-route"])
        assert route["provider"] == "anthropic"
        if stream:
            assert headers["content-type"].startswith("text/event-stream")
            parsed = _parse_sse(raw)
            assert parsed[0][0] == "response.created"
            assert parsed[-1][0] == terminal
            result = parsed[-1][1]["response"]
            assert any(name == "response.output_text.delta" and d["delta"] == "OK"
                       for name, d in parsed) == (not empty_output)
        else:
            result = json.loads(raw)
        assert result["status"] == terminal.removeprefix("response.")
        if status == "incomplete":
            assert result["incomplete_details"] == {"reason": "max_output_tokens"}
    finally:
        servers[0].shutdown()
        servers[0].server_close()
