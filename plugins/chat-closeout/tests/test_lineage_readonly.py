"""Lineage lookups run once per finished card on every sidebar poll: they must open state.db read-only and close it.

A writable SessionDB() per lookup (schema init + system-wide open-file scan, never closed) held the Desktop backend
near 100% CPU; see core/backend-writable-open-guard.md."""
import contextlib
import types
import pytest
from test_closeout import plugin

hermes_state = pytest.importorskip('hermes_state')


@pytest.fixture
def tracked(tmp_path, monkeypatch):
    """A real state.db with a compressed chat (root -> tip), plus a record of every SessionDB open/close."""
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    db = hermes_state.SessionDB(db_path=tmp_path / 'state.db')
    db.create_session('root', source='cli')
    db.end_session('root', 'compression')
    db.create_session('tip', source='cli', parent_session_id='root')
    db.close()
    assembly = pytest.importorskip('persistence_assembly')
    real = assembly.open_persistence_reader
    opens = []

    @contextlib.contextmanager
    def tracked_reader(*args, **kwargs):
        record = types.SimpleNamespace(read_only=True, closed=False)
        opens.append(record)
        try:
            with real(*args, **kwargs) as store:
                yield store
        finally:
            record.closed = True

    monkeypatch.setattr(assembly, 'open_persistence_reader', tracked_reader)
    monkeypatch.setattr(assembly, 'open_persistence', lambda *a, **k: pytest.fail('lineage must not open a writer'))
    return opens


def test_lineage_follows_compression_with_a_closed_read_only_open(tracked):
    assert plugin._lineage('root') == ['root', 'tip']
    assert [(d.read_only, d.closed) for d in tracked] == [(True, True)]


def test_owner_wake_tip_lookup_is_read_only_and_closed(tracked):
    assert plugin._compression_tip('root') == 'tip'
    assert plugin._compression_tip('nope') in (None, 'nope')
    assert all(d.read_only and d.closed for d in tracked) and len(tracked) == 2


def test_proof_pass_keeps_reader_alive_and_closes_on_error(tracked):
    import gc

    with pytest.raises(RuntimeError, match='abort pass'):
        with plugin._proof_pass():
            assert plugin._compression_tip('root') == 'tip'
            gc.collect()  # the generator context, not only its yielded handle, must stay owned
            assert not tracked[0].closed
            assert plugin._compression_tip('tip') == 'tip'
            assert len(tracked) == 1
            raise RuntimeError('abort pass')
    assert tracked[0].closed and plugin._pass_local.res is None
    assert plugin._compression_tip('root') == 'tip'
    assert len(tracked) == 2 and tracked[1].closed
