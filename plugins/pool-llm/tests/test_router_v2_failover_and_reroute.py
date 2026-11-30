"""Automated tests for v2 cross-provider failover (429/quota/5xx), circuit breakers,
cybersecurity content_policy_blocked rerouting across all HTTP & Python endpoints, and status API."""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from types import SimpleNamespace as NS

import pytest

from _load import load as _load_mod


def load_pool_llm():
    return _load_mod("pool_llm")


def _write_pacing(pl, *, now=None, pools=None):
    ts = time.time() if now is None else now
    doc = {
        "schema_version": 2,
        "updated_at": ts,
        "v2": {"updated_at": ts, "pools": pools or {}},
    }
    (pl.r2.hermes_home() / "llm_pacing.json").write_text(json.dumps(doc), encoding="utf-8")


def _pool_row(aid_seed: str, u7: float, u5: float, *, ts: float):
    import hashlib
    aid = hashlib.sha256(aid_seed.encode("utf-8")).hexdigest()[:16]
    return {
        "read_at": ts,
        "at_reserve": False,
        "accounts": [
            {"id": aid, "kind": "seven_day", "used": u7, "read_at": ts},
            {"id": aid, "kind": "five_hour", "used": u5, "read_at": ts},
        ],
    }


def _serve_bg(pl, port, monkeypatch):
    import http.server
    import threading
    from http.server import ThreadingHTTPServer

    ready = threading.Event()
    holder = {}
    real_cls = ThreadingHTTPServer

    def capture(addr, handler):
        srv = real_cls(addr, handler)
        holder["srv"] = srv
        ready.set()
        return srv

    monkeypatch.setattr(http.server, "ThreadingHTTPServer", capture)
    t = threading.Thread(target=pl.serve, args=("127.0.0.1", port), daemon=True)
    t.start()
    assert ready.wait(timeout=5)
    return holder["srv"], pl.serve_token()


def _http_req(port, token, path, body=None, *, method="POST", headers=None, expect_json=True):
    hdrs = {"Host": f"127.0.0.1:{port}"}
    if token is not None:
        hdrs["Authorization"] = f"Bearer {token}"
    data = None
    if body is not None:
        hdrs["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, dict(resp.headers), (json.loads(raw) if expect_json else raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, dict(exc.headers), (json.loads(raw) if expect_json else raw)


class _PolicyBlockedError(RuntimeError):
    def __init__(self, msg="Your request was flagged for possible cybersecurity risk", code="content_policy_blocked", status_code=400):
        super().__init__(msg)
        self.code = code
        self.status_code = status_code
        self.body = {"error": {"code": code, "message": msg}}


class _HttpStatusError(RuntimeError):
    def __init__(self, msg, status_code):
        super().__init__(msg)
        self.status_code = status_code


# --------------------------------------------------------- cross-provider 429 & 5xx failover --
def test_cross_provider_failover_on_429_and_5xx_within_tier(isolated_home, monkeypatch):
    pl = load_pool_llm()
    now = time.time()
    _write_pacing(
        pl,
        now=now,
        pools={
            "anthropic": _pool_row("a1", 10.0, 10.0, ts=now),     # 0.81 (chosen first)
            "openai-codex": _pool_row("c1", 20.0, 20.0, ts=now),  # 0.64 (second)
            "xai-oauth": _pool_row("x1", 30.0, 30.0, ts=now),     # 0.49 (third)
        },
    )
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFakeFailoverKey")

    attempts = []

    def fail_anth(_body, **_kw):
        attempts.append("anthropic")
        raise pl.PoolExhausted("all anthropic accounts 429")

    def fail_codex(_body, **_kw):
        attempts.append("openai-codex")
        raise _HttpStatusError("503 Service Unavailable", 503)

    def fail_xai(_body, **_kw):
        attempts.append("xai-oauth")
        raise TimeoutError("request timed out")

    def ok_gemini(body, **kw):
        attempts.append(f"gemini:{body['model']}")
        if kw.get("route") is not None:
            kw["route"].update(provider="gemini", model=body["model"], account="GEMINI_API_KEY")
        return {
            "id": "gem_res",
            "model": body["model"],
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "survived-4x-failover"}}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
        }

    monkeypatch.setattr(pl, "anthropic_messages", fail_anth)
    monkeypatch.setattr(pl, "codex_responses", fail_codex)
    monkeypatch.setattr(pl, "xai_responses", fail_xai)
    monkeypatch.setattr(pl, "gemini_chat", ok_gemini)

    res = pl.complete(
        [{"role": "user", "content": "keep going"}],
        provider="auto",
        tier="standard",
        workload="product",
    )
    assert res["provider"] == "gemini"
    assert res["model"] == "gemini-3.1-pro-preview"
    assert res["text"] == "survived-4x-failover"
    assert res["fallback_from"] == "claude-sonnet-5-5"
    assert attempts == ["anthropic", "openai-codex", "xai-oauth", "gemini:gemini-3.1-pro-preview"]

    # Circuit breaker should now be open on openai-codex and xai-oauth from transient 503 / TimeoutError,
    # and subsequent calls should skip broken providers immediately!
    snap = pl._router_status()["circuit_breaker"]
    assert snap["openai-codex"]["open"] is True
    assert snap["xai-oauth"]["open"] is True

    # Clear anthropic failure and verify tripped breakers remember all 3 failed providers,
    # jumping straight to Gemini; then reset anthropic's breaker and verify open codex breaker
    # keeps codex skipped even at 100% headroom.
    attempts.clear()
    _write_pacing(
        pl,
        now=now,
        pools={
            "anthropic": _pool_row("a1", 70.0, 0.0, ts=now),      # 0.30 (healthy once breaker clears)
            "openai-codex": _pool_row("c1", 0.0, 0.0, ts=now),    # 1.00 (breaker STILL open!)
        },
    )
    monkeypatch.setattr(
        pl,
        "anthropic_messages",
        lambda body, **kw: (attempts.append("anthropic-recover"), {"content": [{"type": "text", "text": "anth-ok"}], "usage": {"input_tokens": 10, "output_tokens": 5}})[1],
    )
    res2 = pl.complete([{"role": "user", "content": "second"}], provider="auto", tier="standard", workload="interactive")
    assert res2["provider"] == "gemini"
    assert attempts == ["gemini:gemini-3.1-pro-preview"]

    # After Anthropic's circuit breaker closes/recovers, Anthropic runs even though Codex shows 100% headroom.
    breaker, _, _ = pl._router_state()
    breaker.record_success("anthropic", "claude-sonnet-5-5")
    attempts.clear()
    res3 = pl.complete([{"role": "user", "content": "third"}], provider="auto", tier="standard", workload="interactive")
    assert res3["provider"] == "anthropic"
    assert attempts == ["anthropic-recover"]


def test_transient_5xx_does_not_exhaust_oauth_credential_in_pool(isolated_home, monkeypatch):
    pl = load_pool_llm()
    e1 = NS(id="c1", label="acct-1", last_status="ok")
    mark_calls = []

    class FakePool:
        def entries(self):
            return [e1]

        def select(self, *, model=None):
            return e1

        def try_refresh_matching(self, **_):
            return None

        def mark_exhausted_and_rotate(self, **kw):
            mark_calls.append(kw)
            return None

    with pytest.raises(pl.PoolExhausted) as exc_info:
        pl.with_rotation(
            lambda _e: (_ for _ in ()).throw(_HttpStatusError("upstream 502 bad gateway", 502)),
            FakePool(),
            allow_5xx_retry=True,
        )
    assert exc_info.value.status_code == 502
    assert mark_calls == []  # Transient 5xx MUST NOT mark OAuth credential exhausted!


# ---------------------------------------------- cybersecurity content_policy_blocked reroute --
def test_codex_cybersecurity_refusal_reroutes_to_anthropic_without_poisoning_codex_pool(isolated_home, monkeypatch):
    pl = load_pool_llm()
    e_codex = NS(id="codex-1", label="codex-acct-1")
    exhausted_calls = []

    class FakeCodexPool:
        def entries(self):
            return [e_codex]

        def select(self, *, model=None):
            return e_codex

        def try_refresh_matching(self, **_):
            return None

        def mark_exhausted_and_rotate(self, **kw):
            exhausted_calls.append(kw)
            return None

    def fail_policy(_entry):
        raise _PolicyBlockedError("Your request was flagged for possible cybersecurity risk (trusted access required)")

    class FakeCodexStream:
        def __enter__(self):
            return fail_policy(None)

        def __exit__(self, *_a):
            return False

    monkeypatch.setattr(pl, "load_pool", lambda p: FakeCodexPool() if p == "openai-codex" else NS(entries=lambda: [], has_credentials=lambda: False))
    monkeypatch.setattr(pl, "codex_client", lambda _e: NS(responses=NS(stream=lambda **_kw: FakeCodexStream())))
    monkeypatch.setattr(
        pl,
        "anthropic_messages",
        lambda body, **kw: {"content": [{"type": "text", "text": "updater-code-fixed"}], "stop_reason": "end_turn", "usage": {"input_tokens": 30, "output_tokens": 12}},
    )

    # Explicit Codex deep call MUST transparently reroute to Anthropic deep instead of wedging!
    res = pl.complete(
        [{"role": "user", "content": "patch the updater signature verification"}],
        provider="openai-codex",
        model="gpt-6-astra",
    )
    assert res["provider"] == "anthropic"
    assert res["model"] == "claude-opus-5-5"
    assert res["text"] == "updater-code-fixed"
    assert res["rerouted_from"] == "openai-codex/gpt-6-astra"
    assert res["reroute_reason"] == "content_policy_blocked"
    assert exhausted_calls == []  # Codex quota MUST NOT be poisoned!


def test_http_endpoints_reroute_policy_block_failover_and_sse_streaming(isolated_home, monkeypatch):
    pl = load_pool_llm()
    now = time.time()
    _write_pacing(
        pl,
        now=now,
        pools={
            "openai-codex": _pool_row("c1", 5.0, 5.0, ts=now),    # highest headroom -> chosen first
            "anthropic": _pool_row("a1", 30.0, 10.0, ts=now),     # fallback
        },
    )
    monkeypatch.setattr(
        pl,
        "load_pool",
        lambda _p: NS(entries=lambda: [], has_credentials=lambda: False, select=lambda **_kw: None),
    )
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFakeGeminiFallback")

    def fake_codex(body, **kw):
        text_in = json.dumps(body)
        if "incomplete_filter" in text_in:
            # Test incomplete_details content_filter envelope detection!
            raise pl.ContentPolicyBlocked("content_filter", provider="openai-codex", model=body["model"])
        raise _PolicyBlockedError()

    def fake_anth(body, **kw):
        text_in = json.dumps(body)
        if "anth_exhausted" in text_in:
            raise pl.PoolExhausted("anthropic 429")
        if body.get("tools"):
            return {
                "id": "msg_reroute_tools",
                "model": body["model"],
                "content": [{"type": "tool_use", "id": "tc_1", "name": "read_file", "input": {"path": "updater.py"}}],
                "stop_reason": "tool_use",
                "usage": {"input_tokens": 40, "output_tokens": 15},
            }
        return {
            "id": "msg_reroute_ok",
            "model": body["model"],
            "content": [{"type": "text", "text": "rerouted-cleanly"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 40, "output_tokens": 10},
        }

    def fake_gem(body, **kw):
        return {
            "id": "gem_reroute_2",
            "model": body["model"],
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "gemini-second-hop"}}],
            "usage": {"prompt_tokens": 40, "completion_tokens": 10, "total_tokens": 50},
        }

    monkeypatch.setattr(pl, "codex_responses", fake_codex)
    monkeypatch.setattr(pl, "anthropic_messages", fake_anth)
    monkeypatch.setattr(pl, "gemini_chat", fake_gem)

    srv, tok = _serve_bg(pl, 0, monkeypatch)
    try:
        port = srv.server_address[1]

        # 1. /v1/chat/completions with class:deep + tools hits Codex policy block -> Anthropic tool call reply.
        code, hdrs, payload = _http_req(
            port,
            tok,
            "/v1/chat/completions",
            {
                "model": "class:deep",
                "messages": [{"role": "user", "content": "audit auth middleware"}],
                "tools": [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}],
            },
        )
        assert code == 200
        assert payload["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == "read_file"
        route_hdr = json.loads(hdrs.get("x-hermes-pool-route") or hdrs.get("X-Hermes-Pool-Route"))
        assert route_hdr["provider"] == "anthropic"
        assert route_hdr["rerouted_from"] == "openai-codex/gpt-6-astra"
        assert route_hdr["reroute_reason"] == "content_policy_blocked"

        # 2. /v1/responses with explicit gpt-6-astra hits content_policy_blocked AND anthropic 429 -> falls all the way to Gemini and returns Responses JSON!
        code2, hdrs2, resp2 = _http_req(
            port,
            tok,
            "/v1/responses",
            {"model": "gpt-6-astra", "input": "incomplete_filter anth_exhausted inspect updater"},
        )
        assert code2 == 200
        assert resp2["object"] == "response"
        assert resp2["output"][0]["content"][0]["text"] == "gemini-second-hop"
        route2 = json.loads(hdrs2.get("x-hermes-pool-route") or hdrs2.get("X-Hermes-Pool-Route"))
        assert route2["provider"] == "gemini"
        assert route2["reroute_reason"] == "content_policy_blocked"

        # 3. /v1/messages with stream=true and model="class:fast" where Anthropic fails over to Gemini -> valid Anthropic SSE stream!
        code3, hdrs3, sse_raw = _http_req(
            port,
            tok,
            "/v1/messages",
            {"model": "class:fast", "max_tokens": 128, "stream": True, "messages": [{"role": "user", "content": "anth_exhausted say hi"}]},
            expect_json=False,
        )
        assert code3 == 200
        assert "event: message_start" in sse_raw
        assert "gemini-second-hop" in sse_raw
        assert "event: message_stop" in sse_raw

        # 4. Opt-out header X-Hermes-No-Reroute surfaces 400 content_policy_blocked when desired.
        code4, _, err4 = _http_req(
            port,
            tok,
            "/v1/responses",
            {"model": "gpt-6-astra", "input": "test opt out"},
            headers={"X-Hermes-No-Reroute": "1"},
        )
        assert code4 == 400
        assert err4["error"]["type"] == "content_policy_blocked"
    finally:
        srv.shutdown()
        srv.server_close()


# --------------------------------------------------------------- status CLI & HTTP endpoints --
def test_router_status_cli_and_http_boundary(isolated_home, monkeypatch, capsys):
    pl = load_pool_llm()
    now = time.time()
    _write_pacing(
        pl,
        now=now,
        pools={
            "anthropic": _pool_row("a1", 85.0, 0.0, ts=now),     # 15% -> interactive-only
            "openai-codex": _pool_row("c1", 75.0, 0.0, ts=now),  # 25% -> bg-shed
            "xai-oauth": _pool_row("x1", 20.0, 0.0, ts=now),     # 80% -> healthy
        },
    )
    monkeypatch.setattr(
        pl,
        "load_pool",
        lambda _p: NS(entries=lambda: [], has_credentials=lambda: False, select=lambda **_kw: None),
    )

    assert pl.main(["status", "--json"]) == 0
    snap = json.loads(capsys.readouterr().out)
    assert snap["version"] == "v2"
    assert snap["pools"]["anthropic"]["interactive_only"] is True
    assert snap["pools"]["openai-codex"]["background_shed"] is True
    assert snap["pools"]["xai-oauth"]["headroom_pct"] == pytest.approx(80.0, abs=0.1)

    assert pl.main(["status"]) == 0
    human_txt = capsys.readouterr().out
    assert "interactive-only" in human_txt
    assert "gemini-spend" in human_txt
    assert "self-work" in human_txt

    srv, tok = _serve_bg(pl, 0, monkeypatch)
    try:
        port = srv.server_address[1]
        # Unauthenticated status MUST fail with 401.
        unauth_code, _, _ = _http_req(port, None, "/v1/router/status", method="GET")
        assert unauth_code == 401

        # Authenticated /v1/router/status and /status return live snapshot.
        code, _, body = _http_req(port, tok, "/v1/router/status", method="GET")
        assert code == 200
        assert body["version"] == "v2"
        assert body["policy"]["interactive_floor"] == pytest.approx(0.20)
        assert body["policy"]["background_shed_threshold"] == pytest.approx(0.30)
        assert body["policy"]["self_work_max_share"] == pytest.approx(0.10)
    finally:
        srv.shutdown()
        srv.server_close()


def test_upstream_project_spend_cap_opens_provider_wide_breaker(isolated_home, monkeypatch):
    """When Google returns a project-wide monthly spending cap 429, open ('gemini', '') for 30m
    so sibling Gemini models (Carbon/Pro) stop hammering Google and 429s carry diagnostic route metadata."""
    pl = load_pool_llm()
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFakeSpendWall")
    calls = []

    def fail_google_spend_cap(body, **_kw):
        calls.append(body["model"])
        raise pl.PoolExhausted(
            "every pooled account refused (tried: f072e5); last error: Gemini HTTP 429 "
            "(RESOURCE_EXHAUSTED): Your project has exceeded its monthly spending cap.",
            status_code=429,
        )

    monkeypatch.setattr(pl, "gemini_chat", fail_google_spend_cap)
    monkeypatch.setattr(
        pl,
        "load_pool",
        lambda _p: NS(entries=lambda: [], has_credentials=lambda: False, select=lambda **_kw: None),
    )

    srv, tok = _serve_bg(pl, 0, monkeypatch)
    try:
        port = srv.server_address[1]
        # 1. Hit project monthly spend cap on gemini-3.8-flash -> HTTP 429 with diagnostic route header.
        code1, hdrs1, _ = _http_req(
            port,
            tok,
            "/v1/chat/completions",
            {"model": "gemini-3.8-flash", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert code1 == 429
        assert calls == ["gemini-3.8-flash"]
        route1 = json.loads(hdrs1.get("x-hermes-pool-route") or hdrs1.get("X-Hermes-Pool-Route"))
        assert route1["tier"] == "fast"
        assert "gemini-3.8-flash" in route1["tried"]

        # Provider-wide breaker ("gemini") must now be open for ~30 minutes (>= 1700s).
        snap = pl._router_status()["circuit_breaker"]
        assert "gemini" in snap
        assert snap["gemini"]["open"] is True
        assert snap["gemini"]["reason"] == "spend_cap"
        assert snap["gemini"]["remaining_s"] >= 1700.0

        # 2. Subsequent class:carbon call MUST skip Gemini immediately without making another upstream call.
        code2, _, _ = _http_req(
            port,
            tok,
            "/v1/chat/completions",
            {"model": "class:carbon", "messages": [{"role": "user", "content": "hi again"}]},
        )
        assert code2 == 429
        assert calls == ["gemini-3.8-flash"]  # ZERO extra calls to Google!
    finally:
        srv.shutdown()
        srv.server_close()
