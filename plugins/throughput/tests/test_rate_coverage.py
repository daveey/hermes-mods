"""Explicit lower bounds must not disappear or become complete observations."""
import pytest
from throughput_under_test.cp_token_observations import lane_rate

@pytest.mark.parametrize('row, expected', [
    ({'token_coverage': 'complete', 'tokens_per_min': 0}, 0),
    ({'token_coverage': 'incomplete', 'known_tokens_per_min': 123}, 123),
    ({'token_coverage': 'incomplete', 'known_tokens_per_min': 0}, None),
    ({'known_tokens_per_min': 123}, None),
    ({'token_coverage': 'incomplete', 'known_tokens_per_min': True}, None),
    ({'token_coverage': 'incomplete', 'known_tokens_per_min': -1}, None),
])
def test_explicit_lower_bound(row, expected):
    assert lane_rate(row) == expected
