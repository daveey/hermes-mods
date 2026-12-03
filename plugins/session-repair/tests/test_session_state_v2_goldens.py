"""SessionState-v2 obligation/rehome producers are retired, not optional fixtures.

Do not recreate the removed canonical scenario schema or write fake outcomes.
Every former obligation/rehome scenario now proves no finding and no IO.
Live card/wait behavior remains covered by the pattern and current-source tests.
"""
import pytest
from sr_helpers import load, PLUGIN

@pytest.mark.parametrize('scenario', [
    'process_running', 'subagent_running', 'turn_failed', 'stale_replica',
    'rehome', 'unresolved', 'unknown_coverage', 'human_wait',
])
@pytest.mark.parametrize('exact_target', [False, True])
def test_retired_v2_cannot_mint_obligation_rehome_or_nudge(scenario, exact_target, tmp_path):
    scan = load('_sr_retired_v2', PLUGIN / 'scan.py')
    class RefuseIO:
        def __getattr__(self, name):
            raise AssertionError('retired v2 path touched ' + name)
    before = list(tmp_path.iterdir())
    src = RefuseIO()
    assert scan.quiet_chat_findings(src, only=scenario if exact_target else None) == []
    assert scan.canonical_age_reassessment(src, src, {}, {}, {}) is False
    assert list(tmp_path.iterdir()) == before
    assert 'session_state_v2_obligation_rehome' in scan.RETIRED_PATHS
