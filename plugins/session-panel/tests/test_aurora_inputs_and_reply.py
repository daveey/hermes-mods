"""Regression tests for Aurora-only session inputs and reply-only brief projection."""
from __future__ import annotations

import importlib.util
import collections
import sys
import threading
import types
from pathlib import Path

import pytest

PANEL_ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, PANEL_ROOT / rel)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_project_brief_reply_only_without_choices_allows_free_text():
    brief = _load("_sp_test_brief_reply", "brief.py")
    projected = brief.project_brief(
        None,
        {
            "action": "Example build needs re-scoping against current Aurora state.",
            "interaction": "reply",
            "why_human": "Only you can: review and unblock or rescope this card.",
            "scope": "Example build needs re-scoping against current Aurora state.",
        },
        title="Example build",
    )
    assert projected["allow_free_text"] is True
    assert projected["free_text_choice_id"] == "answer-text"
    assert projected["ask_kind"] == "question"


@pytest.mark.parametrize("scope", [{}, {"title": "T"}, {"markdown": None}, {"markdown": ""}, None])
def test_missing_scope_markdown_never_renders_none_and_preserves_legacy_questions(scope):
    brief = _load("_sp_test_scope_fallback", "brief.py")
    projected = brief.project_brief(
        {"kind": "input", "scope": scope}, {"scope": "1. Which region?"}, title="T"
    )
    assert projected["situation"] != "None"
    assert projected["questions"] == ["Which region?"]


def _fake_aurora_readers(tmp_path, monkeypatch):
    parent = sys.modules.get('hermes_cli') or types.ModuleType('hermes_cli')
    monkeypatch.setitem(sys.modules, 'hermes_cli', parent)
    api = _load("_sp_test_aurora_readers", "dashboard/plugin_api.py")
    rows = {"s1": {"id": "s1", "profile_name": "default", "parent_session_id": "parent-a"},
            "s2": {"id": "s2", "profile_name": "default", "parent_session_id": None}}
    calls = []
    fake = types.ModuleType("hermes_cli.aurora_sessions")
    fake.is_aurora_primary_enabled = lambda: True
    fake.aurora_cp_url = lambda: 'http://127.0.0.1:9'
    fake._aurora_cp_token = lambda: 'test-token'
    def batch(ids, *, profile_name, include_lineage=False):
        assert profile_name == 'default'
        calls.extend(ids)
        return {sid: rows[sid] for sid in ids if sid in rows}
    fake.get_sessions_batch = batch
    fake.get_session = lambda sid: pytest.fail('panel must use the scoped batch capability')
    fake.list_sessions = lambda **kw: pytest.fail("must not scan all 5000 sessions")
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_sessions", fake)
    monkeypatch.setattr(parent, "aurora_sessions", fake, raising=False)
    r = api.CoreReaders.__new__(api.CoreReaders)
    r._state_db = tmp_path / 'state.db'
    r._aurora_sessions_lock = threading.Lock()
    r._aurora_io_lock = threading.Lock()
    r._aurora_io = None
    r._aurora_sessions_cache = collections.OrderedDict()
    r.conn = lambda path: None
    r._aurora_profile_gateway = lambda: ('default', '')
    r._session_credential = lambda url: 'test-token'
    return api, r, rows, calls


def test_aurora_rows_only_read_requested_ids_and_reuse_short_cache(tmp_path, monkeypatch):
    api, r, rows, calls = _fake_aurora_readers(tmp_path, monkeypatch)
    clock = [10.0]
    monkeypatch.setattr(api.time, "monotonic", lambda: clock[0])
    assert r._aurora_session_rows(["s1", "s2", "s1"]) == rows
    assert r._aurora_session_rows(["s2", "s1"]) == rows
    assert calls == ["s1", "s2"]
    rows["s1"] = {**rows["s1"], "parent_session_id": "parent-b"}
    clock[0] += 4
    assert r._aurora_session_rows(["s1"])["s1"] == rows["s1"]
    assert calls == ["s1", "s2", "s1"]


def test_aurora_membership_stamp_moves_when_parent_changes(tmp_path, monkeypatch):
    api, r, rows, calls = _fake_aurora_readers(tmp_path, monkeypatch)
    clock = [10.0]
    monkeypatch.setattr(api.time, "monotonic", lambda: clock[0])
    before = r.panel_stamp("s1")
    assert before[2] == "parent-a"
    assert r.panel_stamps(["s1"])["s1"] == before
    rows["s1"] = {**rows["s1"], "parent_session_id": "parent-b"}
    clock[0] += 4
    after = r.panel_stamps(["s1"])["s1"]
    assert after[2] == "parent-b" and after != before
    assert r.panel_stamp("s1") == after





def test_aurora_read_failure_is_not_cached_as_session_deletion(tmp_path, monkeypatch):
    api, r, rows, calls = _fake_aurora_readers(tmp_path, monkeypatch)
    fake = sys.modules['hermes_cli.aurora_sessions']
    def unavailable(ids, **kwargs):
        raise RuntimeError('Aurora unavailable')
    monkeypatch.setattr(fake, 'get_sessions_batch', unavailable)
    with pytest.raises(RuntimeError, match='Aurora unavailable'):
        r._aurora_session_rows(['s1', 's2'])
    assert not r._aurora_sessions_cache
    monkeypatch.setattr(fake, 'get_sessions_batch', lambda ids, **kw: {sid: rows[sid] for sid in ids if sid in rows})
    assert 's1' in r._aurora_session_rows(['s1'])


def test_aurora_cache_is_bounded_and_results_do_not_mutate_cached_rows(tmp_path, monkeypatch):
    api, r, rows, calls = _fake_aurora_readers(tmp_path, monkeypatch)
    out = r._aurora_session_rows(['s1'])
    out['s1']['parent_session_id'] = 'mutated'
    assert r._aurora_session_rows(['s1'])['s1']['parent_session_id'] == 'parent-a'
    r._aurora_session_rows([f'missing-{i}' for i in range(600)])
    assert len(r._aurora_sessions_cache) == 512


def test_aurora_session_rows_uses_batch_fetch_and_propagates_failure(tmp_path, monkeypatch):
    api, r, rows, calls = _fake_aurora_readers(tmp_path, monkeypatch)
    fake = sys.modules['hermes_cli.aurora_sessions']
    rows['s3'] = {'id': 's3', 'profile_name': 'default', 'parent_session_id': None}
    batch_calls = []

    def fake_batch(ids, **kwargs):
        batch_calls.append(list(ids))
        return {sid: rows[sid] for sid in ids if sid in rows}

    monkeypatch.setattr(fake, 'get_sessions_batch', fake_batch, raising=False)
    monkeypatch.setattr(fake, 'get_session', lambda sid: pytest.fail('must use get_sessions_batch when available'))
    clock = [10.0]
    monkeypatch.setattr(api.time, 'monotonic', lambda: clock[0])

    # 3 uncached IDs (+ duplicate + missing) -> 1 single batch HTTP call.
    out = r._aurora_session_rows(['s1', 's2', 's3', 'missing', 's1'])
    assert out == rows
    assert batch_calls == [['s1', 's2', 's3', 'missing']]

    # Warm cache hit within 3s -> 0 additional calls.
    assert r._aurora_session_rows(['s3', 's1', 'missing']) == {k: rows[k] for k in ('s1', 's3')}
    assert len(batch_calls) == 1

    # Batch read failure propagates and is never cached as deletion.
    clock[0] += 4.0
    def fail_batch(ids, **kwargs):
        raise RuntimeError('batch unavailable')
    monkeypatch.setattr(fake, 'get_sessions_batch', fail_batch)
    with pytest.raises(RuntimeError, match='batch unavailable'):
        r._aurora_session_rows(['s1', 's4'])
    assert 's4' not in r._aurora_sessions_cache

    # Malformed non-dict batch return also fails closed rather than caching deletion.
    monkeypatch.setattr(fake, 'get_sessions_batch', lambda ids, **kwargs: None)
    with pytest.raises(TypeError, match='expected dict'):
        r._aurora_session_rows(['s5'])
    assert 's5' not in r._aurora_sessions_cache


def test_aurora_primary_lineage_and_retired_runtime_inputs(tmp_path, monkeypatch):
    api, r, rows, calls = _fake_aurora_readers(tmp_path, monkeypatch)
    fake = sys.modules['hermes_cli.aurora_sessions']
    rows['root'] = {'id': 'root', 'profile_name': 'default', 'parent_session_id': None, '_lineage_ids': ['root', 's1']}
    rows['s1'] = {'id': 's1', 'profile_name': 'default', 'parent_session_id': 'root', '_lineage_ids': ['root', 's1']}
    r._local = threading.local()
    r.home_context = None
    r.require_scope = lambda _name: None

    # No SessionDB or state.db should ever be imported/opened under Aurora primary.
    monkeypatch.setitem(sys.modules, 'hermes_state', None)

    assert r.lineage('s1') == ['s1', 'root']
    assert r.runtime_inputs('s1', ['s1', 'root']) == {'outcome_json': None, 'processes': []}
    assert calls == ['s1']


def test_aurora_primary_session_tasks_card_fail_closed_and_done_skips_run_stats(tmp_path, monkeypatch):
    api, r, rows, calls = _fake_aurora_readers(tmp_path, monkeypatch)
    r._local = threading.local()
    r.home_context = None
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    # A prior real-client test may have populated the parent package attribute.
    # Block both import caches so this actually exercises missing-core refusal.
    parent = sys.modules['hermes_cli']
    monkeypatch.delattr(parent, 'aurora_kanban', raising=False)
    monkeypatch.setitem(sys.modules, 'hermes_cli.aurora_kanban', None)

    monkeypatch.setattr(r, '_aurora_cp_session_tasks', lambda ids, st: (_ for _ in ()).throw(RuntimeError('cp tasks down')))
    with pytest.raises(RuntimeError, match='cp tasks down'):
        r._session_tasks(['s1'], ('ready',))

    monkeypatch.setattr(r, '_aurora_cp_card_detail', lambda cid, board: (_ for _ in ()).throw(RuntimeError('cp card down')))
    with pytest.raises(RuntimeError, match='cp card down'):
        r._card('t_1', 'default')

    monkeypatch.setattr(r, '_session_tasks', lambda ids, st: [{'id': 't_1', 'status': 'done', 'board': 'default'}])
    assert r.done(['s1']) == [{'id': 't_1', 'status': 'done', 'board': 'default'}]

def test_batch_lineages_consumes_one_snapshot_even_for_missing_rows(tmp_path, monkeypatch):
    api, reader, rows, calls = _fake_aurora_readers(tmp_path, monkeypatch)
    reader._local = threading.local()
    monkeypatch.setattr(reader, '_aurora_pass_client', lambda scope: None)
    rows['s1']['_lineage_ids'] = ['s1', 'parent-a']
    with reader.batch(['s1', 'missing']):
        assert reader.lineage('s1') == ['s1', 'parent-a']
        assert reader.lineage('missing') == ['missing']
    assert calls == ['s1', 'missing']


def test_batch_lineage_failure_is_not_retried_per_session(tmp_path, monkeypatch):
    api, reader, rows, calls = _fake_aurora_readers(tmp_path, monkeypatch)
    reader._local = threading.local()
    monkeypatch.setattr(reader, '_aurora_pass_client', lambda scope: None)
    attempts = []
    def fail(ids, **kw):
        attempts.append(list(ids))
        raise TimeoutError('batch unavailable')
    monkeypatch.setattr(reader, '_aurora_session_rows', fail)
    depths = []
    with reader.batch(['s1', 's2', 'missing']):
        for sid in ['s1', 's2', 'missing'] * 10:
            with pytest.raises(TimeoutError, match='batch unavailable') as caught:
                reader.lineage(sid)
            frames = []
            tb = caught.value.__traceback__
            while tb is not None:
                frames.append(tb.tb_frame.f_code.co_name)
                tb = tb.tb_next
            assert 'fail' in frames  # retain the original failed read for diagnosis
            depths.append(len(frames))
    assert len(set(depths)) == 1  # replay must not append every prior session's frames
    assert attempts == [['s1', 's2', 'missing']]
    assert reader._local.batch is None
