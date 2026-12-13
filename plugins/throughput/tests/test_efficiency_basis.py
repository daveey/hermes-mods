"""The value-event window is not an observed CP ledger timestamp."""
from throughput_under_test.value_series import efficiency_summary


def test_ledger_window_is_not_fabricated():
    class Store:
        def efficiency_ledger(self, seconds):
            assert seconds == 300
            return {'totals': {'total_tokens': 100}, 'cards_by_id': {}}
        def lane_net_deltas(self, since, until):
            return {}
        def events_in(self, since, until):
            return []
        def get_items(self, ids):
            return {}
    basis = efficiency_summary(Store(), 100, 400)['efficiency_basis']
    assert basis['source_since'] is None and basis['source_until'] is None
    assert basis['freshness'] == 'source timestamps unavailable'
    assert basis['requested_duration_seconds'] == 300
    assert (basis['value_event_since'], basis['value_event_until']) == (100, 400)
    assert 'since' not in basis and 'until' not in basis
