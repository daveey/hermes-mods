"""The panel cache uses the session producer's credential scope, not admin credentials."""
import pytest

from test_event_recovery import api_module


@pytest.mark.parametrize('primary,secondary,admin,expected', [
    ('primary-token', 'secondary-token', 'admin-token', 'primary-token'),
    ('', 'secondary-token', 'admin-token', 'secondary-token'),
    ('', '', 'admin-token', ''),
])
def test_session_credential_preserves_scope_and_precedence(monkeypatch, tmp_path,
                                                           primary, secondary, admin, expected):
    # Import the supported producer first so no-core classification remains honest.
    pytest.importorskip('hermes_cli.aurora_sessions')
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', primary)
    monkeypatch.setenv('HERMES_CP_API_TOKEN', secondary)
    monkeypatch.setenv('HERMES_CONTROL_PLANE_TOKEN', admin)
    api = api_module()
    # Non-loopback must never acquire credentials from a local env file.
    assert api.CoreReaders._session_credential('https://cp.example.invalid') == expected
