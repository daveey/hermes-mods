"""Tests for feed snapshot slimming, card/row trimming, and the cold-focus fast path."""
import json
import threading
import time
from pathlib import Path

from test_feed import Readers, detail, feedmod, make
from test_routes import load

Feed = feedmod.Feed
API_PATH = Path(__file__).resolve().parents[1] / 'dashboard' / 'plugin_api.py'


def test_snapshot_omits_heavy_cards_and_done_but_preserves_refs_and_wire_restore():
    f, r, pushed, t = make()
    done_rows = [
        {'id': f't_done_{i}', 'title': f'Done {i}', 'status': 'done', 'board': 'default',
         'session': 'S1', 'completed_at': 1000 + i, 'result': 'ok ' * 400}
        for i in range(40)
    ]
    r.done = lambda ids: list(done_rows) if 'S1' in ids else []
    r.cards['t_ccccccc3'] = {
        **detail('t_ccccccc3', 'running', session='S9'),
        'extra_blob': 'x' * 50_000,
    }
    f.changes(['S1'])
    in_memory_bytes = len(json.dumps(f.bundles['S1']['bundle'], default=str))
    expected_refs = set(f.bundles['S1']['refs'])
    assert 't_ccccccc3' in expected_refs and 't_done_0' in expected_refs

    snap = json.loads(json.dumps(f.snapshot()))
    held_snap = snap['bundles']['S1']
    assert held_snap['bundle']['cards'] == {}
    assert held_snap['bundle']['done'] == []
    assert set(held_snap['refs']) == expected_refs
    snap_bytes = len(json.dumps(held_snap['bundle'], default=str))
    assert snap_bytes < in_memory_bytes * 0.5, f'expected >50% reduction ({snap_bytes} vs {in_memory_bytes})'

    restored = Feed(r, emit=pushed.append, clock=lambda: t['now']).restore(snap)
    assert restored.bundles['S1']['refs'] == expected_refs
    wire_out = json.loads(restored.changes_bytes(['S1']))
    assert 'S1' in wire_out['bundles']
    assert wire_out['bundles']['S1']['model']['version'] == 1

    # Next tick recomputes full cards and done and vouches for S1.
    restored.tick()
    assert 't_ccccccc3' in restored.bundles['S1']['bundle']['cards']
    assert len(restored.bundles['S1']['bundle']['done']) == 40
    assert restored._bundle_fresh('S1', t['now'])


def test_slim_task_row_and_trim_card_detail_strip_bloat_and_keep_contract_fields():
    api = load('_spf_fastpath_trim', API_PATH)

    open_row = {
        'id': 't_open_1', 'status': 'running', 'title': 'Work',
        'last_heartbeat_at': 12345,
        'body': 'huge prompt ' * 500,
        'result': 'stale partial result ' * 200,
        'comments': [{'id': 'c1', 'body': 'x' * 5000}],
        'attachments': [{'name': 'big.log'}],
        'metadata': {'wip_branch': 'feat/x', 'wip_commit_sha': 'abc123', 'repo_url': 'https://example/r',
                     'huge_blob': 'y' * 10000},
    }
    done_row = {
        'id': 't_done_1', 'status': 'done', 'title': 'Finished',
        'body': 'huge prompt ' * 500,
        'result': 'R' * 1200,
        'metadata': {'unrelated': 'z' * 5000},
    }
    slimmed = api._calm([open_row, done_row])
    s_open, s_done = slimmed
    assert 'body' not in s_open and 'last_heartbeat_at' not in s_open
    assert 'result' not in s_open and 'comments' not in s_open and 'attachments' not in s_open
    assert s_open['metadata'] == {'wip_branch': 'feat/x', 'wip_commit_sha': 'abc123', 'repo_url': 'https://example/r'}
    assert 'body' not in s_done and 'metadata' not in s_done
    assert len(s_done['result']) == api._MAX_RESULT_CHARS + 1 and s_done['result'].endswith('…')

    rec = {
        'board': 'example',
        'detail': {
            'task': {
                'id': 't_1', 'status': 'blocked', 'body': 'B' * 5000,
                'comments': [{'id': f'c{i}', 'body': 'C' * 2000} for i in range(25)],
                'events': [{'id': f'e{i}'} for i in range(60)],
                'runs': [{'id': f'r{i}'} for i in range(25)],
                'metadata': {'repo_url': 'https://example/r', 'junk': 'J' * 5000},
            },
            'comments': [{'id': f'c{i}', 'body': 'C' * 2000} for i in range(25)],
            'events': [{'id': f'e{i}', 'kind': 'blocked'} for i in range(60)],
            'runs': [{'id': f'r{i}', 'status': 'failed', 'error': 'E' * 2000, 'metadata': {'trace': 'T' * 5000}}
                     for i in range(25)],
            'attachments': [{'id': 'a1'}],
        },
    }
    trimmed = api.CoreReaders._trim_card_detail(rec)
    d = trimmed['detail']
    assert len(d['comments']) == api.CoreReaders._MAX_CARD_COMMENTS
    assert all(len(c['body']) == api.CoreReaders._MAX_TEXT_CHARS + 1 for c in d['comments'])
    assert len(d['events']) == api.CoreReaders._MAX_CARD_EVENTS
    assert len(d['runs']) == api.CoreReaders._MAX_CARD_RUNS
    assert all(len(run['error']) == api.CoreReaders._MAX_TEXT_CHARS + 1 and 'metadata' not in run for run in d['runs'])
    assert d['attachments'] == []
    assert 'body' not in d['task'] and 'comments' not in d['task'] and 'events' not in d['task'] and 'runs' not in d['task']
    assert d['task']['metadata'] == {'repo_url': 'https://example/r'}


def test_cold_focus_fastpath_hydrates_new_session_while_full_tick_is_blocked():
    r = Readers()
    r.lineages['S_heavy'] = ['S_heavy']
    r.lineages['S_new'] = ['S_new']
    heavy_entered = threading.Event()
    heavy_release = threading.Event()
    orig_linked = r.linked

    def slow_linked(ids):
        if 'S_heavy' in ids:
            heavy_entered.set()
            heavy_release.wait(5.0)
        return orig_linked(ids)

    r.linked = slow_linked
    pushed = []
    f = Feed(r, emit=pushed.append)
    f.watch(['S_heavy'])

    tick_thread = threading.Thread(target=f.tick, daemon=True)
    tick_thread.start()
    assert heavy_entered.wait(2.0), 'tick should be blocked on S_heavy'
    try:
        # Brand-new session arrives via single-session peek while S_heavy tick is stuck.
        first = json.loads(f.changes_bytes(['S_new']))
        assert first['bundles'] == {}
        assert f._cold_focus_wake.is_set()

        # Fast-path hydrates S_new immediately without waiting for S_heavy.
        fast_readers = Readers()
        fast_readers.lineages['S_new'] = ['S_new']
        count = f.hydrate_cold_focus(readers=fast_readers)
        assert count == 1
        second = json.loads(f.changes_bytes(['S_new']))
        assert 'S_new' in second['bundles']
        assert second['bundles']['S_new']['model']['version'] == 1
        assert second['bundles']['S_new']['model']['freshness']['trusted'] is True
        assert any('S_new' in (p.get('bundles') or {}) for p in pushed)
        assert tick_thread.is_alive(), 'S_heavy tick should still be blocked'
    finally:
        heavy_release.set()
        tick_thread.join(2.0)


def test_cold_focus_fastpath_triggers_on_visible_session_and_run_cold_thread():
    api = load('_spf_fastpath_cold_lane', API_PATH)
    r = Readers()
    r.lineages['S_brand_new'] = ['S_brand_new']
    r.lineages['S_bg'] = ['S_bg']
    pushed = []
    f = Feed(r, emit=pushed.append)

    class FastReaders(Readers):
        def __init__(self):
            super().__init__()
            self.lineages['S_brand_new'] = ['S_brand_new']
        def release(self):
            pass

    orig_cr = api.CoreReaders
    api.CoreReaders = FastReaders
    t = threading.Thread(target=api._run_cold, args=(f,), daemon=True)
    t.start()
    try:
        # Multi-session request with visible_session pointing to an uncached session.
        f.changes_bytes(['S_brand_new', 'S_bg'], visible_session='S_brand_new', subscriber='win-1')
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if 'S_brand_new' in json.loads(f.changes_bytes(['S_brand_new']))['bundles']:
                break
            time.sleep(0.01)
        out = json.loads(f.changes_bytes(['S_brand_new', 'S_bg']))
        assert 'S_brand_new' in out['bundles']
        assert 'S_bg' not in out['bundles'], 'fast path hydrates only the focused cold session'
    finally:
        f.stopped.set()
        t.join(2.0)
        api.CoreReaders = orig_cr


def test_restored_stripped_bundle_preserves_model_and_refs_across_age_and_canonical_passes():
    f, r, pushed, t = make()
    done_rows = [
        {'id': f't_done_{i}', 'title': f'Done {i}', 'status': 'done', 'board': 'default',
         'session': 'S1', 'completed_at': 1000 + i, 'result': 'ok'}
        for i in range(5)
    ]
    r.done = lambda ids: list(done_rows) if 'S1' in ids else []
    r.decision_inputs = lambda session, lineage: {'outcome_json': {'status': 'idle', 'at': t['now']}, 'requests': []}
    f.changes(['S1'])
    orig_done_ids = [row['id'] for row in f.bundles['S1']['bundle']['model']['sections']['done']]
    orig_refs = set(f.bundles['S1']['refs'])
    assert len(orig_done_ids) == 5 and 't_done_0' in orig_refs and 't_ccccccc3' in orig_refs

    snap = json.loads(json.dumps(f.snapshot()))
    restored = Feed(r, emit=pushed.append, clock=lambda: t['now']).restore(snap)
    assert 'S1' in restored._reissue

    # 1. age_only pass must not re-reduce restored stripped bundle into a hollowed-out model.
    t['now'] += 10
    restored._publish({}, age_only=True)
    assert [row['id'] for row in restored.bundles['S1']['bundle']['model']['sections']['done']] == orig_done_ids
    assert restored.bundles['S1']['refs'] == orig_refs

    # 2. canonical_only decision pass before first full tick must update outcome_json without hollowing model or refs.
    t['now'] += 5
    r.decision_inputs = lambda session, lineage: {'outcome_json': {'status': 'done', 'at': t['now']}, 'requests': []}
    restored.refresh_decisions()
    assert restored.bundles['S1']['bundle']['outcome_json']['status'] == 'done'
    assert [row['id'] for row in restored.bundles['S1']['bundle']['model']['sections']['done']] == orig_done_ids
    assert restored.bundles['S1']['refs'] == orig_refs

    # 3. Full tick hydrates cards/done and clears _reissue.
    restored.tick()
    assert 'S1' not in restored._reissue
    assert [row['id'] for row in restored.bundles['S1']['bundle']['model']['sections']['done']] == orig_done_ids
    assert restored.bundles['S1']['refs'] == orig_refs


def test_run_cold_does_not_clear_shared_cold_focus_wake_on_stop():
    api = load('_spf_fastpath_stop_wake', API_PATH)
    r = Readers()
    prev = Feed(r, emit=lambda p: None)

    class NoopReaders(Readers):
        def release(self):
            pass

    orig_cr = api.CoreReaders
    api.CoreReaders = NoopReaders
    entered_wait = threading.Event()
    orig_wait = prev._cold_focus_wake.wait

    def tracked_wait(*args, **kwargs):
        entered_wait.set()
        return orig_wait(*args, **kwargs)

    prev._cold_focus_wake.wait = tracked_wait
    t = threading.Thread(target=api._run_cold, args=(prev,), daemon=True)
    t.start()
    try:
        assert entered_wait.wait(2.0)
        # Resuming into a successor stops prev (waking shared _cold_focus_wake).
        succ = Feed(r, emit=lambda p: None).resume(prev)
        t.join(2.0)
        assert not t.is_alive()
        assert succ._cold_focus_wake is prev._cold_focus_wake
        assert succ._cold_focus_wake.is_set(), 'stopped predecessor must not clear shared _cold_focus_wake'
    finally:
        prev.stopped.set()
        t.join(2.0)
        api.CoreReaders = orig_cr
