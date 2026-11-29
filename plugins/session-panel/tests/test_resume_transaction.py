"""A failed reload must leave the stopped feed as the retry authority."""
import json
import threading
from types import SimpleNamespace

import pytest

from test_feed import Readers, feedmod, make
from test_fact_lifecycle import api


def test_quiesce_refuses_failed_resume_reader_custody(api):
    old = api._load_feed().PROCESS_FEED
    reader = object()
    old._resume_unused_readers = [(reader, threading.current_thread())]
    assert not api._quiesce(old, timeout=.05)
    assert old._resume_unused_readers == [(reader, threading.current_thread())]
    old._resume_unused_readers.clear()  # fixture release receipt control
    assert api._quiesce(old, timeout=.05)


def source_owner(feed):
    module = feed._source_module()
    owner = SimpleNamespace(
        feed=feed, lock=threading.RLock(), gateway='fixture', profile='default',
        predecessor=None, pending={'S1': 17}, active={}, acquiring={}, chats={},
        tokens={}, attempts={}, scope_attempts={}, role_attempts={},
        projection_attempts={'S1': module.Attempt()}, _local_stamp=None,
        _external_stamp=None, _local_requested=False, _external_requested=False,
        closed=False, service_stop=threading.Event(), service_wake=threading.Event(),
        tickets={}, completed=feedmod.queue.SimpleQueue())
    closes = []
    owner.store = SimpleNamespace(epoch='source-epoch', close=closes.append)
    feed._source_coordinator = feed._board_lane = owner
    return module, owner, closes


def assert_authority(old, wire, epoch, queues, events):
    assert old._successor is None
    assert old._current() is old
    assert 'watch' not in old.__dict__ and 'changes' not in old.__dict__
    assert '_publish' not in old.__dict__
    assert old._wire is wire
    assert old.epoch == epoch
    for name, value in queues.items():
        assert getattr(old, name) is value
    for name, value in events.items():
        assert getattr(old, name) is value
    packet = json.loads(old.changes_bytes(['S1'], epoch=epoch))
    assert packet['epoch'] == epoch and not packet['reset']


@pytest.mark.parametrize('failure', ['wire', 'module', 'pending', 'release', 'memo', 'retire_cancel'])
def test_failed_source_resume_keeps_authority_and_retirement_for_retry(monkeypatch, failure):
    old, _, _, _ = make()
    old.changes(['S1'])
    old.stopped.set()
    module, owner, closes = source_owner(old)
    wire, epoch = old._wire, old.epoch
    queues = {n: getattr(old, n) for n in ('_registrations', '_panel_updates', '_board_demands')}
    events = {n: getattr(old, n) for n in ('_wake', '_cold', '_decide', '_board')}
    candidate = feedmod.Feed(Readers(), emit=lambda _: None, clock=old.clock)

    def fail(*args, **kwargs):
        assert_authority(old, wire, epoch, queues, events)
        raise RuntimeError('injected ' + failure)

    with monkeypatch.context() as patch:
        if failure == 'wire':
            patch.setattr(candidate, '_publish_wire', fail)
        elif failure == 'module':
            patch.setattr(candidate, '_source_module', fail)
        elif failure == 'pending':
            patch.setattr(module, 'PendingSourceOwner', fail)
        elif failure == 'release':
            patch.setattr(candidate.readers, 'release', fail)
        elif failure == 'retire_cancel':
            owner.tickets['S1'] = object()
            owner._cancel_tickets = lambda s, reason: owner.tickets.pop(s, None)
            patch.setattr(owner, '_cancel_tickets', fail)
        else:
            patch.setattr(feedmod, '_close_replaced_memo', fail)
        with pytest.raises(RuntimeError, match='injected'):
            candidate.resume(old)
    assert_authority(old, wire, epoch, queues, events)
    retry = feedmod.Feed(Readers(), emit=lambda _: None, clock=old.clock).resume(old)
    assert old._current() is retry
    assert retry.epoch == epoch and retry.rev == old.rev
    assert retry._source_coordinator.predecessor.state['pending'] == {'S1': 17}
    assert closes == ['source-epoch'], 'retry retired the already mutated owner twice'
    assert owner.closed and owner.service_stop.is_set()
    assert retry._source_coordinator.predecessor.owner is owner
    for name, value in {**queues, **events}.items():
        assert getattr(retry, name) is value
    assert json.loads(old.changes_bytes(['S1'], epoch=epoch))['reset'] is False


def test_legacy_wire_failure_does_not_redirect(monkeypatch):
    old, _, _, _ = make()
    old.changes(['S1'])
    old.stopped.set()
    candidate = feedmod.Feed(Readers(), emit=lambda _: None, clock=old.clock)
    with monkeypatch.context() as patch:
        patch.setattr(candidate, '_publish_wire', lambda: (_ for _ in ()).throw(RuntimeError('wire')))
        with pytest.raises(RuntimeError, match='wire'):
            candidate.resume(old)
    assert old._current() is old
    assert 'changes' not in old.__dict__
    retry = feedmod.Feed(Readers(), emit=lambda _: None, clock=old.clock).resume(old)
    assert old._current() is retry and retry.epoch == old.epoch


def test_pending_installers_survive_failed_preparation(monkeypatch):
    old, _, _, _ = make()
    module, owner, closes = source_owner(old)
    retired = module.RetiringOwner(owner)
    installer = SimpleNamespace(installing=True)
    pending = module.PendingSourceOwner(old, gateway='fixture', profile='default',
                                       predecessor=retired, installers=(installer,))
    pending.installing = True
    old._source_coordinator = old._board_lane = pending
    old.stopped.set()
    candidate = feedmod.Feed(Readers(), emit=lambda _: None, clock=old.clock)
    with monkeypatch.context() as patch:
        patch.setattr(candidate, '_publish_wire', lambda: (_ for _ in ()).throw(RuntimeError('wire')))
        with pytest.raises(RuntimeError, match='wire'):
            candidate.resume(old)
    assert old._current() is old and pending.closed
    retry = feedmod.Feed(Readers(), emit=lambda _: None, clock=old.clock).resume(old)
    assert retry._source_coordinator.predecessor is retired
    assert retry._source_coordinator.installers == (installer, pending)
    assert closes == ['source-epoch']


def test_failed_reader_release_retains_thread_custody(monkeypatch):
    old, _, _, _ = make()
    source_owner(old)
    old.stopped.set()
    candidate = feedmod.Feed(Readers(), emit=lambda _: None, clock=old.clock)
    released = []
    reader = candidate.readers
    def fail():
        raise RuntimeError('release failed')
    with monkeypatch.context() as patch:
        patch.setattr(reader, 'release', fail)
        with pytest.raises(RuntimeError, match='release failed'):
            candidate.resume(old)
    assert old._resume_unused_readers == [(reader, threading.current_thread())]
    monkeypatch.setattr(reader, 'release', lambda: released.append(threading.current_thread()))
    errors = []
    def foreign_retry():
        try:
            feedmod.Feed(Readers(), emit=lambda _: None, clock=old.clock).resume(old)
        except RuntimeError as error:
            errors.append(str(error))
    thread = threading.Thread(target=foreign_retry)
    thread.start(); thread.join(2)
    assert not thread.is_alive()
    assert errors == ['failed resume reader still belongs to another thread']
    assert not released and old._successor is None
    retry = feedmod.Feed(Readers(), emit=lambda _: None, clock=old.clock).resume(old)
    assert released == [threading.current_thread()]
    assert old._resume_unused_readers == [] and old._current() is retry

