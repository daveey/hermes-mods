"""Real current-core absence/refusal contracts, not deleted-service emulation."""
from test_model import NOW, bundle, model


def test_local_unverified_status_cannot_produce_an_ask_or_success():
    base = {'source': 'local-board', 'board': 'default', 'gateway': 'fixture',
            'profile': 'default', 'session': 'chat', 'title': 'Local card'}
    blocked = dict(base, id='blocked', status='blocked', block_kind='needs_input',
                   human_request={'question': 'Approve the operation?'})
    done = dict(base, id='done', status='done', completed_at=NOW)
    result = model.reduce_panel(bundle(blocked, done=[done], outcome_json=None), now=NOW)
    assert result['sections']['needs_you'] == result['sections']['done'] == []
    assert result['sections']['waiting'][0]['evidence_state'] == 'unknown'
