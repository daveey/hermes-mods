"""The retired observer API cannot open, create, or retain a local reader."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from idle_fixture import board, ut


@pytest.mark.parametrize('exists', [False, True])
@pytest.mark.parametrize('retained', [False, True])
def test_sql_reader_refuses_without_opening_or_creating(board, exists, retained):
    path, _, _ = board
    original = path.read_bytes()
    if not exists:
        path.unlink()
    def call():
        with pytest.raises(RuntimeError, match='Local board SQL readers are retired'):
            ut._ro_connect(path, retained=retained)
    with patch('sqlite3.connect', side_effect=AssertionError('must not open SQL')) as connect:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(call).result(timeout=5)
        connect.assert_not_called()
    assert not ut._SWEEP_DBS
    assert path.exists() == exists
    if exists:
        assert path.read_bytes() == original


def test_legacy_stamp_and_cursor_refuse(board):
    path, _, _ = board
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match='Local board observers retired'):
        ut._sweep_db_stamp(str(path))
    with pytest.raises(RuntimeError, match='Local board event cursors retired'):
        ut.board_event_cursor(str(path))
    assert path.read_bytes() == before
    assert not ut._SWEEP_DBS
