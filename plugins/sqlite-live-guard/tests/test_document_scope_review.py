"""Independent review regressions, synthetic filesystem seams only."""
import os
import pytest
import document_scope_support as support
from document_scope_support import certificate, command, g, baseline


@pytest.mark.parametrize('rel', ['kanban.db', 'kanban/boards/demo/kanban.db', 'profiles/demo/state.db'])
def test_nested_live_identity_inventory_and_public_refusal(tmp_path, monkeypatch, rel):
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
    assert (live.st_dev, live.st_ino) in support.ctx._doc_live_identities(g)
    original = os.lstat
    def bind_identity(path, *a, **kw):
        return live if str(path) == str(dst) else original(path, *a, **kw)
    monkeypatch.setattr(os, 'lstat', bind_identity)
    assert not certificate(command(tmp_path))[0]
    assert g.check_shell(command(tmp_path)) == baseline(command(tmp_path))


@pytest.mark.parametrize('error', [PermissionError, NotADirectoryError, OSError])
def test_incomplete_live_stat_withholds_certificate(tmp_path, monkeypatch, error):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    db = home / 'kanban.db'
    db.write_text('sentinel')
    (tmp_path / 'output.md').write_text('ordinary')
    original = os.stat
    def unavailable(path, *a, **kw):
        if str(path) == str(db):
            raise error('synthetic unavailable stat')
        return original(path, *a, **kw)
    monkeypatch.setattr(os, 'stat', unavailable)
    assert support.ctx._doc_live_identities(g) is None
    assert not certificate(command(tmp_path))[0]
    assert g.check_shell(command(tmp_path)) == baseline(command(tmp_path))


def test_complete_census_ordinary_document_control(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    (home / 'profiles' / 'demo').mkdir(parents=True)
    (home / 'profiles' / 'demo' / 'state.db').write_text('sentinel')
    (tmp_path / 'output.md').write_text('ordinary')
    assert certificate(command(tmp_path))[0]
    assert g.check_shell(command(tmp_path)) is None


def test_banned_root_rejected_before_realpath(monkeypatch):
    original = os.path.realpath
    def inaccessible(path, *a, **kw):
        if str(path).startswith('/proc'):
            raise PermissionError('must not inspect banned root')
        return original(path, *a, **kw)
    monkeypatch.setattr(os.path, 'realpath', inaccessible)
    ok, reason, _ = certificate(command('/proc/1/root'))
    assert not ok and reason == 'cwd not process-independent'


def test_linked_subtree_withholds_certificate(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    (home / 'profiles').symlink_to(tmp_path, target_is_directory=True)
    assert support.ctx._doc_live_identities(g) is None


def test_unreadable_subtree_withholds_certificate(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    (home / 'profiles').mkdir(parents=True)
    monkeypatch.setenv('HERMES_HOME', str(home))
    original = os.scandir
    def denied(path):
        if str(path) == str(home / 'profiles'):
            raise PermissionError('synthetic directory denial')
        return original(path)
    monkeypatch.setattr(os, 'scandir', denied)
    assert support.ctx._doc_live_identities(g) is None


def test_enoent_live_file_is_absent(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    db = home / 'kanban.db'
    db.write_text('sentinel')
    original = os.stat
    def vanished(path, *a, **kw):
        if str(path) == str(db):
            raise FileNotFoundError('synthetic vanished file')
        return original(path, *a, **kw)
    monkeypatch.setattr(os, 'stat', vanished)
    assert support.ctx._doc_live_identities(g) == set()


def test_census_budget_withholds_instead_of_partial_result(tmp_path, monkeypatch):
    import contextlib
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HERMES_HOME', str(home))
    (home / 'ordinary.txt').write_text('ordinary')
    with os.scandir(home) as entries:
        entry = next(entries)
    monkeypatch.setattr(os, 'scandir', lambda path: contextlib.nullcontext(iter([entry] * 32769)))
    assert support.ctx._doc_live_identities(g) is None
