"""Historical WAL artifacts cannot supply lifecycle authority or mutate jobs."""
from pathlib import Path

import pytest

from idle_fixture import board, ut
from test_idle_sweep import assert_legacy_refusal, clear_sweep_cache, settled_job
from test_completed_jobs import end


@pytest.mark.parametrize('artifact', ['-wal', '-shm'])
@pytest.mark.parametrize('replacement', [False, True])
def test_lost_or_replaced_sidecars_do_not_restore_sql_authority(board, artifact, replacement):
    path, job, _ = board
    end(job)
    sidecar = path.with_name(path.name + artifact)
    sidecar.write_bytes(b'historical sidecar')
    assert_legacy_refusal(path, job)
    sidecar.unlink()
    if replacement:
        sidecar.write_bytes(b'replacement sidecar')
    assert_legacy_refusal(path, job)
    assert sidecar.exists() == replacement
    if replacement:
        assert sidecar.read_bytes() == b'replacement sidecar'


def test_relative_skip_matches_the_absolute_job(board, monkeypatch):
    _, job = settled_job(board)
    monkeypatch.chdir(job.parent)
    ut.sweep_jobs(skip=Path(job.name))
    assert job not in ut._SWEEP_FINAL
    ut.sweep_jobs()
    assert job in ut._SWEEP_FINAL


@pytest.mark.parametrize('name', ['final.lock/result.json', 'meta.json', 'owner.json'])
def test_malformed_settled_file_is_rechecked_quietly(board, caplog, name):
    _, job = settled_job(board)
    ut.sweep_jobs()
    assert job in ut._SWEEP_FINAL
    path = job / name
    original = path.read_bytes() if path.exists() else None
    path.write_text('{')
    for _ in range(2):
        ut.sweep_jobs()
        assert job not in ut._SWEEP_FINAL
    assert not [rec for rec in caplog.records if rec.levelname == 'ERROR']
    if original is None:
        path.unlink()
    else:
        path.write_bytes(original)
    ut.sweep_jobs()
    assert job in ut._SWEEP_FINAL
