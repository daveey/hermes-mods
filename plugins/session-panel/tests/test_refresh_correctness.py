"""Regressions for composed cache expiry and finite safety-capture retries."""
import pytest

from test_producer_floor import configured
from test_selective_producer import load_api


@pytest.mark.parametrize('carry', [False, True])
def test_safety_capture_failure_respects_finite_backoff_and_retains_owed_work(carry):
    f, r, clock, calls = configured()
    if carry:
        f._producer_carry = {'S1'}
    start = clock['now']
    clock['now'] += 30
    original = f._panel_dirty
    f._producer_pending['S1'] = clock['now']
    def fail(_):
        raise OSError('source capture failed')
    f._panel_dirty = fail
    for attempt in range(8):
        with pytest.raises(OSError):
            f.tick()
        due = f._due(clock['now'])
        if attempt < 3:
            assert due[0] == pytest.approx((0.1, 0.2, 0.4)[attempt])
            clock['now'] += due[0]
        else:
            assert due == (None, None)
        assert f._producer_at['S1'] == start
        assert 'S1' in f._producer_pending
        assert len(calls) == 1
    # A real source event still settles the same owed work after exhaustion.
    f._panel_dirty = original
    r.stamp += 1
    f.tick()
    assert len(calls) == 2
    assert not f._producer_pending
    assert f._admission_failures == 0
    assert f._due(clock['now'])[0] == pytest.approx(30)
