"""Real same-harness contention; full population is an explicit private run."""
import os
from pathlib import Path
from test_reader_batch import graph
from test_core_readers import api, board
from bench_board_snapshot import run_contention


def test_real_source_scheduler_writer_http_contention(graph, monkeypatch, tmp_path):
    chats = int(os.environ.get('B3_CONTENTION_CHATS', '4'))
    cards = int(os.environ.get('B3_CONTENTION_CARDS', '2'))
    root = Path(os.environ.get('B3_CONTENTION_OUTPUT', tmp_path / 'contention'))
    report = run_contention(graph, monkeypatch, root, chats=chats, shared_cards=cards, rounds=1)
    assert report['analysis']['inputs_valid'], report['analysis']
    assert report['analysis']['semantic_oracle'] == 'PASS'
    assert report['contender_calls'] == dict(canonical=1,age=1,heartbeat=1,full=1)
