import json
import pytest
from sr_helpers import load, PLUGIN


def test_unavailable_canonical_coverage_persists_diagnostics_without_spend_or_dedupe(tmp_path):
    run = load('_sr_tick_coverage_test', PLUGIN / 'run.py')
    result = {'source': 'canonical_cp', 'error_count': 1,
              'errors': [{'where': 'BS-no-progress', 'error': 'current-source rule port incomplete'}],
              'coverage': {'BS-no-progress': 'unavailable'},
              'findings': [{'fingerprint': 'must-not-act', 'id': 'BS-overdue-wake', 'fix': {'kind': 'card'}}]}
    out = run._ordinary_tick(home=tmp_path, scanner=lambda: result,
                             runner=lambda *a, **k: pytest.fail('product execution'), now=2000000000,
                             run_mode='live')
    assert out['failed'] and out['source_unavailable'] and out['handed'] == []
    assert 'no actions' in out['line']
    saved = json.loads((tmp_path / 'session-repair' / 'last.json').read_text())
    assert saved['errors'] == result['errors'] and saved['handed'] == []
    assert not (tmp_path / 'session-repair' / 'seen-live.json').exists()
    assert not (tmp_path / 'session-repair' / 'attempts-live.json').exists()


def test_full_tick_refuses_before_saved_nudge_recovery(tmp_path, monkeypatch):
    run = load('_sr_full_tick_coverage_test', PLUGIN / 'run.py')
    sd = tmp_path / 'session-repair'
    sd.mkdir()
    saved = {'fps': {'BS-long-wait:old': {'pending': {'at': 1, 'body': 'saved'}}}, 'sent': []}
    (sd / 'nudges-live.json').write_text(json.dumps(saved))
    monkeypatch.setattr(run, 'load_nudge', lambda: pytest.fail('must not enter legacy recovery'))
    result = {'source': 'canonical_cp', 'findings': [], 'error_count': 1,
              'errors': [{'where': 'canonical source', 'error': 'unavailable'}]}
    out = run.tick(home=tmp_path, scanner=lambda: result, now=2000000000, run_mode='live',
                   runner=lambda *a, **k: pytest.fail('product execution'))
    assert out['failed'] and out['source_unavailable']
    assert json.loads((sd / 'nudges-live.json').read_text()) == saved
    summary = json.loads((sd / 'ticks.jsonl').read_text())
    assert summary['error_count'] and summary['handed'] == []


def test_tick_build_custody_includes_canonical_source_and_rules(tmp_path, monkeypatch):
    run = load('_sr_tick_build_custody_test', PLUGIN / 'run.py')
    code = tmp_path / 'source'
    code.mkdir()
    names = ('scan.py', 'run.py', 'nudge.py', 'producer.py', 'target_reader.py', 'progress.py', 'canonical_sources.py', 'current_scan.py')
    for name in names:
        (code / name).write_text('source fixture')
    monkeypatch.setattr(run, 'HERE', code)
    home = tmp_path / 'home'
    def build():
        run.tick(home=home, run_mode='off', now=2000000000)
        return json.loads((home / 'session-repair' / 'ticks.jsonl').read_text().splitlines()[-1])['build']
    old = build()
    for name in ('canonical_sources.py', 'current_scan.py'):
        (code / name).write_text('changed source fixture')
        new = build()
        assert new != old
        old = new
