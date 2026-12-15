"""Extracted helpers retain per-router warning state and JSON behavior."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace


SPEC = importlib.util.spec_from_file_location(
    "throughput_dashboard_support_test", Path(__file__).resolve().parents[1] / "dashboard_support.py"
)
assert SPEC is not None and SPEC.loader is not None
support = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(support)


def test_storage_warnings_are_deduplicated_per_router_and_reset(monkeypatch):
    enabled = [False]
    modules = {
        "fixture.cards": SimpleNamespace(_aurora_cards_config=lambda root: object() if enabled[0] else None),
        "fixture.store": SimpleNamespace(_aurora_guard=lambda: {
            "env_value": lambda key, root: "", "FALSY": {"false", "0"}}),
        "fixture.value_scorer": SimpleNamespace(aurora_config=lambda root: None),
    }
    monkeypatch.setattr(support.importlib, "import_module", modules.__getitem__)
    warnings = [[], []]
    namespaces = [{
        "pkg": lambda: SimpleNamespace(__name__="fixture"),
        "_UNSET": object(), "_last_inconsistency_sig": None,
        "log": SimpleNamespace(warning=lambda *args, out=out: out.append(args)),
    } for out in warnings]
    checks = [support.storage_checker(ns) for ns in namespaces]
    store = SimpleNamespace(_aurora=True)
    value = SimpleNamespace(_aurora=True)
    for check in checks:
        assert not check(Path("/fixture"), store, value_store=value)
        assert not check(Path("/fixture"), store, value_store=value)
    assert [len(out) for out in warnings] == [1, 1]
    enabled[0] = True
    assert checks[0](Path("/fixture"), store, value_store=value)
    assert namespaces[0]["_last_inconsistency_sig"] is None
    assert namespaces[1]["_last_inconsistency_sig"] is not None
    enabled[0] = False
    assert not checks[0](Path("/fixture"), store, value_store=value)
    assert [len(out) for out in warnings] == [2, 1]


def test_json_safe_recurses_and_keeps_finite_values():
    import json
    class Unknown:
        def __str__(self):
            return "unknown"
    result = support.json_safe({1: (float("nan"), float("inf"), -float("inf"), 1.5),
                                "other": [Unknown(), None, True, {2, 3}]})
    assert result == {"1": [None, None, None, 1.5], "other": ["unknown", None, True, [2, 3]]}
    json.dumps(result, allow_nan=False)
