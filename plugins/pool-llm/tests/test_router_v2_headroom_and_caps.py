"""Automated tests for v2 router dynamic headroom, floors/shedding, 4-tier enforcement,
<=10% self-work daily token ceiling, and pre-call Gemini daily/monthly USD spend caps."""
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
        "v2": {
            "updated_at": ts,
            "pools": pools or {},
        },
    }
    (pl.r2.hermes_home() / "llm_pacing.json").write_text(json.dumps(doc), encoding="utf-8")


def _pool_row(accounts: list[tuple[str, float, float]], *, ts: float, at_reserve: bool = False):
    rows = []
    for label, u7, u5 in accounts:
        aid = label
        if len(aid) != 16:
            import hashlib
            aid = hashlib.sha256(label.encode("utf-8")).hexdigest()[:16]
        rows.append({"id": aid, "kind": "seven_day", "used": u7, "read_at": ts})
        rows.append({"id": aid, "kind": "five_hour", "used": u5, "read_at": ts})
    return {"read_at": ts, "at_reserve": at_reserve, "accounts": rows}


def _install_managed_cfg(monkeypatch, *, routes):
    cfg_doc = {"model_routing": {"routes": routes}}
    mod_routing = NS(
        eligible_routes=lambda policy, level: [
            r for r in (policy.get("routes") or {}).get(level, [])
            if r.get("eligible") is not False and r.get("funding_verified") is not False
        ]
    )
    mod_managed = NS(managed_config=lambda: cfg_doc)
    monkeypatch.setitem(sys.modules, "agent.model_routing", mod_routing)
    monkeypatch.setitem(sys.modules, "agent.model_routing_managed", mod_managed)


def _serve_bg(pl, port, monkeypatch):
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

    import http.server
    monkeypatch.setattr(http.server, "ThreadingHTTPServer", capture)
    t = threading.Thread(target=pl.serve, args=("127.0.0.1", port), daemon=True)
    t.start()
    assert ready.wait(timeout=5)
    return holder["srv"], pl.serve_token()


def _http_json(port, token, path, body=None, *, method="POST", headers=None):
    hdrs = {
        "Authorization": f"Bearer {token}",
        "Host": f"127.0.0.1:{port}",
    }
    data = None
    if body is not None:
        hdrs["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, dict(resp.headers), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), json.loads(exc.read().decode("utf-8"))


# ----------------------------------------------------------------- dynamic headroom scoring --
def test_dynamic_headroom_ignores_static_weight_97(isolated_home, monkeypatch):
    pl = load_pool_llm()
    now = time.time()

    # Deliberately configure the broken static weight=97 hack in model_routing.
    _install_managed_cfg(
        monkeypatch,
        routes={
            "standard": [
                {"provider": "openai-codex", "model": "gpt-6.1-sol", "billing": "subscription", "weight": 97},
                {"provider": "anthropic", "model": "claude-sonnet-5-5", "billing": "subscription", "weight": 1},
                {"provider": "xai-oauth", "model": "grok-4.6", "billing": "subscription", "weight": 1},
            ]
        },
    )

    # First snapshot: Anthropic has much higher headroom (80%) than Codex (25%).
    _write_pacing(
        pl,
        now=now,
        pools={
            "anthropic": _pool_row([("a1", 0.0, 20.0)], ts=now),      # (1-0)*(1-0.2)=0.80
            "openai-codex": _pool_row([("c1", 50.0, 50.0)], ts=now),  # (0.5)*(0.5)=0.25
            "xai-oauth": _pool_row([("x1", 90.0, 90.0)], ts=now),     # 0.01 (below 20% floor anyway)
        },
    )

    calls = []
    monkeypatch.setattr(
        pl,
        "anthropic_messages",
        lambda body, **kw: (calls.append(("anthropic", body["model"])), {"content": [{"type": "text", "text": "from-claude"}], "usage": {"input_tokens": 10, "output_tokens": 5}})[1],
    )
    monkeypatch.setattr(
        pl,
        "codex_responses",
        lambda body, **kw: (calls.append(("codex", body["model"])), {"output": [{"type": "message", "content": [{"type": "output_text", "text": "from-codex"}]}], "usage": {"input_tokens": 10, "output_tokens": 5}})[1],
    )

    res1 = pl.complete([{"role": "user", "content": "hi"}], provider="auto", tier="standard")
    assert res1["provider"] == "anthropic"
    assert res1["model"] == "claude-sonnet-5-5"
    assert calls[-1] == ("anthropic", "claude-sonnet-5-5")

    # Flip live headroom: Codex rises to 72% ((1-0.2)*(1-0.1)=0.72), Anthropic drops to 24%.
    _write_pacing(
        pl,
        now=now,
        pools={
            "anthropic": _pool_row([("a1", 60.0, 40.0)], ts=now),      # 0.4 * 0.6 = 0.24
            "openai-codex": _pool_row([("c1", 20.0, 10.0)], ts=now),  # 0.8 * 0.9 = 0.72
        },
    )
    res2 = pl.complete([{"role": "user", "content": "hi"}], provider="auto", tier="standard")
    assert res2["provider"] == "openai-codex"
    assert res2["model"] == "gpt-6.1-sol"
    assert calls[-1] == ("codex", "gpt-6.1-sol")


def test_account_selection_prefers_account_with_headroom_over_saturated_first_choice(isolated_home, monkeypatch):
    pl = load_pool_llm()
    now = time.time()
    _write_pacing(
        pl,
        now=now,
        pools={
            "anthropic": _pool_row([("acct-saturated", 100.0, 100.0), ("acct-fresh", 10.0, 10.0)], ts=now),
        },
    )
    e_sat = NS(id="id-sat", label="acct-saturated", priority=0, last_status="ok")
    e_fresh = NS(id="id-fresh", label="acct-fresh", priority=1, last_status="ok")

    class FakePool:
        def entries(self):
            return [e_sat, e_fresh]

        def select(self, *, model=None):
            return e_sat

        def try_refresh_matching(self, **_):
            return None

    picked = []
    monkeypatch.setattr(pl, "load_pool", lambda _p: FakePool())
    monkeypatch.setattr(
        pl,
        "anthropic_client",
        lambda entry: (
            picked.append(entry.label),
            NS(messages=NS(create=lambda **_kw: NS(model_dump=lambda **_md: {"content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn"}))),
        )[1],
    )
    res = pl.anthropic_messages({"model": "claude-sonnet-5-5", "messages": [{"role": "user", "content": "hi"}]})
    assert picked == ["acct-fresh"]
    assert res["content"][0]["text"] == "ok"


def test_legacy_samples_and_stale_pacing_handling(isolated_home):
    pl = load_pool_llm()
    r2 = pl.r2
    home = r2.hermes_home()
    now = 1_700_000_000.0
    (home / "llm_pacing.json").write_text(
        json.dumps(
            {
                "anthropic": {
                    "read_at": now - 60,
                    "pace": {"state": "ok"},
                    "samples": [
                        [now - 60, "acct-a", "seven_day", 50.0],
                        [now - 60, "acct-a", "five_hour", 20.0],
                    ],
                },
                "openai-codex": {
                    "read_at": now - 5000,  # stale beyond 1800s default
                    "pace": {"state": "ok"},
                    "samples": [[now - 5000, "acct-c", "seven_day", 10.0]],
                },
            }
        ),
        encoding="utf-8",
    )
    snap = r2.read_pacing_snapshot(isolated_home, now=now, stale_seconds=1800.0)
    assert snap["anthropic"].stale is False
    assert snap["anthropic"].headroom == pytest.approx(0.40, abs=1e-4)
    assert snap["openai-codex"].stale is True
    assert snap["openai-codex"].headroom is None


# ------------------------------------------------ 20% interactive floor & <30% bg shedding --
def test_interactive_floor_20pct_and_background_shed_below_30pct(isolated_home, monkeypatch):
    pl = load_pool_llm()
    r2 = pl.r2
    now = time.time()
    monkeypatch.setenv("HERMES_POOL_GEMINI_FALLBACK", "0")

    _install_managed_cfg(
        monkeypatch,
        routes={
            "fast": [
                {"provider": "anthropic", "model": "claude-haiku-5-5", "billing": "subscription"},
                {"provider": "openai-codex", "model": "gpt-6-luna", "billing": "subscription"},
            ],
            "standard": [
                {"provider": "anthropic", "model": "claude-sonnet-5-5", "billing": "subscription"},
                {"provider": "openai-codex", "model": "gpt-6.1-sol", "billing": "subscription"},
            ],
        },
    )
    monkeypatch.setattr(
        pl,
        "anthropic_messages",
        lambda body, **kw: {"content": [{"type": "text", "text": f"anth:{body['model']}"}], "usage": {"input_tokens": 50, "output_tokens": 20}},
    )
    monkeypatch.setattr(
        pl,
        "codex_responses",
        lambda body, **kw: {"output": [{"type": "message", "content": [{"type": "output_text", "text": f"codex:{body['model']}"}]}], "usage": {"input_tokens": 50, "output_tokens": 20}},
    )

    # Case A: All subscription pools at 15% headroom (<= 20% interactive floor).
    _write_pacing(
        pl,
        now=now,
        pools={
            "anthropic": _pool_row([("a1", 85.0, 0.0)], ts=now),     # 0.15
            "openai-codex": _pool_row([("c1", 85.0, 0.0)], ts=now),  # 0.15
        },
    )
    # Interactive user chat MUST still succeed.
    res_inter = pl.complete([{"role": "user", "content": "urgent question"}], provider="auto", tier="standard", workload="interactive")
    assert res_inter["provider"] in ("anthropic", "openai-codex")

    # Human-created card MUST also qualify for the reserved 20% floor.
    monkeypatch.setenv("HERMES_TASK_CREATOR", "user")
    res_human_card = pl.complete([{"role": "user", "content": "human card"}], provider="auto", tier="standard")
    assert res_human_card["provider"] in ("anthropic", "openai-codex")
    monkeypatch.delenv("HERMES_TASK_CREATOR")

    # Product / non-interactive work MUST NOT eat the reserved 20% interactive floor.
    with pytest.raises(r2.HeadroomReserved):
        pl.complete([{"role": "user", "content": "product task"}], provider="auto", tier="standard", workload="product")

    # Case B: Pools at 25% (>20% floor, <30% shed threshold).
    _write_pacing(
        pl,
        now=now,
        pools={
            "anthropic": _pool_row([("a1", 75.0, 0.0)], ts=now),     # 0.25
            "openai-codex": _pool_row([("c1", 75.0, 0.0)], ts=now),  # 0.25
        },
    )
    # Product succeeds at 25%.
    res_prod = pl.complete([{"role": "user", "content": "routine code"}], provider="auto", tier="standard", workload="product")
    assert res_prod["provider"] in ("anthropic", "openai-codex")

    # Background / cron / self-work / triage MUST all shed at 25% EVEN if Gemini fallback is ON (no paid spill!).
    monkeypatch.setenv("HERMES_POOL_GEMINI_FALLBACK", "1")
    for bg in ("cron", "background", "self_work", "triage", "summary"):
        with pytest.raises(r2.HeadroomReserved):
            pl.complete([{"role": "user", "content": "bg task"}], provider="auto", tier="fast", workload=bg)

    # Case C: Mixed pools — Codex at 20%, Anthropic at 45%: cron runs on Anthropic without hitting Codex.
    _write_pacing(
        pl,
        now=now,
        pools={
            "anthropic": _pool_row([("a1", 55.0, 0.0)], ts=now),     # 0.45 >= 0.30
            "openai-codex": _pool_row([("c1", 80.0, 0.0)], ts=now),  # 0.20 < 0.30
        },
    )
    res_cron = pl.complete([{"role": "user", "content": "digest"}], provider="auto", tier="fast", workload="cron")
    assert res_cron["provider"] == "anthropic"
    assert res_cron["model"] == "claude-haiku-5-5"


def test_product_falls_back_to_gemini_at_20pct_floor_when_enabled(isolated_home, monkeypatch):
    pl = load_pool_llm()
    now = time.time()
    monkeypatch.setenv("HERMES_POOL_GEMINI_FALLBACK", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFakeKey123")
    _write_pacing(
        pl,
        now=now,
        pools={
            "anthropic": _pool_row([("a1", 85.0, 0.0)], ts=now),
            "openai-codex": _pool_row([("c1", 85.0, 0.0)], ts=now),
        },
    )
    monkeypatch.setattr(
        pl,
        "gemini_client",
        lambda _entry: NS(
            chat=NS(
                completions=NS(
                    create=lambda **kw: {
                        "id": "gem_1",
                        "model": kw["model"],
                        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "gem-fallback"}}],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
                    }
                )
            )
        ),
    )
    res = pl.complete([{"role": "user", "content": "routine build"}], provider="auto", tier="standard", workload="product")
    assert res["provider"] == "gemini"
    assert res["model"] == "gemini-3.1-pro-preview"
    assert res["text"] == "gem-fallback"


# ------------------------------------------------------------------ 4-tier policy enforcement --
def test_four_tier_enforcement_rules(isolated_home, monkeypatch):
    pl = load_pool_llm()
    now = time.time()
    _write_pacing(
        pl,
        now=now,
        pools={"anthropic": _pool_row([("a1", 10.0, 0.0)], ts=now)},
    )
    _install_managed_cfg(
        monkeypatch,
        routes={
            "fast": [{"provider": "anthropic", "model": "claude-haiku-5-5", "billing": "subscription"}],
            "standard": [{"provider": "anthropic", "model": "claude-sonnet-5-5", "billing": "subscription"}],
            "deep": [{"provider": "anthropic", "model": "claude-opus-5-5", "billing": "subscription"}],
        },
    )
    seen_models = []
    monkeypatch.setattr(
        pl,
        "anthropic_messages",
        lambda body, **kw: (
            seen_models.append(body["model"]),
            {"content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 20, "output_tokens": 10}},
        )[1],
    )

    # 1. Cron/triage/summary asking for deep MUST be forced to fast.
    for wl in ("cron", "triage", "summary", "heartbeat"):
        r = pl.complete([{"role": "user", "content": "summarize"}], provider="auto", tier="deep", workload=wl)
        assert r["model"] == "claude-haiku-5-5"
        assert r["tier"] == "fast"
        assert r["tier_enforced_from"] == "deep"

    # 2. HERMES_CRON_JOB env without explicit workload MUST force fast.
    monkeypatch.setenv("HERMES_CRON_JOB", "morning-digest")
    r_env_cron = pl.complete([{"role": "user", "content": "run job"}], provider="anthropic", model="claude-opus-5-5")
    assert r_env_cron["model"] == "claude-haiku-5-5"
    assert r_env_cron["tier"] == "fast"
    monkeypatch.delenv("HERMES_CRON_JOB")

    # 3. Routine product coding asking for deep WITHOUT architecture/security/escalation MUST downgrade to standard.
    r_prod = pl.complete([{"role": "user", "content": "write test"}], provider="auto", tier="deep", workload="product")
    assert r_prod["model"] == "claude-sonnet-5-5"
    assert r_prod["tier"] == "standard"
    assert r_prod["tier_enforced_from"] == "deep"

    # 4. Architecture, security, escalation, or interactive ARE allowed deep tier.
    for kw in (
        {"workload": "product", "deep_reason": "architecture"},
        {"workload": "product", "deep_reason": "security"},
        {"workload": "product", "escalated": True},
        {"workload": "interactive"},
    ):
        r_deep = pl.complete([{"role": "user", "content": "design auth"}], provider="auto", tier="deep", **kw)
        assert r_deep["model"] == "claude-opus-5-5"
        assert r_deep["tier"] == "deep"
        assert "tier_enforced_from" not in r_deep


# ----------------------------------------------------------- <=10% self-work daily ceiling --
def test_self_work_10pct_daily_token_ceiling_and_http_429(isolated_home, monkeypatch):
    pl = load_pool_llm()
    r2 = pl.r2
    now = 1_700_000_000.0
    ledger = r2.TokenLedger(isolated_home, clock=lambda: now)

    ctx_prod = r2.classify_workload(workload="product")
    ctx_sw = r2.classify_workload(workload="self_work")

    # Record 90,000 product tokens + 8,000 self-work tokens = 98,000 total (self_work=8.16%).
    ledger.commit("r1", ctx=ctx_prod, tier="standard", provider="anthropic", total_tokens=90_000)
    ledger.commit("r2", ctx=ctx_sw, tier="fast", provider="anthropic", total_tokens=8_000)

    # Another 1,500 self-work tokens -> 9,500 / 99,500 = 9.55% <= 10%: allowed!
    ledger.check_and_reserve("r3", ctx_sw, 1500, max_self_work_share=0.10)
    ledger.commit("r3", ctx=ctx_sw, tier="fast", provider="anthropic", total_tokens=1500)

    # Next 1,000 self-work tokens -> 10,500 / 100,500 = 10.45% > 10%: blocked BEFORE calling LLM!
    with pytest.raises(r2.SelfWorkCeilingExceeded) as exc_info:
        ledger.check_and_reserve("r4", ctx_sw, 1000, max_self_work_share=0.10)
    assert exc_info.value.status_code == 429
    assert exc_info.value.reason == "self_work_daily_ceiling_exceeded"

    # Product work is NOT blocked even when self-work hit ceiling.
    ledger.check_and_reserve("r5", ctx_prod, 5000, max_self_work_share=0.10)
    ledger.release("r5")

    # Advancing UTC clock to next day resets the daily self-work ceiling cleanly.
    day2 = now + 86400.0
    ledger_day2 = r2.TokenLedger(isolated_home, clock=lambda: day2)
    ledger_day2.commit("d2_1", ctx=ctx_prod, tier="standard", provider="anthropic", total_tokens=10_000)
    ledger_day2.check_and_reserve("d2_2", ctx_sw, 500, max_self_work_share=0.10)
    ledger_day2.release("d2_2")

    # Verify HTTP endpoint returns 429 for self-work over ceiling without invoking upstream.
    _, _, tl_live = pl._router_state()
    tl_live.commit("live1", ctx=ctx_prod, tier="standard", provider="anthropic", total_tokens=9_000)
    tl_live.commit("live2", ctx=ctx_sw, tier="fast", provider="anthropic", total_tokens=1_000)
    upstream_called = []
    monkeypatch.setattr(pl, "anthropic_messages", lambda *a, **kw: upstream_called.append(1))
    monkeypatch.setattr(pl, "load_pool", lambda _p: NS(entries=lambda: [], has_credentials=lambda: True))
    srv, tok = _serve_bg(pl, 0, monkeypatch)
    try:
        port = srv.server_address[1]
        code, _, payload = _http_json(
            port,
            tok,
            "/v1/chat/completions",
            {"model": "class:fast", "messages": [{"role": "user", "content": "self heal"}]},
            headers={"X-Hermes-Workload": "self_work"},
        )
        assert code == 429
        assert payload["error"]["code"] == "self_work_daily_ceiling_exceeded"
        assert upstream_called == []
    finally:
        srv.shutdown()
        srv.server_close()


# ------------------------------------------------ hard Gemini daily/monthly USD spend caps --
def test_gemini_hard_daily_and_monthly_usd_spend_cap_checked_before_google(isolated_home, monkeypatch):
    pl = load_pool_llm()
    r2 = pl.r2

    # Check pricing math including >200k Pro tier and 2026-12-01 Carbon rate doubling.
    assert r2.compute_gemini_cost_usd("gemini-3.8-flash", prompt_tokens=1_000_000, output_tokens=0) == pytest.approx(0.75)
    assert r2.compute_gemini_cost_usd("gemini-3.1-pro-preview", prompt_tokens=250_000, output_tokens=0) == pytest.approx(1.00)  # $4/M above 200k
    assert r2.compute_gemini_cost_usd("gemini-4-carbon", prompt_tokens=1_000_000, output_tokens=0, utc_day="2026-11-30") == pytest.approx(2.00)
    assert r2.compute_gemini_cost_usd("gemini-4-carbon", prompt_tokens=1_000_000, output_tokens=0, utc_day="2026-12-01") == pytest.approx(4.00)

    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFakeSpendKey")
    monkeypatch.setenv("HERMES_POOL_GEMINI_DAILY_CAP_USD", "0.02")
    monkeypatch.setenv("HERMES_POOL_GEMINI_MONTHLY_CAP_USD", "0.03")

    google_calls = []

    def fake_create(**kw):
        google_calls.append(kw["model"])
        return {
            "id": "gem_ok",
            "model": kw["model"],
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
            # 10,000 prompt @ $0.75/M = $0.0075 + 2,000 out @ $3.75/M = $0.0075 -> $0.015 total.
            "usage": {"prompt_tokens": 10_000, "completion_tokens": 2_000, "total_tokens": 12_000},
        }

    monkeypatch.setattr(pl, "gemini_client", lambda _e: NS(chat=NS(completions=NS(create=fake_create))))

    # First call ($0.015 < $0.02 daily cap) succeeds and commits $0.015.
    r1 = pl.gemini_chat({"model": "gemini-3.8-flash", "messages": [{"role": "user", "content": "hello"}]})
    assert r1["choices"][0]["message"]["content"] == "ok"
    assert len(google_calls) == 1

    # Second call needs ~$0.008 predicted + $0.015 already spent = $0.023 > $0.02 daily cap -> MUST fail BEFORE calling Google!
    with pytest.raises(r2.SpendCapExceeded) as exc_daily:
        pl.gemini_chat({"model": "gemini-3.8-flash", "messages": [{"role": "user", "content": "x" * 16000}]})
    assert exc_daily.value.period == "daily"
    assert len(google_calls) == 1  # Google was NEVER called!

    # Test monthly cap across days via SpendTracker directly.
    day_ts = [1_764_374_400.0]  # 2025-11-29 UTC
    st = r2.SpendTracker(isolated_home, clock=lambda: day_ts[0])
    st.check_and_reserve("m1", "gemini-4-carbon", 1000, 1000, daily_cap_usd=5.0, monthly_cap_usd=0.05)
    st.commit("m1", "gemini-4-carbon", prompt_tokens=10_000, output_tokens=2_500)  # $0.02 + $0.025 = $0.045
    day_ts[0] += 86400.0  # Next UTC day, SAME month!
    with pytest.raises(r2.SpendCapExceeded) as exc_month:
        st.check_and_reserve("m2", "gemini-4-carbon", 20_000, 2000, daily_cap_usd=5.0, monthly_cap_usd=0.05)
    assert exc_month.value.period == "monthly"

    # Test failed Gemini call releases inflight reservation so cap isn't leaked.
    monkeypatch.setenv("HERMES_POOL_GEMINI_DAILY_CAP_USD", "0.05")
    def fail_create(**_kw):
        raise pl.PoolExhausted("transient", status_code=503)

    monkeypatch.setattr(pl, "gemini_client", lambda _e: NS(chat=NS(completions=NS(create=fail_create))))
    with pytest.raises(pl.PoolExhausted):
        pl.gemini_chat({"model": "gemini-3.8-flash", "messages": [{"role": "user", "content": "fail"}]})
    snap = pl._router_status()["gemini_spend"]
    assert snap["inflight_usd"] == 0.0
