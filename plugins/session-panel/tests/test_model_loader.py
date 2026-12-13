"""Compilation reuse must not reuse mutable reducer generations or stale bytes."""
import builtins
import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_feed import feedmod


def test_unchanged_model_compiles_once_but_executes_fresh(tmp_path, monkeypatch):
    path = tmp_path / 'model.py'
    path.write_text('items = []\n')
    monkeypatch.setattr(feedmod, '_MODEL_PATH', path)
    original, calls = builtins.compile, []
    def counted(source, filename, *args, **kwargs):
        if filename == str(path):
            calls.append(source)
        return original(source, filename, *args, **kwargs)
    monkeypatch.setattr(builtins, 'compile', counted)
    first = feedmod._model()
    first.items.append('private mutation')
    second = feedmod._model()
    assert first is not second and second.items == []
    assert len(calls) == 1


def test_same_metadata_rewrite_and_invalid_source_never_use_old_code(tmp_path, monkeypatch):
    path = tmp_path / 'model.py'
    path.write_text('value = 1\n')
    monkeypatch.setattr(feedmod, '_MODEL_PATH', path)
    stamp = path.stat()
    assert feedmod._model().value == 1
    path.write_text('value = 2\n')
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert feedmod._model().value == 2
    path.write_text('value = !\n')
    with pytest.raises(SyntaxError):
        feedmod._model()
    path.write_text('value = 3\n')
    assert feedmod._model().value == 3
    path.unlink()
    with pytest.raises(FileNotFoundError):
        feedmod._model()


def test_imported_dependency_is_reexecuted_and_paths_are_distinct(tmp_path, monkeypatch):
    a, b = tmp_path / 'a.py', tmp_path / 'b.py'
    source = 'value = __file__\n'
    a.write_text(source); b.write_text(source)
    monkeypatch.setattr(feedmod, '_MODEL_PATH', a)
    assert feedmod._model().value == str(a)
    monkeypatch.setattr(feedmod, '_MODEL_PATH', b)
    assert feedmod._model().value == str(b)
    # Executing cached bytecode still performs dependency loading on each call.
    b.write_text('import builtins\nvalue = builtins._panel_loader_probe()\n')
    values = iter([1, 2])
    monkeypatch.setattr(builtins, '_panel_loader_probe', lambda: next(values), raising=False)
    assert feedmod._model().value == 1
    assert feedmod._model().value == 2


def test_real_split_model_compiles_parts_once_but_keeps_fresh_globals(monkeypatch):
    feedmod._model_code.cache_clear()
    original, calls = builtins.compile, []
    def counted(source, filename, *args, **kwargs):
        if os.path.basename(filename).startswith('model'):
            calls.append(filename)
        return original(source, filename, *args, **kwargs)
    monkeypatch.setattr(builtins, 'compile', counted)
    first = feedmod._model()
    first._private_probe = {'private'}
    second = feedmod._model()
    assert first is not second
    assert not hasattr(second, '_private_probe')
    assert len(calls) == 9 and len(set(calls)) == 9
    assert feedmod._model_code.cache_info().currsize == 9


def test_concurrent_models_have_isolated_globals(tmp_path, monkeypatch):
    path = tmp_path / 'model.py'
    path.write_text('items = []\n')
    monkeypatch.setattr(feedmod, '_MODEL_PATH', path)
    with ThreadPoolExecutor(max_workers=4) as pool:
        modules = list(pool.map(lambda _: feedmod._model(), range(24)))
    assert len({id(m.items) for m in modules}) == 24
