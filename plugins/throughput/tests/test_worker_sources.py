"""Persistent and ephemeral local files are never throughput sources after cutover."""
import pytest
from throughput_under_test import sampler

@pytest.mark.parametrize('primary', ['0', '1', ''])
def test_retained_worker_and_profile_files_are_not_sources(tmp_path, monkeypatch, primary):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path))
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', primary)
    paths = [tmp_path/'state.db', tmp_path/'profiles/example/state.db', tmp_path/'runs/run/.hermes/state.db']
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'retained')
    monkeypatch.setenv('HERMES_WORKER_WORK_ROOT', str(tmp_path/'runs'))
    assert sampler.state_dbs(tmp_path) == []
    assert sampler.token_state_dbs(tmp_path) == []
    for path in paths:
        with pytest.raises(RuntimeError, match='retired'):
            sampler.ro_connect(path)
        assert path.read_bytes() == b'retained'
