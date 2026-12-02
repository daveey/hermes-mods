import importlib.util
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('quota_telemetry_test', HERE / 'telemetry.py')
tm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tm)


def row(used=40, state='ready', provider='anthropic'):
    return {'slug': provider, 'usage': {'accounts': [
        {'id': 'private-id', 'label': 'private@example.com', 'state': state,
         'windows': [{'label': 'Weekly', 'scope': 'account', 'used_percent': used, 'resets_at': None}]}]}}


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


def test_real_forecast_matches_runout_over_seven_days(tmp_path):
    fc = tm.forecast_module()
    # Deterministic seven-day fixture with steady burn and weekly resets; not live soak evidence.
    start = 1800000000
    for hour in range(169):
        now = start + hour * 3600
        r = row((hour * 2) % 100)
        a = tm.forecast_accounts(r['usage']['accounts'])
        expected = fc.forecast(tmp_path, 'anthropic', a, now)
        text = tm.collect(tmp_path, [r], fc, now)
        if expected['burn_per_h'] is None:
            assert 'hermes_llm_quota_runway_seconds{' not in text
        else:
            seconds = (168 if expected['runout_h'] is None else expected['runout_h']) * 3600
            assert f'hermes_llm_quota_runway_seconds{{provider="anthropic"}} {seconds}' in text
