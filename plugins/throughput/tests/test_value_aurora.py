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
    with pytest.raises(RuntimeError):
        ValueStore(path)
    assert not path.exists()


def test_arbitrary_value_fixture_is_refused(live):
    with pytest.raises(RuntimeError, match='exact default/profile path'):
        ValueStore(live / 'fixture-value.sqlite')
    assert not (live / 'fixture-value.sqlite').exists()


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
    with pytest.raises(RuntimeError, match='token is missing'):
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


def test_pg_bridge_wraps_timeout_and_disconnect_and_clears_stale_tx(monkeypatch):
    import http.client
    import io
    import json as _json
    import urllib.error
    import urllib.request
    from throughput_under_test.pg_bridge import CPPostgresConnection

    conn = CPPostgresConnection('http://127.0.0.1:9', 'tok', 'throughput_value')

    def _raise_timeout(req, timeout=None):
        raise TimeoutError('timed out')

    monkeypatch.setattr(urllib.request, 'urlopen', _raise_timeout)
    with pytest.raises(RuntimeError, match='timed out'):
        conn._post('/exec', {'sql': 'SELECT 1'})

    def _raise_disconnect(req, timeout=None):
        raise http.client.RemoteDisconnected('Remote end closed connection without response')

    monkeypatch.setattr(urllib.request, 'urlopen', _raise_disconnect)
    with pytest.raises(RuntimeError, match='Remote end closed connection'):
        conn._post('/exec', {'sql': 'SELECT 1'})

    conn._tx_id = 'tx_stale_123'

    def _raise_tx_not_found(req, timeout=None):
        body = io.BytesIO(_json.dumps({'detail': 'transaction_not_found'}).encode('utf-8'))
        raise urllib.error.HTTPError(req.full_url, 404, 'Not Found', hdrs=None, fp=body)

    monkeypatch.setattr(urllib.request, 'urlopen', _raise_tx_not_found)
    with pytest.raises(RuntimeError, match='transaction_not_found'):
        conn._post('/tx/tx_stale_123/exec', {'sql': 'SELECT 1'})
    assert conn._tx_id is None

    # Idempotent single-shot writes (ValueStore.upsert_item/record_event/set_meta) retry transient timeouts once.
    attempts = 0

    class _OkResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return _json.dumps({'results': [{'columns': [], 'rows': [], 'rowcount': 1}]}).encode('utf-8')

    def _flaky_once(req, timeout=None):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TimeoutError('timed out during CP rollover')
        return _OkResp()

    monkeypatch.setattr(urllib.request, 'urlopen', _flaky_once)
    monkeypatch.setattr('time.sleep', lambda _s: None)
    cur = conn.execute('INSERT INTO value_meta(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', ('k', 'v'), idempotent=True)
    assert cur.rowcount == 1
    assert attempts == 2


def test_value_store_avoids_write_tx_for_reads_and_single_shot_writes(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from typing import Optional
    from throughput_under_test import value_store as VSM

    backing = sqlite3.connect(tmp_path / 'backing.sqlite')
    backing.row_factory = sqlite3.Row
    tx_calls: list[bool] = []
    direct_execs: list[str] = []

    class FakePGConn:
        def __init__(self, *, read_only: bool = False):
            self.read_only = read_only
            self.in_tx = False
            self._cm = None

        @contextmanager
        def transaction(self, *, read_only: Optional[bool] = None):
            eff_ro = self.read_only if read_only is None else bool(read_only)
            tx_calls.append(eff_ro)
            self.in_tx = True
            try:
                with backing:
                    yield self
            finally:
                self.in_tx = False

        def __enter__(self):
            self._cm = self.transaction()
            return self._cm.__enter__()

        def __exit__(self, exc_type, exc, tb):
            assert self._cm is not None
            return self._cm.__exit__(exc_type, exc, tb)

        def execute(self, sql, params=()):
            if not self.in_tx:
                direct_execs.append(sql.strip().split()[0].upper())
                with backing:
                    return backing.execute(sql, tuple(params))
            return backing.execute(sql, tuple(params))

        def executescript(self, script):
            return backing.executescript(script)

        def close(self):
            pass

    monkeypatch.setitem(
        VSM._PG,
        'open_store',
        lambda *args, read_only=False, **kwargs: FakePGConn(read_only=read_only),
    )
    try:
        store = ValueStore(tmp_path / 'cache/throughput/value.sqlite')
        tx_calls.clear()
        direct_execs.clear()

        store.set_meta('k1', 'v1')
        assert store.get_meta('k1') == 'v1'
        assert store.record_event(
            'ev:1',
            item_id='card:t1',
            item_kind='card',
            event_kind='failure',
            delta=-1.5,
            raw_score=1.5,
            gateway='hub',
            title='Card 1',
            rationale='failed',
            created_at=100.0,
        )
        assert store.existing_event_ids(['ev:1', 'ev:2']) == {'ev:1'}
        # None of set_meta / get_meta / record_event / existing_event_ids opened any /tx/begin transaction!
        assert tx_calls == []
        assert len(direct_execs) == 4

        # Multi-step apply_override DOES open a write transaction (read_only=False).
        store.apply_override('card:t1', 5.0, reason='human', now=110.0)
        assert tx_calls == [False]
    finally:
        backing.close()


@pytest.mark.usefixtures("sqlite_stores")
def test_aurora_card_penalties_skip_existing_events_and_remote_scorer_gate(tmp_path, monkeypatch):
    from throughput_under_test import value_scorer as VS

    store = ValueStore(tmp_path / 'isolated.sqlite')
    assert store.record_event(
        'failure:card:c1:run:r_old',
        item_id='card:c1',
        item_kind='card',
        event_kind='failure',
        delta=-1.5,
        raw_score=1.5,
        gateway='worker-a1',
        title='Card 1',
        rationale='old failure',
        created_at=100.0,
    )

    def _fake_fetcher(path, params=None):
        if path == '/v1/cards':
            return {
                'cards': [
                    {
                        'id': 'c1',
                        'title': 'Card 1',
                        'status': 'ready',
                        'created_at': '2026-12-07T00:00:00Z',
                        'updated_at': '2026-12-07T00:10:00Z',
                        'run_count': 2,
                        'consecutive_failures': 1,
                    }
                ]
            }
        if path == '/v1/cards/c1':
            return {
                'card': {'id': 'c1'},
                'runs': [
                    {'id': 'r_old', 'status': 'failed', 'worker_id': 'worker-a1', 'ended_at': '2026-12-07T00:05:00Z'},
                    {'id': 'r_new', 'status': 'failed', 'worker_id': 'worker-a1', 'ended_at': '2026-12-07T00:09:00Z'},
                ],
                'comments': [],
            }
        raise AssertionError(f'unexpected path {path}')

    scorer = VS.ValueScorer(tmp_path, store=store, local_gateway=lambda: 'hub', aurora_fetcher=_fake_fetcher)
    real_record = store.record_event
    spy_calls: list[str] = []

    def _spy_record(event_id, **kw):
        spy_calls.append(event_id)
        return real_record(event_id, **kw)

    monkeypatch.setattr(store, 'record_event', _spy_record)
    _cards, _deleg, penalties, _ovh, _hints = scorer._read_cards_aurora(0.0, 2000000000.0)
    assert spy_calls == ['failure:card:c1:run:r_new']
    assert penalties == 1

    # Remote Aurora-primary client without throughput-aurora-source.json skips background scorer ticks.
    monkeypatch.delenv(VS.OFF_ENV, raising=False)
    monkeypatch.setattr(VS, 'aurora_config', lambda r: ('http://cp.example.invalid:8780', 'tok'))
    assert VS._should_run_background_scorer(tmp_path) is False

    # Loopback CP or throughput-aurora-source.json owner or non-Aurora host DOES run background scorer.
    monkeypatch.setattr(VS, 'aurora_config', lambda r: None)
    assert VS._should_run_background_scorer(tmp_path) is True
    monkeypatch.setattr(VS, 'aurora_config', lambda r: ('http://127.0.0.1:8780', 'tok'))
    assert VS._should_run_background_scorer(tmp_path) is True
    monkeypatch.setattr(VS, 'aurora_config', lambda r: ('http://cp.example.invalid:8780', 'tok'))
    (tmp_path / 'throughput-aurora-source.json').write_text('{"gateway":"hub","scope":"aurora_sessions"}')
    assert VS._should_run_background_scorer(tmp_path) is True
