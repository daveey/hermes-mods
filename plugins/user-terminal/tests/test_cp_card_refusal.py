"""A CP completion repository does not implement card-prompt lifecycle custody."""
import importlib.util
import json
from pathlib import Path
import uuid

import pytest
from cp_fixture import cp_home, cp_service

pytestmark = pytest.mark.requires_core
spec = importlib.util.spec_from_file_location('ut_cp_card_refusal', Path(__file__).resolve().parents[1] / '__init__.py')
assert spec is not None and spec.loader is not None
ut = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ut)


def owner():
    return {'kind': 'card', 'task_id': 'ut-card-' + uuid.uuid4().hex,
            'board': 'default', 'run_id': str(uuid.uuid4())}


def test_cp_card_has_explicit_unavailable_lifecycle_not_empty_or_local(cp_home, monkeypatch):
    stale = cp_home / 'kanban.db'
    stale.write_bytes(b'leftover local file is not authority')
    monkeypatch.setattr(ut, 'board_db_path', lambda _: str(stale))
    monkeypatch.setattr(ut, 'confirm_mode', lambda: 'off')
    job = ut.create_job('true', 'staging files only; never opened', str(cp_home), owner=owner())
    meta, recorded = ut._job_meta_owner(job)
    assert recorded['board_backend'] == 'cp'
    assert meta['board_db'] is None
    with pytest.raises(RuntimeError, match='CP card lifecycle unavailable'):
        ut._board_check(recorded, meta['created'])
    attached = ut.attach_job(job)
    assert attached['attached'] is False and 'lifecycle unavailable' in attached['why']
    assert not (job / 'attachment.json').exists()
    called = []
    monkeypatch.setattr(ut, '_signed_opener_python', lambda: called.append('opened'))
    with pytest.raises(RuntimeError, match='CP card lifecycle unavailable'):
        ut.open_window(job)
    assert not called and not (job / 'opened').exists()
    # The persisted CP identity must not become local authority after env changes.
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '0')
    with pytest.raises(RuntimeError, match='CP card lifecycle unavailable'):
        ut._board_check(recorded, meta['created'])


@pytest.mark.parametrize('remote', [False, True])
def test_cp_card_new_prompt_refuses_before_window_relay_or_job(cp_home, monkeypatch, remote):
    monkeypatch.setattr(ut, 'owner_refusal', lambda *a, **kw: None)
    monkeypatch.setattr(ut, 'job_owner', lambda *a: owner())
    called = []
    monkeypatch.setattr(ut, 'create_job', lambda *a, **kw: called.append('job'))
    monkeypatch.setattr(ut, 'spawn_watchdog', lambda *a: called.append('watchdog'))
    monkeypatch.setattr(ut, 'pick_courier', lambda *a: called.append('courier'))
    handler = ut.handle_remote if remote else ut.handle
    result = json.loads(handler({'command': 'true', 'cwd': str(cp_home)}))
    assert result['ok'] is False and 'CP card lifecycle unavailable' in result['error']
    assert not called
    assert not list((cp_home / 'jobs').glob('*'))
