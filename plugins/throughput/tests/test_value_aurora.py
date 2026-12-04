"""No fixture is allowed to contact production CP; dead loopback by default."""
import sqlite3
from pathlib import Path
import pytest
from throughput_under_test.value_store import ValueStore
from throughput_under_test.store import _aurora_throughput_config
import concurrent.futures
import importlib.util
import os
import sys
import uuid
from urllib.parse import urlparse


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_VALUE', '1')
    monkeypatch.setenv('HERMES_AURORA_CP_URL', 'http://127.0.0.1:1')
    monkeypatch.setenv('HERMES_AURORA_CP_TOKEN', 'fixture')
    return tmp_path


def test_live_value_never_falls_back_on_cp_failure(live):
    path = live / 'cache/throughput/value.sqlite'
    with pytest.raises(sqlite3.OperationalError):
        ValueStore(path)
    assert not path.exists()


def test_arbitrary_value_fixture_remains_sqlite(live):
    path = live / 'isolated.sqlite'
    store = ValueStore(path)
    store.set_meta('example', 'yes')
    assert store.get_meta('example') == 'yes'


def test_series_primary_and_url_are_resolved_from_cp_env(live, monkeypatch):
    for key in ('HERMES_AURORA_PRIMARY', 'HERMES_AURORA_STORES', 'HERMES_AURORA_THROUGHPUT',
                'HERMES_AURORA_CP_URL', 'HERMES_AURORA_CP_TOKEN', 'HERMES_CP_API_TOKEN',
                'HERMES_CONTROL_PLANE_TOKEN'):
        monkeypatch.delenv(key, raising=False)
    (live / 'aurora-cp.env').write_text('HERMES_AURORA_PRIMARY=1\nHERMES_AURORA_CP_URL=http://127.0.0.1:1\nHERMES_AURORA_CP_TOKEN=fixture\n')
    cfg = _aurora_throughput_config(live / 'cache/throughput/series.sqlite')
    assert cfg == ('http://127.0.0.1:1', 'fixture', 'default')


def test_value_profile_inherits_root_cp_settings(live, monkeypatch):
    from throughput_under_test import sqlite_cp
    for key in ('HERMES_AURORA_PRIMARY', 'HERMES_AURORA_STORES', 'HERMES_AURORA_VALUE',
                'HERMES_AURORA_CP_URL', 'HERMES_AURORA_CP_TOKEN', 'HERMES_CP_API_TOKEN',
                'HERMES_CONTROL_PLANE_TOKEN'):
        monkeypatch.delenv(key, raising=False)
    (live / 'aurora-cp.env').write_text('HERMES_AURORA_PRIMARY=1\nHERMES_AURORA_CP_URL=http://127.0.0.1:1\nHERMES_AURORA_CP_TOKEN=fixture\n')
    profile = live / 'profiles/example'
    monkeypatch.setenv('HERMES_HOME', str(profile))
    path = profile / 'cache/throughput/value.sqlite'
    assert sqlite_cp.config(path, 'cache/throughput/value.sqlite', 'HERMES_AURORA_VALUE') == (
        'http://127.0.0.1:1', 'fixture')
    assert sqlite_cp.namespace(path, 'cache/throughput/value.sqlite') == 'profile:example'


def test_primary_without_token_fails_closed(live, monkeypatch):
    from throughput_under_test import sqlite_cp
    for key in ('HERMES_AURORA_CP_TOKEN', 'HERMES_CP_API_TOKEN', 'HERMES_CONTROL_PLANE_TOKEN'):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(sqlite3.OperationalError, match='token is missing'):
        sqlite_cp.open_store(live / 'cache/throughput/value.sqlite', 'cache/throughput/value.sqlite',
                             'HERMES_AURORA_VALUE', 'throughput_value')


@pytest.fixture
def local_cp(live, monkeypatch):
    url = os.environ.get('HERMES_AUX_TEST_CP_URL')
    if not url:
        pytest.skip('optional end-to-end proof needs a disposable local CP + PostgreSQL')
    parsed = urlparse(url)
    assert parsed.hostname == '127.0.0.1' and parsed.port not in (None, 8780)
    monkeypatch.setenv('HERMES_AURORA_CP_URL', url)
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '1')
    return live


def test_real_cp_value_semantics_and_atomic_overrides(local_cp):
    store = ValueStore(local_cp / 'cache/throughput/value.sqlite')
    item = 'card:' + uuid.uuid4().hex
    store.upsert_item(item, kind='card', title='example', gateway='local', created_at=1,
                      est_value=3, status='estimated', now=2)
    assert store.get_items([item])[item]['est_value'] == 3
    kwargs = dict(item_id=item, item_kind='card', event_kind='settled', delta=3,
                  raw_score=3, gateway='local', title='example', rationale='', created_at=3)
    assert store.record_event(item, **kwargs)
    assert not store.record_event(item, **kwargs)
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda score: store.apply_override(item, score, now=score + 10), [5, 7]))
    current = store.get_item(item)
    assert store.item_settled_delta(item) == current['settled_value']
    assert len(store.item_events(item)) == 3
    assert store.existing_event_ids([item]) == {item}
    assert len(store.calibration_examples()) >= 1
    store.set_meta(item, 'yes')
    assert store.get_meta(item) == 'yes'
    assert not (local_cp / 'cache/throughput/value.sqlite').exists()


def _account_module(name):
    path = Path(__file__).resolve().parents[2] / 'account-usage' / (name + '.py')
    spec = importlib.util.spec_from_file_location('b5_e2e_' + name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_real_cp_selection_cas_and_consume_are_atomic(local_cp):
    selection = _account_module('selection')
    store = selection.PendingStore(local_cp / 'account_usage_selection.sqlite3')
    key = ('example', uuid.uuid4().hex, 'example')
    def replace(_):
        try:
            return store.replace(key, expected_revision=0, model='example', account_id='example')
        except selection.SelectionConflict:
            return None
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        changed = list(pool.map(replace, range(2)))
        consumed = list(pool.map(lambda _: store.consume(key, model='example'), range(2)))
    assert sum(x is not None for x in changed) == 1
    assert sum(x is not None for x in consumed) == 1
    assert store.read(key)['revision'] == 2
    assert not (local_cp / 'account_usage_selection.sqlite3').exists()


def test_real_cp_forecast_reads_pacing_without_legacy_file(local_cp):
    forecast = _account_module('forecast')
    path = local_cp / forecast.PACING_DB
    provider = uuid.uuid4().hex
    pg = forecast._storage.open_store(path, forecast.PACING_DB, 'HERMES_AURORA_ACCOUNT_USAGE', 'llm_pacing')
    try:
        with pg:
            pg.execute('INSERT INTO samples(ts,provider,account_hash,kind,used,reset_at,source,rowid) '
                       'VALUES(?,?,?,?,?,?,?,?)', (1, provider, 'example', 'seven_day', 20, None, provider, 1))
            pg.execute('INSERT INTO samples(ts,provider,account_hash,kind,used,reset_at,source,rowid) '
                       'VALUES(?,?,?,?,?,?,?,?)', (2, provider, 'example', 'seven_day', 30, None, 'default',
                                                 int(uuid.uuid4().hex[:12], 16)))
        assert forecast.read_samples(local_cp, provider, 0) == [(2.0, 'example', 30.0, None)]
        assert not path.exists()
    finally:
        pg.close()


@pytest.mark.parametrize('store_name', ['value', 'selection', 'pacing'])
def test_real_cp_backfill_dry_run_commit_retry(local_cp, store_name, monkeypatch):
    from throughput_under_test import migrate_aux_sqlite as migration
    from throughput_under_test import sqlite_cp
    relative, schema, feature, _ = migration.STORES[store_name]
    path = local_cp / relative
    identity = uuid.uuid4().hex
    if store_name == 'value':
        # Seed via an explicitly nonlive fixture, not a removed live opt-out.
        seed = local_cp / 'seed.sqlite'
        legacy = ValueStore(seed)
        legacy.set_meta(identity, 'original')
        path.parent.mkdir(parents=True, exist_ok=True)
        seed.replace(path)
        table, key_sql, key = 'value_meta', 'key=?', (identity,)
    elif store_name == 'selection':
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE selection(profile,session,provider,revision,model,account_id,state,'
                       'PRIMARY KEY(profile,session,provider))')
            db.execute('INSERT INTO selection VALUES(?,?,?,?,?,?,?)',
                       (identity, 'example', 'example', 1, 'example', 'example', 'pending'))
        table, key_sql, key = 'selection', 'profile=?', (identity,)
    else:
        with sqlite3.connect(path) as db:
            db.executescript('CREATE TABLE samples(ts,provider,account_hash,kind,used,reset_at);'
                             'CREATE TABLE tokens(ts,provider,cumulative_io);'
                             'CREATE TABLE events(ts,provider,account_hash,type,detail_json);'
                             'CREATE TABLE machine_counters(provider,machine,value,ts,PRIMARY KEY(provider,machine));')
            # Duplicate values must survive as TWO rowid-keyed records.
            db.executemany('INSERT INTO samples VALUES(?,?,?,?,?,?)',
                           [(1, identity, 'example', 'seven_day', 20, None)] * 2)
        table, key_sql, key = 'samples', 'source=?', (identity,)
    pg = sqlite_cp.open_store(path, relative, feature, schema)
    sql = 'SELECT COUNT(*) FROM ' + table + ' WHERE ' + key_sql
    before_mtime = path.stat().st_mtime_ns
    try:
        report = migration.migrate(path, store_name, pg, source=identity)
        assert not report['committed']
        assert pg.execute(sql, key).fetchone()[0] == 0
        report = migration.migrate(path, store_name, pg, source=identity, commit=True)
        count = pg.execute(sql, key).fetchone()[0]
        assert count == (2 if store_name == 'pacing' else 1)
        migration.migrate(path, store_name, pg, source=identity, commit=True)
        assert pg.execute(sql, key).fetchone()[0] == count
        assert path.stat().st_mtime_ns == before_mtime
    finally:
        pg.close()



def test_real_cp_backfill_rejects_divergent_value_event_lineage(local_cp):
    from throughput_under_test import migrate_aux_sqlite as migration
    from throughput_under_test import sqlite_cp
    source = local_cp / 'legacy-value.sqlite'
    old = ValueStore(source)
    item = 'card:' + uuid.uuid4().hex
    old.apply_override(item, 3, now=10)
    path = local_cp / 'cache/throughput/value.sqlite'
    pg = sqlite_cp.open_store(path, 'cache/throughput/value.sqlite',
                             'HERMES_AURORA_VALUE', 'throughput_value')
    try:
        migration.migrate(source, 'value', pg, commit=True)
        old.apply_override(item, 5, now=20)
        current = ValueStore(path)
        current.apply_override(item, 7, now=30)
        with pytest.raises(RuntimeError, match='Value catch-up conflict'):
            migration.migrate(source, 'value', pg, commit=True)
        assert current.get_item(item)['settled_value'] == 7
        assert current.item_settled_delta(item) == 7  # never the corrupt 9
        assert len(current.item_events(item)) == 2
    finally:
        pg.close()
