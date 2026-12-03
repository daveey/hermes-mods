"""Tests for Aurora provider_budget write deduplication and throttling in Collector."""
from __future__ import annotations

import json
from types import SimpleNamespace

from plugins.runners.collector import Collector
from test_collector import config


class _FakeCP:
    def __init__(self, initial_budget=None):
        self.cache = {}
        if initial_budget is not None:
            self.cache['provider_budget'] = json.dumps(initial_budget)
        self.put_calls = []

    def get_cache(self, key):
        return {'payload': self.cache.get(key)}

    def put_cache(self, key, payload):
        self.cache[key] = payload
        self.put_calls.append((key, payload))


class _FakeAuroraStore:
    is_aurora = True

    def __init__(self, initial_budget=None):
        self.cp = _FakeCP(initial_budget=initial_budget)
        self._depth = 0
        self._tx_cache = {}


class _DummyAdapter:
    def __init__(self):
        self.state_sink = None
        self.restored = None

    def restore_state(self, state):
        self.restored = state


def test_aurora_budget_dedupes_and_throttles_healthy_writes():
    t = [100.0]
    initial = {'cred': {'remaining': 4500, 'reset': 2000.0, 'until': 0, 'failures': 0, 'next_at': 100.0, 'cause': None}}
    store = _FakeAuroraStore(initial_budget=initial)
    adapter = _DummyAdapter()
    collector = Collector(store, config(), adapter, clock=lambda: 1000.0, monotonic=lambda: t[0])

    # Identical payload -> skipped
    collector._save_budget(dict(initial))
    assert store.cp.put_calls == []

    # Pre-request inflight reservation + post-request clear within 30s -> buffered, not flushed immediately
    t[0] = 105.0
    collector._save_budget({'cred': {'remaining': 4499, 'reset': 2000.0, 'until': 1310.0, 'failures': 0, 'next_at': 101.0, 'cause': None}})
    collector._save_budget({'cred': {'remaining': 4499, 'reset': 2000.0, 'until': 0, 'failures': 0, 'next_at': 101.0, 'cause': None}})
    assert store.cp.put_calls == []

    # After 30s elapsed -> flushed once
    t[0] = 131.0
    collector._save_budget({'cred': {'remaining': 4498, 'reset': 2000.0, 'until': 0, 'failures': 0, 'next_at': 102.0, 'cause': None}})
    assert len(store.cp.put_calls) == 1
    assert json.loads(store.cp.put_calls[0][1])['cred']['remaining'] == 4498


def test_aurora_budget_flushes_immediately_on_error_or_low_quota():
    t = [100.0]
    initial = {'cred': {'remaining': 4500, 'reset': 2000.0, 'until': 0, 'failures': 0, 'next_at': 100.0, 'cause': None}}
    store = _FakeAuroraStore(initial_budget=initial)
    adapter = _DummyAdapter()
    collector = Collector(store, config(), adapter, clock=lambda: 1000.0, monotonic=lambda: t[0])

    # Rate-limit / error transition flushes immediately even at t=101
    t[0] = 101.0
    collector._save_budget({'cred': {'remaining': 0, 'reset': 2000.0, 'until': 1600.0, 'failures': 1, 'next_at': 100.0, 'cause': 'rate_limited'}})
    assert len(store.cp.put_calls) == 1

    # Low quota (<= 100) decrease also flushes immediately
    t[0] = 102.0
    collector._save_budget({'cred': {'remaining': 50, 'reset': 2000.0, 'until': 0, 'failures': 1, 'next_at': 100.0, 'cause': None}})
    # Going from 0 -> 50 is recovery (buffered); dropping 50 -> 49 under low quota flushes immediately
    assert len(store.cp.put_calls) == 1
    collector._last_budget_state['cred']['remaining'] = 60
    t[0] = 103.0
    collector._save_budget({'cred': {'remaining': 50, 'reset': 2000.0, 'until': 0, 'failures': 1, 'next_at': 100.0, 'cause': None}})
    assert len(store.cp.put_calls) == 2
