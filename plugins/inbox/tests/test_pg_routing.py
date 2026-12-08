"""Project routing must not consult a stale/absent projects.db after B2 cutover."""
import importlib.util
from pathlib import Path
import sqlite3
import sys
import pytest

ROOT = Path(__file__).resolve().parents[1]
def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod

@pytest.mark.parametrize('legacy', [False, True])
def test_cp_only_projects_route_without_sqlite(tmp_path, monkeypatch, legacy):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    if legacy:
        with sqlite3.connect(home / 'projects.db') as db:
            db.execute('CREATE TABLE projects(id TEXT,slug TEXT,primary_path TEXT,archived INT)')
            db.execute("INSERT INTO projects VALUES ('stale','pr','/wrong',0)")
    bridge = load('_inbox_routing_test_bridge', 'pg_bridge.py')
    calls = []
    def post(self, path, payload, **kwargs):
        calls.append((path, payload))
        sql = payload['statements'][0]['sql']
        if 'project_folders' in sql:
            cols, rows = ['path'], [['/correct']]
        else:
            cols, rows = ['id','primary_path'], [['p','/correct']]
        return {'results':[{'columns':cols,'rows':rows,'rowcount':1}]}
    monkeypatch.setattr(bridge._base.CPPostgresConnection, '_post', post)
    routing = load('_inbox_routing_test', 'routing.py')
    assert routing.project_path(home) == '/correct'
    assert len(calls) == 2
    assert all('/pg-schema/projects/' in path and payload['read_only'] and payload['profile'] == 'default' for path,payload in calls)


def test_selected_cp_failure_never_reads_legacy_projects(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    routing = load('_inbox_routing_test_failure', 'routing.py')
    with pytest.raises(sqlite3.OperationalError):
        routing.project_path(home)
    assert not (home / 'projects.db').exists()
