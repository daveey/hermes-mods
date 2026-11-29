"""Cold/warm mandatory publication gates without waiting for real lane workers."""
import threading
from types import SimpleNamespace

import pytest

pytest.importorskip('hermes_cli.serve_producer_runtime')
from test_panel_parity_changes import load


@pytest.mark.parametrize('state', ['warm', 'warm-failed', 'cold', 'cold-failed'])
def test_mandatory_snapshot_availability_and_reader_release(state):
    module = load('_provider_snapshot_guards', 'producer_provider.py')
    producer = object.__new__(module.PanelProducer)
    calls = []
    present = state.startswith('warm')
    failed = state.endswith('failed')
    wire = b'{"bundles":{"chat":{"ready":true}}}'
    feed = SimpleNamespace(
        clock=lambda: 1000.,
        lock=threading.Lock(),
        failures={'chat': {'error': 'capture failed'}} if failed else {},
        _wire=(None, None, {'chat': b'wire'} if present else {}),
        changes_bytes=lambda sessions, **kw: calls.append(('demand', sessions)),
        _drain=lambda: calls.append(('drain',)),
        prepared_changes_bytes=lambda sessions, **kw: calls.append(('prepared',)) or wire,
    )
    producer.feed = feed
    producer.readers = SimpleNamespace(release=lambda: calls.append(('release',)))
    producer._lease_lock = threading.Lock()
    producer._leases = {}
    body = {'sessions': ['chat'], '_wire_identity': {'feed': 'feed', 'profile': 'named'}}
    if present:
        assert producer({'body': body}) == b'{"feed":"feed","profile":"named",' + wire[1:]
        assert calls[-2:] == [('prepared',), ('release',)]
    else:
        with pytest.raises(RuntimeError, match='source capture unavailable' if failed else 'cold or missing'):
            producer({'body': body})
        assert ('prepared',) not in calls
        assert calls[-1] == ('release',)
