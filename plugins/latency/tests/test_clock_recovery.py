"""Clock policy: finite same-origin recovery, never silent future arrival loss."""
import json
from unittest.mock import patch
import pytest
from test_canonical import canonical, UNTIL, values
from test_histogram_state import histogram


def complete(snap):
    return values(snap, 'complete')[0][1]


@pytest.mark.parametrize('owner,mono', [('same', 1), ('foreign', 10000), ('same', 10000)])
def test_unwitnessed_gap_recovers_with_bounded_stability(owner, mono):
    with patch.object(canonical.time, 'monotonic', return_value=10000), patch.object(canonical.socket, 'gethostname', return_value='same'):
        raw, first = canonical.update(None, [('m', 'h', 1, 5)], 0, UNTIL, UNTIL)
    for minute in range(17):
        wall = UNTIL + 7200 + minute * 60
        with patch.object(canonical.time, 'monotonic', return_value=mono + minute * 60), patch.object(canonical.socket, 'gethostname', return_value=owner):
            raw, snap = canonical.update(raw, [('m', 'h', 1, 5)], 0, wall, wall)
        assert snap[0] == first[0]
        assert json.loads(raw)['metrics'] == {'m': 1}
        assert complete(snap) == int(minute >= 16)


def test_threshold_owner_and_reboot_are_not_ignored():
    with patch.object(canonical.time, 'monotonic', return_value=10000), patch.object(canonical.socket, 'gethostname', return_value='same'):
        raw, _ = canonical.update(None, [], 0, UNTIL, UNTIL)
    for owner, mono in [('foreign', 17200), ('same', 1), ('same', 10060)]:
        with patch.object(canonical.time, 'monotonic', return_value=mono), patch.object(canonical.socket, 'gethostname', return_value=owner):
            _, snap = canonical.update(raw, [], 0, UNTIL + 7200, UNTIL + 7200)
        assert complete(snap) == 0


def test_backward_clock_correction_after_confirmed_leap_recovers():
    raw = None
    for minute in range(18):
        wall = UNTIL if minute == 0 else UNTIL + 86400 + minute * 60
        with patch.object(canonical.time, 'monotonic', return_value=minute * 60):
            raw, snap = canonical.update(raw, [], 0, wall, wall)
    origin = snap[0]
    for minute in range(17):
        wall = UNTIL + (minute + 18) * 60
        with patch.object(canonical.time, 'monotonic', return_value=(minute + 18) * 60):
            raw, snap = canonical.update(raw, [], 0, wall, wall)
        assert snap[0] == origin
        assert complete(snap) == int(minute >= 16)
        assert int(snap[1][0][1]['timeUnixNano']) <= wall * 10**9 + 10**6


def test_arrival_spike_is_counted_loss_not_future_timestamp():
    obs = [('hermes_turn_stage_seconds', {'stage': 'work', 'host': 'h'}, 1.5)] * 5
    raw = None
    for minute in range(21):
        wall = UNTIL + minute * 60
        observed = wall + 86400 if minute == 10 else wall
        with patch.object(histogram.time, 'time_ns', return_value=observed * 10**9), patch.object(histogram.time, 'monotonic', return_value=minute * 60):
            raw, snap = histogram.update(raw, obs)
        assert json.loads(raw)['at'] <= wall * 1000
    state = json.loads(raw)
    assert sum(row['count'] for row in state['rows'].values()) == 100
    assert state['drops']['stage_range'] == state['drops']['range'] == 5


def test_sampler_directly_refuses_v4():
    with pytest.raises(histogram.LegacyHistogramState):
        histogram.update(json.dumps({'version': 4}), [])
