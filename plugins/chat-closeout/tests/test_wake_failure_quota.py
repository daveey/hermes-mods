"""A failed wake keeps the authoritative quota clock without spending."""
from types import SimpleNamespace

import pytest
from test_relay_retry import setup, plugin


@pytest.mark.parametrize("relay", [False, True])
def test_wake_failure_uses_authoritative_quota_reset(tmp_path, monkeypatch, relay):
    led, _, _ = setup(tmp_path, monkeypatch)
    now, reset = 1000.0, 2800.0
    agent = {"agent_error": "The recorded allowance is exhausted", "agent_failure": {"failure_resets_at": reset}}
    monkeypatch.setattr(plugin, "_server", lambda: SimpleNamespace(
        _find_live_session_by_key=lambda _: ("live", agent)))
    monkeypatch.setattr(plugin, "_quota_wall", lambda *args: pytest.fail("use the actual failure"))

    if relay:
        from test_quota_wall import ASK
        cards = ASK
    else:
        cards = {"work": {"status": "done"}}
        led.write("chat", batch=["work"], settled_at=1,
                  settled_sig=plugin.core.closeout_key({"batch": ["work"]}, cards))
    result = plugin.wake_tick(now=now, wake=lambda *a, **k: "error", unseen={}, last_user=lambda _: 0,
                              read=lambda _: cards, proof=lambda *args: False)
    assert result[0]["result"] == "quota"
    row = led.get("chat")
    assert row["wake_result"] == "quota" and row["retry_after"] == reset


@pytest.mark.parametrize('reset', [None, 999, True, float('inf'), float('nan'), '2800'])
def test_invalid_or_expired_build_reset_does_not_hide_error(tmp_path, monkeypatch, reset):
    led, _, tick = setup(tmp_path, monkeypatch, 'error')
    session = {'agent_error': 'failed', 'agent_failure': {'failure_resets_at': reset}}
    monkeypatch.setattr(plugin, '_server', lambda: SimpleNamespace(_find_live_session_by_key=lambda _: ('live', session)))
    monkeypatch.setattr(plugin, '_quota_wall', lambda *args: None)
    tick(1000)
    assert led.get('chat')['wake_result'] == 'error'
