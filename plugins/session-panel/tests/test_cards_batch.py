from __future__ import annotations

import importlib.util
import sys
import threading
import time
from pathlib import Path


def _load_feed():
    root = Path(__file__).resolve().parents[1]
    path = root / "dashboard" / "feed.py"
    name = "_test_session_panel_feed_batch"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_compute_uses_cards_batch_for_multi_card_frontier():
    feed = _load_feed()
    batch_calls = []

    class BatchReaders:
        def lineage(self, session):
            return [session]

        def linked(self, lineage):
            return [
                {"id": "c1", "board": "default", "status": "blocked"},
                {"id": "c2", "board": "default", "status": "blocked"},
                {"id": "c3", "board": "default", "status": "running"},
            ]

        def done(self, lineage):
            return []

        def card(self, cid, board):
            return {
                "board": board,
                "detail": {
                    "task": {"id": cid, "status": "running", "board": board},
                    "links": {"parents": [], "children": []},
                    "runs": [],
                    "events": [],
                },
            }

        def cards_batch(self, items):
            batch_calls.append(list(items))
            out = []
            for cid, board in items:
                parents = ["p1"] if cid == "c1" else []
                status = "blocked" if cid in ("c1", "c2") else "running"
                out.append({
                    "board": board,
                    "detail": {
                        "task": {"id": cid, "status": status, "board": board},
                        "links": {"parents": parents, "children": []},
                        "runs": [],
                        "events": [],
                    },
                })
            return out

    f = feed.Feed(BatchReaders(), emit=lambda *_a, **_kw: None)
    bundle = f.compute("sess-1")
    assert batch_calls == [[("c1", "default"), ("c2", "default"), ("c3", "default")]]
    assert set(bundle["cards"].keys()) == {"c1", "c2", "c3", "p1"}


def test_core_readers_cards_batch_hydrates_concurrently_under_aurora(monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[1]
    path = root / "dashboard" / "plugin_api.py"
    name = "_test_session_panel_plugin_api_batch"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)

    monkeypatch.setenv("HERMES_AURORA_PRIMARY", "1")
    readers = mod.CoreReaders(state_db=tmp_path / "state.db")
    active = 0
    peak = 0
    lock = threading.Lock()

    def fake_card(cid, board):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return {"board": board, "detail": {"task": {"id": cid, "status": "blocked"}}}

    monkeypatch.setattr(readers, "_card", fake_card)
    res = readers.cards_batch([("c1", "default"), ("c2", "default"), ("c3", "default"), ("c4", "default")])
    assert [r["detail"]["task"]["id"] for r in res] == ["c1", "c2", "c3", "c4"]
    assert peak >= 2, f"expected concurrent card hydration, peak concurrency was {peak}"
