"""Aurora-only source and runtime boundary regressions (no reference fixture)."""
from __future__ import annotations

import ast
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

from throughput_under_test import cards, pg_bridge, sampler, sqlite_cp, store, value_scorer, value_series, value_store

ROOT = Path(__file__).resolve().parents[1]


def test_production_has_no_sqlite_driver_imports():
    checked = []
    for path in sorted(ROOT.rglob('*.py')):
        if 'tests' in path.relative_to(ROOT).parts:
            continue
        checked.append(path)
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not any(n.name in ('sqlite3', '_sqlite3', 'pysqlite3') for n in node.names), path
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or '').split('.')[0] not in ('sqlite3', '_sqlite3', 'pysqlite3'), path
    assert checked


def test_fresh_process_imports_without_sqlite_available(tmp_path):
    code = r'''
import importlib.abc, importlib.util, pathlib, sys
class NoSQLite(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in ('sqlite3', '_sqlite3', 'pysqlite3'):
            raise AssertionError('production imported SQLite: ' + fullname)
sys.meta_path.insert(0, NoSQLite())
root = pathlib.Path(sys.argv[1])
spec = importlib.util.spec_from_file_location('throughput_probe', root/'__init__.py', submodule_search_locations=[str(root)])
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
import importlib
for path in root.glob('*.py'):
    if path.stem != '__init__':
        importlib.import_module('throughput_probe.' + path.stem)
from throughput_probe import store, value_store, sampler
home = pathlib.Path(sys.argv[2])
for cls, filename in ((store.Store, 'series.sqlite'), (value_store.ValueStore, 'value.sqlite')):
    try:
        cls(home/'cache/throughput'/filename)
    except RuntimeError:
        pass
    else:
        raise AssertionError('missing credentials admitted')
for retired in ('ro_connect', 'state_dbs', 'token_state_dbs', '_aurora_primary_enabled_for'):
    assert not hasattr(sampler, retired), retired
assert not any(n in sys.modules for n in ('sqlite3', '_sqlite3', 'pysqlite3'))
assert not (home/'cache').exists()
print('Aurora-only imports and missing-credential refusal verified')
'''
    home = tmp_path / 'home'
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(('HERMES_AURORA', 'HERMES_CP_', 'HERMES_CONTROL_PLANE'))}
    env['HERMES_HOME'] = str(home)
    env['HERMES_AURORA_CP_URL'] = 'http://127.0.0.1:1'
    result = subprocess.run([sys.executable, '-c', code, str(ROOT), str(home)], env=env, text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'refusal verified' in result.stdout


@pytest.mark.parametrize('relative', ['cache/throughput/series.sqlite', 'cache/throughput/value.sqlite'])
@pytest.mark.parametrize('flags', ['0', '1', ''])
def test_arbitrary_paths_refuse_even_with_force_and_credentials(tmp_path, monkeypatch, relative, flags):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    monkeypatch.setenv('HERMES_AURORA_STORES_FORCE', '1')
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', flags)
    path = tmp_path / 'unowned' / relative
    with pytest.raises(RuntimeError, match='exact default/profile path'):
        sqlite_cp.config(path, relative, 'HERMES_AURORA_THROUGHPUT')
    assert not path.parent.exists()


@pytest.mark.parametrize('profile', [None, 'example'])
@pytest.mark.parametrize('flags', ['0', '1', ''])
def test_credentials_and_namespace_are_mandatory_not_feature_flags(tmp_path, monkeypatch, profile, flags):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    for key in ('HERMES_AURORA_CP_TOKEN', 'HERMES_CP_API_TOKEN', 'HERMES_CONTROL_PLANE_TOKEN'):
        monkeypatch.delenv(key, raising=False)
    for key in ('HERMES_AURORA_PRIMARY', 'HERMES_AURORA_THROUGHPUT', 'HERMES_AURORA_VALUE'):
        monkeypatch.setenv(key, flags)
    home = tmp_path if profile is None else tmp_path / 'profiles' / profile
    path = home / 'cache/throughput/series.sqlite'
    with pytest.raises(RuntimeError, match='token is missing'):
        store.Store(path)
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    instance = store.Store(path)
    assert instance._aurora == ('http://127.0.0.1:1', 'fixture', 'default' if profile is None else 'profile:example')
    with pytest.raises((OSError, RuntimeError)):
        instance.get_meta('key')
    with pytest.raises(RuntimeError):
        value_store.ValueStore(home / 'cache/throughput/value.sqlite')
    assert not path.parent.exists()


def test_cards_cp_error_never_reads_replicas(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    for key in ('HERMES_AURORA_PRIMARY', 'HERMES_AURORA_THROUGHPUT'):
        monkeypatch.setenv(key, '0')
    retained = tmp_path / 'kanban/sync-shadow/local.db'
    retained.parent.mkdir(parents=True)
    retained.write_bytes(b'retained')
    request = Mock(side_effect=OSError('CP unavailable'))
    monkeypatch.setattr(cards, '_cp_request', request)
    with pytest.raises(OSError, match='CP unavailable'):
        cards.Cards(tmp_path).events()
    with pytest.raises(RuntimeError, match='retired'):
        cards.Cards(tmp_path, replica_dir=retained.parent).events()
    assert retained.read_bytes() == b'retained'
    assert cards.replica_paths(tmp_path) == []


def test_value_scorer_rejects_replica_selection_before_scoring(tmp_path):
    ledger = Mock()
    llm = Mock(side_effect=AssertionError('must not score without Aurora'))
    scorer = value_scorer.ValueScorer(tmp_path, store=ledger, llm=llm, replica_dir=tmp_path)
    with pytest.raises(RuntimeError, match='retired'):
        scorer.tick()
    llm.assert_not_called()
    assert not ledger.mock_calls
    with pytest.raises(RuntimeError, match='retired'):
        value_series._linked_cards_for_session(tmp_path, 'session', replica_dir=tmp_path)


def test_bridge_mapping_rows_and_errors_do_not_depend_on_sqlite(monkeypatch):
    connection = pg_bridge.CPPostgresConnection('http://example.invalid', 'fixture', schema='throughput_value')
    post = Mock(return_value={'results': [{'columns': ['item_id', 'score'], 'rows': [['card:1', 7.5]], 'rowcount': 1}]})
    monkeypatch.setattr(connection, '_post', post)
    row = connection.execute('SELECT item_id, score FROM value_items').fetchone()
    assert dict(row) == {'item_id': 'card:1', 'score': 7.5}
    assert row[0] == row['item_id']
    connection.row_factory = None
    assert connection.execute('SELECT item_id, score FROM value_items').fetchone() == ('card:1', 7.5)
    assert issubclass(pg_bridge.IntegrityError, RuntimeError)
    assert issubclass(pg_bridge.OperationalError, RuntimeError)
