import importlib.util
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('quota_telemetry_test', HERE / 'telemetry.py')
tm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tm)


def row(used=40, state='ready', provider='anthropic'):
    return {'slug': provider, 'usage': {'accounts': [
        {'id': 'private-id', 'label': 'private@example.com', 'state': state,
         'observed_at': 1234, 'windows': [{'label': 'Weekly', 'scope': 'account', 'used_percent': used, 'resets_at': None}]}]}}


class Forecast:
    HORIZON_H = 168

    def __init__(self, burn=10, runout=4):
        self.burn, self.runout = burn, runout

    def forecast(self, home, provider, accounts, now):
        return {'left': 60, 'burn_per_h': self.burn, 'runout_h': self.runout}


def test_metrics_units_labels_and_forecast_parity(tmp_path):
    text = tm.collect(tmp_path, [row()], Forecast(), 1234)
    assert 'hermes_llm_quota_remaining_ratio{provider="anthropic"} 0.59999999999999998' in text
    assert 'hermes_llm_quota_runway_seconds{provider="anthropic"} 14400' in text
    assert 'private' not in text and '@' not in text


def test_learning_and_censored_are_not_zero_runway(tmp_path):
    text = tm.collect(tmp_path, [row()], Forecast(burn=None), 1234)
    assert 'hermes_llm_quota_runway_seconds{' not in text
    text = tm.collect(tmp_path, [row()], Forecast(runout=None), 1234)
    assert 'hermes_llm_quota_runway_seconds{provider="anthropic"} 604800' in text
    assert 'hermes_llm_quota_runway_censored{provider="anthropic"} 1' in text


def test_unknown_partial_invalid_and_provider_ids_never_emit(tmp_path):
    for r in [row(None), row(float('nan')), row(state='unavailable'), row(provider='private@example.com')]:
        assert '{provider=' not in tm.collect(tmp_path, [r], Forecast(), 1234)
    r = row()
    r['usage']['accounts'].append({'state': 'unknown', 'windows': []})
    assert '{provider=' not in tm.collect(tmp_path, [r], Forecast(), 1234)


def test_real_forecast_matches_runout_over_seven_days(tmp_path, monkeypatch, cp_store):
    fc = tm.forecast_module()
    cp = cp_store
    monkeypatch.setattr(fc._storage, 'open_store', cp.open_store)
    # Deterministic seven-day fixture with steady burn and weekly resets; not live soak evidence.
    start = 1800000000
    for hour in range(169):
        now = start + hour * 3600
        r = row((hour * 2) % 100)
        r['usage']['accounts'][0]['observed_at'] = now
        a = tm.forecast_accounts(r['usage']['accounts'])
        expected = fc.forecast(tmp_path, 'anthropic', a, now)
        text = tm.collect(tmp_path, [r], fc, now)
        if expected['burn_per_h'] is None:
            assert 'hermes_llm_quota_runway_seconds{' not in text
        else:
            seconds = (168 if expected['runout_h'] is None else expected['runout_h']) * 3600
            assert f'hermes_llm_quota_runway_seconds{{provider="anthropic"}} {seconds}' in text

def test_persisted_pool_reader_never_heals_or_recovers(monkeypatch):
    import sys
    import types
    from datetime import datetime, timezone
    snapshots, calls = {}, []
    def forbidden(*args, **kwargs):
        raise AssertionError('credential mutation path reached')
    entries = [types.SimpleNamespace(id='a', label='a', last_status='ok', runtime_api_key='a', off=False),
               types.SimpleNamespace(id='b', label='b', last_status='ok', runtime_api_key='b', off=True),
               types.SimpleNamespace(id='empty', label='empty', last_status='ok', runtime_api_key='', off=False)]
    def fetch(p, **kw):
        assert kw['read_only'] is True
        calls.append((p, kw['identity_id']))
        snapshots[(p, kw['identity_id'])] = types.SimpleNamespace(fetched_at=datetime.now(timezone.utc),
            windows=[types.SimpleNamespace(label='Weekly', scope='account', used_percent=20, reset_at=None)])
    modules = {
        'agent.account_usage': dict(fetch_account_usage=fetch),
        'agent.account_usage_cache': dict(_identity_id_for=lambda p,e:e.id,
            cached_account_usage=lambda p,identity_id: snapshots.get((p,identity_id)),
            snapshot_is_stale=lambda s:s is None),
        'agent.credential_pool': dict(PooledCredential=types.SimpleNamespace(from_dict=lambda p,r:r['entry']),
            STATUS_DEAD='dead', _exhausted_until=lambda e,**kw:None, load_pool=forbidden),
        'agent.credential_pool_disabled': dict(is_credential_disabled=lambda p,e:e.off),
        'agent.account_usage_recovery': dict(clear_recovered_quota_benches=forbidden),
        'hermes_cli.auth': dict(read_credential_pool=lambda p:[{'entry':e} for e in entries] if p=='anthropic' else []),
        'hermes_cli.inventory': dict(_cooldown_cause=lambda e:('cooldown','rate_limit'),
            _pool_entry_route_base_url=lambda p,e:None, _pool_entry_host=lambda p,e:'example.com'),
    }
    for name, attrs in modules.items():
        m = types.ModuleType(name)
        m.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, m)
    rows = tm.inventory_rows()
    assert calls == [('anthropic','a')]
    accts = rows[0]['usage']['accounts']
    assert [a['disabled'] for a in accts] == [False, True, False]
    tm.inventory_rows()
    assert len(calls) == 1  # 120-second cache throttle
    assert accts[0]['observed_at'] == snapshots[('anthropic', 'a')].fetched_at.timestamp()
    # Failed refresh retains a 600s-old snapshot. Core's broader cache TTL may
    # still accept it; the telemetry bound must not, nor re-stamp it as current.
    old = datetime.fromtimestamp(tm.time.time() - 600, timezone.utc)
    snapshots[('anthropic', 'a')].fetched_at = old
    monkeypatch.setattr(sys.modules['agent.account_usage'], 'fetch_account_usage', lambda *a, **k: None)
    retained = tm.inventory_rows()
    assert retained[0]['usage']['accounts'][0]['observed_at'] == old.timestamp()
    assert '{provider=' not in tm.collect(Path('.'), retained, Forecast(), tm.time.time())


def test_disabled_and_singleton_mapping(tmp_path):
    r = row()
    disabled = row(99)['usage']['accounts'][0]
    disabled.update(id='off', disabled=True)
    r['usage']['accounts'].append(disabled)
    class Capture(Forecast):
        def forecast(self, home, provider, accounts, now):
            assert accounts[1]['disabled'] is True
            return super().forecast(home, provider, accounts, now)
    assert '0.59999999999999998' in tm.collect(tmp_path, [r], Capture(), 1234)
    single = {'slug':'anthropic','usage':{'observed_at':1234, 'windows':row()['usage']['accounts'][0]['windows']}}
    assert 'hermes_llm_quota_remaining_ratio{provider="anthropic"}' in tm.collect(tmp_path, [single], Forecast(),1234)


def test_source_time_is_oldest_enabled_and_not_collection_time(tmp_path):
    r = row()
    r['usage']['accounts'].append(dict(row()['usage']['accounts'][0], id='second', observed_at=1200))
    class Capture(Forecast):
        def forecast(self, home, provider, accounts, now):
            assert now == 1200  # failed refresh cannot add a reading at collection time
            return super().forecast(home, provider, accounts, now)
    text = tm.collect(tmp_path, [r], Capture(), 1250)
    assert 'hermes_llm_quota_observed_timestamp_seconds{provider="anthropic"} 1200\n' in text
    for stamp in (None, 0, float('nan'), float('inf'), 1251, 949):
        r['usage']['accounts'][1]['observed_at'] = stamp
        assert '{provider=' not in tm.collect(tmp_path, [r], Capture(), 1250)
    r['usage']['accounts'][1]['disabled'] = True
    assert '{provider=' in tm.collect(tmp_path, [r], Forecast(), 1250)


def test_unavailable_accounts_do_not_poison_source_freshness(tmp_path):
    r = row()
    dead = dict(row()['usage']['accounts'][0], id='dead', state='unavailable', observed_at=None)
    r['usage']['accounts'].append(dead)
    for stamp in (None, 0, 600, float('nan'), 2000):
        dead['observed_at'] = stamp
        text = tm.collect(tmp_path, [r], Forecast(), 1234)
        assert 'hermes_llm_quota_runway_seconds{provider="anthropic"} 14400' in text
        assert 'hermes_llm_quota_observed_timestamp_seconds{provider="anthropic"} 1234\n' in text


def test_retained_cache_does_not_append_history_as_new_observation(tmp_path, monkeypatch, cp_store):
    fc = tm.forecast_module()
    cp = cp_store
    monkeypatch.setattr(fc._storage, 'open_store', cp.open_store)
    r = row()
    tm.collect(tmp_path, [r], fc, 1234)
    before = fc.history_path(tmp_path).read_bytes()
    tm.collect(tmp_path, [r], fc, 1500)
    assert fc.history_path(tmp_path).read_bytes() == before
    assert '{provider=' not in tm.collect(tmp_path, [r], fc, 1600)
    assert fc.history_path(tmp_path).read_bytes() == before


def test_real_core_borrowed_empty_token_and_failed_refresh(monkeypatch, tmp_path):
    from core_path import use_core
    use_core()
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    import hermes_cli.auth as auth
    import agent.account_usage as usage
    import agent.account_usage_cache as cache
    try:
        import agent.credential_pool_disabled as disabled
    except ImportError:
        disabled = None
    from agent.credential_persistence import sanitize_borrowed_credential_payload
    from datetime import datetime, timezone
    borrowed = sanitize_borrowed_credential_payload(dict(
        id='metadata-only', label='fixture', source='env:CODEX_TOKEN',
        access_token='fixture-token', last_status='ok'), 'openai-codex')
    assert not borrowed.get('access_token')
    monkeypatch.setattr(auth, 'read_credential_pool', lambda p: [borrowed] if p == 'openai-codex' else [])
    if disabled is not None:
        monkeypatch.setattr(disabled, 'is_credential_disabled', lambda *a: False)
    monkeypatch.setattr(cache, 'cached_account_usage', lambda *a, **kw: None)
    def forbidden(*a, **kw):
        raise AssertionError('ambient credential resolver or network reached')
    monkeypatch.setattr(usage, 'resolve_codex_runtime_credentials', forbidden)
    monkeypatch.setattr(usage, '_get_json', forbidden)
    # Real PooledCredential, persistence sanitizer and core imports; no mocked fetch.
    assert '{provider=' not in tm.collect(tmp_path, tm.inventory_rows(), Forecast(), tm.time.time())
    now = tm.time.time()
    snap = usage.AccountUsageSnapshot(provider='anthropic', source='fixture',
        fetched_at=datetime.fromtimestamp(now - 600, timezone.utc),
        windows=(usage.AccountUsageWindow(label='Current week', used_percent=20, scope='account'),))
    monkeypatch.setattr(auth, 'read_credential_pool', lambda p: [dict(
        id='fixture', label='fixture', source='manual', access_token='fixture-token',
        last_status='ok')] if p == 'anthropic' else [])
    monkeypatch.setattr(cache, 'cached_account_usage', lambda *a, **kw: snap)
    monkeypatch.setattr(usage, 'fetch_account_usage', lambda *a, **kw: None)
    assert not cache.snapshot_is_stale(snap)  # real core still retains the old cache
    rows = tm.inventory_rows()
    assert rows[0]['usage']['accounts'][0]['observed_at'] == snap.fetched_at.timestamp()
    assert '{provider=' not in tm.collect(tmp_path, rows, tm.forecast_module(), now)
    assert not (tmp_path / 'state/account-usage-history.jsonl').exists()


def test_actual_desktop_weekly_mapping_matches_exporter():
    import json
    import shutil
    import subprocess
    import pytest
    if not shutil.which('node'):
        pytest.skip('Node unavailable for composed Desktop mapping proof')
    plugin = HERE.parents[1] / 'desktop-plugins/account-usage/plugin.js'
    # Reuse the Desktop tests' SDK/React import adapter, then invoke real exported helpers.
    harness = (plugin.parent / 'test/refresh.test.mjs').read_text().split("const m = await import('../plugin.js')")[0]
    harness += '\nconst m = await import(' + json.dumps(plugin.as_uri()) + ');\n'
    r = row()
    r['usage']['accounts'][0]['disabled'] = True
    raw = row()
    harness += 'console.log(JSON.stringify(m.forecastRequest(m.summarize({providers:[' + json.dumps(raw) + ']}, {}, 0, {supported:true,accounts:{anthropic:["private-id"]}}))))'
    wire = json.loads(subprocess.check_output(['node', '--input-type=module', '-e', harness], text=True))
    assert wire['providers'][0]['accounts'] == tm.forecast_accounts(r['usage']['accounts'])
