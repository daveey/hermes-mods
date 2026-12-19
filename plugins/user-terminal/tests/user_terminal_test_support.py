"""Shared facade, fixtures and builders for the split user-terminal regression suites.

Import fixtures explicitly in the suites that need them: registering these autouse
fixtures in conftest would change unrelated tests. Keep one facade instance so
monkeypatches are visible to helpers and the fake Desktop courier alike.
"""

import importlib.util
import json
import os
import pty
import select
import subprocess
import sys
import time
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]

import pytest
from cp_lifecycle_fixture import Board, run_id

_spec = importlib.util.spec_from_file_location("user_terminal", PLUGIN_ROOT / "__init__.py")
ut = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ut)
_REAL_SPAWN = ut.spawn_watchdog


def _drive(job: Path, answers: list[str], timeout: float = 20) -> bytes:
    """Run runner.sh in a pty, typing each answer once its prompt shows up. With a confirm file the first
    answer goes to ``Run it?``; without one every answer goes to ``Press Enter``."""
    asks = (job / "confirm").exists()
    pid, fd = pty.fork()
    if pid == 0:
        os.environ["SHELL"] = "/bin/bash"
        os.execv("/bin/bash", ["/bin/bash", str(job / "runner.sh"), str(job)])
    buf, deadline, pending = b"", time.time() + timeout, list(answers)
    while time.time() < deadline:
        r, _, _ = select.select([fd], [], [], 0.2)
        if r:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
        if pending and (b"Run it?" in buf if asks and len(pending) == len(answers) else b"Press Enter" in buf):
            os.write(fd, pending.pop(0).encode())
    os.waitpid(pid, 0)
    return buf


@pytest.fixture(autouse=True)
def _confirm_env(monkeypatch):
    monkeypatch.setenv("HERMES_PLATFORM", "cli")  # local-handler cases are owner CLI calls
    # Command/relay tests have an explicit canonical source observation. Source
    # admission/outage tests below override this boundary, never caller_surfaces.
    from contextlib import nullcontext
    from types import SimpleNamespace
    source_store = SimpleNamespace(sessions=SimpleNamespace(
        get=lambda sid: SimpleNamespace(source='cli')))
    monkeypatch.setattr(ut, '_cp_persistence_reader', lambda home: nullcontext(source_store))
    # This suite tests direct terminal fallback. Responsibility routing has its own
    # suite; never discover a developer's installed app behind mocked subprocesses.
    monkeypatch.setattr(ut, "_signed_opener_python", lambda: None, raising=False)
    monkeypatch.delenv("HERMES_USER_TERMINAL_CONFIRM", raising=False)
    # No detached watchdogs from unit tests (they would judge fake runner pids); _watch() runs the real one.
    monkeypatch.setattr(ut, "spawn_watchdog", lambda job: None, raising=False)
    # Runner-started watchdogs are covered by test_runner_starts_one_watchdog_before_the_command.
    monkeypatch.setenv("HERMES_USER_TERMINAL_RUNNER_WATCHDOG", "0")
    for k in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKER_TASK", "HERMES_KANBAN_RUN_ID", "HERMES_KANBAN_BOARD",
              "HERMES_KANBAN_DB", "HERMES_KANBAN_HOME", "HERMES_USER_TERMINAL_MAX_WAIT_MINUTES",
              "HERMES_CONTROL_PLANE_CARD_ID", "HERMES_CONTROL_PLANE_RUN_ID", "HERMES_CONTROL_PLANE_LEASE_TOKEN"):
        monkeypatch.delenv(k, raising=False)  # this suite may itself run inside a Kanban worker


# The job runner wraps the command in BSD/macOS `script -q FILE cmd...`; util-linux `script` takes
# `-c cmd FILE`, so tests that execute the runner script itself can only pass on macOS.
needs_bsd_script = pytest.mark.skipif(sys.platform != "darwin",
                                      reason="job runner uses macOS `script -q FILE cmd` syntax (util-linux differs)")


# ---------------------------------------------------------------- remote mode (relay to the owner's Mac)

import threading  # noqa: E402

_rspec = importlib.util.spec_from_file_location(
    "sm_relay_files", PLUGIN_ROOT.parent / "session-mentions" / "relay_files.py")
rf = importlib.util.module_from_spec(_rspec)
_rspec.loader.exec_module(rf)

ORIGIN = {"gateway": "nous-1", "profile": "mac-ops", "session_id": "20261021_000505_e1e78133", "title": "Token revoke"}


@pytest.fixture
def remote(tmp_path, monkeypatch):
    """A screenless gateway home (tmp/gw) and the Mac's job dir (tmp/mac); session identity from env only."""
    gw, mac = tmp_path / "gw", tmp_path / "mac"
    gw.mkdir()
    mac.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(gw))
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(mac))
    for k in ("HERMES_PLATFORM", "HERMES_SESSION_PLATFORM", "HERMES_SESSION_SOURCE", "HERMES_USER_TERMINAL_DEVICE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(ut, "_home", lambda: gw)
    monkeypatch.setattr(ut, "configured_device", lambda: ut._slug(os.environ.get("HERMES_USER_TERMINAL_DEVICE", "")))
    return ut._root(), mac


def _beat(base: Path, device: str, aliases=()) -> None:
    rf.register_courier(base, device, list(aliases) or [device], ["nous-1"], home=False)


def _outbox(base: Path) -> list:
    return list((base / "outbox").glob("*.json")) if (base / "outbox").is_dir() else []


# Round trip: remote tool -> outbox -> fake Desktop courier (real claim rule) -> Mac-side local path -> result.
class FakeCourier(threading.Thread):
    """Plays a Mac's Desktop courier: claims with relay_files' real rule, runs the request through the
    user-terminal Mac routes' functions (start_relayed / relayed_status) and posts the result.
    legacy=True plays a courier from before request ids were passed to the Mac; start_delay holds the start
    answer back (a Mac whose answer arrives after the gateway stopped waiting)."""

    def __init__(self, base: Path, device: str, gateway_key: str = "nous-1", aliases=(), legacy=False,
                 start_delay=0.0, old_withdraw=False, old_focus=False):
        super().__init__(daemon=True)
        self.base, self.device, self.gw, self.aliases = base, device, gateway_key, list(aliases) or [device]
        self.legacy, self.start_delay, self.old_withdraw = legacy, start_delay, old_withdraw
        self.old_focus = old_focus  # a plugin.js from before action=focus: it treats the request as a status poll
        self.stop, self.claimed = threading.Event(), []

    def run(self):
        while not self.stop.is_set():
            for req in rf.claim_pending(self.base, home=False, courier=self.device, reach=["nous-1"], aliases=self.aliases):
                self.claimed.append(req)
                a = req["args"]
                if a.get("withdraw_request") and not self.old_withdraw:  # plugin.js: /start with origin.withdraw
                    res = ut.start_relayed("", "", "", {"gateway": self.gw, "request_id": a["withdraw_request"],
                                                        "job_id": a.get("withdraw_job") or "",
                                                        "withdraw": a.get("reason") or "withdrawn by its gateway"})
                elif a.get("focus") and a.get("job_id") and not self.old_focus:  # plugin.js: /start origin.focus
                    res = ut.start_relayed("", "", "", {"gateway": self.gw, "job_id": a["job_id"], "focus": True})
                elif a.get("job_id"):
                    res = ut.relayed_status(a["job_id"], self.gw, a.get("wait_s") or 0)
                else:
                    origin = {"gateway": self.gw, "profile": req["sender"].get("profile"),
                              "session_id": req["sender"].get("session_id"), "title": req["sender"].get("title")}
                    if not self.legacy:
                        origin["request_id"] = req["id"]
                    res = ut.start_relayed(a.get("command") or "", a.get("reason"), a.get("cwd"), origin)
                    time.sleep(self.start_delay)
                rf.write_result(req["id"], {**res, "device": self.device}, self.base)
            time.sleep(0.1)


# t_01a1d40fc0dda5c3: a relayed job outlives a Desktop restart / courier reconnect, and a lost job_id or record
# never reads as "unknown job_id" (= "never ran"), which invites resending a Terraform apply.
def _go_offline(base: Path, courier: "FakeCourier", device: str = "macbook") -> None:
    courier.stop.set()
    courier.join(2)
    old = time.time() - 120
    os.utime(base / "couriers" / f"{device}.json", (old, old))


def _mac_jobs(mac: Path) -> list:
    return sorted(p for p in mac.iterdir() if p.is_dir())


# ---- launchers must not pass a Kanban worker's identity to the terminal app

WORKER_ENV = {"HERMES_KANBAN_TASK": "t_dead", "HERMES_KANBAN_RUN_ID": "5045", "HERMES_KANBAN_WORKER_TASK": "t_dead"}


@pytest.fixture
def worker(monkeypatch, tmp_path):
    for k, v in WORKER_ENV.items():
        monkeypatch.setenv(k, v)
    calls = []

    def fake_run(argv, **kw):
        calls.append((list(argv), kw))
        return subprocess.CompletedProcess(argv, 0, stdout="workspace:7", stderr="")

    monkeypatch.setattr(ut.subprocess, "run", fake_run)
    monkeypatch.setattr(ut.time, "sleep", lambda s: None)
    job = tmp_path / "job"
    job.mkdir()
    return calls, job



# ---- every opener failed: the job is persisted as failed (never left waiting_for_user) and waits end at once

def _all_openers_fail(monkeypatch):
    monkeypatch.setattr(ut, "terminal_order", lambda: ["iterm", "terminal"])

    def boom(name):
        def f(*_a, **_k):
            raise RuntimeError(f"{name} refused")
        return f

    monkeypatch.setattr(ut, "_open_iterm", boom("iterm"))
    monkeypatch.setattr(ut, "_open_terminal_app", boom("terminal"))


def _only_job(d: Path) -> Path:
    jobs = [p for p in d.iterdir() if p.is_dir()]
    assert len(jobs) == 1, jobs
    return jobs[0]


def _assert_failed_status(job: Path, *needles: str) -> dict:
    st = json.loads((job / "status.json").read_text())
    assert st["status"] == "failed" and st["job_id"] == job.name, st
    for n in needles:
        assert n in st["error"], st
    assert not list(job.glob("*.tmp")) and not list(job.glob(".status*"))  # no torn/temp write left behind
    return st


# ---- osascript timeout: name the TCC-responsible process when the OS tells us, labelled unknown otherwise

def _osa_timeout(monkeypatch):
    def fake_run(argv, **kw):
        if argv and argv[0] == "osascript":
            raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
    monkeypatch.setattr(ut.subprocess, "run", fake_run)


# ---- single-start gate: an opener that errors after its window started must not cause a second run or a false
# "failed / nothing ran"; fail_job and every runner contend for the same atomic gate (mkdir start.lock).

def _spawn_runner(job: Path):
    pid, fd = pty.fork()
    if pid == 0:
        os.environ["SHELL"] = "/bin/bash"
        os.execv("/bin/bash", ["/bin/bash", str(job / "runner.sh"), str(job)])
    return pid, fd


def _read_until(fd: int, needle: bytes, timeout: float = 10, buf: bytes = b"") -> bytes:
    deadline = time.time() + timeout
    while needle not in buf and time.time() < deadline:
        r, _, _ = select.select([fd], [], [], 0.1)
        if r:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
    return buf


def _finish(pid: int, fd: int, answers=(), timeout: float = 15) -> bytes:
    """Answer each 'Press Enter' with the next answer and reap the runner."""
    buf, pending, deadline = b"", list(answers), time.time() + timeout
    while time.time() < deadline:
        r, _, _ = select.select([fd], [], [], 0.1)
        if r:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
        if pending and b"Press Enter" in buf:
            os.write(fd, pending.pop(0).encode())
    try:  # never hang the suite on a runner still waiting at a prompt
        os.kill(pid, 9)
    except ProcessLookupError:
        pass
    os.waitpid(pid, 0)
    return buf


def _wait_status(job: Path, wanted: tuple, timeout: float = 10) -> dict:
    deadline = time.time() + timeout
    st = ut.read_status(job)
    while st.get("status") not in wanted and time.time() < deadline:
        time.sleep(0.05)
        st = ut.read_status(job)
    return st


def _simulate_runner_started(job: Path, status: str) -> None:
    """What a runner leaves behind once it took the start gate (no pty: works on every platform)."""
    # a live pid: resume paths now reconcile, and a dead runner pid would (correctly) become "abandoned"
    (job / "opened").write_text(f"{os.getpid()}\n")
    (job / "start.lock").mkdir()
    (job / "start.lock" / "owner").write_text(f"runner {os.getpid()}\n")
    st = {"status": status} if status == "running" else {"status": "ran", "exit_code": 0}
    (job / "status.json").write_text(json.dumps(st))


def _openers(monkeypatch, first):
    """iterm = `first(job)`; terminal = counts calls and fails. Returns the terminal call list."""
    calls = []
    monkeypatch.setattr(ut, "terminal_order", lambda: ["iterm", "terminal"])
    monkeypatch.setattr(ut, "_open_iterm", lambda shell_cmd: first(Path(shell_cmd.split()[-1].strip("'"))))

    def term(shell_cmd):
        calls.append(shell_cmd)
        raise RuntimeError("terminal refused")
    monkeypatch.setattr(ut, "_open_terminal_app", term)
    return calls


def _timeout_after(status):
    def opener(job):
        _simulate_runner_started(job, status)
        raise ut.OpenFailed("osascript timed out after 20s. TCC responsible process: unknown (x).",
                            {"responsible_process": {"status": "unknown"}})
    return opener



# ---------------------------------------------------------------- owned prompts: withdrawal, max age, dead runner

def _watch(job: Path, secs: float = 3.0, env: dict | None = None) -> None:
    """The job-local watchdog as it really runs: this plugin file executed with --watchdog (bounded)."""
    e = {**os.environ, **(env or {})}
    subprocess.run([sys.executable, str(Path(ut.__file__)), "--watchdog", str(job), str(secs), "0.2"], env=e,
                   timeout=secs + 20, capture_output=True)


def _board(tmp_path: Path, status="blocked") -> Path:
    import sqlite3
    db = tmp_path / "kanban.db"
    with sqlite3.connect(db) as con:
        con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT)")
        con.execute("INSERT INTO tasks VALUES ('t_card', ?)", (status,))
    return db


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


# ---- withdrawing a relayed request (t_01a1d47bf0506084): an owner chat superseded a relayed Terraform apply
# while the MacBook's Desktop was away and could not take it back.

def _ledger(base: Path, rid: str) -> dict:
    return json.loads((ut.ledger_dir(base) / f"{rid}.json").read_text())


def _sent_unclaimed(base: Path, monkeypatch, tmp_path, command="terraform apply") -> dict:
    """A start written to the outbox whose tool call was interrupted before any courier claimed it."""
    monkeypatch.setattr(ut, "_tool_control", lambda **_: "stop")
    first = json.loads(ut.handle_remote({"command": command, "cwd": str(tmp_path), "wait_s": 1}, "s1"))
    monkeypatch.setattr(ut, "_tool_control", lambda **_: "continue")
    assert first["error"] == "interrupted" and len(_outbox(base)) == 1, first
    return first


def _age(job: Path, secs: float, drop_new_keys: bool = False) -> None:
    meta = json.loads((job / "meta.json").read_text())
    meta["created"] = time.time() - secs
    if drop_new_keys:  # a job written before owners existed (e.g. 20261031-090513-2e0275)
        meta = {k: meta[k] for k in ("command", "reason", "cwd", "origin", "created")}
        (job / "owner.json").unlink(missing_ok=True)
    (job / "meta.json").write_text(json.dumps(meta))


@pytest.fixture
def victim():
    """A process in its own group that dies on SIGTERM/SIGUSR1/SIGKILL: proof of any stray signal."""
    p = subprocess.Popen(["sleep", "60"], start_new_session=True)
    yield p
    p.kill()
    p.wait()


# ---------------------------------------------------------------- abandonment, identities, legacy runners

# The runner.sh shipped before start/final gates, runners identities and the withdraw trap existed (the shape of
# job 20261031-090513-2e0275): it never writes opened/runners, ignores start.lock and the withdraw marker.
LEGACY_RUNNER = r"""#!/bin/bash
JOB="$1"
status() { printf '%s' "$1" > "$JOB/status.json.tmp" && mv "$JOB/status.json.tmp" "$JOB/status.json"; }
status '{"status":"running"}'
cd "$(cat "$JOB/cwd.txt")" || exit 1
/usr/bin/script -q "$JOB/output.log" /bin/bash -c "/bin/bash \"$JOB/cmd.sh\"; echo \$? > \"$JOB/rc\""
status "{\"status\":\"ran\",\"exit_code\":$(cat "$JOB/rc" 2>/dev/null || echo 1)}"
"""


def _legacy_job(tmp_path, age_s: float) -> Path:
    job = ut.create_job("echo hi", "r", str(tmp_path))
    (job / "runner.sh").write_text(LEGACY_RUNNER)
    (job / "watchdog.sh").unlink()
    _age(job, age_s, drop_new_keys=True)
    return job


def _wait_pid_file(path: Path, timeout: float = 5.0) -> int:
    end = time.time() + timeout
    while time.time() < end:
        try:
            txt = path.read_text().strip()
            if txt.isdigit():
                return int(txt)
        except OSError:
            pass
        time.sleep(0.05)
    raise AssertionError(f"no pid in {path}")


def _proc_gone(pid: int, timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if not ut._pid_alive(pid) or "Z" in subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(pid)],
                                                           capture_output=True, text=True).stdout:
            return True
        time.sleep(0.05)
    return False


def _killpg_quiet(pg: int) -> None:
    try:
        os.killpg(pg, 9)
    except (ProcessLookupError, PermissionError):
        pass


# The member ignores TERM (like a sudo deferring it inside pam_authenticate); bash/sleep inherit the ignore.
_STUBBORN = "trap '' TERM; while :; do sleep 0.1; done"


def _fake_legacy_runner(job: Path) -> subprocess.Popen:
    """A process whose argv is the legacy window's (bash runner.sh JOB) without running the command."""
    return subprocess.Popen(["/bin/bash", "-c", "sleep 30; :", str(job / "runner.sh"), str(job)],
                            start_new_session=True)


# ---------------------------------------------------------------- yield: a chat message hands control back
# Core's yield contract (tools/interrupt.py request_yield/consume_yield): a mid-turn user message asks the
# running tool thread to return so the message is delivered. Stop (is_interrupted) is a different signal.


@pytest.fixture
def interrupt_api(monkeypatch):
    """Unit-only signal producer; real dispatch is in test_plugin_runtime.py."""
    from types import SimpleNamespace
    lock, yields, stops = threading.Lock(), set(), set()
    def request_yield(tid):
        with lock:
            yields.add(tid)
    def set_interrupt(active, thread_id=None, **_kw):
        tid = thread_id if thread_id is not None else threading.current_thread().ident
        with lock:
            (stops.add if active else stops.discard)(tid)
            if not active:
                yields.discard(tid)
    def poll(**_):
        tid = threading.current_thread().ident
        with lock:
            if tid in stops:
                return 'stop'
            if tid in yields:
                yields.discard(tid)
                return 'yield'
            return 'continue'
    monkeypatch.setattr(ut, '_tool_control', poll)
    return SimpleNamespace(request_yield=request_yield, set_interrupt=set_interrupt)


def _signal_after(api, tid_box, delay, kind="yield"):
    def go():
        time.sleep(delay)
        if kind == "yield":
            api.request_yield(tid_box[0])
        else:
            api.set_interrupt(True, tid_box[0])
    threading.Thread(target=go, daemon=True).start()


def _job_files(job: Path) -> dict:
    return {p.name: p.read_bytes() for p in job.iterdir() if p.is_file()}


# agent-c92065f334: a job's window opened (and was activated) once, then sat buried under other windows for 17 min
# while the user looked for it ("or bring window foreground"); the tool had no way to raise it again.
def _pending_job(tmp_path, monkeypatch, origin=None):
    monkeypatch.setenv("HERMES_USER_TERMINAL_DIR", str(tmp_path / "jobs"))
    job = ut.create_job("true", "sign in", str(tmp_path), origin)
    _fake_runner(job, monkeypatch)
    return job


_FAKE_RUNNERS: list = []


@pytest.fixture(autouse=True)
def _reap_fake_runners():
    yield
    while _FAKE_RUNNERS:
        p = _FAKE_RUNNERS.pop()
        p.kill()
        p.wait()


def _fake_runner(job, monkeypatch):
    """A live process standing in for the window's runner.sh, recorded the way runner.sh records itself."""
    p = subprocess.Popen(["sleep", "120"])
    _FAKE_RUNNERS.append(p)
    monkeypatch.setattr(ut, "_test_runner_pid", p.pid, raising=False)
    (job / "runners").write_text(f"{p.pid} {ut._proc_start(p.pid)}\n")
    return p
