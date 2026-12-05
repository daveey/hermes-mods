"""Offline helper custody controls; no installed Codex or provider required."""
import errno
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import types

import pytest


@pytest.fixture
def helper(monkeypatch):
    path = Path(__file__).resolve().parents[1] / "bin/check-responses-terminal.py"
    spec = importlib.util.spec_from_file_location("terminal_replay_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    common = types.SimpleNamespace(generate_issues_from_response_texts=lambda texts: [])
    monkeypatch.setitem(sys.modules, "vet", types.ModuleType("vet"))
    identifiers = types.ModuleType("vet.issue_identifiers")
    identifiers.common = common
    monkeypatch.setitem(sys.modules, "vet.issue_identifiers", identifiers)
    return module


def fake_run(helper, monkeypatch, stdout='{"type":"turn.completed"}\n', code=0):
    def run(args, **kwargs):
        home = Path(kwargs["env"]["CODEX_HOME"])
        (home / ".git").mkdir()
        (home / ".git" / "diagnostic").write_text("synthetic writer evidence")
        return subprocess.CompletedProcess(args, code, stdout, "synthetic stderr")
    monkeypatch.setattr(helper.subprocess, "run", run)


def invoke(helper, tmp_path):
    return helper.replay(lambda response: [{"type": "response.completed"}],
                         {"final_text": lambda events: '{"issues":[]}'},
                         "synthetic-codex", tmp_path, "completed", [{}])


def test_cleanup_error_cannot_erase_or_mask_result(helper, monkeypatch, tmp_path):
    fake_run(helper, monkeypatch)
    def cleanup(*args, **kwargs):
        raise OSError(errno.ENOTEMPTY, "synthetic concurrent writer", ".git")
    monkeypatch.setattr(helper.tempfile._shutil, "rmtree", cleanup)
    row = invoke(helper, tmp_path)
    home = Path(row["evidence_directory"])
    assert row["accepted"]
    assert (home / ".git/diagnostic").read_text() == "synthetic writer evidence"
    assert (home / "codex.stdout.jsonl").read_text() == '{"type":"turn.completed"}\n'
    assert (home / "codex.stderr.txt").read_text() == "synthetic stderr"


def test_parse_failure_retains_raw_diagnostics(helper, monkeypatch, tmp_path):
    fake_run(helper, monkeypatch, stdout="not-json\n")
    with pytest.raises(json.JSONDecodeError):
        invoke(helper, tmp_path)
    homes = list(tmp_path.glob("synthetic-codex-*"))
    assert len(homes) == 1
    assert (homes[0] / "codex.stdout.jsonl").read_text() == "not-json\n"
    state = json.loads((homes[0] / "retention.json").read_text())
    assert state["state"] == "failed"
    assert state["error_type"] == "JSONDecodeError"


def test_nonzero_exit_is_not_an_accepted_verdict(helper, monkeypatch, tmp_path):
    fake_run(helper, monkeypatch, code=1)
    row = invoke(helper, tmp_path)
    assert not row["accepted"]
    assert row["codex_exit"] == 1


def test_timeout_retains_partial_output(helper, monkeypatch, tmp_path):
    def timeout(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 30, output=b"partial synthetic stdout", stderr=b"partial synthetic stderr")
    monkeypatch.setattr(helper.subprocess, "run", timeout)
    with pytest.raises(subprocess.TimeoutExpired):
        invoke(helper, tmp_path)
    home, = tmp_path.glob("synthetic-codex-*")
    assert (home / "codex.stdout.jsonl").read_bytes() == b"partial synthetic stdout"
    assert (home / "codex.stderr.txt").read_bytes() == b"partial synthetic stderr"


def test_retained_directory_does_not_remove_late_writes(helper, tmp_path):
    with helper.retained_directory("synthetic-codex-", tmp_path) as home:
        directory = Path(home)
    # A post-return writer must not find its parent removed by the harness.
    (directory / "late-write").write_text("synthetic")
    assert (directory / "late-write").read_text() == "synthetic"
    assert json.loads((directory / "retention.json").read_text())["state"] == "retained"


def test_real_descendant_can_finish_after_scope_returns(helper, tmp_path):
    # Handshake, not a timing race: the writer is released only AFTER scope exit.
    signal = tmp_path / "release-writer"
    with helper.retained_directory("synthetic-codex-", tmp_path) as home:
        writer = subprocess.Popen([sys.executable, "-c",
            "import pathlib,sys,time; "
            "signal=pathlib.Path(sys.argv[1]); home=pathlib.Path(sys.argv[2]); "
            "exec('while not signal.exists(): time.sleep(0.01)'); "
            "(home/'late-writer-evidence').write_text('synthetic')", str(signal), home],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        signal.touch()
        stdout, stderr = writer.communicate(timeout=10)
        assert writer.returncode == 0, (stdout, stderr)
        assert Path(home, "late-writer-evidence").read_text() == "synthetic"
    finally:
        if writer.poll() is None:
            writer.kill()
            writer.wait()


def main_args(helper, monkeypatch, tmp_path):
    adapter = tmp_path / "synthetic_adapter.py"
    adapter.write_text("def apply(): pass\ndef final_text(events): raise ValueError('synthetic late error')\n")
    receipt = tmp_path / "receipt.json"
    monkeypatch.setattr(sys, "argv", ["replay", "--source", str(Path(helper.__file__)),
                                     "--adapter", str(adapter), "--receipt", str(receipt)])
    monkeypatch.setattr(helper.subprocess, "check_output", lambda *args, **kwargs: "synthetic-codex")
    monkeypatch.setattr(helper, "load_translation", lambda path: None)
    return receipt


def test_failed_assertion_never_writes_passing_receipt(helper, monkeypatch, tmp_path):
    receipt = main_args(helper, monkeypatch, tmp_path)
    monkeypatch.setattr(helper, "replay", lambda *args, **kwargs: {"accepted": True})
    with pytest.raises(AssertionError):
        helper.main()
    assert not receipt.exists()
    directory, = tmp_path.glob("terminal-replay-*")
    assert json.loads((directory / "retention.json").read_text())["state"] == "failed"


def test_existing_receipt_refused_before_execution(helper, monkeypatch, tmp_path):
    receipt = main_args(helper, monkeypatch, tmp_path)
    receipt.write_text("previous result")
    with pytest.raises(SystemExit) as exc:
        helper.main()
    assert exc.value.code == 2
    assert receipt.read_text() == "previous result"
    assert not list(tmp_path.glob("terminal-replay-*"))
