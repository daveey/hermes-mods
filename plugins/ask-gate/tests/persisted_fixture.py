"""Legacy raw-evidence fixtures, published through the real core reducer/store.

This is a test producer, not a consumer fallback. Call explicitly after fixture
writes; raw comments/events remain in place for the warning and custody tests.
"""
import contextlib
import json
import sqlite3
import time


def publish_boards(gate, session, paths, *, extra_rows=(), passive=None, errors=None):
    from hermes_session_state_reducer import reduce
    from hermes_session_state_store import SessionStateStore
    home = gate.core.home()
    now = time.time()
    rows, locations = {}, {}
    for i, path in enumerate(paths):
        board = 'default' if i == 0 else 'fixture' + str(i)
        locations[board] = path
        with contextlib.closing(sqlite3.connect(path)) as conn:
            conn.row_factory = sqlite3.Row
            tasks = [dict(r) for r in conn.execute('SELECT * FROM tasks')]
            try:
                subs = {r['task_id']: dict(r) for r in conn.execute('SELECT * FROM kanban_notify_subs WHERE chat_id=?', (session,))}
            except sqlite3.Error:
                subs = {}
        for raw in tasks:
            if raw.get('session_id') != session and raw['id'] not in subs:
                continue
            hr = raw.get('human_request')
            if isinstance(hr, str):
                try:
                    hr = json.loads(hr)
                except ValueError:
                    hr = None
            if isinstance(hr, dict) and hr.get('action'):
                # Older fixtures omitted fields now required by core's human-owned contract.
                hr = {'why_human': 'Human approval required', 'interaction': 'approval',
                      'scope': 'fixture', 'evidence': 'fixture evidence', **hr}
            row = {**raw, 'human_request': hr, 'board': board, 'gateway': 'local',
                   'profile': 'default', 'linked': True,
                   'via': 'created' if raw.get('session_id') == session else 'subscribed'}
            rows[board + '/' + row['id']] = row
    for row in extra_rows:
        rows[row['key']] = {**row, 'linked': True}
    for row in rows.values():
        if row.get('status') == 'running':
            row['current_run_id'] = 1
            row['execution_observations'] = [{'version': 1,
                'identity': {'gateway': row['gateway'], 'profile': row['profile'], 'board': row['board'],
                             'kind': 'card', 'work_id': row['id'], 'run_id': 1},
                'owner': {'gateway': row['gateway'], 'profile': row['profile']},
                'state': 'running', 'source': 'kanban.local_run', 'source_revision': 'fixture:1',
                'evidence_refs': ['run:1'], 'observed_at': now, 'valid_until': now + 120,
                'freshness': 'current'}]
    gate.core._board_path = lambda board: locations.get(board)
    identity = {'gateway': 'local', 'profile': 'default', 'session_id': session, 'owner_epoch': 'lineage:' + session}
    parts = {'identity': identity, 'generation': 0, 'since': 0, 'prior': None,
             'ids': [session], 'errors': {}, 'control_asks': [], 'control_waits': [],
             'subagents': [], 'lost_before': [], 'processes': [], 'goals': [],
             'turn': {'state': 'completed', 'generation': 0}, 'live': [], 'muted': False,
             'started': True, 'acknowledged': []}
    inputs = {'lineage': session, 'tip': session, 'parts': parts,
              'dependency_graph': {'rows': rows, 'parents': {k: [] for k in rows}, 'episodes': {}},
              'errors': errors or {}, 'requests': [], 'passive': passive or {}}
    obj = reduce(inputs, now=now).to_dict()
    obj['computed_at'] = now

    class DB:
        db_path = home / 'state.db'
        @contextlib.contextmanager
        def _read_ctx(self):
            with contextlib.closing(sqlite3.connect(self.db_path)) as conn:
                yield conn
        def _execute_write(self, fn):
            with contextlib.closing(sqlite3.connect(self.db_path)) as conn, conn:
                return fn(conn)
    store = SessionStateStore(DB(), home=home)
    store._persist(session, session, obj, inputs)
    return obj
