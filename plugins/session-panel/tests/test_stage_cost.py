"""Measured CPython boundary costs, never inferred no-I/O from construction."""
import sqlite3
import sys

import pytest

from test_feed import feedmod


def probe():
    return feedmod.Feed._source_module().StageCost()


def test_call_monitor_does_not_enable_per_python_frame_profile():
    if not hasattr(sys, 'monitoring'):
        pytest.skip('CALL-only monitor requires CPython monitoring')
    cost = probe(); cost.start()
    try:
        assert sys.getprofile() is None, 'I/O telemetry profiles every Python frame'
        conn = sqlite3.connect(':memory:')
        try:
            conn.execute('select 1').fetchone()
        finally:
            conn.close()
    finally:
        result = cost.finish()
    assert result == dict(available=True, db_opens=1, sql_calls=1, network_calls=0)


def test_call_monitor_counts_concurrent_threads_without_shared_totals():
    import threading
    source = feedmod.Feed._source_module()
    barrier = threading.Barrier(2)
    results = [None, None]
    def worker(index):
        cost = source.StageCost(); cost.start()
        conn = sqlite3.connect(':memory:')
        try:
            barrier.wait(timeout=3)
            for _ in range(index + 1):
                conn.execute('select 1').fetchone()
            barrier.wait(timeout=3)
        finally:
            conn.close()
            results[index] = cost.finish()
    threads = [threading.Thread(target=worker, args=(index,)) for index in range(2)]
    for thread in threads: thread.start()
    for thread in threads: thread.join(timeout=5)
    assert all(not thread.is_alive() for thread in threads)
    assert results == [dict(available=True, db_opens=1, sql_calls=index + 1, network_calls=0)
                       for index in range(2)]
    assert source._monitor_id is None and not source._monitor_stages


def test_call_monitor_preserves_successor_callback():
    if not hasattr(sys, 'monitoring'):
        pytest.skip('CALL-only monitor requires CPython monitoring')
    source = feedmod.Feed._source_module()
    cost = source.StageCost(); cost.start()
    tool = cost.monitor_id
    assert tool is not None
    def successor(*args):
        pass
    sys.monitoring.register_callback(tool, sys.monitoring.events.CALL, successor)
    try:
        assert cost.finish() == dict(available=False, reason='monitor_replaced')
        actual = sys.monitoring.register_callback(tool, sys.monitoring.events.CALL, successor)
        assert actual is successor
        assert sys.monitoring.get_tool(tool) == source._monitor_name
    finally:
        sys.monitoring.set_events(tool, 0)
        sys.monitoring.register_callback(tool, sys.monitoring.events.CALL, None)
        sys.monitoring.free_tool_id(tool)


def test_stage_cost_counts_real_sqlite_and_quiet_intervals():
    cost = probe()
    cost.start()
    conn = sqlite3.connect(':memory:')
    try:
        assert conn.execute('select 1').fetchall() == [(1,)]
    finally:
        conn.close()
    measured = cost.finish()
    assert measured['available'] and measured['db_opens'] == 1
    assert measured['sql_calls'] == 1 and measured['network_calls'] == 0
    quiet = probe(); quiet.start()
    assert quiet.finish() == dict(available=True, db_opens=0, sql_calls=0, network_calls=0)
    assert sys.getprofile() is None


def test_stage_cost_does_not_replace_preexisting_profiler():
    calls = []
    def profiler(frame, event, arg):
        calls.append(event)
    previous = sys.getprofile()
    sys.setprofile(profiler)
    try:
        cost = probe(); cost.start()
        result = cost.finish()
        assert result == dict(available=False, reason='preexisting_profiler')
        assert sys.getprofile() is profiler and calls
    finally:
        sys.setprofile(previous)


def test_stage_cost_counts_real_local_socket_io_without_external_network():
    import socket
    first, second = socket.socketpair()
    cost = probe(); cost.start()
    try:
        assert first.send(b'x') == 1
        assert second.recv(1) == b'x'
    finally:
        measured = cost.finish()
        first.close(); second.close()
    assert measured == dict(available=True, db_opens=0, sql_calls=0, network_calls=2)


def test_stage_cost_marks_replaced_probe_unavailable_without_clobbering_successor():
    previous = sys.getprofile()
    def successor(frame, event, arg):
        pass
    cost = probe(); cost.start()
    sys.setprofile(successor)
    try:
        assert cost.finish() == dict(available=False, reason='profiler_replaced')
        assert sys.getprofile() is successor
    finally:
        sys.setprofile(previous)
