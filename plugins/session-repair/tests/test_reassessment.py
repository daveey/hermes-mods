"""Retired Board-replica receipt integration: historical proof cannot authorize."""
import pytest
from sr_helpers import load, PLUGIN

@pytest.mark.parametrize('receipt', [None, {}, {'verified': True, 'reassess_at': 9999999999}])
def test_retired_replica_receipt_never_grants_exemption_or_writes(receipt):
    scan = load('_sr_retired_replica', PLUGIN / 'scan.py')
    class RefuseIO:
        def __getattr__(self, name):
            raise AssertionError('retired replica path touched ' + name)
    assert scan.canonical_age_reassessment(RefuseIO(), RefuseIO(),
        {'receipt': receipt}, {'kind': 'ci', 'ref': 'job'}, {'state': 'pending'}) is False
