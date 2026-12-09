"""Synthetic injected-CP reader benchmark; not a network or production SLA.

Run with core and pytest on PYTHONPATH:
  python tests/benchmark_readers.py --output /private/path/result.json
"""
import argparse
import json
import platform
import tempfile
import time
from pathlib import Path
import pytest
from test_cards_batch import CountingCP, _current_core_reader


def run(root):
    with pytest.MonkeyPatch.context() as patch:
        cp = CountingCP(23)
        api, reader = _current_core_reader(patch, root, cp)
        feed = api._load_feed().Feed(reader, emit=lambda _: None)
        sessions = [f'S{i}' for i in range(23)]
        feed.watch(sessions)
        began, cpu = time.perf_counter(), time.process_time()
        feed.tick()
        cold_s, cpu_s = time.perf_counter() - began, time.process_time() - cpu
        assert not feed.failures and set(feed.bundles) == set(sessions)
        assert all(feed.bundles[s]['bundle']['tasks'] for s in sessions)
        assert reader._local.pass_reads is None
        return {'python': platform.python_version(), 'sessions': len(sessions),
                'bundles': len(feed.bundles), 'cold_tick_s': cold_s, 'cpu_s': cpu_s,
                'raw_reads': sum(cp.calls.values()), 'failures': feed.failures,
                'limits': 'Synthetic injected CP transport, real core translation and panel reduction; no network, production data, or deployed-process proof.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='session-panel-benchmark-') as directory:
        result = run(Path(directory))
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(result, indent=2))
