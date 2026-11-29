"""N1: disposable-log regressions, including the source audit's exact append schedule."""
import importlib.util
import json
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

HERE = Path(__file__).resolve().parents[1]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


st = load('_drain_store_test', 'store.py')
ja = load('_drain_audit_test', 'junk_audit.py')


def seed(home, mode=0o600):
    p = home / 'inbox/refusals.jsonl'
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps(dict(title='First', body='a', family='cli', key='one',
                                reason='ask_missing', routing_error='down')) + '\n')
    p.chmod(mode)
    return p


def rows(p):
    return [json.loads(x) for x in p.read_text().splitlines()]


def fail_route(**kw):
    raise OSError('fixture unavailable')


def test_n1a_preserved_audit_append_schedule(tmp_path):
    # Same actual _refuse callback and 2-row pre-publication assertion as audit test_12;
    # invert its defect-observation assertion to require retention of Second.
    p = seed(tmp_path)
    box = st.Inbox(home=tmp_path, task_creator=fail_route)

    def creator(**kw):
        with pytest.raises(st.AgentOwnedPost):
            box._refuse('ask_missing', 'Second', 'b', 'choose', 'cli', 'two')
        assert len(p.read_text().splitlines()) == 2
        return 'fixture-first-task'

    assert ja.drain_refusals(tmp_path, creator) == 1
    assert [r['title'] for r in rows(p)] == ['First', 'Second']
    assert rows(p)[0]['task'] == 'fixture-first-task'
    assert rows(p)[1]['routing_error'] and not rows(p)[1].get('task')
    assert ja.drain_refusals(tmp_path, lambda **kw: 'fixture-second-task') == 1
    assert ja.drain_refusals(tmp_path, lambda **kw: pytest.fail('already filed')) == 0


@pytest.mark.parametrize('mode', [0o600, 0o400])
def test_n1b_rewrite_preserves_restrictive_mode(tmp_path, mode):
    p = seed(tmp_path, mode)
    before = p.stat().st_mode & 0o777
    old = os.umask(0o002)
    try:
        assert ja.drain_refusals(tmp_path, lambda **kw: 'fixture-task') == 1
    finally:
        os.umask(old)
    assert before == mode == p.stat().st_mode & 0o777


def test_concurrent_drainer_does_not_own_same_snapshot(tmp_path):
    p = seed(tmp_path)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def slow(**kw):
        calls.append(kw)
        entered.set()
        assert release.wait(5)
        return 'first-owner'

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(ja.drain_refusals, tmp_path, slow)
        assert entered.wait(5)
        try:
            assert ja.drain_refusals(tmp_path, lambda **kw: pytest.fail('second owner')) == 0
        finally:
            release.set()
        assert first.result(timeout=5) == 1
    assert len(calls) == 1
    assert rows(p)[0]['task'] == 'first-owner'


def test_failed_publication_keeps_evidence_and_cleans_temp(tmp_path, monkeypatch):
    p = seed(tmp_path)
    original = p.read_bytes()
    def fail(*args):
        raise OSError('replace failure')
    monkeypatch.setattr(os, 'replace', fail)
    with pytest.raises(OSError, match='replace failure'):
        ja.drain_refusals(tmp_path, lambda **kw: 'fixture-task')
    assert p.read_bytes() == original
    assert not list(p.parent.glob('*.tmp'))


def test_malformed_evidence_and_late_partial_line_preserved(tmp_path):
    p = seed(tmp_path)
    with p.open('ab') as out:
        out.write(b'not-json\n')
    def creator(**kw):
        with p.open('ab') as out:
            out.write(b'{"late":')
        return 'fixture-task'
    assert ja.drain_refusals(tmp_path, creator) == 1
    assert p.read_bytes().endswith(b'not-json\n{"late":')


def test_appender_waits_through_replace_then_opens_current_inode(tmp_path, monkeypatch):
    p = seed(tmp_path)
    attempting = threading.Event()
    real_lock, real_replace = st.refusal_log_lock, os.replace
    from contextlib import contextmanager

    @contextmanager
    def observed_lock(path, **kw):
        attempting.set()
        with real_lock(path, **kw) as owned:
            yield owned

    monkeypatch.setattr(st, 'refusal_log_lock', observed_lock)
    box = st.Inbox(home=tmp_path, task_creator=fail_route)
    def append():
        with pytest.raises(st.AgentOwnedPost):
            box._refuse('ask_missing', 'Second', 'b', 'choose', 'cli', 'two')

    with ThreadPoolExecutor(1) as pool:
        pending = []
        def replace(src, dst):
            # Drainer currently owns the append lock. A waiting writer must not
            # open the old inode first and append to it after the rename.
            pending.append(pool.submit(append))
            assert attempting.wait(5)
            assert not pending[0].done()
            real_replace(src, dst)
        monkeypatch.setattr(os, 'replace', replace)
        assert ja.drain_refusals(tmp_path, lambda **kw: 'fixture-task') == 1
        pending[0].result(timeout=5)
    assert [r['title'] for r in rows(p)] == ['First', 'Second']


def test_nonappend_mutation_fails_closed(tmp_path):
    p = seed(tmp_path)
    def creator(**kw):
        p.write_bytes(b'changed evidence\n')
        return 'fixture-task'
    with pytest.raises(RuntimeError, match='outside append protocol'):
        ja.drain_refusals(tmp_path, creator)
    assert p.read_bytes() == b'changed evidence\n'


def test_failed_creator_keeps_original_retry_evidence(tmp_path):
    p = seed(tmp_path)
    original = p.read_bytes()
    with pytest.raises(RuntimeError, match='refusal drain failed'):
        ja.drain_refusals(tmp_path, fail_route)
    assert p.read_bytes() == original


def test_mixed_drain_preserves_failed_row_bytes(tmp_path):
    p = seed(tmp_path)
    failed = b'{ "title": "Second", "routing_error": "original failure", "key": "two" }\n'
    with p.open('ab') as out:
        out.write(failed)

    def creator(**kw):
        if kw['title'] == 'Inbox refused: Second':
            raise OSError('retry still unavailable')
        return 'fixture-first-task'

    with pytest.raises(RuntimeError, match='filed=1'):
        ja.drain_refusals(tmp_path, creator)
    assert p.read_bytes().splitlines(keepends=True)[1] == failed
    assert rows(p)[0]['task'] == 'fixture-first-task'


def test_complete_json_without_newline_is_not_committed_event(tmp_path):
    p = seed(tmp_path)
    partial = b'{"title":"Second","routing_error":"down","key":"two"}'
    with p.open('ab') as out:
        out.write(partial)
    calls = []

    def creator(**kw):
        calls.append(kw['title'])
        return 'fixture-first-task'

    assert ja.drain_refusals(tmp_path, creator) == 1
    assert calls == ['Inbox refused: First']
    assert p.read_bytes().endswith(b'\n' + partial)


def test_n2_documented_separate_slug_grammars():
    text = (HERE / 'README.md').read_text()
    assert '`assignee`/`board` match `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`' in text
    assert 'each skill matches `^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$`' in text


def test_n3_conditional_remediation_contract_documented():
    text = (HERE / 'README.md').read_text()
    assert 'a conditional mute refusal does not queue' not in text
    assert 'Like the default path, a conditional mute refusal queues a remediation Kanban card.' in text
