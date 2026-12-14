"""Lane requirements live in repository contracts, not sidecar skills."""
import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest


def bridge_module():
    path = Path(__file__).resolve().parents[1] / "repopt_bridge.py"
    spec = importlib.util.spec_from_file_location("_lane_contract_bridge", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def env(tmp_path):
    bridge = bridge_module()
    repo = tmp_path / "repo"
    repo.mkdir()
    bridge._find_lane_repo_path = Mock(return_value=str(repo))
    bridge._cp_config = Mock(return_value=("https://example.com", "test"))
    bridge._cp_request = Mock(return_value={"lanes": [{"name": "example", "session_id": "canonical"}]})
    return bridge, tmp_path, repo


def test_contract_metadata_and_guidance(env):
    bridge, home, repo = env
    (repo / "OPTIMIZE.md").write_text("# Contract\n")
    active = repo / "docs/specs/active"
    active.mkdir(parents=True)
    (active / "b.md").write_text("# B\n")
    (active / "a.md").write_text("# A\n")
    (active / "README.md").write_text("Index")
    result = bridge.ensure_lane_session(home, "example", {"repo_path": "/ignored"})
    assert result["session_id"] == "canonical"
    contract = result["contract"]
    assert contract["status"] == "present"
    assert contract["optimize"]["status"] == "present"
    assert contract["active_specs"]["files"] == ["docs/specs/active/a.md", "docs/specs/active/b.md"]
    assert "not verified" in result["context"]
    assert "hub-local skills" in result["context"]
    assert "priority" in result["context"]
    assert all(call.args[2] == "GET" for call in bridge._cp_request.call_args_list)


def test_missing_and_unavailable_are_not_alignment_claims(env):
    bridge, home, repo = env
    assert bridge.lane_contract_status(home, "example")["status"] == "missing"
    bridge._find_lane_repo_path.return_value = ""
    assert bridge.ensure_lane_session(home, "example")["contract"]["status"] == "unavailable"
    bridge._find_lane_repo_path.side_effect = OSError("offline")
    assert bridge.ensure_lane_session(home, "example")["contract"]["status"] == "unavailable"


def test_update_card_preserves_override_and_canonical_owner(env):
    bridge, home, repo = env
    bridge._cp_request.side_effect = [
        {"lanes": [{"name": "example", "session_id": "canonical"}]},
        {"card": {"id": "t_update"}},
    ]
    bridge.invalidate_cache = Mock()
    result = bridge.create_lane_contract_update(home, "example", {
        "requirement": "Use automated retrieval; no manual exports.",
        "idempotency_key": "turn-7",
        "session_id": "imposter", "repo_path": "/ignored",
    })
    assert result["card_id"] == "t_update"
    call = bridge._cp_request.call_args_list[-1]
    assert call.args[2:] == ("POST", "/v1/cards")
    card = call.kwargs["body"]
    assert card["priority"] == 1
    assert card["lane"] == "example"
    assert card["owning_session_id"] == "canonical"
    assert "Use automated retrieval; no manual exports." in card["body"]
    assert "OPTIMIZE.md" in card["body"] and "docs/specs/active/" in card["body"]
    assert "PR" in card["body"] and "merged" in card["body"]
    assert card["metadata"]["repo_path"] == str(repo)
    assert not list(repo.iterdir())  # never mutate the live checkout
    assert card["idempotency_key"] == "lane-contract:example:turn-7"


@pytest.mark.parametrize("payload", [{}, {"requirement": " "}, {"requirement": "x", "idempotency_key": ""}])
def test_invalid_override_never_writes(env, payload):
    bridge, home, _ = env
    with pytest.raises(ValueError):
        bridge.create_lane_contract_update(home, "example", payload)
    assert not any(c.args[2] != "GET" for c in bridge._cp_request.call_args_list)


def test_context_only_for_cp_bound_chat_and_bounded_reads(env):
    bridge, home, _ = env
    assert bridge.lane_chat_contract_context(home, "lookalike") is None
    assert "OPTIMIZE.md" in bridge.lane_chat_contract_context(home, "canonical")
    assert bridge._cp_request.call_count == 1
    bridge._LANE_CHAT_BINDINGS.clear()
    bridge._cp_request.side_effect = OSError("offline")
    with pytest.raises(OSError):
        bridge.lane_chat_contract_context(home, "canonical")


def test_registered_tool_and_hook_use_profile_home(env, monkeypatch):
    import json
    import sys
    from types import SimpleNamespace
    bridge, home, _ = env
    path = Path(__file__).resolve().parents[1] / "__init__.py"
    spec = importlib.util.spec_from_file_location("_lane_contract_plugin", path)
    assert spec is not None and spec.loader is not None
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    monkeypatch.setitem(sys.modules, "hermes_constants", SimpleNamespace(get_hermes_home=lambda: home))
    monkeypatch.setattr(plugin, "_contract_bridge", lambda: bridge)
    monkeypatch.setattr(plugin, "store_module", Mock(side_effect=RuntimeError("no store")))
    tools, hooks = {}, {}
    plugin.register(SimpleNamespace(
        register_tool=lambda **kw: tools.update({kw["name"]: kw}),
        register_hook=lambda name, fn: hooks.update({name: fn}),
        register_cli_command=lambda *a, **kw: None))
    tool = tools["lane_contract"]["handler"]
    out = json.loads(tool({"action": "status", "lane": "example"}))
    assert out["session_id"] == "canonical"
    hook = hooks["pre_llm_call"]
    assert "OPTIMIZE.md" in hook(session_id="canonical", platform="desktop")["context"]
    assert hook(session_id="lookalike", platform="desktop") is None
    assert hook(session_id="canonical", platform="cli") is None
    monkeypatch.setenv("HERMES_KANBAN_TASK", "test-worker")
    assert hook(session_id="canonical", platform="desktop") is None


def test_ambiguous_post_is_not_retried(env):
    bridge, home, _ = env
    bridge._cp_request.side_effect = [
        {"lanes": [{"name": "example", "session_id": "canonical"}]}, OSError("timeout")]
    with pytest.raises(OSError):
        bridge.create_lane_contract_update(home, "example", {"requirement": "new direction", "idempotency_key": "a"})
    assert [c.args[2] for c in bridge._cp_request.call_args_list] == ["GET", "POST"]


def test_no_repo_or_binding_never_files_unroutable_card(env):
    bridge, home, _ = env
    bridge._find_lane_repo_path.return_value = ""
    with pytest.raises(ValueError, match="repository"):
        bridge.create_lane_contract_update(home, "example", {"requirement": "x", "idempotency_key": "a"})
    assert not any(c.args[2] != "GET" for c in bridge._cp_request.call_args_list)
