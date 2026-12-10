"""The split must retain the historical standalone, fresh, patchable facade."""
import importlib.util
import os
from pathlib import Path
import shutil
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]


def load(path=ROOT / 'model.py'):
    spec = importlib.util.spec_from_file_location('_panel_split_fixture', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_facade_functions_keep_one_patchable_namespace(monkeypatch):
    model = load()
    for name in ('reduce_panel', 'ask', '_legacy_ask', 'diagnostic', 'observation',
                 'waiting_blocker', 'human_owned', 'wait_target', 'row_health',
                 'section_pips', 'obj', '_load_panel_part'):
        function = getattr(model, name)
        assert function.__globals__ is vars(model), name
        assert function.__module__ == model.__name__
    original_text = model.text
    monkeypatch.setattr(model, 'text', lambda value: 'patched')
    assert model.flat(None) == 'patched'
    monkeypatch.setattr(model, 'text', original_text)
    monkeypatch.setattr(model, 'wait_info', lambda *a, **kw: {'text': 'park override'})
    assert model.wait_phrase({}, 0) == 'park override'
    monkeypatch.setattr(model, 'ask', lambda *a: {'actions': [], 'details': []})
    assert model.overdue_card({}, {})['kind'] == 'overdue'


def test_concurrent_facades_keep_constants_dependencies_and_globals_isolated():
    with ThreadPoolExecutor(max_workers=4) as pool:
        models = list(pool.map(lambda _: load(), range(12)))
    assert len({id(m.TERMINAL) for m in models}) == len(models)
    assert len({id(m._brief) for m in models}) == len(models)
    assert len({id(m.reduce_panel.__globals__) for m in models}) == len(models)
    models[0].TERMINAL.add('private-state')
    assert all('private-state' not in m.TERMINAL for m in models[1:])
    assert all(m.reduce_panel.__globals__ is vars(m) for m in models)


def test_model_parts_use_source_bytes_and_preserve_old_generation(tmp_path):
    for path in ROOT.glob('*.py'):
        shutil.copy2(path, tmp_path / path.name)
    path = tmp_path / 'model_common.py'
    first = load(tmp_path / 'model.py')
    stamp = path.stat()
    source = path.read_text()
    assert 'STUCK_S = 7200' in source
    path.write_text(source.replace('STUCK_S = 7200', 'STUCK_S = 7201'))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    second = load(tmp_path / 'model.py')
    assert first.STUCK_S == 7200 and second.STUCK_S == 7201
    assert first.reduce_panel.__globals__['STUCK_S'] == 7200
    assert second.reduce_panel.__globals__['STUCK_S'] == 7201


def test_generation_digest_includes_all_model_parts(tmp_path):
    from test_feed import feedmod
    spec = importlib.util.spec_from_file_location('_split_generation_fixture', ROOT / 'dashboard' / 'generation.py')
    generation = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generation)
    dashboard = tmp_path / 'dashboard'
    dashboard.mkdir()
    api = dashboard / 'plugin_api.py'
    api.write_text('')
    (tmp_path / 'model.py').write_text('')
    before = generation.digest(api)
    for part in sorted(ROOT.glob('model_*.py')):
        (tmp_path / part.name).write_bytes(part.read_bytes())
        after = generation.digest(api)
        assert after != before, part.name
        before = after
    assert feedmod._model().reduce_panel.__globals__['STUCK_S'] == 7200
