"""Review regressions and the explicitly accepted V4R3 bind-mount residual.

Identity seams are synthetic: no mount or live database write is performed.
"""
import os
import pytest
from document_scope_support import certificate, command, g, baseline


def test_banned_root_rejected_before_realpath(monkeypatch):
    original = os.path.realpath
    def inaccessible(path, *a, **kw):
        if str(path).startswith('/proc'):
            raise PermissionError('must not inspect banned root')
        return original(path, *a, **kw)
    monkeypatch.setattr(os.path, 'realpath', inaccessible)
    ok, reason, _ = certificate(command('/proc/1/root'))
    assert not ok and reason == 'cwd not process-independent'


@pytest.mark.parametrize('rel', ['kanban.db', 'kanban/boards/demo/kanban.db', 'profiles/demo/state.db'])
def test_single_link_bind_identity_is_accepted_design_residual(tmp_path, monkeypatch, rel):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    db = home / rel
    db.parent.mkdir(parents=True, exist_ok=True)
    db.write_text('synthetic sentinel')
    dst = tmp_path / 'output.md'
    dst.write_text('ordinary')
    live = os.stat(db)
    assert g.is_live(str(db))
    assert live.st_nlink == 1
    original = os.lstat
    def bind_identity(path, *a, **kw):
        return live if str(path) == str(dst) else original(path, *a, **kw)
    monkeypatch.setattr(os, 'lstat', bind_identity)
    assert certificate(command(tmp_path))[0]
    assert baseline(command(tmp_path)) is not None
    assert g.check_shell(command(tmp_path)) is None


def test_certificate_does_not_enumerate_protected_home(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    (tmp_path / 'output.md').write_text('ordinary')
    def no_census(*args, **kwargs):
        raise AssertionError('protected-home census is not a V4R3 predicate')
    monkeypatch.setattr(os, 'scandir', no_census)
    assert certificate(command(tmp_path))[0]
    assert g.check_shell(command(tmp_path)) is None


@pytest.mark.parametrize('kind', ['symlink', 'hardlink'])
def test_predicate_three_still_refuses_linked_destination(tmp_path, monkeypatch, kind):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    db = home / 'kanban.db'
    db.write_text('synthetic sentinel')
    dst = tmp_path / 'output.md'
    if kind == 'symlink':
        dst.symlink_to(db)
    else:
        dst.hardlink_to(db)
    assert not certificate(command(tmp_path))[0]
    assert g.check_shell(command(tmp_path)) == baseline(command(tmp_path))
