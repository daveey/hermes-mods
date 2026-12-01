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


def test_inputs_read_uses_aurora_session_outcomes_when_state_db_conn_is_none(tmp_path):
    inputs = _load("_sp_test_inputs_aurora", "inputs.py")

    class FakeReader:
        home_context = None

        def state_db(self):
            return tmp_path / "state.db"

        def conn(self, _path):
            return None

        def _aurora_session_outcomes(self, ids):
            return {"sess-1": {"kind": "decision", "items": [{"card_id": "t_1"}]}} if "sess-1" in ids else {}

        def user_step_requests(self, _session, _lineage):
            return []

    out = inputs.read(FakeReader(), "sess-1", ["sess-1"])
    assert out["outcome_json"] == {"kind": "decision", "items": [{"card_id": "t_1"}]}
    assert "user-steps requests unavailable" not in out["input_errors"]
    assert "session outcome unavailable" not in out["input_errors"]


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
    rows = {"s1": {"id": "s1", "parent_session_id": "parent-a", "outcome": {"kind": "done"}},
            "s2": {"id": "s2", "parent_session_id": None, "outcome": {}}}
    calls = []
    fake = types.ModuleType("hermes_cli.aurora_sessions")
    fake.is_aurora_primary_enabled = lambda: True
    fake.get_session = lambda sid: calls.append(sid) or rows.get(sid)
    fake.list_sessions = lambda **kw: pytest.fail("must not scan all 5000 sessions")
    monkeypatch.setitem(sys.modules, "hermes_cli.aurora_sessions", fake)
    monkeypatch.setattr(parent, "aurora_sessions", fake, raising=False)
    r = api.CoreReaders.__new__(api.CoreReaders)
    r._state_db = tmp_path / 'state.db'
    r._aurora_sessions_lock = threading.Lock()
    r._aurora_sessions_cache = collections.OrderedDict()
    r.conn = lambda path: None
    return api, r, rows, calls


def test_aurora_outcomes_only_read_requested_ids_and_reuse_short_cache(tmp_path, monkeypatch):
    api, r, rows, calls = _fake_aurora_readers(tmp_path, monkeypatch)
    clock = [10.0]
    monkeypatch.setattr(api.time, "monotonic", lambda: clock[0])
    assert r._aurora_session_outcomes(["s1", "s2", "s1"]) == {"s1": {"kind": "done"}, "s2": {}}
    assert r._aurora_session_outcomes(["s2", "s1"]) == {"s1": {"kind": "done"}, "s2": {}}
    assert calls == ["s1", "s2"]
    rows["s1"] = {**rows["s1"], "outcome": {"kind": "waiting"}}
    clock[0] += 4
    assert r._aurora_session_outcomes(["s1"])["s1"] == {"kind": "waiting"}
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


def test_explicit_home_never_loads_global_pg_bridge(tmp_path, monkeypatch):
    api = _load("_sp_test_explicit_bridge", "dashboard/plugin_api.py")
    home = tmp_path / "explicit"
    home.mkdir()
    reader = api.CoreReaders.__new__(api.CoreReaders)
    reader.home_context = types.SimpleNamespace(home=home)
    reader._local = threading.local()
    reader._unavailable_lock = threading.Lock()
    reader._unavailable_hits = set()
    monkeypatch.setattr(api, "_load_pg_bridge", lambda path: pytest.fail("global bridge under explicit home"), raising=False)
    assert reader.conn(home / "user-steps" / "actions.sqlite3") is None
    with pytest.raises(Exception, match="outside_home_store"):
        reader.conn(tmp_path / "outside" / "actions.sqlite3")


def test_pg_bridge_loader_caches_module_and_invalidates_source_change(tmp_path):
    api = _load("_sp_test_bridge_cache", "dashboard/plugin_api.py")
    path = tmp_path / "pg_bridge.py"
    path.write_text("value = object()\n")
    first = api._load_pg_bridge(path)
    assert api._load_pg_bridge(path) is first
    path.write_text("value = object()\nchanged = True\n")
    assert api._load_pg_bridge(path) is not first


def test_aurora_read_failure_is_not_cached_as_session_deletion(tmp_path, monkeypatch):
    api, r, rows, calls = _fake_aurora_readers(tmp_path, monkeypatch)
    fake = sys.modules['hermes_cli.aurora_sessions']
    def unavailable(sid):
        raise RuntimeError('Aurora unavailable')
    monkeypatch.setattr(fake, 'get_session', unavailable)
    with pytest.raises(RuntimeError, match='Aurora unavailable'):
        r._aurora_session_outcomes(['s1', 's2'])
    assert not r._aurora_sessions_cache
    monkeypatch.setattr(fake, 'get_session', lambda sid: rows.get(sid))
    assert 's1' in r._aurora_session_outcomes(['s1'])


def test_aurora_cache_is_bounded_and_results_do_not_mutate_cached_rows(tmp_path, monkeypatch):
    api, r, rows, calls = _fake_aurora_readers(tmp_path, monkeypatch)
    out = r._aurora_session_outcomes(['s1'])
    out['s1']['kind'] = 'mutated'
    assert r._aurora_session_outcomes(['s1'])['s1']['kind'] == 'done'
    r._aurora_session_outcomes([f'missing-{i}' for i in range(600)])
    assert len(r._aurora_sessions_cache) == 512


def test_enabled_pg_bridge_failure_never_falls_back_to_sqlite(tmp_path, monkeypatch):
    api = _load('_sp_test_bridge_unavailable', 'dashboard/plugin_api.py')
    reader = api.CoreReaders.__new__(api.CoreReaders)
    reader._is_legacy_kanban_sqlite_path = lambda path: False
    def unavailable(*args, **kwargs):
        raise RuntimeError('bridge unavailable')
    monkeypatch.setattr(api, '_load_pg_bridge', lambda path: types.SimpleNamespace(open_user_steps_pg=unavailable))
    monkeypatch.setattr(api.sqlite3, 'connect', lambda *a, **kw: pytest.fail('stale SQLite fallback'))
    with pytest.raises(RuntimeError, match='bridge unavailable'):
        reader.conn(tmp_path / 'actions.sqlite3')


def test_aurora_session_rows_uses_batch_fetch_and_propagates_failure(tmp_path, monkeypatch):
    api, r, rows, calls = _fake_aurora_readers(tmp_path, monkeypatch)
    fake = sys.modules['hermes_cli.aurora_sessions']
    rows['s3'] = {'id': 's3', 'parent_session_id': None, 'outcome': {'kind': 'waiting'}}
    batch_calls = []

    def fake_batch(ids):
        batch_calls.append(list(ids))
        return {sid: rows[sid] for sid in ids if sid in rows}

    monkeypatch.setattr(fake, 'get_sessions_batch', fake_batch, raising=False)
    monkeypatch.setattr(fake, 'get_session', lambda sid: pytest.fail('must use get_sessions_batch when available'))
    clock = [10.0]
    monkeypatch.setattr(api.time, 'monotonic', lambda: clock[0])

    # 3 uncached IDs (+ duplicate + missing) -> 1 single batch HTTP call.
    out = r._aurora_session_outcomes(['s1', 's2', 's3', 'missing', 's1'])
    assert out == {'s1': {'kind': 'done'}, 's2': {}, 's3': {'kind': 'waiting'}}
    assert batch_calls == [['s1', 's2', 's3', 'missing']]

    # Warm cache hit within 3s -> 0 additional calls.
    assert r._aurora_session_outcomes(['s3', 's1', 'missing']) == {'s1': {'kind': 'done'}, 's3': {'kind': 'waiting'}}
    assert len(batch_calls) == 1

    # Batch read failure propagates and is never cached as deletion.
    clock[0] += 4.0
    def fail_batch(ids):
        raise RuntimeError('batch unavailable')
    monkeypatch.setattr(fake, 'get_sessions_batch', fail_batch)
    with pytest.raises(RuntimeError, match='batch unavailable'):
        r._aurora_session_outcomes(['s1', 's4'])
    assert 's4' not in r._aurora_sessions_cache

    # Malformed non-dict batch return also fails closed rather than caching deletion.
    monkeypatch.setattr(fake, 'get_sessions_batch', lambda ids: None)
    with pytest.raises(TypeError, match='expected dict'):
        r._aurora_session_outcomes(['s5'])
    assert 's5' not in r._aurora_sessions_cache


def test_inputs_read_batches_subagent_titles_and_isolates_fallback_errors(tmp_path, monkeypatch):
    inputs = _load('_sp_test_inputs_subagent_batch', 'inputs.py')

    def _fake_annotate(rows):
        rows[0]['execution_observations'] = [
            {'identity': {'kind': 'subagent', 'work_id': 'sub-1', 'gateway': 'gw', 'profile': 'default'}},
            {'identity': {'kind': 'subagent', 'work_id': 'sub-2', 'gateway': 'gw', 'profile': 'default'}},
        ]

    sub_mod = types.ModuleType('hermes_cli.subagent_session_activity')
    sub_mod.annotate_subagent_activity = _fake_annotate
    proc_mod = types.ModuleType('hermes_cli.process_session_activity')
    proc_mod.annotate_background_activity = lambda rows: rows
    parent = sys.modules.get('hermes_cli') or types.ModuleType('hermes_cli')
    monkeypatch.setitem(sys.modules, 'hermes_cli', parent)
    monkeypatch.setitem(sys.modules, 'hermes_cli.subagent_session_activity', sub_mod)
    monkeypatch.setitem(sys.modules, 'hermes_cli.process_session_activity', proc_mod)

    fake_as = types.ModuleType('hermes_cli.aurora_sessions')
    fake_as.is_aurora_primary_enabled = lambda: True
    batch_calls = []
    fake_as.get_sessions_batch = lambda ids: batch_calls.append(list(ids)) or {
        'sub-1': {'id': 'sub-1', 'title': 'Alpha'},
        'sub-2': {'id': 'sub-2', 'title': 'Beta'},
    }
    monkeypatch.setitem(sys.modules, 'hermes_cli.aurora_sessions', fake_as)
    monkeypatch.setattr(parent, 'aurora_sessions', fake_as, raising=False)

    class FakeReader:
        home_context = None

        def state_db(self):
            return tmp_path / 'state.db'

        def conn(self, _path):
            return None

        def _aurora_session_outcomes(self, ids):
            return {'sess-1': {}} if 'sess-1' in ids else {}

        def user_step_requests(self, _session, _lineage):
            return []

    # 1. Happy path: 1 batch call for both subagents.
    out = inputs.read(FakeReader(), 'sess-1', ['sess-1'])
    assert [s['title'] for s in out['subagents']] == ['Alpha', 'Beta']
    assert batch_calls == [['sub-1', 'sub-2']]
    assert 'subagent title unavailable' not in out['input_errors']

    # 2. Malformed non-dict batch return records error and falls back to default title.
    fake_as.get_sessions_batch = lambda ids: None
    out_err = inputs.read(FakeReader(), 'sess-1', ['sess-1'])
    assert [s['title'] for s in out_err['subagents']] == ['Sub-agent', 'Sub-agent']
    assert out_err['input_errors'].count('subagent title unavailable') == 2

    # 3. Fallback when get_sessions_batch is absent isolates per-subagent errors.
    delattr(fake_as, 'get_sessions_batch')
    def get_one(wid):
        if wid == 'sub-2':
            raise RuntimeError('boom')
        return {'id': wid, 'title': 'Alpha'}
    fake_as.get_session = get_one
    out_fb = inputs.read(FakeReader(), 'sess-1', ['sess-1'])
    assert [s['title'] for s in out_fb['subagents']] == ['Alpha', 'Sub-agent']
    assert out_fb['input_errors'].count('subagent title unavailable') == 1
