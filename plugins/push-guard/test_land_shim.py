"""Public landing shim: launch/display-only. A fake parent (explicit double) answers the real wire framing."""
import _sqlite3
import sqlite3


def _denied(*_a, **_k):
    raise AssertionError("SQL is excluded from this suite")


sqlite3.connect = _denied
_sqlite3.connect = _denied

import array
import importlib.util
import io
import json
import socket
import threading
from pathlib import Path

import pytest


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


land = load('land')
HEAD, BASE = 'a' * 40, 'b' * 40
NONCE = 'n' * 48


class Parent:
    """Answers one SEQPACKET request like Launch._handle; records exactly what arrived."""

    def __init__(self, reply):
        self.reply, self.packets, self.server, self.child = reply, [], *socket.socketpair(
            socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def locator(self):
        return json.dumps({'fd': self.child.fileno(), 'nonce': NONCE})

    def _serve(self):
        self.server.settimeout(5)
        try:
            data, anc, _flags, _ = self.server.recvmsg(65536, socket.CMSG_SPACE(4 * 4))
        except OSError:
            return
        if not data:  # the child endpoint closed without a request
            return
        fds = array.array('i')
        for level, kind, payload in anc:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                fds.frombytes(payload[:len(payload) - len(payload) % fds.itemsize])
        self.packets.append(json.loads(data))
        if self.reply is None:
            for fd in fds:
                socket.socket(fileno=fd).close()
            return
        with socket.socket(fileno=fds[0]) as out:
            out.send(json.dumps(self.reply).encode())

    def close(self):
        self.thread.join(5)
        self.server.close()
        self.child.close()


ARGV = ['--pr', '7', '--head', HEAD, '--base', BASE]
MERGED = {'ok': True, 'outcome': 'merged_verified', 'merge_commit_sha': 'c' * 40}


def run(argv, parent, **kw):
    env = {} if parent is None else {land.ENV_KEY: parent.locator()}
    out, err = io.StringIO(), io.StringIO()
    code = land.run(argv, env, out, err, **kw)
    return code, out.getvalue(), err.getvalue()


def test_sends_only_data_selectors_under_the_landing_operation():
    parent = Parent(MERGED)
    code, out, _ = run(ARGV + ['--review-task', 't_r', '--implementation-task', 't_i'], parent)
    parent.close()
    assert code == 0 and json.loads(out)['outcome'] == 'merged_verified'
    (packet,) = parent.packets
    assert set(packet) == {'nonce', 'args', 'operation'}
    assert packet['operation'] == 'mods_land' and packet['nonce'] == NONCE
    assert packet['args'] == {'repo': land.REPO, 'pr': 7, 'head': HEAD, 'base': BASE,
                              'implementation_task': 't_i', 'review_task': 't_r'}


def test_github_route_sends_empty_task_selectors():
    parent = Parent(MERGED)
    assert run(ARGV, parent)[0] == 0
    parent.close()
    assert parent.packets[0]['args']['review_task'] == '' == parent.packets[0]['args']['implementation_task']


def test_child_cannot_claim_success_the_parent_did_not_report():
    for reply in ({'ok': True}, {'ok': True, 'outcome': 'no_effect_admitted'},
                  {'ok': False, 'outcome': 'merged_verified'}, {'ok': True, 'outcome': 'outcome_unknown'}):
        parent = Parent(reply)
        code, out, err = run(ARGV, parent)
        parent.close()
        assert code == 1 and not out and 'PR LANDING REFUSED' in err


def test_refusal_text_comes_from_the_parent_reply():
    parent = Parent({'ok': False, 'error': 'No independent review approves the current exact head'})
    code, out, err = run(ARGV, parent)
    parent.close()
    assert code == 1 and not out and 'No independent review approves' in err


def test_no_offered_launch_refuses_without_legacy_or_direct_effect():
    called = []
    code, out, err = run(ARGV, None, gh=lambda *a: called.append(a))
    assert code == 1 and not out and 'managed launch' in err and not called


def test_broken_channel_is_unknown_and_never_retried_or_direct():
    parent = Parent(None)
    code, out, err = run(ARGV, parent)
    parent.close()
    assert code == 1 and not out and 'unknown' in err and len(parent.packets) == 1


@pytest.mark.parametrize('locator', ['', 'nope', '{"fd":-1,"nonce":"x"}', '{"fd":99999,"nonce":"x"}',
                                      '{"fd":true,"nonce":"x"}', '{"fd":3}'])
def test_malformed_locator_is_unknown_not_fallback(locator):
    out, err = io.StringIO(), io.StringIO()
    assert land.run(ARGV, {land.ENV_KEY: locator}, out, err) == 1
    assert 'PR LANDING REFUSED' in err.getvalue() and not out.getvalue()


@pytest.mark.parametrize('argv', [
    ['--pr', '0', '--head', HEAD, '--base', BASE], ['--pr', '7', '--head', 'A' * 40, '--base', BASE],
    ['--pr', '7', '--head', HEAD, '--base', 'xyz'], ARGV + ['--worktree', '/tmp'],
    ARGV + ['--review-task', 't'], ARGV + ['--implementation-task', 't'],
    ARGV + ['--review-task', 't', '--implementation-task', 't'],
])
def test_invalid_or_unsupported_selectors_refuse_before_any_send(argv):
    parent = Parent(MERGED)
    code, out, _ = run(argv, parent)
    parent.child.close()
    parent.close()
    assert code == 1 and not out and not parent.packets


def test_base_is_only_a_selector_read_when_not_supplied():
    parent = Parent(MERGED)
    seen = []

    def gh(*args):
        seen.append(args)
        return {'base': {'sha': BASE}}
    code, _, _ = run(['--pr', '7', '--head', HEAD], parent, gh=gh)
    parent.close()
    assert code == 0 and seen == [('api', f'repos/{land.REPO}/pulls/7')]
    assert parent.packets[0]['args']['base'] == BASE


def test_unreadable_base_selector_refuses_before_send():
    parent = Parent(MERGED)
    code, _, err = run(['--pr', '7', '--head', HEAD], parent, gh=lambda *a: {'base': {}})
    parent.child.close()
    assert code == 1 and not parent.packets and 'base' in err


def test_unconfigured_repository_refuses_before_send():
    parent = Parent(MERGED)
    code, _, _ = run(ARGV + ['--repo', 'someone/else'], parent)
    parent.child.close()
    assert code == 1 and not parent.packets
