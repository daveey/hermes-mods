"""The panel's actual reader producer must reconcile a populated authorized home."""
import json
import sqlite3

import test_explicit_home_acquisition as support

api = support.api
worlds = support.worlds
tripwires = support.tripwires


def test_reader_producer_mints_unseeded_action_without_ambient_access(api, worlds, tripwires):
    home = worlds['explicit']
    ask = dict(action='Choose the scope. Unblock = continue; archive = abandon.',
               why_human='This choice belongs to the user', interaction='reply',
               scope='An isolated fixture', evidence='Explicit home fixture',
               choices=[dict(label='Continue', value='unblock'), dict(label='Drop', value='archive')])
    with sqlite3.connect(home / 'kanban.db') as c:
        tid = c.execute('SELECT id FROM tasks LIMIT 1').fetchone()[0]
        c.execute("UPDATE tasks SET status='blocked',human_request=? WHERE id=?", (json.dumps(ask), tid))
        c.execute("INSERT INTO task_events(task_id,kind,payload,created_at) VALUES (?,'blocked','{}',1700000000)", (tid,))
    readers = api.CoreReaders(home_context=support.ctx_for(home))
    try:
        assert not (home / 'user-steps/actions.sqlite3').exists()
        assert readers.reconcile_sources(['chat']) == set()
        assert readers.reconcile_unreached == []
        assert len(readers.reconcile_timings) == 1
        rows = readers.user_step_requests('chat', ['chat'])
        assert len(rows) == 1
        assert rows[0]['state'] == 'open'
        assert rows[0]['owner']['storedSessionId'] == 'chat'
        assert rows[0]['owner']['gatewayId'] == 'install:' + 'a' * 32
        assert tripwires == []
    finally:
        readers.release()


def test_captured_hub_only_change_moves_bound_source_stamp(api, worlds, tripwires):
    home = worlds['explicit']
    hub = home.parent / 'installation-hub.db'
    hub.write_bytes(b'fixture-before')
    readers = api.CoreReaders(home_context=support.ctx_for(home),
        installation={'remote_sources': {'hub_db': str(hub)}})
    try:
        assert hub in readers.external_paths()
        assert hub in readers.watch_paths()
        before = readers.external_stamps()
        hub.write_bytes(b'fixture-after-owner-update')
        assert readers.external_stamps() != before
        assert tripwires == []
    finally:
        readers.release()
