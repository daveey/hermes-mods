"""Token cost per slot and the slots each limit allows against hand-computed fixtures."""
import pytest

from throughput_under_test import slots as S


def test_plan_hand_computed():
    # 900 s window. worker-1: 900k tokens over 9000 busy slot-seconds = 100 tokens per slot-second, 10 busy slots.
    # hub: 100k over 1000 = 100. worker-a1: 20k tokens but only 120 busy seconds: no cost of its own -> median 100.
    usage = {"worker-1": 900_000.0, "hub": 100_000.0, "worker-a1": 20_000.0}
    busy = {"worker-1": 9000.0, "hub": 1000.0, "worker-a1": 120.0}
    got = S.plan(1000.0, usage, busy)
    total, even = 1_020_000.0, 1 / 3
    share_w1 = S.EVEN_SHARE * even + (1 - S.EVEN_SHARE) * 900_000.0 / total
    assert got["worker-1"]["share"] == pytest.approx(share_w1, abs=1e-4)
    assert got["worker-1"]["tokens_per_slot_per_s"] == 100.0 and got["worker-1"]["cost_source"] == "measured"
    assert got["worker-1"]["by_throttle"] == int(share_w1 * 1000.0 / 100.0) == 7
    assert got["worker-1"]["avg_busy"] == 10.0 and "by_pacing" not in got["worker-1"]
    assert got["worker-1"]["allowed"] == 7
    assert got["worker-a1"]["cost_source"] == "fleet_median" and got["worker-a1"]["tokens_per_slot_per_s"] == 100.0
    assert sum(g["share"] for g in got.values()) == pytest.approx(1.0, abs=1e-3)


def test_plan_no_cap_zero_cap_and_unknown_cost():
    usage, busy = {"worker-1": 900_000.0}, {"worker-1": 9000.0}
    assert S.plan(None, usage, busy)["worker-1"]["allowed"] is None            # throttle off: nothing crossed out
    zero = S.plan(0.0, usage, busy)["worker-1"]
    assert (zero["by_throttle"], zero["allowed"]) == (0, 0)                    # level 100 %: every slot crossed out
    assert S.plan(1000.0, usage, busy)["worker-1"]["allowed"] == 10            # 1000 tokens/s / 100 per slot
    cold = S.plan(1000.0, {"worker-a3": 0.0}, {})["worker-a3"]                 # nothing measured anywhere
    assert cold["tokens_per_slot_per_s"] is None and cold["cost_source"] is None and cold["allowed"] is None


pytestmark = pytest.mark.usefixtures("sqlite_stores")
