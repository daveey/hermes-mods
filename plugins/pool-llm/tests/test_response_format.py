"""Structured chat formats survive legacy, routed and tool translation to SDK wires."""
import copy
import json
from contextlib import contextmanager
from types import SimpleNamespace as NS

import pytest
from _load import load

pl = load("pool_llm")
SCHEMA = {"type": "object", "properties": {"verdict": {"type": "string", "enum": ["approve"]}},
          "required": ["verdict"], "additionalProperties": False}
FORMATS = [{"type": "json_object"}, {"type": "json_schema", "json_schema": {
    "name": "review", "description": "Review verdict", "strict": True, "schema": SCHEMA}}]


@pytest.fixture
def wire(monkeypatch, isolated_home):
    seen = []
    entry = NS(id="fixture", label="fixture")
    pool = NS(entries=lambda: [entry], select=lambda **kw: entry)
    monkeypatch.setattr(pl, "load_pool", lambda provider: pool)
    monkeypatch.setattr(pl, "resolve_model", lambda provider, model=None, tier=None: model or "gpt-test")
    monkeypatch.setattr(pl, "_pacing_entry_for", lambda provider: None)
    monkeypatch.setattr(pl.r2, "read_pacing_snapshot", lambda **kw: {})

    def anthropic(**kwargs):
        seen.append(("anthropic", kwargs))
        return NS(model_dump=lambda **kw: {"content": [{"type": "text", "text": '{"verdict":"approve"}'}],
                  "stop_reason": "end_turn", "usage": {"input_tokens": 2, "output_tokens": 3}})

    @contextmanager
    def codex(**kwargs):
        seen.append(("openai-codex", kwargs))
        yield NS(get_final_response=lambda: {"status": "completed", "output": [{"type": "message",
                 "content": [{"type": "output_text", "text": '{"verdict":"approve"}'}]}]})

    def gemini(**kwargs):
        seen.append(("gemini", kwargs))
        return {"choices": [{"message": {"role": "assistant", "content": '{"verdict":"approve"}'},
                             "finish_reason": "stop"}], "usage": {"prompt_tokens": 2, "completion_tokens": 3}}

    monkeypatch.setattr(pl, "anthropic_client", lambda e: NS(messages=NS(create=anthropic)))
    monkeypatch.setattr(pl, "codex_client", lambda e: NS(responses=NS(stream=codex)))
    monkeypatch.setattr(pl, "gemini_client", lambda e: NS(chat=NS(completions=NS(create=gemini))))
    return seen


def instructions(provider, body):
    if provider == "anthropic":
        assert body["system"][0]["text"] == pl.CC_PREFIX
        return "\n\n".join(block["text"] for block in body["system"][1:])
    if provider == "openai-codex":
        return body["instructions"]
    return "\n\n".join(m["content"] for m in body["messages"] if m["role"] == "system")


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("provider,model", [("anthropic", "claude-test"), ("openai-codex", "gpt-test"),
                                           ("gemini", "gemini-test")])
@pytest.mark.parametrize("routed", [False, True])
def test_format_reaches_sdk(wire, monkeypatch, fmt, provider, model, routed):
    if routed or provider == "gemini":
        def run(**kwargs):
            route = {}
            reply, _ = kwargs["invoke"](NS(provider=provider, model=model), route)
            return reply, route
        monkeypatch.setattr(pl, "_run_routed", run)
    body = {"model": "class:standard" if routed else model,
            "messages": [{"role": "system", "content": "Original system"},
                         {"role": "developer", "content": "Original developer"},
                         {"role": "user", "content": "Review this"}], "response_format": fmt}
    before = copy.deepcopy(body)
    reply = pl._chat_completions(body, {})
    assert json.loads(reply["choices"][0]["message"]["content"]) == {"verdict": "approve"}
    assert len(wire) == 1
    actual_provider, sent = wire[0]
    assert actual_provider == provider
    prompt = instructions(provider, sent)
    assert "Original system\n\nOriginal developer" in prompt
    assert "JSON" in prompt and "markdown" in prompt
    if fmt["type"] == "json_schema":
        assert json.dumps(SCHEMA, sort_keys=True, separators=(",", ":"), ensure_ascii=False) in prompt
    else:
        assert "object" in prompt
    if provider == "gemini":
        assert sent["response_format"] == fmt
    else:
        assert "response_format" not in sent  # subscription wires use deterministic instructions
    assert body == before


@pytest.mark.parametrize("fmt", FORMATS)
def test_anthropic_tool_chat_preserves_format(wire, fmt):
    body = {"model": "claude-test", "messages": [{"role": "user", "content": "Review"}],
            "tools": [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}],
            "response_format": fmt}
    before = copy.deepcopy(body)
    pl._chat_completions(body, {})
    provider, sent = wire[0]
    assert "JSON" in instructions(provider, sent)
    assert sent["tools"][0]["name"] == "mcp__lookup"
    assert body == before


@pytest.mark.parametrize("fmt", [None, {"type": "text"}])
def test_no_json_constraint_for_text_or_null(wire, fmt):
    pl._chat_completions({"model": "claude-test", "messages": [{"role": "user", "content": "Hi"}],
                          "response_format": fmt}, {})
    assert wire[0][1]["system"] == [{"type": "text", "text": pl.CC_PREFIX}]


@pytest.mark.parametrize("fmt", ["json", {}, {"type": "other"}, {"type": "json_schema"},
    {"type": "json_schema", "json_schema": {}},
    {"type": "json_schema", "json_schema": {"schema": "not a schema"}}])
def test_invalid_format_rejected_before_provider(wire, fmt):
    with pytest.raises(ValueError, match="response_format"):
        pl._chat_completions({"model": "claude-test", "messages": [{"role": "user", "content": "Hi"}],
                              "response_format": fmt}, {})
    assert not wire


@pytest.mark.parametrize("provider,model", [("anthropic", "claude-test"), ("openai-codex", "gpt-test"),
                                           ("gemini", "gemini-test")])
@pytest.mark.parametrize("fmt", FORMATS + [{"type": "unsupported"}])
def test_real_http_format_boundary(wire, monkeypatch, provider, model, fmt):
    from test_router_v2_failover_and_reroute import _serve_bg, _http_req

    def run(**kwargs):
        route = {}
        reply, _ = kwargs["invoke"](NS(provider=provider, model=model), route)
        return reply, route

    monkeypatch.setattr(pl, "_run_routed", run)
    server, token = _serve_bg(pl, 0, monkeypatch)
    try:
        status, _, reply = _http_req(server.server_port, token, "/v1/chat/completions", {
            "model": model, "messages": [{"role": "user", "content": "Review"}], "response_format": fmt})
        assert isinstance(reply, dict)
        if fmt["type"] == "unsupported":
            assert status == 400 and "response_format" in reply["error"]["message"]
            assert not wire
        else:
            assert status == 200
            assert json.loads(reply["choices"][0]["message"]["content"]) == {"verdict": "approve"}
            assert "JSON" in instructions(*wire[0])
    finally:
        server.shutdown()
        server.server_close()
