"""Profile selectors and independent watcher custody on the real API module."""
import importlib.util
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]


def api_module():
    spec = importlib.util.spec_from_file_location('_inbox_profile_scope_test', HERE / 'dashboard/plugin_api.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.needs_core
def test_explicit_default_from_named_scope_selects_root(tmp_path):
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    mod = api_module()
    named = tmp_path / 'profiles' / 'named'
    token = set_hermes_home_override(named)
    try:
        assert mod._inbox().home == named
        assert mod._inbox('default').home == tmp_path
        assert mod._inbox('named').home == named
        assert mod._inbox('other').home == tmp_path / 'profiles' / 'other'
    finally:
        reset_hermes_home_override(token)


@pytest.mark.needs_core
@pytest.mark.parametrize('order', [('named', 'default'), ('default', 'named')])
def test_each_feed_keeps_its_own_watcher_in_both_request_orders(tmp_path, monkeypatch, order):
    import asyncio
    from hermes_constants import set_hermes_home_override, reset_hermes_home_override
    mod = api_module()
    named = tmp_path / 'profiles' / 'named'
    sidecar = named / 'inbox' / 'inbox.db'
    sidecar.parent.mkdir(parents=True)
    sidecar.touch()  # discovery only; no SQL or real store write
    monkeypatch.setattr(mod, '_all_profile_payload', lambda _: dict(items=[], social_sessions=[], discussions={}))
    monkeypatch.setattr(mod, 'WATCH_TICK_S', 3600)
    try:
        for name in order:
            token = set_hermes_home_override(named if name == 'named' else tmp_path)
            try:
                asyncio.run(mod.items())
            finally:
                reset_hermes_home_override(token)
        watchers = list(getattr(mod, 'WATCHES', {'legacy': mod.WATCH}).values())
        coverage = {tuple(w._resolve()) for w in watchers}
        assert coverage == {(sidecar,), (tmp_path / 'inbox' / 'inbox.db', sidecar)}
        assert len(watchers) == 2
        for w in watchers:
            assert w.thread.is_alive()
        # Both feeds see named writes; only the aggregate sees root writes.
        # Drive the real post-write fan-out, not individual watcher.check calls.
        sent = {home: [] for home in mod.WATCHES}
        for home, watcher in mod.WATCHES.items():
            watcher._emit = sent[home].append
        sidecar.write_bytes(b'named write')
        asyncio.run(mod._changed())
        assert {home: len(events) for home, events in sent.items()} == {tmp_path: 1, named: 1}
        (tmp_path / 'inbox').mkdir(exist_ok=True)
        (tmp_path / 'inbox/inbox.db').write_bytes(b'root write')
        asyncio.run(mod._changed())
        assert {home: len(events) for home, events in sent.items()} == {tmp_path: 2, named: 1}
        asyncio.run(mod._changed())
        assert {home: len(events) for home, events in sent.items()} == {tmp_path: 2, named: 1}
    finally:
        for w in getattr(mod, 'WATCHES', {'legacy': mod.WATCH}).values():
            w.stop.set()
            if w.thread is not None:
                w.thread.join(timeout=2)
                assert not w.thread.is_alive()

