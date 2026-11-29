"""End-to-end bound retiring receipt observer and canonical compression parity."""
from contextlib import closing
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sqlite3
import threading

import pytest
import test_panel_bound_remote as remote_helpers
import test_panel_explicit_reconcile as local_helpers

remote_world = remote_helpers.remote_world
world = local_helpers.world
publish, remote_rows = remote_helpers.publish, remote_helpers.remote_rows


@pytest.fixture
def observer(remote_world, monkeypatch):
    w = remote_world
    home, api, paths, _, owner, reconcile, _ = w
    module = api._load('kanban_mirror')
    core = api._load('core')
    remote_module = module._remote_module()
    store = core.ActionStore(home / 'user-steps/actions.sqlite3')
    mirror = api._load('bound_mirror').create(core, module, home, store,
        install_id='a'*32, profile='named', remote_sources=paths, memo_scope=('life','auth'))
    state = {'record': None, 'requests': []}
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            state['requests'].append((self.command, self.path, self.headers.get('Authorization')))
            value = state['record']
            data = json.dumps({'request': value}).encode()
            self.send_response(404 if value is None else 200)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        def do_POST(self):
            pytest.fail('read-only source attempted decision submission')
        def log_message(self, *args):
            pass
    for key in ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','http_proxy','https_proxy','all_proxy'):
        monkeypatch.delenv(key, raising=False)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    (home/'gateway.key').write_text('synthetic-retirement-key\n')
    cfg = {'kanban': {'sync': {'enabled': True, 'gateway': 'source',
                              'url': f'http://127.0.0.1:{server.server_port}'}}}
    (home/'config.yaml').write_text(json.dumps(cfg))
    try:
        assert reconcile() == []
        request = remote_rows(w)[0]
        choice = request['choices'][0]
        op = store.decide(owner, dict(requestId=request['requestId'], expectedRevision=1,
            choiceId=choice['id'], revisionText=choice['label'], idempotencyKey='bound-retirement'))['operation']
        yield w, store, mirror, op, state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
        assert not thread.is_alive()


def record_for(mirror, op, state):
    envelope = mirror.remote.envelope(op, mirror._bound(op))
    receipt = dict(copy.deepcopy(envelope['args']['answer']), originGateway='source',
        destination='kanban_ask', executionStarted=False, decisionProvenance='recorded_desktop_operation')
    return dict(copy.deepcopy(envelope), id=mirror.remote._rid(op), state=state,
                result=receipt, **{'from': 'gw:source'})


@pytest.mark.parametrize('outcome', ['done','pending','absent','rejected','mismatch'])
def test_bound_retirement_observes_exact_receipt_without_submission(observer, outcome):
    w, store, mirror, op, http = observer
    owner = w[4]
    http['record'] = None if outcome == 'absent' else record_for(mirror, op,
        'done' if outcome == 'mismatch' else outcome)
    if outcome == 'mismatch':
        http['record']['result']['operationId'] = 'foreign-operation'
    # Normal same-generation pending operations never poll the command receipt.
    assert w[5]() == []
    assert http['requests'] == []
    publish(w, card_answer_generation='b'*64)
    assert w[5]() == []
    result = store.operation(owner, op['operationId'])['operation']
    expected = 'delivered' if outcome == 'done' else 'pending' if outcome == 'mismatch' else 'cancelled'
    assert result['dispatchState'] == expected
    assert len(http['requests']) == (2 if outcome == 'done' else 1)
    assert all(method == 'GET' and auth == 'Bearer synthetic-retirement-key'
               for method, _, auth in http['requests'])
    opens = [r for r in remote_rows(w) if r['state'] == 'open']
    assert len(opens) == (1 if outcome in ('done','rejected','mismatch') else 0)
    if outcome in ('pending','absent'):
        assert result['retired']['evidence'] == 'remote-retiring'
        # A late exact receipt is read back independently before settlement and remint.
        http['record'] = record_for(mirror, op, 'done')
        assert w[5]() == []
        assert store.operation(owner, op['operationId'])['operation']['dispatchState'] == 'delivered'
        assert len(http['requests']) == 3
        assert len([r for r in remote_rows(w) if r['state'] == 'open']) == 1


@pytest.mark.parametrize('pending', [False, True])
def test_bound_remote_compression_matches_canonical_owner_reducer(remote_world, monkeypatch, pending):
    w = remote_world
    home, api, paths, task, owner, _, _ = w
    core, module = api._load('core'), api._load('kanban_mirror')
    monkeypatch.setattr(core.time, 'time', lambda: 1700000000.)
    assert w[5]() == []
    store = core.ActionStore(home/'user-steps/actions.sqlite3')
    if pending:
        row = remote_rows(w)[0]
        choice = row['choices'][0]
        store.decide(owner, dict(requestId=row['requestId'], expectedRevision=1,
            choiceId=choice['id'], revisionText=choice['label'], idempotencyKey='compression-pending'))
    # Clone the pre-transition store so immutable operation IDs/receipt bytes are
    # identical, rather than deleting fields to make two random operations match.
    with closing(sqlite3.connect(store.path)) as source, closing(sqlite3.connect(home/'compression-control.sqlite3')) as target:
        source.backup(target)
    control = module.Mirror(core, core.ActionStore(home/'compression-control.sqlite3'),
                            boards={}, state_path=home/'state.db')
    remote = module._remote_module()
    from hermes_cli.kanban_origin_ledger import project
    from hermes_cli.kanban_origin_adapter import _resolve_session
    from hermes_cli.kanban_session_activity import _merge_origin_links
    view_module = remote.load_file(remote_helpers.ROOT.parent/'hub-sync/hubview.py')
    def cards(own):
        # Compute canonical membership from the real ledger, not an assumed tip
        # mapping. Accepted origin receipt aliases need not rotate on compression.
        rows = project(home/'kanban/origin-ledger.db', replica=home/'courier.db',
                       gateway='source', profile='named', home=home)
        rows = _merge_origin_links(rows, [], lambda sid: _resolve_session(home/'state.db', sid))
        with closing(sqlite3.connect(paths['hub_db'])) as connection:
            connection.row_factory = sqlite3.Row
            return remote.hydrate_linked_cards(own, rows, view_module.View(connection))
    control.remote.cards = cards
    control.remote.gateway = lambda: 'source'
    from hermes_state import SessionDB
    state = SessionDB(db_path=home/'state.db')
    try:
        state.end_session('session-a', end_reason='compression')
        state.create_session('tip', parent_session_id='session-a', source='desktop')
    finally:
        state.close()
    assert api.panel_reconcile(home, 'tip', ['session-a'], install_id='a'*32, profile='named',
        bound=True, remote_sources=paths) == []
    owners = api.panel_owners(home,'tip',['session-a'],install_id='a'*32,profile='named',bound=True)
    for own in owners:
        control.remote.reconcile(own)
    actual = api.panel_requests(home,'tip',['session-a'],install_id='a'*32,profile='named',
                               bound=True,reconcile=False)
    def selected(rows):
        return [r for r in rows if any('remote' in str(ref) for ref in r['scope']['sourceRefs'])]
    actual = selected(actual)
    expected = selected(control.views(owners, include_withdrawn=True))
    assert len([r for r in actual if r['state'] == 'open']) == 1
    assert json.dumps(actual,sort_keys=True) == json.dumps(expected,sort_keys=True)
