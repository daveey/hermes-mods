"""Independent populated-source acceptance probes (review only)."""
import sqlite3
import time
import pytest
from test_explicit_home_acquisition import api, worlds, tripwires, ctx_for


def test_explicit_requests_do_not_resolve_ambient(api, worlds, tripwires):
    readers = api.CoreReaders(home_context=ctx_for(worlds['explicit']))
    try:
        with pytest.raises(api._home_context_mod().UnsupportedHomeAdapter) as refused:
            readers.user_step_requests('chat', ['chat'])
        assert refused.value.scope == 'user_steps'
        assert readers.unavailable_seen() == frozenset({'user_steps'})
        assert tripwires == []
    finally:
        readers.release()


def test_producer_lane_cannot_certify_skipped_reconciliation(api, worlds):
    readers = api.CoreReaders(home_context=ctx_for(worlds['explicit']))
    try:
        deferred = readers.reconcile_sources(['chat'])
        assert 'chat' in deferred or 'chat' in readers.reconcile_unreached
    finally:
        readers.release()


def test_bad_config_is_unavailable_not_disabled(api, worlds, tripwires):
    (worlds['explicit'] / 'config.yaml').write_text('kanban: [unterminated')
    readers = api.CoreReaders(home_context=ctx_for(worlds['explicit']))
    try:
        with pytest.raises(Exception):
            readers.decision_inputs('chat', ['chat'])
    finally:
        readers.release()
