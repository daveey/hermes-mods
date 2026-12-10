"""Idle job sweep, retired-observer lifecycle, and detached job-local watchdog loop."""
from __future__ import annotations

import json
import logging
import os
import shlex
import shutil
import subprocess
import threading
import uuid
from pathlib import Path
from typing import Any

_ut: Any = globals().get('_ut')

WATCH_INTERVAL_S = 15.0
RECONCILE_RETRY_INTERVAL_S = 60.0  # the watchdog's own retry of a failed closed-ask reconcile...
RECONCILE_RETRY_WINDOW_S = 600.0  # ...for up to 10 min, then the tool handler's sweep_jobs takes over
WATCHDOG_BUSY_TIMEOUT_S = 30.0  # the detached watchdog's board lock wait (the live board is often busy > 2 s)
LAUNCH_GRACE_S = 90.0  # >= 3 openers x OSA_TIMEOUT (20 s) + open grace: a window that never started by then never will


# Process-local, bounded hints only: never persist a negative reconciliation verdict.
# Sweeps may run on the tool and reconciler threads; observers have no open transaction.
#
# WAL generations: an observer that kept a deleted -wal/-shm mapped (an external process unlinked the
# sidecars after a stray close dropped this process's locks) would read a frozen data_version and make
# core kanban_generation.recover() refuse every board connect in the process. So each observer records
# its -shm identity and is dropped when the live one differs, observers open through core's registered
# reader (_ro_connect(retained=True)) and _sweep_evict is a registered core reader cache. _SWEEP_DB_LOCK
# guards _SWEEP_DBS and every observer use/close; it is never held across an open (an open runs
# recover(), which calls _sweep_evict), and _sweep_evict never waits on it.
_SWEEP_LOCK = threading.Lock()
_SWEEP_DB_LOCK = threading.Lock()
_SWEEP_FINAL: dict = {}
# job dir name -> (jobs root, job Path, state-file path strings). Path building and pathlib stat
# calls dominated a steady pass over hundreds of settled jobs; the signatures themselves are unchanged.
_SWEEP_PATHS: dict = {}
_SWEEP_DBS: dict = {}  # path -> (file identity, connection, generation, -shm identity)
_SWEEP_DB_GENERATION = 0
_SWEEP_DB_MAX = 32
_SWEEP_GENERATION_HOOK = False
_SWEEP_RETIRED = False
_SWEEP_UNREGISTER = None
_SWEEP_FILES = ('status.json', 'meta.json', 'owner.json', 'final.lock/result.json',
                'attachment.json', 'completion-receipt.json', 'completion-payload.json',
                'completion-pending.json')


def _sweep_stat(path):
    try:
        st = os.stat(path)  # str or Path; the steady sweep passes prebuilt strings
        return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    except FileNotFoundError:
        return None


def _sweep_shm(path: str):
    try:
        st = os.stat(path + '-shm')
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def _sweep_close(con) -> None:
    try:
        con.close()
    except Exception:  # noqa: BLE001 -- a retired observer; nothing to recover
        _ut.log.debug("user_terminal: closing a sweep observer failed", exc_info=True)


def _sweep_evict(path: str) -> None:
    """Core reader-cache hook (``path`` is a realpath): close our observers of that board before core
    reopens it on a new WAL generation. Never waits: a sweep mid-read raises, and core's caller retries."""
    if not _ut._SWEEP_DB_LOCK.acquire(blocking=False):
        try:
            from hermes_cli.kanban_generation import DeletedWalGenerationError as _Busy
        except ImportError:
            try:
                from persistence import DeletedWalGeneration as _Busy
            except ImportError:  # no-core caller retains retryable native error

                _Busy = RuntimeError
        raise _Busy(f"user-terminal sweep observer of {path} is in use; retry")
    try:
        for key in [k for k in _ut._SWEEP_DBS if os.path.realpath(k) == path]:
            _ut._sweep_close(_ut._SWEEP_DBS.pop(key)[1])
    finally:
        _ut._SWEEP_DB_LOCK.release()


def _sweep_register_hook() -> None:
    """Serialize registration with retirement, but never hold this lock across an open."""
    with _ut._SWEEP_DB_LOCK:
        if _ut._SWEEP_RETIRED:
            raise _ut._SweepBoardBusy('sweep observer owner was unloaded')
        if _ut._SWEEP_GENERATION_HOOK:
            return
        try:
            from hermes_cli import kanban_generation
            from hermes_cli.kanban_generation import register_reader_cache
        except ImportError:  # older core: -shm checks still retire stranded observers
            return
        register_reader_cache(_ut._sweep_evict)
        _ut._SWEEP_UNREGISTER = getattr(kanban_generation, 'unregister_reader_cache', None)
        _ut._SWEEP_GENERATION_HOOK = True


def _sweep_retire() -> None:
    """Terminal lifecycle boundary: drain readers and fence opens already in flight."""
    with _ut._SWEEP_DB_LOCK:
        _ut._SWEEP_RETIRED = True
        for observer in _ut._SWEEP_DBS.values():
            _ut._sweep_close(observer[1])
        _ut._SWEEP_DBS.clear()
        if _ut._SWEEP_GENERATION_HOOK and _ut._SWEEP_UNREGISTER is not None:
            _ut._SWEEP_UNREGISTER(_ut._sweep_evict)
        _ut._SWEEP_GENERATION_HOOK = False
        _ut._SWEEP_UNREGISTER = None


def _is_board_busy(exc) -> bool:
    """True for a board that is only busy (core ``BoardLifecycleBusy``, native SQLITE_BUSY/LOCKED, or a
    reader waiting out a dead WAL generation): "retry next pass", not a broken board. Core re-raises
    these on purpose so callers can retry; logging them as ERROR files false self-heal defects."""
    try:
        from persistence import DeletedWalGeneration, StoreContention
    except ImportError:
        pass  # no-core watchdog retains native SQLite busy detection
    else:
        if isinstance(exc, (DeletedWalGeneration, StoreContention)):
            return True

    return False


class _SweepBoardBusy(Exception):
    """This pass already found the board busy: skip the job quietly, no second open."""


def _sweep_db_stamp(path: str):
    raise RuntimeError('Local board observers retired; use Aurora CP lifecycle snapshots')


def _sweep_json_object(path: Path):
    """The file's JSON object, or None when unreadable, malformed or not an object. The legacy readers
    tolerate such files silently, so a fallback decision is re-inspected next pass (never memoized)
    without logging on every tick."""
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _sweep_nondeliverable(owner: dict) -> bool:
    """True when watch_once's reconcile pass is a no-op for this FINAL job's owner.

    reconcile_closed_ask and reconcile_completed_card act only on a card owner with a
    task id and a board path; reconcile_session only on a session owner. Any other
    decoded owner (none at all, relayed, an unknown kind, or a card lacking either
    field) has nothing to reconcile, whatever the board, clock or environment say.
    Keep this in step with those three functions' early returns.
    """
    kind = owner.get('kind')
    if kind == 'session':
        return False
    if kind == 'card':
        # A CP card has no local board file. Absence of a SQLite path is not
        # proof there is nothing to reconcile (old unbound jobs must refuse).
        return not (owner.get('task_id') or owner.get('task'))
    return True


def _sweep_remember(job: Path, stamp, db: str) -> None:
    if len(_ut._SWEEP_FINAL) >= 4096:
        _ut._SWEEP_FINAL.pop(next(iter(_ut._SWEEP_FINAL)))
    _ut._SWEEP_FINAL[job] = (stamp, db)


def _sweep_entry_is_dir(entry) -> bool:
    try:
        return entry.is_dir()  # follows symlinks, like Path.is_dir
    except OSError:
        return False


def _sweep_enumerate(root: Path):
    """(job dirs under ``root``, {job: its state-file path strings}), in directory order.

    Same jobs and the same files as ``[p for p in root.iterdir() if p.is_dir()]`` with
    ``job / name`` per file, but one directory scan (a stat only for symlinks or where the
    filesystem reports no entry type) and paths built once
    per job name instead of every pass. Nothing about a job's content is remembered here.
    """
    root_s = str(root)
    with os.scandir(root_s) as it:
        names = [entry.name for entry in it if _ut._sweep_entry_is_dir(entry)]
    jobs, job_files = [], {}
    for name in names:
        entry = _ut._SWEEP_PATHS.get(name)
        if entry is None or entry[0] != root_s:
            entry = (root_s, root / name, tuple(os.path.join(root_s, name, f) for f in _ut._SWEEP_FILES))
            _ut._SWEEP_PATHS[name] = entry
        jobs.append(entry[1])
        job_files[entry[1]] = entry[2]
    if len(_ut._SWEEP_PATHS) > len(names):
        keep = set(names)
        for name in [n for n in _ut._SWEEP_PATHS if n not in keep]:
            _ut._SWEEP_PATHS.pop(name, None)
    return jobs, job_files


def sweep_jobs(skip: Path | None = None) -> None:
    """Inspect active jobs every pass; memoize only successfully proven final no-work jobs."""
    if not _ut._SWEEP_LOCK.acquire(blocking=False):
        return  # another sweep owns reconciliation; no second concurrent DB observer use
    try:
        try:
            root = _ut.jobs_dir(create=False).absolute()
            jobs, job_files = _ut._sweep_enumerate(root)
        except OSError:
            return
        present = set(jobs)
        # Jobs are absolute (root is): compare an absolute skip, or a relative one never matches.
        skip_abs = Path(skip).absolute() if skip is not None else None
        for old in list(_ut._SWEEP_FINAL):
            if old.parent == root and old not in present:
                _ut._SWEEP_FINAL.pop(old, None)
        # All jobs on one board share a pre-inspection observation for this pass.
        # Commits during the pass invalidate it on the next pass, never get relabelled.
        db_stamps = {}
        busy_dbs = set()  # boards found busy this pass: later jobs on them skip without reopening

        def db_stamp(db):
            if not db:
                return None
            if db in busy_dbs:
                raise _ut._SweepBoardBusy(db)
            if db not in db_stamps:
                try:
                    db_stamps[db] = _ut._sweep_db_stamp(db)
                except Exception as exc:
                    if _ut._is_board_busy(exc):
                        busy_dbs.add(db)
                        _ut.log.debug("user_terminal: board %s busy (%s); retry next pass", db, exc)
                        raise _ut._SweepBoardBusy(db) from exc
                    raise
            return db_stamps[db]

        for job in jobs:
            if job == skip_abs:
                continue
            try:
                # Capture BEFORE inspection, never label an old decision with new inputs.
                files = tuple(_ut._sweep_stat(path) for path in job_files[job])
                cached = _ut._SWEEP_FINAL.get(job)
                if cached is not None:
                    previous, db = cached
                    if files == previous[0]:
                        stamp = (files, db_stamp(db))
                        if stamp == previous:
                            continue
                    _ut._SWEEP_FINAL.pop(job, None)
                st = _ut.read_status(job)
                if st.get('status') not in _ut.FINAL:
                    _ut.watch_once(job, {})  # time/process checks are never memoized
                    continue
                _, owner = _ut._job_meta_owner(job)

                def malformed() -> bool:
                    # The legacy readers tolerate malformed/unreadable files; don't memoize
                    # their fallback decisions. A healthy next pass must retry those reads.
                    # Quietly: the sweep never logged these before the memo existed.
                    return any(files[_ut._SWEEP_FILES.index(name)] is not None and _ut._sweep_json_object(job / name) is None
                               for name in ('status.json', 'meta.json', 'owner.json', 'final.lock/result.json'))

                if (job / 'terminal-enrollment.json').exists():
                    # CP authority cannot be memoized by a local SQLite board's
                    # stat or historical audit text. Pending attempts always retry.
                    _ut.watch_once(job, {})
                    continue
                if _ut._sweep_nondeliverable(owner):
                    # Structural no-action proof: for a final job, watch_once's reconcile
                    # pass reads only these job files and returns without any effect, so
                    # their pre-inspection signatures alone key the memo (no board read).
                    if malformed():
                        _ut.watch_once(job, {})  # unchanged legacy pass; never a proof
                        continue
                    _ut._sweep_remember(job, (files, None), '')
                    continue
                db = (str(owner.get('db') or '')
                      if owner.get('kind') == 'card' and owner.get('board_backend') != 'cp' else '')
                if db:
                    # Historical local-board jobs have no completion authority. Do
                    # not call the retired observer (or reconcile them) on each tick.
                    # File-only memoization still retries when owner/state changes.
                    if not malformed():
                        _ut.log.debug("user_terminal: %s has a retired local board owner; skipping", job)
                        _ut._sweep_remember(job, (files, None), '')
                    continue
                stamp = (files, db_stamp(db))
                # completion.deliver treats an existing receipt as terminal before any
                # authority/route lookup. Pending/backoff/lock contention are NOT receipts.
                settled_session = False
                receipt_ok = True
                if owner.get('kind') == 'session' and files[_ut._SWEEP_FILES.index('completion-receipt.json')] is not None:
                    receipt = _ut._sweep_json_object(job / 'completion-receipt.json')
                    receipt_ok = receipt is not None
                    settled_session = receipt is not None and receipt.get('status') in ('admitted', 'missing')
                if not settled_session and _ut._completed_card_needs_sweep(job, st):
                    _ut.watch_once(job, {})
                    continue  # an attempted reconcile/delivery is NOT a settled decision
                if not receipt_ok or malformed():
                    _ut.log.debug("user_terminal: %s has a malformed state file; not memoized", job)
                    continue
                _ut._sweep_remember(job, stamp, db)
            except _ut._SweepBoardBusy:
                _ut._SWEEP_FINAL.pop(job, None)  # logged once per board above; never memoized
            except Exception as exc:
                _ut._SWEEP_FINAL.pop(job, None)
                if _ut._is_board_busy(exc):  # a board read inside watch_once: normal, retried next pass
                    _ut.log.debug("user_terminal: reconciling %s: board busy (%s); retry next pass", job, exc)
                else:
                    _ut.log.exception("user_terminal: reconciling %s failed", job)
    finally:
        _ut._SWEEP_LOCK.release()


def _claim_watchdog(job: Path) -> bool:
    """The job's single watchdog: mkdir watchdog.lock (owner "pid lstart"). A lock whose owner is gone is stale."""
    lock = job / "watchdog.lock"
    me = f"{os.getpid()} {_ut._proc_start(os.getpid())}"
    for _ in range(3):
        try:
            lock.mkdir()
            (lock / "owner").write_text(me + "\n")
            return True
        except FileExistsError:
            try:
                ident = _ut._parse_ident((lock / "owner").read_text().strip())
            except OSError:
                ident = None
            if ident is None:
                try:  # being written right now, or a crash between mkdir and owner: young -> respect it
                    if _ut.time.time() - lock.stat().st_mtime < 5:
                        return False
                except OSError:
                    continue
            elif _ut._same_process(*ident):
                return False
            stale = job / f".watchdog.stale.{uuid.uuid4().hex[:8]}"
            try:
                os.rename(lock, stale)
                shutil.rmtree(stale, ignore_errors=True)
            except OSError:
                pass
    return False


def _release_watchdog(job: Path) -> None:
    lock = job / "watchdog.lock"
    try:
        if (lock / "owner").read_text().split()[0] == str(os.getpid()):
            shutil.rmtree(lock, ignore_errors=True)
    except (OSError, IndexError):
        pass


def watchdog(job: Path, interval: float = WATCH_INTERVAL_S, max_s: float | None = None) -> dict:
    if not _ut._claim_watchdog(job):
        import sys

        print(f"user_terminal watchdog: {job.name} is already watched; exiting", file=sys.stderr)
        return _ut.read_status(job)
    try:
        # The detached watchdog may wait out a busy board; the tool handler's sweep keeps 2 s.
        seen: dict = {"busy_timeout": _ut.WATCHDOG_BUSY_TIMEOUT_S}
        if max_s is None:
            meta, _ = _ut._job_meta_owner(job)
            limit = _ut._valid_minutes(meta.get("max_wait_minutes")) or _ut.max_wait_minutes()
            created = float(meta.get("created") or _ut.time.time())
            end = max(created + limit * 60 + 120, _ut.time.time() + _ut.LAUNCH_GRACE_S + 30)
        else:
            end = _ut.time.time() + max_s
        while _ut.time.time() < end:
            r = _ut.watch_once(job, seen)
            if r and r.get("status") in _ut.FINAL + ("gone",):
                _ut._retry_reconcile(job, r, seen)
                return r
            if r is None and _ut.retry_consent_open(job) == "failed":
                continue  # the next pass reconciles the failure
            _ut.time.sleep(max(0.05, min(interval, _ut.WATCH_INTERVAL_S)))
        r = _ut.watch_once(job, seen) or _ut.read_status(job)
        _ut._retry_reconcile(job, r, seen)
        return r
    finally:
        _ut._release_watchdog(job)


def watchdog_python() -> str:
    """The interpreter watchdog.sh execs and spawn_watchdog runs: this (gateway) process's own Python.
    Tests resolve the gateway's interpreter the same way (tests/test_closed_asks.py::production_python)."""
    import sys

    return sys.executable


def _watchdog_script() -> str:
    root = _ut.launch_env().get("HERMES_USER_TERMINAL_CORE_ROOT", "")
    export = f"export HERMES_USER_TERMINAL_CORE_ROOT={shlex.quote(root)}\n" if root else ""
    return (f"#!/bin/bash\n# this job's watchdog (one per job; see watchdog.lock)\n" + export +
            f"exec {shlex.quote(_ut.watchdog_python())} {shlex.quote(str(Path(_ut.__file__).resolve()))} --watchdog \"$1\"\n")


def spawn_watchdog(job: Path) -> None:
    """Job-local detached watchdog (this file run as a script), polling every 15 s. Its stderr (and any spawn
    failure) goes to JOB/watchdog.log; a second watchdog for the same job exits (watchdog.lock)."""
    import sys

    logf = None
    try:
        logf = open(job / "watchdog.log", "ab")
        subprocess.Popen([_ut.watchdog_python(), str(Path(_ut.__file__).resolve()), "--watchdog", str(job)],
                         stdin=subprocess.DEVNULL, stdout=logf, stderr=logf,
                         start_new_session=True, env=_ut.watchdog_environment())
    except Exception as e:
        _ut.log.error("user_terminal: could not start the watchdog for %s: %s", job.name, e)
        try:
            with open(job / "watchdog.log", "a") as f:
                f.write(f"{_ut.time.strftime('%Y-%m-%d %H:%M:%S')} spawn failed: {type(e).__name__}: {e}\n")
        except OSError:
            pass
    finally:
        if logf is not None:
            logf.close()


def watchdog_main(argv: list[str]) -> int:
    """Detached watchdog entry point: own session (survives the window's SIGHUP), log to stderr (JOB/watchdog.log),
    and a crash prints its traceback and exits 1 rather than vanishing."""
    import sys
    import traceback

    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(asctime)s %(levelname)s %(message)s")
    try:
        os.setsid()
    except OSError:
        pass  # already a session leader (spawned with start_new_session)
    try:
        _ut.watchdog(Path(argv[0]), interval=float(argv[2]) if len(argv) > 2 else _ut.WATCH_INTERVAL_S,
                 max_s=float(argv[1]) if len(argv) > 1 else None)
        return 0
    except Exception:
        print(f"user_terminal watchdog for {argv[0]} crashed:", file=sys.stderr)
        traceback.print_exc()
        return 1


_EXPORTS = (
    "WATCH_INTERVAL_S",
    "RECONCILE_RETRY_INTERVAL_S",
    "RECONCILE_RETRY_WINDOW_S",
    "WATCHDOG_BUSY_TIMEOUT_S",
    "LAUNCH_GRACE_S",
    "_SWEEP_LOCK",
    "_SWEEP_DB_LOCK",
    "_SWEEP_FINAL",
    "_SWEEP_PATHS",
    "_SWEEP_DBS",
    "_SWEEP_DB_GENERATION",
    "_SWEEP_DB_MAX",
    "_SWEEP_GENERATION_HOOK",
    "_SWEEP_RETIRED",
    "_SWEEP_UNREGISTER",
    "_SWEEP_FILES",
    "_sweep_stat",
    "_sweep_shm",
    "_sweep_close",
    "_sweep_evict",
    "_sweep_register_hook",
    "_sweep_retire",
    "_is_board_busy",
    "_SweepBoardBusy",
    "_sweep_db_stamp",
    "_sweep_json_object",
    "_sweep_nondeliverable",
    "_sweep_remember",
    "_sweep_entry_is_dir",
    "_sweep_enumerate",
    "sweep_jobs",
    "_claim_watchdog",
    "_release_watchdog",
    "watchdog",
    "watchdog_python",
    "_watchdog_script",
    "spawn_watchdog",
    "watchdog_main",
)
