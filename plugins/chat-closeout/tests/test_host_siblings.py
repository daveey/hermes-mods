"""Pre-read row invalidation under active siblings; real covered board and transcript readers."""
import sqlite3
import pytest
from test_closeout import plugin
from test_host_idle_skip import clock, spy, world, tick, T0


def test_residual_and_injected_passes_leave_host_memos_untouched(world, spy, clock):
    for _ in range(3):
        tick(spy, lambda: clock.wall - 10)
        clock.wall += 30
    before = dict(plugin._wi['host_pre_rows'])
    memo = plugin._state['host_memo']
    plugin.wake_tick(only={'c3'}, wake=lambda *a, **k: 'busy')
    assert plugin._wi['host_pre_rows'] == before
    assert plugin._state['host_memo'] == memo
    plugin.wake_tick(now=clock.wall, wake=lambda *a, **k: 'busy', last_user=lambda ids: clock.wall - 10)
    assert plugin._wi['host_pre_rows'] == before
    assert plugin._state['host_memo'] == memo
