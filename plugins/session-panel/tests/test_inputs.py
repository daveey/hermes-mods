import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('panel_inputs_test', ROOT / 'inputs.py')
inputs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inputs)


def test_presentation_reads_current_asks_and_owned_rentals_without_an_outcome(tmp_path, monkeypatch):
    events = []

    class Reader:
        def state_db(self):
            return tmp_path / 'state.db'

        def decision_inputs(self, session, lineage):
            events.append((session, lineage))
            return {'requests': [
                {'requestId': 'open', 'state': 'open'},
                {'requestId': 'old', 'state': 'withdrawn'},
            ]}

        def _aurora_profile_gateway(self):
            return 'default', 'fixture'

    class Rentals:
        def start_refresh(self):
            pass

        def inventory(self, **kwargs):
            return {'gateway_id': 'fixture', 'machines': [
                {'key': 'owned', 'ownership': [
                    {'gateway_id': 'fixture', 'profile': 'default', 'session_id': 'chat'}]},
                {'key': 'foreign', 'ownership': [
                    {'gateway_id': 'other', 'profile': 'default', 'session_id': 'chat'}]},
            ]}

    monkeypatch.setitem(sys.modules, '_session_panel_rentals_api', SimpleNamespace(
        _plugin=lambda: SimpleNamespace(get_service=Rentals)))
    result = inputs.read(Reader(), 'chat', ['chat'])
    assert events == [('chat', ['chat'])]
    assert [request['state'] for request in result['requests']] == ['open', 'withdrawn']
    assert result['outcome_json'] is None
    assert result['subagents'] == result['processes'] == []
    assert [machine['id'] for machine in result['rentals']] == ['owned']
    assert result['input_errors'] == []
