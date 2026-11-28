"""Atomic local type publication, including same-process concurrent writers."""
import importlib.util
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest


def load_types():
    path = Path(__file__).resolve().parents[1] / 'card_types.py'
    spec = importlib.util.spec_from_file_location('_inbox_atomic_types_test', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def definition(label):
    return {'label': label, 'actions': [{'id': 'yes', 'label': 'Yes', 'kind': 'resolve'}]}


def test_same_name_concurrent_definitions_publish_their_own_bytes(tmp_path, monkeypatch):
    ct = load_types()
    registry = ct.Registry(tmp_path, skill_dirs=[])
    first_ready, second_done = threading.Event(), threading.Event()
    replace = ct.os.replace
    published = {}

    def ordered_replace(src, dst):
        label = json.loads(Path(src).read_text())['label']
        if label == 'first':
            first_ready.set()
            assert second_done.wait(5), 'second writer never published'
        else:
            assert first_ready.wait(5), 'first writer never reached rename'
        published[label] = json.loads(Path(src).read_text())
        replace(src, dst)
        if label == 'second':
            second_done.set()

    monkeypatch.setattr(ct.os, 'replace', ordered_replace)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(registry.define, 'race', definition('first'))
        assert first_ready.wait(5)
        second = pool.submit(registry.define, 'race', definition('second'))
        results = {'second': second.result(timeout=6), 'first': first.result(timeout=6)}
    for label, result in results.items():
        assert {k: v for k, v in result.items() if k != 'source'} == published[label]
    assert json.loads((registry.local_dir / 'race.yaml').read_text()) == published['first']
    assert not list(registry.local_dir.glob('.*.tmp'))


@pytest.mark.parametrize('boundary', ['replace', 'fsync'])
def test_failed_publication_removes_owned_temp(tmp_path, monkeypatch, boundary):
    ct = load_types()
    registry = ct.Registry(tmp_path, skill_dirs=[])
    def fail(*args):
        raise OSError('injected publication failure')
    monkeypatch.setattr(ct.os, boundary, fail)
    with pytest.raises(OSError, match='injected publication failure'):
        registry.define('failure', definition('failure'))
    assert not list(registry.local_dir.iterdir())


def test_serial_definition_returns_written_spec(tmp_path):
    ct = load_types()
    registry = ct.Registry(tmp_path, skill_dirs=[])
    for label in ('first', 'second'):
        result = registry.define('serial', definition(label))
        assert result['label'] == label
        assert registry.get('serial') == result

