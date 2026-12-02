"""Static API boundary guard for load-bearing hermes-mods plugins.

Prevents regressions against upstream-aligned Hermes cores (realign/upstream-v2):
1. Load-bearing plugins must never unconditionally import removed fork-only
   core internals (hermes_cli.kanban_sync_client, hermes_cli.kanban_lanes,
   hermes_cli.kanban_worker_node, hermes_cli.aurora_kanban, etc.).
2. Load-bearing plugins must never unconditionally import PyYAML (`yaml`)
   without a `ruamel.yaml` fallback (upstream core ships `ruamel.yaml`, not PyYAML).
3. Load-bearing plugins must only register and declare hooks in `VALID_HOOKS`.
4. The lean plugin profile manifest (`docs/lean-plugins.yaml`) stays well-formed
   and consistent with `plugins/`.

Stdlib unittest only so `.github/workflows/repo-guards.yml` runs it on Python 3.11
and 3.14 on every push and PR.
"""
from __future__ import annotations

import ast
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGINS_DIR = ROOT / "plugins"
MANIFEST_PATH = ROOT / "docs" / "lean-plugins.yaml"

LOAD_BEARING_PLUGINS = (
    "account-usage",
    "session-panel",
    "session-outcome",
    "lanes",
    "runners",
    "throughput",
    "hub-status",
    "latency",
    "pool-llm",
    "llm-split",
)

ALL_ENABLED_MODS_PLUGINS = (
    "account-usage",
    "backend-restart-guard",
    "browser-focus",
    "busy-tree-guard",
    "compute-rentals",
    "core-update",
    "cpu-load-guard",
    "evidence-clobber-guard",
    "hub-status",
    "hub-sync",
    "inbox",
    "kanban-honest-done",
    "kanban-pr-wake-guard",
    "kanban-wait-chain-guard",
    "lanes",
    "latency",
    "live-checkout-guard",
    "llm-split",
    "mac-ops",
    "oauth-keepalive",
    "orchestrator",
    "owner-recommendation-guard",
    "pool-llm",
    "push-guard",
    "remote-screen",
    "runners",
    "service-owner-guard",
    "session-mentions",
    "session-outcome",
    "session-panel",
    "ship-only-guard",
    "skill-size-budget",
    "skill-triggers",
    "slack-workspace",
    "spin-out",
    "sqlite-live-guard",
    "stash-worktree-guard",
    "tailnet",
    "throughput",
    "topic-shift",
    "user-chat-probe-guard",
    "user-terminal",
)

# Fork-only internal modules absent from realign/upstream-v2.
# Enabled plugins must either remove them, use Aurora Control Plane HTTP
# (`plugins/aurora_cp.py`), or guard optional legacy paths with `try/except ImportError`.
REMOVED_CORE_MODULES = frozenset({
    "agent.codex_entitlements",
    "agent.credential_pool_disabled",
    "agent.gemini_native_adapter",
    "agent.model_routing",
    "agent.model_routing_managed",
    "hermes_cli.annotation_file_events",
    "hermes_cli.aurora_kanban",
    "hermes_cli.aurora_sessions",
    "hermes_cli.core_update_force",
    "hermes_cli.core_update_progress",
    "hermes_cli.execution_observations",
    "hermes_cli.git_fingerprint",
    "hermes_cli.kanban_actionability_sources",
    "hermes_cli.kanban_activity_revision",
    "hermes_cli.kanban_admission_score",
    "hermes_cli.kanban_capability_registry",
    "hermes_cli.kanban_capacity_evidence",
    "hermes_cli.kanban_chat_links",
    "hermes_cli.kanban_db_sync",
    "hermes_cli.kanban_db_values",
    "hermes_cli.kanban_dispatch_owner",
    "hermes_cli.kanban_execution_observations",
    "hermes_cli.kanban_foreign_card",
    "hermes_cli.kanban_generation",
    "hermes_cli.kanban_governor_lanes",
    "hermes_cli.kanban_governor_observation",
    "hermes_cli.kanban_governors",
    "hermes_cli.kanban_human_request",
    "hermes_cli.kanban_human_request_migration",
    "hermes_cli.kanban_lane_samples",
    "hermes_cli.kanban_lanes",
    "hermes_cli.kanban_lanes_cli",
    "hermes_cli.kanban_lanes_flow",
    "hermes_cli.kanban_lanes_flow_pr",
    "hermes_cli.kanban_lanes_sources",
    "hermes_cli.kanban_lockguard",
    "hermes_cli.kanban_model_tier",
    "hermes_cli.kanban_nonrunning_reason",
    "hermes_cli.kanban_open_asks",
    "hermes_cli.kanban_origin",
    "hermes_cli.kanban_origin_adapter",
    "hermes_cli.kanban_origin_ledger",
    "hermes_cli.kanban_origin_obligations",
    "hermes_cli.kanban_primary_execution",
    "hermes_cli.kanban_queue_position",
    "hermes_cli.kanban_relayed_human",
    "hermes_cli.kanban_session_acquisition",
    "hermes_cli.kanban_session_activity",
    "hermes_cli.kanban_session_activity_card_details",
    "hermes_cli.kanban_session_activity_release",
    "hermes_cli.kanban_session_outcome_tasks",
    "hermes_cli.kanban_session_wait_rows",
    "hermes_cli.kanban_sync_client",
    "hermes_cli.kanban_table_columns",
    "hermes_cli.kanban_task_change",
    "hermes_cli.kanban_triage_attention",
    "hermes_cli.kanban_wake_check",
    "hermes_cli.kanban_worker_node",
    "hermes_cli.loop_accounting",
    "hermes_cli.machine_metrics",
    "hermes_cli.machine_throughput_metrics",
    "hermes_cli.process_session_activity",
    "hermes_cli.serve_producer_runtime",
    "hermes_cli.session_list_flight",
    "hermes_cli.subagent_session_activity",
    "hermes_cli.web_thread_lanes",
    "hermes_completion_receipt",
    "hermes_state_ids",
    "hermes_state_keys",
    "hermes_state_local",
    "hermes_state_messages",
    "hermes_state_outcome",
    "hermes_state_page_pack",
    "hermes_state_producer_admission",
    "hermes_state_runtime",
    "tools.xai_http",
    "tui_gateway.kanban_remote_notices",
    "tui_gateway.kanban_remote_notices_keyed",
    "tui_gateway.notification_loaded_f",
    "tui_gateway.session_start_requests",
})

# Union of `hermes_cli.plugins.VALID_HOOKS` across origin/main and upstream-aligned cores.
VALID_HOOKS = frozenset({
    "agent_loop_stopped",
    "api_request_error",
    "gateway_platform_event",
    "kanban_start_gate",
    "kanban_task_blocked",
    "kanban_task_claimed",
    "kanban_task_completed",
    "on_human_input_request",
    "on_human_input_resolved",
    "on_interim_message",
    "on_kanban_dispatch_tick",
    "on_kanban_task_updated",
    "on_kanban_worker_exited",
    "on_kanban_worker_spawned",
    "on_kanban_worker_stale_claim",
    "on_room_member_activity",
    "on_session_delete",
    "on_session_end",
    "on_session_finalize",
    "on_session_open",
    "on_session_prompt",
    "on_session_prompt_settled",
    "on_session_reset",
    "on_session_start",
    "on_skill_lifecycle",
    "on_stream_delta",
    "on_stream_end",
    "on_stream_start",
    "post_api_request",
    "post_approval_response",
    "post_auxiliary_call",
    "post_compaction",
    "post_curator_run",
    "post_gateway_admission",
    "post_llm_call",
    "post_tool_call",
    "pre_api_request",
    "pre_approval_request",
    "pre_auxiliary_call",
    "pre_command",
    "pre_final_gate",
    "pre_gateway_dispatch",
    "pre_llm_call",
    "pre_tool_call",
    "pre_transcription",
    "pre_verify",
    "subagent_start",
    "subagent_stop",
    "transform_api_error_classification",
    "transform_llm_output",
    "transform_terminal_output",
    "transform_tool_result",
})

_IMPORT_CATCH_NAMES = frozenset({"ImportError", "ModuleNotFoundError", "Exception", "BaseException"})


def _handler_catches_import(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    if isinstance(handler.type, ast.Name):
        return handler.type.id in _IMPORT_CATCH_NAMES
    if isinstance(handler.type, ast.Tuple):
        return any(isinstance(e, ast.Name) and e.id in _IMPORT_CATCH_NAMES for e in handler.type.elts)
    return False


def _iter_plugin_py_files(plugin_name: str):
    pdir = PLUGINS_DIR / plugin_name
    for py in sorted(pdir.rglob("*.py")):
        if (
            "tests" in py.parts
            or py.name.startswith("test_")
            or py.name.startswith("tests_")
            or py.name.endswith("_test.py")
        ):
            continue
        yield py


def _scan_file(path: Path) -> tuple[list[str], list[str], list[str]]:
    """Return (removed_import_violations, bare_yaml_violations, unknown_hook_violations)."""
    rel = str(path.relative_to(ROOT))
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=rel)
    removed_hits: list[str] = []
    yaml_hits: list[str] = []
    hook_hits: list[str] = []

    def walk(node: ast.AST, in_import_try: bool = False) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            # Only definition-time exceptions are caught by an enclosing try;
            # call-time imports inside the function body are NOT guarded by it.
            for child in ast.iter_child_nodes(node):
                walk(child, False)
            return

        if isinstance(node, ast.Try):
            catches = any(_handler_catches_import(h) for h in node.handlers)
            for child in node.body:
                walk(child, in_import_try or catches)
            for h in node.handlers:
                for child in h.body:
                    walk(child, in_import_try)
            for child in node.orelse + node.finalbody:
                walk(child, in_import_try)
            return

        if not in_import_try:
            if isinstance(node, ast.ImportFrom) and node.module:
                for alias in node.names:
                    full = f"{node.module}.{alias.name}" if node.module == "hermes_cli" else node.module
                    if full in REMOVED_CORE_MODULES or node.module in REMOVED_CORE_MODULES:
                        removed_hits.append(f"{rel}:{node.lineno}: from {node.module} import {alias.name}")
                    if node.module == "yaml" or node.module.startswith("yaml."):
                        yaml_hits.append(f"{rel}:{node.lineno}: from {node.module} import {alias.name}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in REMOVED_CORE_MODULES:
                        removed_hits.append(f"{rel}:{node.lineno}: import {alias.name}")
                    if alias.name == "yaml" or alias.name.startswith("yaml."):
                        yaml_hits.append(f"{rel}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.Call):
                fn = node.func
                if (
                    isinstance(fn, ast.Attribute)
                    and fn.attr == "import_module"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and isinstance(node.args[0].value, str)
                ):
                    target = node.args[0].value
                    if target in REMOVED_CORE_MODULES:
                        removed_hits.append(f"{rel}:{node.lineno}: import_module({target!r})")
                    if target == "yaml" or target.startswith("yaml."):
                        yaml_hits.append(f"{rel}:{node.lineno}: import_module({target!r})")

        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
            if (
                name == "register_hook"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                hook = node.args[0].value
                if hook not in VALID_HOOKS:
                    hook_hits.append(f"{rel}:{node.lineno}: register_hook({hook!r})")

        for child in ast.iter_child_nodes(node):
            walk(child, in_import_try)

    walk(tree, False)
    return removed_hits, yaml_hits, hook_hits


def _parse_provides_hooks(plugin_yaml: Path) -> list[str]:
    if not plugin_yaml.is_file():
        return []
    hooks: list[str] = []
    in_section = False
    for raw in plugin_yaml.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if re.match(r"^provides_hooks:\s*$", line):
            in_section = True
            continue
        if in_section:
            if not raw.startswith((" ", "\t")):
                in_section = False
                continue
            m = re.match(r"^\s*-\s*([A-Za-z0-9_.:-]+)\s*$", line)
            if m:
                hooks.append(m.group(1))
    return hooks


class CoreApiBoundaryTests(unittest.TestCase):
    def test_no_unconditional_removed_core_imports(self):
        violations: list[str] = []
        for pname in ALL_ENABLED_MODS_PLUGINS:
            self.assertTrue((PLUGINS_DIR / pname).is_dir(), f"missing plugin {pname}")
            for py in _iter_plugin_py_files(pname):
                removed, _, _ = _scan_file(py)
                violations.extend(removed)
        self.assertEqual(
            violations,
            [],
            "Unconditional imports of removed fork internals in enabled plugins:\n"
            + "\n".join(violations),
        )

    def test_no_unconditional_pyyaml_imports(self):
        violations: list[str] = []
        for pname in ALL_ENABLED_MODS_PLUGINS:
            for py in _iter_plugin_py_files(pname):
                _, bare_yaml, _ = _scan_file(py)
                violations.extend(bare_yaml)
        self.assertEqual(
            violations,
            [],
            "Unconditional `import yaml` (PyYAML absent on upstream core; guard with ruamel.yaml fallback):\n"
            + "\n".join(violations),
        )

    def test_only_valid_hooks_registered_or_declared(self):
        violations: list[str] = []
        for pname in ALL_ENABLED_MODS_PLUGINS:
            for py in _iter_plugin_py_files(pname):
                _, _, hooks = _scan_file(py)
                violations.extend(hooks)
            pyaml = PLUGINS_DIR / pname / "plugin.yaml"
            for hook in _parse_provides_hooks(pyaml):
                if hook not in VALID_HOOKS:
                    violations.append(f"{pyaml.relative_to(ROOT)}: provides_hooks {hook!r}")
        self.assertEqual(
            violations,
            [],
            "Unknown hook registrations/declarations outside VALID_HOOKS:\n"
            + "\n".join(violations),
        )

    def test_spec_from_file_location_registers_sys_modules_before_exec(self):
        """Python 3.14 @dataclass looks up cls.__module__ in sys.modules during exec_module."""
        violations: list[str] = []

        def check_stmts(stmts: list[ast.stmt], rel: str) -> None:
            spec_line = None
            has_modules = False
            for st in stmts:
                for attr in ("body", "orelse", "finalbody"):
                    sub = getattr(st, attr, None)
                    if isinstance(sub, list):
                        check_stmts(sub, rel)
                if isinstance(st, ast.Try):
                    for h in st.handlers:
                        check_stmts(h.body, rel)
                txt = ast.unparse(st)
                if "spec_from_file_location(" in txt:
                    spec_line = st.lineno
                    has_modules = ".modules[" in txt or ".modules.__setitem__" in txt
                elif spec_line is not None:
                    if ".modules[" in txt or ".modules.__setitem__" in txt:
                        if "exec_module(" in txt:
                            if txt.find(".modules") < txt.find("exec_module("):
                                has_modules = True
                        else:
                            has_modules = True
                    if "exec_module(" in txt:
                        if not has_modules:
                            violations.append(f"{rel}:{spec_line}->exec@{st.lineno}")
                        spec_line = None
                        has_modules = False

        for pname in ALL_ENABLED_MODS_PLUGINS:
            for py in _iter_plugin_py_files(pname):
                if "main_floor" in py.parts:
                    continue
                rel = str(py.relative_to(ROOT))
                tree = ast.parse(py.read_text(encoding="utf-8", errors="replace"), filename=rel)
                check_stmts(tree.body, rel)

        self.assertEqual(
            violations,
            [],
            "spec_from_file_location without preceding sys.modules[spec.name] = mod before exec_module:\n"
            + "\n".join(violations),
        )

    def test_lean_plugin_manifest_is_valid_and_disjoint(self):
        self.assertTrue(MANIFEST_PATH.is_file(), f"missing {MANIFEST_PATH.relative_to(ROOT)}")
        text = MANIFEST_PATH.read_text(encoding="utf-8")
        sections: dict[str, list[str]] = {}
        current = None
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].rstrip()
            if not line.strip():
                continue
            m_sec = re.match(r"^([a-z_]+):\s*$", line)
            if m_sec:
                current = m_sec.group(1)
                sections.setdefault(current, [])
                continue
            if current is not None:
                m_item = re.match(r"^\s*-\s*name:\s*([A-Za-z0-9_.-]+)\s*$", line)
                if m_item:
                    sections[current].append(m_item.group(1))
        load_bearing = set(sections.get("load_bearing", []))
        disabled = set(sections.get("disabled_for_burnin", []))
        self.assertEqual(load_bearing, set(LOAD_BEARING_PLUGINS))
        self.assertGreaterEqual(len(disabled), 20, "expected >=20 guard/retired plugins in disabled_for_burnin")
        self.assertEqual(load_bearing & disabled, set(), "plugin cannot be both load_bearing and disabled")
        for pname in sorted(load_bearing | disabled):
            self.assertTrue((PLUGINS_DIR / pname).is_dir(), f"manifest lists nonexistent plugin {pname!r}")


if __name__ == "__main__":
    unittest.main()
