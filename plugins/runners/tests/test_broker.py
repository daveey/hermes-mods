"""Broker server over a real Unix socket in tmp; fake ports, fictional ids."""
import json
import os
import socket
import stat
import struct
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.runners import operations as ops
from plugins.runners.broker import server
from plugins.runners.tests.test_operations import (CANARY, HOST, REPAIR, SIBLING, FakeGitHub, FakeProcesses,
                                                   FakeSystemd, policy, request)


def test_peer_uid_linux_keeps_ucred_layout_and_precedence(monkeypatch):
    monkeypatch.setattr(server, 'socket', SimpleNamespace(SOL_SOCKET=1, SO_PEERCRED=17, LOCAL_PEERCRED=1))
    conn = Mock()
    conn.getsockopt.return_value = struct.pack('3i', 2345, 1234, 4321)
    assert server.peer_uid(conn) == 1234
    conn.getsockopt.assert_called_once_with(1, 17, struct.calcsize('3i'))
    conn.getpeereid.assert_not_called()


@pytest.mark.parametrize('uid', [1234, 0, 2**32 - 2])
def test_peer_uid_local_peercred_uses_unsigned_cr_uid(monkeypatch, uid):
    monkeypatch.setattr(server, 'socket', SimpleNamespace(LOCAL_PEERCRED=1))
    conn = Mock()
    # Darwin xucred: version, uid, group count, padding, 16 groups.
    conn.getsockopt.return_value = struct.pack('@IIh2x16I', 0, uid, 1, *([4321] * 16))
    assert server.peer_uid(conn) == uid
    conn.getsockopt.assert_called_once_with(0, 1, struct.calcsize('@IIh2x16I'))
    conn.getpeereid.assert_not_called()


@pytest.mark.parametrize('raw', [b'', b'\x00' * 8, struct.pack('@IIh2x16I', 1, 1234, 1, *([0] * 16))])
def test_peer_uid_rejects_invalid_xucred(monkeypatch, raw):
    monkeypatch.setattr(server, 'socket', SimpleNamespace(LOCAL_PEERCRED=1))
    conn = Mock()
    conn.getsockopt.return_value = raw
    with pytest.raises(OSError):
        server.peer_uid(conn)
    conn.getpeereid.assert_not_called()


def test_peer_uid_getpeereid_fallback(monkeypatch):
    monkeypatch.setattr(server, 'socket', SimpleNamespace())
    conn = Mock(spec=['getpeereid'])
    conn.getpeereid.return_value = (1234, 4321)
    assert server.peer_uid(conn) == 1234


def test_peer_uid_unsupported_platform_fails_closed(monkeypatch):
    monkeypatch.setattr(server, 'socket', SimpleNamespace())
    with pytest.raises(OSError):
        server.peer_uid(object())


@pytest.mark.parametrize('constants', [dict(SOL_SOCKET=1, SO_PEERCRED=17), dict(LOCAL_PEERCRED=1)])
def test_peer_uid_kernel_failure_does_not_fall_back(monkeypatch, constants):
    monkeypatch.setattr(server, 'socket', SimpleNamespace(**constants))
    conn = Mock()
    conn.getsockopt.side_effect = PermissionError('kernel refused credentials')
    with pytest.raises(PermissionError):
        server.peer_uid(conn)
    conn.getpeereid.assert_not_called()


def test_peer_uid_real_socketpair():
    client, accepted = socket.socketpair()
    with client, accepted:
        assert server.peer_uid(accepted) == os.getuid()


@pytest.fixture
def socket_dir():
    # AF_UNIX has a short path limit; pytest's descriptive per-test paths can
    # exceed it in worker workspaces. Stay under the supplied scratch TMPDIR.
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory(prefix='rs-', dir=os.environ.get('TMPDIR')) as root:
        yield Path(root)


@pytest.fixture
def broker(tmp_path, socket_dir):
    systemd = FakeSystemd()
    pol = policy(clients=[dict(uid=os.getuid())])
    eng = ops.Engine(pol, systemd=systemd, github=FakeGitHub(), processes=FakeProcesses(),
                     locks=ops.FlockLocks(tmp_path / 'locks'))
    path = socket_dir / 'manage.sock'
    srv = server.ManagementServer(str(path), eng, socket_mode=0o660)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield path, systemd, srv
    srv.shutdown()
    thread.join(5)


def raw(path, payload):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(10)
        s.connect(str(path))
        s.sendall(payload)
        s.shutdown(socket.SHUT_WR)
        data = b''
        while chunk := s.recv(65536):
            data += chunk
    return json.loads(data)


def test_socket_is_private_to_owner_and_clients_group(broker):
    path, _, _ = broker
    assert stat.S_IMODE(path.stat().st_mode) == 0o660


def test_round_trip_uses_kernel_peer_credentials(broker):
    path, systemd, _ = broker
    client = ops.BrokerClient(str(path))
    result = client.request(request())
    assert result['ok'] is True, result
    assert systemd.started == ['gh-runner-canary@1.service']


def test_peer_uid_from_kernel_not_payload(tmp_path, socket_dir):
    eng = ops.Engine(policy(clients=[dict(uid=os.getuid() + 1)]), systemd=FakeSystemd(), github=FakeGitHub(),
                     processes=FakeProcesses(), locks=ops.FlockLocks(tmp_path / 'locks'))
    path = socket_dir / 'm.sock'
    srv = server.ManagementServer(str(path), eng)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        body = request('diagnose', peer_uid=os.getuid() + 1)
        assert raw(path, json.dumps(body).encode())['refusal'] in ('peer_not_authorized', 'unknown_field')
        assert raw(path, json.dumps(request('diagnose')).encode())['refusal'] == 'peer_not_authorized'
    finally:
        srv.shutdown()
        t.join(5)


def test_malformed_and_oversize_requests_refused(broker):
    path, systemd, _ = broker
    assert raw(path, b'not json')['refusal'] == 'invalid_request'
    assert raw(path, b'[1,2]')['refusal'] == 'invalid_request'
    assert raw(path, b'{"x":"' + b'a' * (server.MAX_REQUEST + 10) + b'"}')['refusal'] == 'request_too_large'
    assert systemd.started == []


def test_management_api_is_separate_from_claim_api(broker):
    path, systemd, _ = broker
    assert set(server.ROUTES) == {'management'}
    for api in ('claims', 'claim', 'admin', ''):
        body = request()
        body['api'] = api
        assert raw(path, json.dumps(body).encode())['refusal'] == 'unknown_api'
    assert systemd.started == []


def test_one_request_per_connection(broker):
    path, systemd, _ = broker
    two = json.dumps(request()).encode() + b'\n' + json.dumps(request(target=SIBLING, subject=SIBLING)).encode()
    assert raw(path, two)['refusal'] == 'invalid_request'
    assert systemd.started == []


def test_policy_file_must_be_root_owned_and_not_agent_writable(tmp_path):
    p = tmp_path / 'policy.json'
    p.write_text(json.dumps(dict(version=1, host_id=HOST, management_operations=False, clients=[dict(uid=1000)], targets=[])))
    os.chmod(p, 0o640)
    with pytest.raises(PermissionError):
        server.read_policy(p, require_root_owner=True)
    assert server.read_policy(p, require_root_owner=False)['management_operations'] is False
    os.chmod(p, 0o646)
    with pytest.raises(PermissionError):
        server.read_policy(p, require_root_owner=False)


# --- plugin-side management tool (repair chat entry point) --------------------

class RecordingClient:
    def __init__(self):
        self.sent = []

    def request(self, body):
        self.sent.append(body)
        return dict(ok=True, data=dict(operation=body['operation'], target_id=body['target_id']))


def config(flag=True):
    return dict(features=dict(observe=True, repair_sessions=True, management_operations=flag),
                bindings=[dict(runner_id='runner_' + '3' * 32, host_id=HOST, service_ref=CANARY),
                          dict(runner_id='runner_' + '4' * 32, host_id=HOST, service_ref=SIBLING)],
                hosts=[dict(id=HOST)])


def repair(state='active', entity='runner_' + '3' * 32):
    return dict(id=REPAIR, entity_id=entity, state=state)


def test_tool_refuses_when_plugin_flag_off_without_contacting_broker():
    client = RecordingClient()
    out = ops.operate_tool(dict(operation='service_start', target_id=CANARY, repair_id=REPAIR),
                           config=config(False), repair=repair(), client=client)
    assert out == dict(ok=False, refusal='management_operations_disabled', detail=out['detail'])
    assert client.sent == []


def test_tool_diagnose_allowed_with_flag_off_and_binds_repair_subject():
    client = RecordingClient()
    out = ops.operate_tool(dict(operation='diagnose', target_id=CANARY, repair_id=REPAIR),
                           config=config(False), repair=repair(), client=client)
    assert out['ok'] is True
    sent = client.sent[0]
    assert sent['repair'] == dict(id=REPAIR, subject_target_id=CANARY)
    assert sent['host_id'] == HOST and sent['api'] == 'management'


def test_tool_refuses_sibling_and_inactive_repair_and_extra_args():
    client = RecordingClient()
    assert ops.operate_tool(dict(operation='service_start', target_id=SIBLING, repair_id=REPAIR),
                            config=config(), repair=repair(), client=client)['refusal'] == 'sibling_target_refused'
    assert ops.operate_tool(dict(operation='service_start', target_id=CANARY, repair_id=REPAIR),
                            config=config(), repair=repair(state='closed'), client=client)['refusal'] == 'repair_not_active'
    assert ops.operate_tool(dict(operation='service_start', target_id=CANARY, repair_id=REPAIR, command='id'),
                            config=config(), repair=repair(), client=client)['refusal'] == 'unknown_field'
    assert ops.operate_tool(dict(operation='service_start', target_id=CANARY, repair_id='repair_' + '9' * 32),
                            config=config(), repair=repair(), client=client)['refusal'] == 'repair_mismatch'
    assert client.sent == []


def test_tool_reports_broker_unreachable_as_refusal(tmp_path):
    client = ops.BrokerClient(str(tmp_path / 'absent.sock'))
    out = ops.operate_tool(dict(operation='diagnose', target_id=CANARY, repair_id=REPAIR),
                           config=config(), repair=repair(), client=client)
    assert out['ok'] is False and out['refusal'] == 'broker_unavailable'
