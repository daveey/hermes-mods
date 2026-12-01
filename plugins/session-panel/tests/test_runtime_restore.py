"""A restored chat's carried process evidence is re-captured by the runtime lane after a serve restart.

[t_ac5b75b41785415c] A serve restart restored a chat holding a process observation from the previous
process. That process exited after the restart. The chat then kept a dead process "running" and a stale
green outcome for 40+ minutes. The runtime capture ran only after the chat's canonical decision read
succeeded, so a chat whose user-steps read kept failing never re-probed its processes, and the failure was
logged at DEBUG only.
"""
import json
import logging

from test_feed import feedmod, make
from test_runtime_due import Procs


def _roundtrip(snap):
    return json.loads(json.dumps(snap))


def held(f, s):
    return [x['id'] for x in f.bundles[s]['bundle'].get('processes') or ()]


def outcome(f, s):
    return (f.bundles[s]['bundle'].get('outcome_json') or {}).get('status')


class Runtime(Procs):
    """Process probes whose outcome follows the chat's live processes, as core's refresh_outcome does."""
    def capture(self, session, lineage):
        fresh = super().capture(session, lineage)
        fresh['outcome_json'] = {'status': 'running' if fresh['processes'] else 'done', 'at': self.clock['now']}
        return fresh


def restored(*, process):
    """A feed restored from a snapshot the previous serve process saved, with `process` held for S1."""
    old, r, pushed, t = make()
    p = Runtime(r, t)
    old.changes(['S1', 'S2'])
    if process:
        p.write(S1=['proc_a'])
        old.refresh_decisions()
        assert held(old, 'S1') == ['proc_a'] and outcome(old, 'S1') == 'running'
    else:
        p.write(S1=['proc_old'])
        old.refresh_decisions()
        p.write(S1=[])
        old.refresh_decisions()
        assert held(old, 'S1') == [] and outcome(old, 'S1') == 'done'
    snap = _roundtrip(old.snapshot())
    t['now'] += 80  # the restart: the carried observation is older than its lease
    new = feedmod.Feed(r, emit=pushed.append, clock=lambda: t['now']).restore(snap)
    new.changes(['S1', 'S2'])  # the Desktop re-registers its watch
    return new, r, p, t


def run_lanes(f, t, seconds, *, tick=True):
    """Alternate board sweeps with decision passes, as the serve's two lanes do, for `seconds`."""
    end = t['now'] + seconds
    while t['now'] < end:
        if tick:
            f.tick()
        f.refresh_decisions()
        t['now'] += 1


def test_restored_process_that_exits_after_the_restart_clears_within_reprobe():
    f, r, p, t = restored(process=True)
    assert held(f, 'S1') == ['proc_a']
    started = t['now']
    p.write(S1=[])  # exits after the restart: its fingerprint None equals a never-captured None
    run_lanes(f, t, feedmod.RUNTIME_REPROBE_S, tick=False)
    assert held(f, 'S1') == []
    assert outcome(f, 'S1') == 'done'
    assert f.bundles['S1']['bundle']['outcome_json']['at'] >= started, 'outcome refreshed after the restart'


def test_birth_after_the_restart_turns_the_outcome_non_done():
    f, r, p, t = restored(process=False)
    assert outcome(f, 'S1') == 'done'
    p.write(S1=['proc_new'])
    run_lanes(f, t, 2)
    assert held(f, 'S1') == ['proc_new']
    assert outcome(f, 'S1') == 'running'


def test_failing_decision_read_does_not_freeze_process_evidence(caplog):
    f, r, p, t = restored(process=True)
    good = r.decision_inputs
    def decisions(session, lineage):
        if session == 'S1':
            raise OSError('user-steps owner lookup unavailable')
        return good(session, lineage)
    r.decision_inputs = decisions
    started = t['now']
    p.write(S1=[])
    with caplog.at_level(logging.WARNING):
        run_lanes(f, t, feedmod.RUNTIME_REPROBE_S, tick=False)
    assert held(f, 'S1') == [], 'the runtime capture publishes even though the decision read fails'
    assert outcome(f, 'S1') == 'done' and f.bundles['S1']['bundle']['outcome_json']['at'] >= started
    assert 'S1' in f._decision_failures, 'the failed decision read stays unvouched'
    warned = [rec for rec in caplog.records if 'S1' in rec.getMessage() and rec.levelno == logging.WARNING]
    assert len(warned) == 1, 'a failure streak is reported once at WARNING, not every retry'
    # A birth while decisions still fail is captured too.
    p.write(S1=['proc_b'])
    run_lanes(f, t, 2, tick=False)
    assert held(f, 'S1') == ['proc_b'] and outcome(f, 'S1') == 'running'
    # Recovery clears the failure.
    r.decision_inputs = good
    run_lanes(f, t, 5, tick=False)
    assert 'S1' not in f._decision_failures


def test_failing_decision_read_without_runtime_work_publishes_nothing():
    f, r, p, t = restored(process=False)
    def down(session, lineage):
        raise OSError('down')
    r.decision_inputs = down
    rev = f.bundles['S1']['rev']
    run_lanes(f, t, 3, tick=False)
    assert f.bundles['S1']['rev'] == rev, 'a decision failure alone never publishes carried inputs'
    assert 'S1' in f._decision_failures


def test_first_failed_decision_read_on_runtime_path_is_never_pushed_trusted():
    """Without restore: a watched, trusted chat whose decision read starts failing in the same pass as a
    runtime capture must publish that revision unvouched, not list it as fresh."""
    f, r, pushed, t = make()
    p = Runtime(r, t)
    f.changes(['S1', 'S2'])
    f._panel_subscribers['window'] = ('S1', t['now'] + 1000)
    f.refresh_decisions()
    assert 'S1' not in f._decision_failures
    good = r.decision_inputs
    def decisions(session, lineage):
        if session == 'S1':
            raise OSError('storage_unavailable')
        return good(session, lineage)
    r.decision_inputs = decisions
    p.write(S1=['proc_a'])
    del pushed[:]
    f.refresh_decisions()
    assert held(f, 'S1') == ['proc_a'], 'the runtime capture still publishes'
    assert 'S1' in f._decision_failures
    assert all('S1' not in (push.get('fresh') or ()) for push in pushed), pushed
    wire = json.loads(f.changes_bytes(['S1']))['bundles']['S1']['model']['freshness']
    assert wire['trusted'] is False


def test_flapping_lane_failures_stay_rate_limited(caplog):
    """A source alternating failure and success warns at most once per LANE_WARN_EVERY_S, and only a
    streak that warned logs its recovery."""
    f, r, p, t = make()[0], None, None, None
    with caplog.at_level(logging.INFO):
        for _ in range(20):
            f._note_lane_failure('decision', 'S1', OSError('database is locked'))
            f._note_lane_recovered('decision', 'S1')
    mine = [rec for rec in caplog.records if 'S1' in rec.getMessage()]
    assert [rec.levelno for rec in mine] == [logging.WARNING, logging.INFO]
    f._forget('S1')
    assert not any(k[1] == 'S1' for k in f.__dict__.get('_lane_warned', {}))
