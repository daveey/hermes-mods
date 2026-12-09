"""Retired backfills cannot reopen retained sources or write Aurora."""
from unittest.mock import Mock
import pytest
from throughput_under_test import migrate_aux_sqlite as migration

@pytest.mark.parametrize('commit', [False, True])
def test_retired_backfill_refuses_before_source_or_destination(tmp_path, commit):
    path = tmp_path / 'value.sqlite'
    path.write_bytes(b'retained source bytes')
    pg = Mock()
    with pytest.raises(RuntimeError, match='retired'):
        migration.migrate(path, 'value', pg, commit=commit)
    assert path.read_bytes() == b'retained source bytes'
    assert not pg.mock_calls
    with pytest.raises(RuntimeError, match='retired'):
        with migration.frozen_source(path):
            pytest.fail('retired source admitted')
