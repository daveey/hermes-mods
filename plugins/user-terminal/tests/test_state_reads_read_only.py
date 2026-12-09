"""Production session reads use owned read-only handles on the exact scoped home."""
import importlib.util
import sys
from pathlib import Path
from contextlib import contextmanager
import pytest
from cp_fixture import cp_home, cp_service

pytestmark = pytest.mark.requires_core
_spec = importlib.util.spec_from_file_location("user_terminal_ro", Path(__file__).resolve().parents[1] / "__init__.py")
plugin = importlib.util.module_from_spec(_spec)
sys.modules["user_terminal_ro"] = plugin
_spec.loader.exec_module(plugin)

@pytest.fixture
def opens(cp_home, monkeypatch):
    tmp_path = cp_home
    import hermes_cli  # public core classification before the assembly
    import persistence_assembly as assembly
    from persistence.conversation.sessions import NewSession
    from uuid import uuid4
    sid = uuid4().hex
    with assembly.open_persistence(assembly.profile_scope(home=tmp_path), physical=True) as store:
        store.sessions.create(NewSession(session_id=sid, source="slack"))
        store.sessions.set_title(sid, "Weekly sync")
    real = assembly.open_persistence_reader
    seen = []
    @contextmanager
    def spy(target, **kw):
        assert target.resolve() == tmp_path.resolve()
        with real(target, **kw) as reader:
            seen.append([reader.read_only, False])
            try:
                yield reader
            finally:
                seen[-1][1] = True
    monkeypatch.setattr(assembly, "open_persistence_reader", spy)
    return sid, seen

def test_sender_title_is_read_only(opens):
    sid, opens = opens
    assert plugin._sender(sid)["title"] == "Weekly sync"
    assert opens and all(read_only and closed for read_only, closed in opens)

def test_caller_surfaces_session_source_is_read_only(opens):
    sid, opens = opens
    assert "slack" in plugin.caller_surfaces(sid)
    assert opens == [[True, True]]

def test_missing_store_read_does_not_create(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "absent"))
    assert plugin._sender("s1")["title"] == ""
    assert not (tmp_path / "absent").exists()
