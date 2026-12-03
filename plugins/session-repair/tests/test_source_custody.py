"""Unavailable custody is visible, never an empty foreign set or universal ownership."""
import builtins
import pytest
from sr_helpers import load, PLUGIN


@pytest.mark.parametrize('verb', ['own_gateway', 'copies'])
def test_missing_custody_provider_never_returns_safe_default(monkeypatch, verb):
    scan = load('_sr_unknown_custody', PLUGIN / 'scan.py')
    original = builtins.__import__
    def missing(name, *a, **kw):
        if name == 'hermes_cli.kanban_wake_check':
            raise ModuleNotFoundError('custody provider unavailable', name=name)
        return original(name, *a, **kw)
    monkeypatch.setattr(builtins, '__import__', missing)
    src = scan.Sources.__new__(scan.Sources)
    src._own, src._copies = {}, {}
    src.conn = lambda *a: pytest.fail('missing custody must not read a fallback store')
    with pytest.raises(ModuleNotFoundError, match='custody provider unavailable'):
        getattr(src, verb)('default')
    assert src._own == {} and src._copies == {}


def test_failed_ownership_read_has_no_partial_linked_chat_or_wake(tmp_path, monkeypatch):
    pytest.importorskip('hermes_cli.kanban_db')
    from sr_helpers import Env, fixtures
    env = Env(tmp_path, monkeypatch)
    tid = fixtures().card(env.conn, 'Unknown custody', status='scheduled', session='chat')
    before = [tuple(r) for r in env.conn.execute('SELECT * FROM tasks WHERE id=?', (tid,))]
    events = [tuple(r) for r in env.conn.execute('SELECT * FROM task_events WHERE task_id=?', (tid,))]
    src = env.sources()
    def unavailable(*a):
        raise OSError('canonical custody read failed')
    monkeypatch.setattr(src, 'own_gateway', unavailable)
    result = env.scan_mod.scan(src, rules=['BS-long-wait'])
    assert result['chats'] == 0 and result['cards'] == 0 and result['findings'] == []
    assert result['error_count'] >= 1
    assert any('custody read failed' in e['error'] for e in result['errors'])
    assert before == [tuple(r) for r in env.conn.execute('SELECT * FROM tasks WHERE id=?', (tid,))]
    assert events == [tuple(r) for r in env.conn.execute('SELECT * FROM task_events WHERE task_id=?', (tid,))]
    src.readers.release()
    env.conn.close()
    env.state.close()
