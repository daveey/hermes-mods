"""Tests for dead Claude Code hook pruning in install.sh."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SH = REPO_ROOT / "install.sh"


def _run_install(tmp_path: Path, settings_path: Path) -> subprocess.CompletedProcess[str]:
    hermes_home = tmp_path / "hermes-home"
    hermes_home.mkdir(exist_ok=True)
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir(exist_ok=True)

    gitleaks = stub_bin / "gitleaks"
    gitleaks.write_text("#!/bin/sh\necho 8.28.0\n", encoding="utf-8")
    gitleaks.chmod(0o755)

    hermes = stub_bin / "hermes"
    hermes.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "config" ] && [ "$2" = "get" ]; then\n'
        f'  echo \'["{REPO_ROOT}/skills"]\'\n'
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    hermes.chmod(0o755)

    env = os.environ.copy()
    env["HERMES_HOME"] = str(hermes_home)
    env["CLAUDE_SETTINGS"] = str(settings_path)
    env["PATH"] = f"{stub_bin}:{env.get('PATH', '')}"

    return subprocess.run(
        ["bash", str(INSTALL_SH)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )


def test_install_prunes_dead_hermes_claude_hooks_and_preserves_others(tmp_path: Path) -> None:
    hermes_home = tmp_path / "hermes-home"
    live_hook = REPO_ROOT / "plugins" / "live-checkout-guard" / "claude_hook.py"
    assert live_hook.exists()

    other_missing = tmp_path / "non-hermes" / "missing_hook.py"
    dead_hermes_plugin = hermes_home / "plugins" / "service-owner-guard" / "claude_hook.py"
    dead_mods_plugin = REPO_ROOT / "plugins" / "sqlite-live-guard" / "claude_hook.py"
    dead_worktree_owner = hermes_home / "plugins" / "worktree-owner" / "agent_hook.py"

    settings = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [
                        {"type": "command", "command": f"python3 {dead_hermes_plugin}", "timeout": 10}
                    ],
                },
                {
                    "matcher": "Bash",
                    "hooks": [
                        {"type": "command", "command": f"python3 {dead_mods_plugin}", "timeout": 10},
                        {"type": "command", "command": f"python3 {live_hook}", "timeout": 10},
                    ],
                },
                {
                    "matcher": "Bash",
                    "hooks": [
                        {"type": "command", "command": f"python3 {other_missing}", "timeout": 10}
                    ],
                },
            ],
            "Stop": [
                {
                    "hooks": [
                        {"type": "command", "command": f"python3 {dead_worktree_owner} claude", "timeout": 10}
                    ]
                }
            ],
        },
        "model": "opus[1m]",
    }

    settings_path = tmp_path / "settings.json"
    settings_path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    settings_path.chmod(0o600)

    res = _run_install(tmp_path, settings_path)
    assert "pruned dead hook" in res.stdout

    # Permissions preserved.
    assert stat.S_IMODE(settings_path.stat().st_mode) == 0o600

    updated = json.loads(settings_path.read_text(encoding="utf-8"))
    assert updated["model"] == "opus[1m]"
    assert updated["hooks"]["Stop"] == []

    pre = updated["hooks"]["PreToolUse"]
    assert len(pre) == 2
    assert pre[0]["hooks"] == [
        {"type": "command", "command": f"python3 {live_hook}", "timeout": 10}
    ]
    assert pre[1]["hooks"] == [
        {"type": "command", "command": f"python3 {other_missing}", "timeout": 10}
    ]

    # Idempotent: second run does not rewrite settings.json.
    mtime_before = settings_path.stat().st_mtime_ns
    res2 = _run_install(tmp_path, settings_path)
    assert "pruned dead hook" not in res2.stdout
    assert settings_path.stat().st_mtime_ns == mtime_before


def test_install_preserves_inline_wrappers_env_vars_symlinks_and_non_dict_json(tmp_path: Path) -> None:
    hermes_home = tmp_path / "hermes-home"
    live_hook = REPO_ROOT / "plugins" / "live-checkout-guard" / "claude_hook.py"
    dead_hook = hermes_home / "plugins" / "branch-pin-guard" / "claude_hook.py"

    # Symlinked settings.json must preserve the symlink and update its target.
    real_settings = tmp_path / "dotfiles-settings.json"
    link_settings = tmp_path / "settings.json"
    link_settings.symlink_to(real_settings)

    shell_wrapped = f'bash -c "ENV=1 python3 {live_hook}"'
    python_module = "python3 -m hermes_mods.plugins.live_checkout_guard"
    env_var_hook = "python3 $UNSET_VAR/hermes-mods/plugins/live-checkout-guard/claude_hook.py"
    flagged_live = f"python3 -u -B {live_hook}"

    settings = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [
                        {"type": "command", "command": f"python3 -u {dead_hook}"},
                        {"type": "command", "command": shell_wrapped},
                        {"type": "command", "command": python_module},
                        {"type": "command", "command": env_var_hook},
                        {"type": "command", "command": flagged_live},
                    ],
                }
            ]
        }
    }
    real_settings.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")

    _run_install(tmp_path, link_settings)
    assert link_settings.is_symlink()
    updated = json.loads(real_settings.read_text(encoding="utf-8"))
    kept_cmds = [h["command"] for h in updated["hooks"]["PreToolUse"][0]["hooks"]]
    assert kept_cmds == [shell_wrapped, python_module, env_var_hook, flagged_live]

    # Non-dict and corrupt JSON must skip cleanly without failing install.sh.
    for payload in ("null\n", "[]\n", "{not json"):
        bad = tmp_path / "bad.json"
        bad.write_text(payload, encoding="utf-8")
        _run_install(tmp_path, bad)
        assert bad.read_text(encoding="utf-8") == payload

