"""Linked chats display one canonical offer, never a newly owned approval."""
import json
import sqlite3

import pytest
from test_kanban_mirror import fixture
from test_withdrawal import ROOT, OWNER, core, load_module


def setup_offer(tmp_path):
    mirror, store, path, hr = fixture(tmp_path)
    target = tmp_path / 'user-steps' / 'actions.sqlite3'
    target.parent.mkdir()
    store.path.rename(target)
    store.path = target
    hr.update(action="Release this card? Release = resume with more runs. Don't = keep it stopped.",
              scope="Reviewer allowance exhausted. Release resumes this scope; safety holds still apply.",
              interaction='approval', release_target={'task': 't_test', 'episode': 'episode-1'},
              choices=[{'label': 'Release', 'value': 'release'}, {'label': "Don't", 'value': 'dont'}])
    with sqlite3.connect(path) as c:
        c.execute('UPDATE tasks SET human_request=?', (json.dumps(hr),))
        c.executescript('CREATE TABLE kanban_sync_state(gateway_id TEXT);'
                        "INSERT INTO kanban_sync_state VALUES ('gateway-a');"
                        'CREATE TABLE task_chat_links(task_id TEXT, chat_gateway TEXT, chat_profile TEXT,'
                        'chat_session TEXT,kind TEXT,released INTEGER);'
                        "INSERT INTO task_chat_links VALUES ('t_test','gateway-a','default','session-a','created',0);"
                        "INSERT INTO task_chat_links VALUES ('t_test','gateway-a','default','session-b','shepherd',0);")
    with sqlite3.connect(tmp_path / 'state.db') as c:
        c.executescript("CREATE TABLE sessions(id TEXT PRIMARY KEY);"
                        "INSERT INTO sessions VALUES ('session-a'),('session-b');")
    mirror.remote.cards = lambda owner: []
    mirror.reconcile(OWNER)
    return mirror, store, path, hr


def test_shepherd_reads_same_request_owner_and_revision(tmp_path):
    mirror, store, path, hr = setup_offer(tmp_path)
    linked = load_module('linked_release_test', ROOT / 'linked_release.py')
    original = store.requests(OWNER)[0]
    target = dict(OWNER, storedSessionId='session-b')
    result = linked.requests(core, store, tmp_path, [target], presenter=mirror)
    assert len(result['session-b']) == 1
    shared = result['session-b'][0]
    assert (shared['requestId'], shared['revision'], shared['owner']) == (
        original['requestId'], original['revision'], original['owner'])
    assert store.requests(target) == []
    assert [c['label'] for c in shared['choices']] == ['Release', "Don't"]


@pytest.mark.parametrize('invalid', ['released', 'foreign-gateway', 'foreign-profile', 'changed-episode',
                                      'new-generation', 'completed', 'withdrawn', 'no-stamp'])
def test_no_authority_from_stale_or_unqualified_offer(tmp_path, invalid):
    mirror, store, path, hr = setup_offer(tmp_path)
    if invalid == 'withdrawn':
        r = store.requests(OWNER)[0]
        store.withdraw(OWNER, r['requestId'], expected_revision=r['revision'], reason='retired', by='user')
    else:
        with sqlite3.connect(path) as c:
            if invalid == 'released':
                c.execute('UPDATE task_chat_links SET released=1')
            elif invalid == 'foreign-gateway':
                c.execute("UPDATE task_chat_links SET chat_gateway='elsewhere'")
            elif invalid == 'foreign-profile':
                c.execute("UPDATE task_chat_links SET chat_profile='elsewhere'")
            elif invalid == 'new-generation':
                c.execute("INSERT INTO task_events(task_id,kind) VALUES ('t_test','blocked')")
            elif invalid == 'completed':
                c.execute("UPDATE tasks SET status='done'")
            else:
                if invalid == 'changed-episode':
                    hr['release_target']['episode'] = 'episode-2'
                else:
                    hr.pop('release_target')
                c.execute('UPDATE tasks SET human_request=?', (json.dumps(hr),))
    linked = load_module('linked_release_invalid', ROOT / 'linked_release.py')
    target = dict(OWNER, storedSessionId='session-b')
    assert linked.requests(core, store, tmp_path, [target], presenter=mirror) == {'session-b': []}


def panel_scenario(tmp_path, monkeypatch):
    """Real producer -> single/batch reader -> reducer, creator + shepherd."""
    mirror, store, path, hr = setup_offer(tmp_path)
    monkeypatch.setattr(core, 'home', lambda: tmp_path)
    monkeypatch.setattr(core, 'server_owner', lambda sid: dict(OWNER, storedSessionId=sid))
    api = load_module('linked_panel_api', ROOT / 'dashboard' / 'plugin_api.py')
    load = api._load
    monkeypatch.setattr(api, '_load', lambda name: core if name == 'core' else load(name))
    # Presentation-only: the reader must not construct a competing reconciler.
    monkeypatch.setattr(api, '_panel_presenter', lambda *a, **kw: mirror)
    rows = api.panel_requests_many(tmp_path, {'session-a': [], 'session-b': ['session-a']})
    original = store.requests(OWNER)[0]
    assert len(rows['session-a']) == len(rows['session-b']) == 1
    assert rows['session-a'][0]['release_binding_current'] is True
    assert rows['session-b'][0]['release_binding_current'] is True
    assert 'release_binding_current' not in store.requests(OWNER)[0]
    single = api.panel_requests(tmp_path, 'session-b', [], reconcile=False)
    assert single == rows['session-b']
    model = load_module('linked_panel_model', ROOT.parent / 'session-panel' / 'model.py')
    now = 1_800_000_000
    bundle = dict(session='session-b', gateway='gateway-a', profile='default',
                  gateway_aliases=[OWNER['gatewayId']], computed_at=now,
                  outcome_json={'state': 'stuck', 'reason_codes': ['linked_work_open', 'triage_overdue']},
                  tasks=[dict(id='t_test', title='Finish acceptance after reviewer allowance', status='triage',
                              board='default', gateway='gateway-a', profile='default', stale=True,
                              human_request=hr, unfinished=True)])
    reduced = model.reduce_panel(bundle, now=now, requests=single)
    ask = reduced['sections']['needs_you'][0]
    assert not reduced['sections']['waiting']
    assert ask['request_id'] == original['requestId']
    assert ask['request_revision'] == original['revision']
    assert next(a for a in ask['actions'] if a['kind'] == 'decide')['owner'] == OWNER
    assert [o['choice_id'] for o in ask['options']] == ['card-0', 'card-1']
    return dict(model=reduced, request=single[0], now=now)


def test_reader_to_reducer_shared_offer_survives_stale_board(tmp_path, monkeypatch):
    panel_scenario(tmp_path, monkeypatch)


def test_revision_change_during_presentation_is_not_shared(tmp_path):
    mirror, store, path, hr = setup_offer(tmp_path)
    linked = load_module('linked_revision_race', ROOT / 'linked_release.py')
    views = mirror.views
    def changed(*a, **kw):
        return [dict(r, revision=r['revision'] + 1) for r in views(*a, **kw)]
    mirror.views = changed
    assert linked.requests(core, store, tmp_path, [dict(OWNER, storedSessionId='session-b')],
                           presenter=mirror) == {'session-b': []}


def test_cross_session_hygiene_preserves_linked_chat_control():
    watcher = load_module('linked_hygiene', ROOT / 'stale_watch.py')
    body = watcher.cross_dup_card(dict(namespace='fixture', ids=['older', 'newer'],
                                       sessions=['session-a', 'session-b']))['body']
    assert 'Never withdraw a cross-session copy whose chat is linked to that card' in body
    assert 'exact canonical request owner, id and revision' in body


if __name__ == '__main__':
    from pathlib import Path
    from tempfile import TemporaryDirectory
    import os
    with TemporaryDirectory(prefix='linked-release-', dir=os.environ.get('TMPDIR')) as directory:
        with pytest.MonkeyPatch.context() as patch:
            print(json.dumps(panel_scenario(Path(directory), patch)))
