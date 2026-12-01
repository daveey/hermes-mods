"""Aurora cutover never reads or queues into the retired hub replica."""
import sqlite3

import pytest


@pytest.mark.parametrize("flag", ["1", "true", "yes", "on", " TRUE "])
@pytest.mark.parametrize("symlink_state", [False, True])
def test_primary_blocks_hub_before_sqlite_open(hub, monkeypatch, tmp_path, flag, symlink_state):
    hv, state = hub
    if symlink_state:
        alias = tmp_path / "state-link"
        alias.symlink_to(state, target_is_directory=True)
        monkeypatch.setenv("HERMES_HUB_STATE", str(alias))
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", flag)

    def forbidden(*args, **kwargs):
        pytest.fail("Aurora-primary must not open hub.db")

    monkeypatch.setattr(hv.sqlite3, "connect", forbidden)
    # Both the configured alias and its resolved target must be rejected.
    assert hv.ro_connect(hv.db_path()) is None
    assert hv.ro_connect(state / "hub.db") is None
    assert hv.open_view() is None


@pytest.mark.parametrize("flag", ["0", "", "false", "no", "off", "unknown"])
def test_falsy_flag_keeps_legacy_reads(hub, monkeypatch, flag):
    hv, _ = hub
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", flag)
    conn = hv.ro_connect(hv.db_path())
    assert conn is not None
    try:
        assert conn.execute("SELECT v FROM meta WHERE k='gateway'").fetchone()[0] == "laptop"
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("CREATE TABLE forbidden (value)")
    finally:
        conn.close()


def test_primary_still_reads_worker_ledger(hub, monkeypatch, tmp_path):
    hv, _ = hub
    ledger = tmp_path / "worker-scaler.db"
    with sqlite3.connect(ledger) as conn:
        conn.execute("CREATE TABLE slot (k TEXT PRIMARY KEY, v TEXT)")
        conn.execute("INSERT INTO slot VALUES ('slot', 'snapshot')")
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    conn = hv.ro_connect(ledger)
    assert conn is not None
    try:
        assert conn.execute("SELECT v FROM slot").fetchone()[0] == "snapshot"
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM slot")
    finally:
        conn.close()
    missing = tmp_path / "missing.db"
    assert hv.ro_connect(missing) is None
    assert not missing.exists()


def test_primary_unavailability_and_request_reason(hub, monkeypatch):
    hv, _ = hub
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    result = hv.status()
    assert result["available"] is False
    assert result["installed"] is True
    assert result["reason"] == "aurora_primary"
    with pytest.raises(hv.RequestError) as error:
        hv.request({})
    assert error.value.status == 503
    assert error.value.detail == "hub-sync disabled: aurora_primary (legacy hub.db is retired)"


def test_primary_reason_precedes_missing_client_and_db(hub, monkeypatch):
    hv, state = hub
    (state / "hub.db").unlink()
    monkeypatch.setattr(hv, "load_client", lambda: None)
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "on")
    assert hv.status()["reason"] == "aurora_primary"
    with pytest.raises(hv.RequestError, match="aurora_primary") as error:
        hv.request({})
    assert error.value.status == 503


def test_primary_rest_reason_and_503(api_client, monkeypatch):
    client, hv, _ = api_client
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "yes")
    assert client.get("/status").json()["reason"] == "aurora_primary"
    response = client.post("/request", json={})
    assert response.status_code == 503
    assert response.json() == {
        "detail": "hub-sync disabled: aurora_primary (legacy hub.db is retired)"
    }


def test_unreadable_is_not_reported_as_primary(hub):
    hv, state = hub
    (state / "hub.db").write_text("not sqlite")
    assert hv.status().get("reason") != "aurora_primary"
    with pytest.raises(hv.RequestError, match="hub.db unreadable") as error:
        hv.request({})
    assert error.value.status == 503


def test_process_env_is_authoritative_over_unloaded_dotenv(hub, monkeypatch, tmp_path):
    hv, _ = hub
    # hub-sync consumes the launcher's effective environment, never reparses .env.
    home = tmp_path / "hermes"
    home.mkdir()
    (home / ".env").write_text("HERMES_AURORA_PRIMARY=1\n")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "0")
    view = hv.open_view()
    assert view is not None
    view.conn.close()
    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    assert hv.open_view() is None
