import importlib.util
import json
import sqlite3
import urllib.request

import pytest
from test_ownership import ROOT, load
from test_inventory import machine as _machine, result


def machine(provider_id, display_name, status):
    return dict(_machine(provider_id=provider_id), display_name=display_name, status=status)


def autolink():
    spec = importlib.util.spec_from_file_location('compute_autolink_test', ROOT / 'autolink.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_state_db(home, calls):
    """calls: list of (session_id, parent, tool_name, arguments_dict)."""
    db = sqlite3.connect(home / 'state.db')
    db.execute('CREATE TABLE sessions (id TEXT PRIMARY KEY, parent_session_id TEXT)')
    db.execute('CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, tool_calls TEXT)')
    for sid, parent, name, args in calls:
        db.execute('INSERT OR IGNORE INTO sessions VALUES (?,?)', (sid, parent))
        tc = json.dumps([dict(type='function', function=dict(name=name, arguments=json.dumps(args)))])
        db.execute('INSERT INTO messages (session_id, role, tool_calls) VALUES (?,?,?)', (sid, 'assistant', tc))
    db.commit()
    db.close()


def service_with(tmp_path, machines):
    service = load('inventory').InventoryService(tmp_path / 'compute-rentals', providers=('vast',))
    service.register_adapter('vast', lambda: result(machines))
    service.inventory(refresh=True)
    return service


def call(name, arguments):
    return dict(function=dict(name=name, arguments=arguments))


def test_matches_only_machines_named_in_tool_arguments():
    al = autolink()
    machines = [
        dict(machine('55327483', 'fixture-machine', 'running'), key='mine'),
        dict(machine('55999999', 'another-machine', 'running'), key='theirs'),
        dict(machine('55123456', 'ssh-machine', 'running'), key='ssh', ssh='ssh -p 42 user@fixture'),
    ]
    text = al._call_text(json.dumps([
        call('terminal', {'command': 'vastai create instance --label fixture-machine'}),
        call('terminal', r'{"command": "ssh -p 42 user\u0040fixture"}'),
        call('compute_rentals_list', {'machine_key': '55999999'}),
        call('compute_rentals_attach', {'machine_key': '55999999'}),
        call('write_file', {'content': "pid='55999999'"}),
    ]))
    assert al.evidenced_machines(machines, text) == ['mine', 'ssh']
    assert al._call_text('not JSON') == ''
    assert al._call_text('{}') == ''


def test_only_whole_tokens_match_and_shared_nodes_never_match():
    al = autolink()
    machines = [
        dict(machine('123456', 'x', 'running'), key='substring'),
        dict(machine('654321', 'y', 'stopped'), key='stopped'),
        dict(machine('111111', 'shared-machine', 'running'), key='physical', resource_kind='physical_node'),
        dict(machine('222222', 'shared-prepaid', 'running'), key='prepaid', billing_class='internal_prepaid'),
    ]
    assert al.evidenced_machines(machines, 'echo 91234567 654321 111111 222222') == ['stopped']
    assert al.machine_tokens(machine('12345', 'short', 'running')) == []


def test_auto_link_refuses_populated_transcript_without_opening_or_attaching(tmp_path, monkeypatch):
    make_state_db(tmp_path, [('s', None, 'terminal', {'command': 'vastai show instance 55327483'})])
    source = tmp_path / 'state.db'
    before = source.read_bytes()
    svc = service_with(tmp_path, [machine('55327483', 'fixture-machine', 'running')])
    assert svc.inventory()['machines'][0]['ownership'] == []

    def unexpected_io(*args, **kwargs):
        pytest.fail('retired auto-link attempted I/O or ownership mutation')

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, 'connect', unexpected_io)
        patch.setattr(urllib.request, 'urlopen', unexpected_io)
        patch.setattr(svc.ownership, 'attach', unexpected_io)
        for home in (tmp_path, None):
            with pytest.raises(RuntimeError, match='backfill is retired'):
                autolink().auto_link(svc, 's', 'default', home=home)

    assert source.read_bytes() == before
    assert sorted(p.name for p in tmp_path.glob('state.db*')) == ['state.db']
    assert svc.inventory()['machines'][0]['ownership'] == []


def plugin_init():
    spec = importlib.util.spec_from_file_location('compute_init_test', ROOT / '__init__.py', submodule_search_locations=[str(ROOT)])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_attach_by_provider_id_refreshes_until_new_rental_appears(tmp_path):
    seen = []
    later = machine(provider_id='77777777', display_name='daveey-new-box', status='starting')
    def collect():
        seen.append(1)
        return result([later] if len(seen) >= 3 else [])
    service = load('inventory').InventoryService(tmp_path / 'compute-rentals', providers=('vast',))
    service.register_adapter('vast', collect)
    init = plugin_init()
    key = init.resolve_machine_key(service, 'vast', '77777777', attempts=5, sleep=lambda s: None)
    assert json.loads(key)[3] == '77777777'
    out = init.binding(service, 'attach', dict(provider='vast', provider_id='77777777', profile='default', session_id='s1'))
    assert out['ownership'] == [dict(gateway_id=service.gateway_id, profile='default', session_id='s1')]
    with service.ownership.connect() as db:
        assert db.execute('select source from bindings').fetchall() == [('manual',)]


def test_attach_unknown_provider_id_raises_lookup(tmp_path):
    service = service_with(tmp_path, [])
    with pytest.raises(LookupError):
        plugin_init().resolve_machine_key(service, 'vast', '123', attempts=2, sleep=lambda s: None)
