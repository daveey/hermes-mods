"""A chat whose exact-pinned subscription model is quota-walled is a clock wait, not a broken relay path."""
import pytest

from test_relay_retry import setup, plugin

ASK = {'ask': {'status': 'blocked', 'block_kind': 'needs_input', 'human_request': {
    'action': 'Choose', 'why_human': 'Only you know', 'interaction': 'reply',
    'scope': 'account', 'evidence': 'Two accounts'}}, 'work': {'status': 'running'}}


def test_quota_walled_relay_backs_off_to_reset_and_is_not_flagged(tmp_path, monkeypatch):
    led, calls, tick = setup(tmp_path, monkeypatch, 'error')
    monkeypatch.setattr(plugin, '_quota_wall', lambda sid, now=None: 1000 + 1800)
    tick(1000)
    row = led.get('chat')
    assert row['wake_result'] == 'quota' and row['retry_after'] == 2800  # reset sooner than the hourly cap
    tick(1700)  # past the plain 10-min error backoff: still waiting for the reset
    assert len(calls) == 1
    plugin._state['mono_seen'] = {}
    filed = []
    args = dict(unseen={}, force=True, post=lambda *a: filed.append(a), read=lambda _: ASK)
    plugin.watchdog_tick(now=1001, mono=1, **args)
    assert not plugin.watchdog_tick(now=2902, mono=1902, **args)
    assert filed == []


def test_far_reset_is_rechecked_hourly(tmp_path, monkeypatch):
    led, calls, tick = setup(tmp_path, monkeypatch, 'error')
    monkeypatch.setattr(plugin, '_quota_wall', lambda sid, now=None: 1000 + 86400)
    tick(1000)
    assert led.get('chat')['retry_after'] == 1000 + plugin.QUOTA_RECHECK_S
    tick(1000 + plugin.QUOTA_RECHECK_S)
    assert len(calls) == 2


def test_error_without_wall_still_flags(tmp_path, monkeypatch):
    led, _, tick = setup(tmp_path, monkeypatch, 'error')
    monkeypatch.setattr(plugin, '_quota_wall', lambda sid, now=None: None)
    tick(1000)
    assert led.get('chat')['wake_result'] == 'error'
    plugin._state['mono_seen'] = {}
    filed = []
    args = dict(unseen={}, force=True, post=lambda *a: filed.append(a), read=lambda _: ASK)
    plugin.watchdog_tick(now=1001, mono=1, **args)
    assert plugin.watchdog_tick(now=2902, mono=1902, **args)
    assert len(filed) == 1


def test_wall_lifted_while_quota_recorded_flags_again(tmp_path, monkeypatch):
    """A stale ``quota`` result never hides a failure once the wall is gone (e.g. the user switched model)."""
    led, _, tick = setup(tmp_path, monkeypatch, 'error')
    monkeypatch.setattr(plugin, '_quota_wall', lambda sid, now=None: now + 100)
    tick(1000)
    monkeypatch.setattr(plugin, '_quota_wall', lambda sid, now=None: None)
    plugin._state['mono_seen'] = {}
    filed = []
    args = dict(unseen={}, force=True, post=lambda *a: filed.append(a), read=lambda _: ASK)
    plugin.watchdog_tick(now=1001, mono=1, **args)
    assert plugin.watchdog_tick(now=2902, mono=1902, **args)


PIN = {"exact_pin": True, "billing_group": "subscription", "selected_provider": "openai-codex",
       "selected_model": "test-model"}


def _session_db(home, route):
    assembly = pytest.importorskip("persistence_assembly")
    from persistence import SessionId
    from persistence.conversation.sessions import NewSession

    with assembly.open_persistence(assembly.profile_scope(home=home)) as store:
        store.sessions.create(NewSession(SessionId("chat"), source="desktop", model_config={"model_routing": route}))
    return home / "state.db"


def test_probe_reads_exact_pin_and_oauth_cooldown(tmp_path, monkeypatch):
    import time

    now = time.time()
    reset = now + 1800
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = _session_db(tmp_path, PIN)
    from hermes_cli import auth
    from agent import credential_pool

    monkeypatch.setattr(plugin, "state_dbs", lambda: [db])
    seen = []

    def pool(provider):
        seen.append(provider)
        return [
            {"id": "fixture-oauth", "auth_type": "oauth", "last_status": "exhausted",
             "last_error_code": 429, "last_error_reset_at": reset},
            {"id": "fixture-metered", "auth_type": "api_key"},
        ]

    monkeypatch.setattr(auth, "read_credential_pool", pool)
    monkeypatch.setattr(credential_pool, "load_pool", lambda *a, **k: pytest.fail("read-only check loaded live pool"))
    assert plugin._quota_wall("chat", now=now) == reset
    assert seen == ["openai-codex"]
    assert plugin._quota_wall("chat", now=reset + 1) is None


def test_probe_ignores_class_routes_without_reading_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = _session_db(tmp_path, {**PIN, "exact_pin": False})
    from hermes_cli import auth

    monkeypatch.setattr(plugin, "state_dbs", lambda: [db])
    monkeypatch.setattr(auth, "read_credential_pool", lambda *_: pytest.fail("class route is outside the quota probe"))
    assert plugin._quota_wall("chat") is None


def test_probe_skips_other_profile_home(tmp_path, monkeypatch):
    other = tmp_path / "other"
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = _session_db(other, PIN)
    from hermes_cli import auth

    monkeypatch.setattr(plugin, "state_dbs", lambda: [db])
    monkeypatch.setattr(auth, "read_credential_pool", lambda *_: pytest.fail("different profile"))
    assert plugin._quota_wall("chat") is None
