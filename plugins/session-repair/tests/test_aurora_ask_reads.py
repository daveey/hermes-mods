"""No live-work obligation producer: missing coverage is never idle authority."""
from sr_helpers import load, PLUGIN


def test_retired_obligation_reader_conservatively_refuses_without_store_io():
    scan = load('_sr_retired_obligations', PLUGIN / 'scan.py')
    class RefuseIO:
        def __getattr__(self, name):
            raise AssertionError('retired obligation path touched ' + name)
    src = scan.Sources.__new__(scan.Sources)
    src.readers = RefuseIO()
    assert src.chat_obligations('session') is True
    assert src.outcome_rows() == []
    assert 'outcome_live_work' in scan.RETIRED_PATHS
