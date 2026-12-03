"""chat-closeout: a chat that hands work to Kanban cards always shows what it waits on, and closes itself out when
they finish. Logic lives in core.py; this file wires Hermes hooks and the backend thread.

  post_llm_call     waiting ledger: stamp the chat's open cards at every turn end (and close a settled batch)
  pre_llm_call      a turn that runs after the whole batch settled gets the close-out brief (handoffs + what to say)
  pre_final_gate    a reply promising to report later with nothing tracked behind it is held (then annotated)
  thread (serve)    owner wake (owner_wake.py): a card parked for an agent-owned reason starts one supervise turn in
                    its owning chat (archived/reaped/gone chat -> board-supervisor card), once per card per premise
  thread (serve)    close-out waker: wake an idle chat whose cards all settled, once per batch state (in-process
                    resume via server._wake_session_turn), at most MAX_WAKES_PER_HOUR per chat; watchdog every 15 min: Kanban card + WARNING for a chat
                    with unseen kanban results > 30 min or a settled batch with no close-out > 30 min
  host lease        (``run_pass``) one process per Hermes home (core ``host_loop_lease`` ``chat-closeout``, gateway first)
                    runs the scans above; every other backend wakes only the chats live in it (their ledger rows by
                    key, plus owner wakes the holder relayed because it was refused there). Older core: every process.
Every hook fails open. [daveey]
"""
from __future__ import annotations

import contextlib
import importlib.util
import json
import logging
import math
import os
import re
import sqlite3
import sys
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Optional

def _load_helper_vars(path):
    """Load a sibling helper file and return its namespace without touching ``sys.argv``.

    ``runpy.run_path`` rewrites the process-global ``sys.argv[0]`` while the helper executes,
    which corrupts concurrent readers (gateway publication). importlib has no such side effect.
    The module is registered in ``sys.modules`` only while executing (dataclasses/typing look
    ``cls.__module__`` up there) under a unique name, so consumers keep isolated copies.
    """
    import importlib.util
    import os
    import sys
    import uuid

    path = os.fspath(path)
    name = "_hermes_helper_%s_%s" % (os.path.splitext(os.path.basename(path))[0], uuid.uuid4().hex)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load helper %s" % path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return vars(module)


_board_db_files = _load_helper_vars(str(Path(__file__).resolve().parents[1] / "kanban_inventory.py"))["board_db_files"]

if __package__:
    from . import core
    from . import owner_wake
    from . import routing
    from . import waiting_inputs as wi
    from . import hook_work
else:  # pytest imports the hyphenated plugin dir without a parent package
    _spec = importlib.util.spec_from_file_location("chat_closeout_core", Path(__file__).with_name("core.py"))
    core = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(core)
    core = sys.modules.setdefault("chat_closeout_core", core)
    _spec = importlib.util.spec_from_file_location("chat_closeout_owner_wake", Path(__file__).with_name("owner_wake.py"))
    owner_wake = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(owner_wake)
    owner_wake = sys.modules.setdefault("chat_closeout_owner_wake", owner_wake)
    _spec = importlib.util.spec_from_file_location("chat_closeout_routing", Path(__file__).with_name("routing.py"))
    routing = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(routing)
    routing = sys.modules.setdefault("chat_closeout_routing", routing)
    _spec = importlib.util.spec_from_file_location("chat_closeout_waiting_inputs",
                                                   Path(__file__).with_name("waiting_inputs.py"))
    wi = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(wi)
    wi = sys.modules.setdefault("chat_closeout_waiting_inputs", wi)
    _spec = importlib.util.spec_from_file_location("chat_closeout_hook_work", Path(__file__).with_name("hook_work.py"))
    hook_work = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(hook_work)

# Strict work continues off the turn-end path. No stale projection can acknowledge
# a handoff, and another turn's closeout read may not overtake its pending stamp.
# Keep custody across plugin reload: an old daemon must finish before the new
# module can brief the same session. Construct fully before publishing.
from types import ModuleType
_runtime_candidate = ModuleType('_chat_closeout_hook_runtime_v1')
_runtime_candidate.turn_ends = hook_work.Lanes()
_runtime_candidate.gate_reads = hook_work.Lanes()
_runtime = sys.modules.setdefault(_runtime_candidate.__name__, _runtime_candidate)
_turn_ends = _runtime.turn_ends
_gate_reads = _runtime.gate_reads
_HOOK_WAIT_S = 0.4


def _hook_key(session_id):
    try:
        from hermes_constants import get_hermes_home
        home = str(get_hermes_home())
    except ImportError:
        home = os.environ.get("HERMES_HOME", str(Path.home() / ".hermes"))
    return home, os.environ.get("CHAT_CLOSEOUT_DB"), session_id


def _turn_end_key(session_id):
    # Turns carry a profile-home scope; the host wake daemon does not. Both
    # consume the same ledger, so stamp custody must follow that ledger, not
    # the caller's scope. Gate reads retain their profile-qualified hook key.
    return str(ledger().path.resolve()), session_id


def _flush_turn_end(session_id, timeout=_HOOK_WAIT_S):
    return _turn_ends.flush(_turn_end_key(session_id), timeout)


def _flush_gate(session_id, timeout=_HOOK_WAIT_S):
    deadline = time.monotonic() + timeout
    return all(_gate_reads.flush((_hook_key(session_id), probe), max(0, deadline - time.monotonic()))
               for probe in ("backed", "shown"))


def _gate_probe(session_id, probe, call, *, signature=()):
    # Repeated gates share an in-flight read, not another lock-waiting thread.
    future = _gate_reads.submit((_hook_key(session_id), probe), call,
                                reuse=True, signature=signature)
    return future.result(timeout=0.2)


logger = logging.getLogger("chat_closeout")
SKIP_PLATFORMS = {"cron", "kanban", "webhook", "subagent"}
TICK_S = float(os.environ.get("CHAT_CLOSEOUT_TICK_S", "30"))
_state: dict[str, Any] = {}
_thread_lock = threading.Lock()
_waiting_lock = threading.Lock()


# ---- environment -----------------------------------------------------------------------------------------------
def _off() -> bool:
    return bool(os.environ.get("CHAT_CLOSEOUT_OFF"))


def _kanban_root() -> Path:
    try:
        from hermes_cli import kanban_db
        return Path(kanban_db.kanban_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")


def ledger() -> "core.Ledger":
    path = os.environ.get("CHAT_CLOSEOUT_DB") or str(_kanban_root() / "cache" / "chat-closeout" / "ledger.db")
    if _state.get("ledger_path") != path:
        _state.update(ledger_path=path, ledger=core.Ledger(Path(path)))
    return _state["ledger"]


def _aurora_kanban_selected() -> bool:
    try:
        from hermes_cli import aurora_kanban
    except ImportError:
        return False
    return aurora_kanban.is_primary() or aurora_kanban.is_enabled()


def board_paths() -> list[Path]:
    if _aurora_kanban_selected():
        return []
    root = _kanban_root()
    try:
        from hermes_cli import kanban_db
    except ImportError:
        paths = [root / "kanban.db", *_board_db_files(root / "kanban" / "boards")]
    else:
        paths = [Path(board["db_path"]) for board in kanban_db.list_boards(include_archived=False)]
    return list(dict.fromkeys(path for path in paths if path.is_file()))


def remote_cards() -> list[dict]:
    """The retired Board projections provide no card or absence evidence."""
    return []


def _read_key(ids: list[str], light: bool, paths: list[Path]) -> Optional[tuple]:
    """Content key of ``read_cards``'s local half: the ids, the mode, the board list and each board's committed
    revision (retained observer ``data_version``). None when a board cannot be observed: no reuse."""
    boards = tuple(str(path) for path in paths)
    tokens = tuple(core.revision_token(Path(p), board=True) for p in boards)
    if None in tokens:
        return None
    return light, tuple(sorted(set(ids))), boards, tokens


def _fresh_card(card: dict) -> dict:
    out = dict(card)
    if isinstance(out.get("parents"), list):
        out["parents"] = list(out["parents"])
    return out


_read_memo_lock = threading.Lock()
_read_memo: dict[bool, dict] = {}  # last successful local read by light/full mode


def read_cards(ids: list[str], light: bool = False, reuse: bool = False) -> dict:
    """Read board-qualified local ledger entries. Historical keys stay unresolved."""
    want = set(ids)
    qualified = {key for key in want if key.count("/") == 1}
    paths = board_paths()
    content = _read_key(ids, light, paths) if reuse else None
    if content is not None:
        with _read_memo_lock:
            snap = _read_memo.get(light)
        if snap is not None and snap["key"] == content:
            out = core.Cards({key: _fresh_card(card) for key, card in snap["cards"].items()})
            out.uncertain = out.absence_veto = snap["uncertain"]
            out.readable = False
            return out
    failures: list = []
    cards = core.read_cards(paths, qualified, light=light,
                            failed_out=failures)
    out = core.Cards(cards)
    out.uncertain = out.absence_veto = frozenset(want - set(out))
    out.readable = False
    if content is not None and not failures and _read_key(ids, light, board_paths()) == content:
        with _read_memo_lock:
            _read_memo[light] = {"key": content, "cards": {k: _fresh_card(v) for k, v in cards.items()},
                                 "uncertain": out.uncertain}
    return out


def _pass_reader(light: bool = False, rows: Optional[list[dict]] = None) -> Callable[[list[str]], dict]:
    """Share one local board read across pending rows in this pass."""
    union: dict[str, Any] = {}

    def read(ids: list[str]) -> dict:
        if "ids" not in union:
            try:
                union["ids"] = {i for row in (ledger().pending() if rows is None else rows) for i in row["batch"]}
            except Exception:
                union["ids"] = set()
        want = set(ids)
        if not want or not want <= union["ids"]:
            return read_cards(ids, light=light)
        if "cards" not in union:
            union["cards"] = read_cards(sorted(union["ids"]), light=light, reuse=True)
        full = union["cards"]
        out = core.Cards({key: card for key, card in full.items() if key in want})
        out.uncertain = frozenset(full.uncertain & want)
        out.absence_veto = frozenset(full.absence_veto & want)
        out.readable = False
        return out

    read.healthy = lambda: False  # no authority to age out historical ledger entries
    return read


# One waiting pass (``_proof_pass``): its connections, SessionDB and lineage lookups, reused by every proof in it.
_pass_local = threading.local()


@contextlib.contextmanager
def _proof_pass():
    """Share reads across one ``pending_closeouts`` pass: ~50 proofs each opened a SessionDB (for the compression
    tip) and a connection per state.db, ~45 ms of the sidebar's waiting source. Closed when the pass ends."""
    if getattr(_pass_local, "res", None) is not None:
        yield
        return
    res: dict[str, Any] = {"pool": core.ReadPool(), "tips": {}, "db": None,
                           "reader_stack": contextlib.ExitStack()}
    _pass_local.res = res
    try:
        yield
    finally:
        _pass_local.res = None
        try:
            res["pool"].close()
        finally:
            res["reader_stack"].close()


def state_dbs() -> list[Path]:
    res = getattr(_pass_local, "res", None)
    if res is not None and "state_dbs" in res:
        return res["state_dbs"]
    root = _kanban_root()
    try:
        from persistence_assembly import profile_scope, store_location
    except ImportError:
        pass
    else:
        if store_location(profile_scope(home=root)) is None:
            return []
    out = [root / "state.db"]
    out += sorted((root / "profiles").glob("*/state.db")) if (root / "profiles").is_dir() else []
    out = [p for p in out if p.is_file()]
    if res is not None:
        res["state_dbs"] = out
    return out


_ACTIVE_STATUSES = ("todo", "ready", "running", "scheduled", "review")
_LISTED_STATUSES = (*_ACTIVE_STATUSES, "blocked", "triage")


def _session_cards(session_id: str, statuses: tuple[str, ...]) -> list[dict]:
    chats = _lineage(session_id)
    if _aurora_kanban_selected():
        from hermes_cli.aurora_kanban_panel import session_tasks_for_panel
        return session_tasks_for_panel(chats, statuses)

    from hermes_cli import kanban_db
    cards = []
    for path in board_paths():
        board = path.parent.name if path.parent.parent.name == "boards" else "default"
        with contextlib.closing(core.ro_connect(path, board=True)) as conn:
            for sid in chats:
                tasks = kanban_db.list_tasks(conn, session_id=sid, include_archived="archived" in statuses)
                cards.extend({"id": task.id, "board": board, "status": task.status}
                             for task in tasks if task.status in statuses)
    return cards


def open_card_ids(session_id: str) -> list[str]:
    """Open cards with an authoritative local Kanban session association."""
    # Aurora panel rows establish visibility, but the local close-out ledger
    # has no corresponding notification cursor or owner-qualified verifier.
    if _aurora_kanban_selected():
        return []
    return sorted({core.card_key(task) for task in _session_cards(session_id, _LISTED_STATUSES)})


def subscribed_open_cards(session_id: str, db_paths: Optional[list[Path]] = None) -> list[str]:
    """Working cards created elsewhere that notify this chat (``kanban_notify_subs``): a worker's follow-up card, or
    a card the chat commented on. Their completion notice arrives here as a new turn, so they back a promise just
    like a card the chat created. ``session_tasks`` only sees cards whose creator/origin is the chat, so without
    this a chat waiting on four subscribed cards was told it had none. Same link rule as ask-gate's
    ``linked_cards``; a board without the subs table (older core) contributes nothing."""
    if _aurora_kanban_selected():
        return []
    active = _ACTIVE_STATUSES
    ids = [i for i in _lineage(session_id) if i]
    if not ids:
        return []
    found: set[str] = set()
    for path in db_paths if db_paths is not None else board_paths():
        try:
            conn = core.ro_connect(Path(path))
        except sqlite3.Error:
            continue
        try:
            rows = conn.execute(
                "SELECT DISTINCT t.id FROM tasks t JOIN kanban_notify_subs s ON s.task_id = t.id "
                f"WHERE s.platform = 'tui' AND s.chat_id IN ({','.join('?' for _ in ids)}) "
                f"AND t.status IN ({','.join('?' for _ in active)})", (*ids, *active)).fetchall()
            found.update(str(r[0]) for r in rows)
        except sqlite3.Error:
            pass
        finally:
            conn.close()
    return sorted(found)


def session_proof(sid: str, tid: str, card: dict) -> bool:
    """Transcript evidence that a finished card's final notice was delivered to the chat and answered. Inside a
    ``_proof_pass`` every card of one lineage is proven from one ``core.AckIndex`` per state.db (one transcript
    read per lineage, not one per card), shared across passes while the lineage's transcript key holds
    (``_shared_ack_index``)."""
    try:
        at = card.get("completed_at")
        if at is None:
            return False
        res = getattr(_pass_local, "res", None)
        if res is None:
            return core.ack_proven(state_dbs(), _lineage(sid), tid, float(at))
        ids = [i for i in dict.fromkeys(_lineage(sid)) if i]
        if not ids or not tid:
            return False
        acks = res.setdefault("acks", {})
        for path in state_dbs():
            idx = acks.get((str(path), tuple(ids)))
            if idx is None:
                idx = acks[(str(path), tuple(ids))] = _shared_ack_index(path, ids, res["pool"])
            if idx.proves(tid, float(at), res["pool"]):
                return True
        return False
    except Exception:
        logger.debug("chat-closeout: ack proof unavailable", exc_info=True)
        return False


# Cross-pass transcript proofs (IDLE-READS.md "Transcript proofs"): (state.db, lineage ids) -> (file id, AckIndex).
_ACK_MEMO_CAP = 1024
_ack_memo_lock = threading.Lock()
_ack_memo: "OrderedDict[tuple[str, tuple[str, ...]], tuple[Optional[tuple], core.AckIndex]]" = OrderedDict()


def _ack_memo_reset() -> None:
    with _ack_memo_lock:
        _ack_memo.clear()


def _shared_ack_index(path: Path, ids: list[str], pool: "core.ReadPool") -> "core.AckIndex":
    """The lineage's answered-notice index, reused from an earlier pass (the sidebar's, a hook's, the waker's) while
    nothing it can read changed: the same state.db file and a current ``core.transcript_key`` (on this pass's
    connection) equal to the key the index's rows were read under (``AckIndex.key``, same snapshot as the rows).
    Otherwise a fresh keyed index; one for a lineage with no session in this state.db is not kept (nothing to
    reuse, and every profile's state.db is asked). Unkeyable state.db: a plain per-pass index, as before."""
    memo_key = (str(path), tuple(ids))
    ident: Optional[tuple] = None
    try:
        st = os.stat(path)
        ident = (st.st_dev, st.st_ino)
        key = core.transcript_key(pool.get(path), ids)
    except (OSError, sqlite3.Error):
        key = None
    if key is None:
        with _ack_memo_lock:
            _ack_memo.pop(memo_key, None)
        return core.AckIndex(path, ids)
    with _ack_memo_lock:
        hit = _ack_memo.get(memo_key)
        if hit is not None and hit[0] == ident and hit[1].usable and hit[1].key == key:
            _ack_memo.move_to_end(memo_key)
            return hit[1]
        idx = core.AckIndex(path, ids, keyed=True)
        if key[1][5]:  # some session of the lineage lives in this state.db
            _ack_memo[memo_key] = (ident, idx)
            _ack_memo.move_to_end(memo_key)
            while len(_ack_memo) > _ACK_MEMO_CAP:
                _ack_memo.popitem(last=False)
        else:
            _ack_memo.pop(memo_key, None)
        return idx


def _reconcile_asks(sid: str, row: dict, cards: dict) -> dict:
    return core.reconcile_asks(row, cards, lambda _t, c: core.quoted_ask(
        state_dbs(), _lineage(sid), c, pool=_pass_pool()))


def _eligible(session_id: str, platform: str = "") -> bool:
    return bool(session_id) and not _off() and not os.environ.get("HERMES_KANBAN_TASK") \
        and (platform or "").lower() not in SKIP_PLATFORMS


# ---- hooks -----------------------------------------------------------------------------------------------------
def _turn_succeeded(conversation_history: Any) -> bool:
    """The turn ended in a successful final reply: its last assistant message has text, no tool calls, a final
    display kind and ``finish_reason`` stop/end_turn (the transcript ack rule, ``core.AckIndex``). No history (an
    older core that passes none) keeps the previous behaviour: post_llm_call only fires for an uninterrupted
    turn with a response."""
    if not isinstance(conversation_history, list):
        return True
    for msg in reversed(conversation_history):
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        content = msg.get("content")
        text = content if isinstance(content, str) else " ".join(
            str(p.get("text") or "") for p in content if isinstance(p, dict)) if isinstance(content, list) else ""
        return (bool(text.strip()) and not msg.get("tool_calls") and msg.get("finish_reason") in ("stop", "end_turn")
                and msg.get("display_kind") in (None, "", "final"))
    return False


def post_llm_call(session_id: str = "", platform: str = "", conversation_history: Any = None, **_: Any) -> None:
    """Waiting ledger: every turn end stamps ``waiting_on`` (the chat's open cards)."""
    if not _eligible(session_id, platform):
        return
    try:
        observed = _state.setdefault("observed", {}).pop(session_id, None)
        asked = _state.setdefault("observed_ask", {}).pop(session_id, None)
        succeeded = _turn_succeeded(conversation_history)
        future = _turn_ends.submit(_turn_end_key(session_id),
                                  lambda: _stamp_turn_end(session_id, observed, asked, succeeded))
        try:
            future.result(timeout=_HOOK_WAIT_S)
        except TimeoutError:
            logger.info("chat-closeout: deferred turn-end stamp session=%s", session_id)
    except Exception:
        logger.debug("chat-closeout post_llm_call failed", exc_info=True)


def _stamp_turn_end(session_id, observed, asked, succeeded):
    try:
        out = core.record_turn_end(ledger(), session_id, open_card_ids(session_id), read_cards,
                                   observed_sig=observed, succeeded=succeeded)
        if asked and succeeded:
            row = ledger().get(session_id) or {}
            batch = set(row.get("batch") or [])
            ids = {t for t, _ in asked if t in batch}
            ledger().write(session_id, covered=set(row.get("covered") or []) | ids,
                           relayed=set(row.get("relayed") or []) | {p for t, p in asked if t in ids})
        if out.get("open") or out.get("closeout"):
            logger.info("chat-closeout: %s waiting_on=%s%s", session_id, out.get("open"),
                        " (close-out turn: covered %s)" % sorted(out.get("covered") or [])
                        if out.get("closeout") else "")
    except Exception:
        logger.debug("chat-closeout post_llm_call failed", exc_info=True)


def _named_cards(read: Callable[[list[str]], dict], row: dict, cards: dict) -> Optional[dict]:
    """Live rows of the cards receipt-less handoffs name (``core.handoff_refs``), read now for the close-out prompt
    (self-heal agent-f82d813de9). None when the read fails: the prompt then prints no live lines rather than
    calling an unread card open or missing."""
    refs = core.handoff_refs(row, cards)
    if not refs:
        return {}
    boards = {card.get("board") for card in cards.values() if not card.get("remote")}
    board = next(iter(boards)) if len(boards) == 1 else None
    keys = {ref: f"{board}/{ref}" if board else ref for ref in refs}
    try:
        current = read(list(keys.values()))
        return {ref: current[key] for ref, key in keys.items() if key in current}
    except Exception:
        logger.debug("chat-closeout: handoff-named card read failed", exc_info=True)
        return None


def pre_llm_call(session_id: str = "", platform: str = "", user_message: Any = None, **_: Any) -> Optional[dict]:
    """Conditional: only when this chat's whole batch has settled and no close-out turn has run for it (the live
    path: a kanban notice turn in an open chat). No tokens otherwise."""
    if not _eligible(session_id, platform):
        return None
    try:
        if not _flush_turn_end(session_id):
            # Do not read/brief an older generation while its stamp is in flight.
            return None
        _state.setdefault("observed", {}).pop(session_id, None)
        _state.setdefault("observed_ask", {}).pop(session_id, None)
        row = ledger().get(session_id)
        if not row or not (row.get("batch") or core.unlinked_removed(row)):
            return None
        cards = read_cards(row["batch"])
        fix = _reconcile_asks(session_id, row, cards)
        with _proof_pass():  # one state.db connection and one lineage index for every card (shared across passes)
            fix.update(core.reconcile_done({**row, **fix}, cards, lambda t, c: session_proof(session_id, t, c)))
        if fix:
            ledger().write(session_id, **fix)
            row = {**row, **fix}
            if not row["batch"] and not core.unlinked_removed(row):
                return None
        key = core.pending_key(row, cards)
        if not key and row.get("closing") is None:
            cands = core.ask_candidates(row, cards) if core.ask_relay_key(row, cards) else []
            if cands:  # the user is here anyway: tell this turn what waits on them (covered at its end)
                _state.setdefault("observed_ask", {})[session_id] = cands
                return {"context": core.ask_relay_prompt(row, cards, [t for t, _ in cands], now=time.time())}
        if not key or row.get("closing") is not None:
            return None  # nothing new to report, or the waker already briefed this turn
        _state["observed"][session_id] = key
        prompt = core.closeout_prompt(row, cards, now=time.time(),
                                      named=_named_cards(read_cards, row, cards))
        # the brief names each unlinked entry; this turn is its one mention
        ledger().write(session_id, closing=sorted(row["batch"]), unlinked=core.briefed(row.get("unlinked"), time.time()))
        return {"context": prompt}
    except Exception:
        logger.debug("chat-closeout pre_llm_call failed", exc_info=True)
        return None


def _backed(session_id: str) -> bool:
    try:
        if _session_cards(session_id, _ACTIVE_STATUSES):
            return True
    except Exception:
        logger.debug("chat-closeout: card probe failed; letting the reply through", exc_info=True)
        return True  # every hook fails open: a broken probe never blocks a reply
    try:
        if subscribed_open_cards(session_id):
            return True
    except Exception:
        logger.debug("chat-closeout: subscription probe failed; letting the reply through", exc_info=True)
        return True
    return False


# ---- turn-end visibility: cards created this turn must show in the chat's own task list -------------------------
_CREATE_TOOL = "kanban_create"
_BRIDGE_CALL = "tool_call"
_TASK_ID_RE = re.compile(r"^t_[A-Za-z0-9_]+$")
VISIBILITY_RECHECK_S = 3.0
_visibility_sleep = time.sleep  # tests replace it
# Statuses that count as "the chat shows it": a card that already finished within the turn is not missing.
_VISIBLE_EXTRA = ("done", "archived")


def _as_json(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return None


def _content_text(content: Any) -> Any:
    if isinstance(content, list):  # multi-part tool content
        return "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    return content


def _created_id(result: Any) -> Optional[str]:
    """The task id a kanban_create result reports as created; None for refusals, overlaps, queued-only placements
    (no id yet) and anything unparsable."""
    r = _as_json(result)
    if not isinstance(r, dict) or r.get("ok") is False or r.get("created") is False or r.get("error"):
        return None
    tid = r.get("task_id")
    return tid if isinstance(tid, str) and _TASK_ID_RE.match(tid) else None


def _bridge_create_ids(args: Any, content: Any) -> list[str]:
    """kanban_create run through the deferred-tool bridge (``tool_call``): its result entries name the tool, or a
    single bridged create comes back unwrapped."""
    parsed_args = _as_json(args)
    calls = parsed_args.get("calls") if isinstance(parsed_args, dict) else None
    names = [c.get("name") for c in calls or [] if isinstance(c, dict)]
    if _CREATE_TOOL not in names:
        return []
    parsed = _as_json(content)
    if names == [_CREATE_TOOL] and (tid := _created_id(parsed)):
        return [tid]
    out: list[str] = []
    entries = parsed.get("results") if isinstance(parsed, dict) else parsed
    for i, entry in enumerate(entries if isinstance(entries, list) else []):
        if not isinstance(entry, dict):
            continue
        name = entry.get("name") or (names[i] if i < len(names) else None)
        if name != _CREATE_TOOL:
            continue
        for key in ("result", "content", "output"):
            if key in entry and (tid := _created_id(_content_text(entry[key]))):
                out.append(tid)
                break
    return out


def created_this_turn(turn_messages: Any) -> list[str]:
    """Task ids of every successful kanban_create in this turn (local, placed on another gateway, or bridged),
    read from the tool results themselves, never from the reply's wording."""
    calls: dict[Any, tuple[Any, Any]] = {}
    out: list[str] = []
    for msg in turn_messages if isinstance(turn_messages, list) else []:
        if not isinstance(msg, dict):
            continue
        if msg.get("role") == "assistant":
            for tc in msg.get("tool_calls") or []:
                if isinstance(tc, dict):
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                    calls[tc.get("id")] = (fn.get("name") or tc.get("name"), fn.get("arguments", tc.get("arguments")))
        elif msg.get("role") == "tool":
            name, args = calls.get(msg.get("tool_call_id"), (msg.get("name"), None))
            content = _content_text(msg.get("content"))
            if name == _CREATE_TOOL:
                if tid := _created_id(content):
                    out.append(tid)
            elif name == _BRIDGE_CALL:
                out.extend(_bridge_create_ids(args, content))
    return list(dict.fromkeys(out))


def _shown_ids(session_id: str) -> set[str]:
    """Card IDs listed by the selected Kanban store for this lineage."""
    return {str(row["id"]) for row in _session_cards(session_id, (*_LISTED_STATUSES, *_VISIBLE_EXTRA))}


def _visibility_gate(session_id: str, turn_messages: Any, attempt: int) -> Optional[dict]:
    """Hold once, then warn when a created card stays missing after a task-list re-read."""
    created = created_this_turn(turn_messages)
    if not created:
        return None
    try:
        shown = _gate_probe(session_id, "shown", lambda: _shown_ids(session_id))
        missing = [t for t in created if t not in shown]
        if missing:
            _visibility_sleep(VISIBILITY_RECHECK_S)
            shown = _gate_probe(session_id, "shown", lambda: _shown_ids(session_id))
            missing = [t for t in missing if t not in shown]
    except Exception:
        logger.debug("chat-closeout: task-list read failed; letting the reply through", exc_info=True)
        return None
    for tid in created:
        logger.info("chat-closeout: turn-end visibility %s card=%s session=%s attempt=%d",
                    "held" if tid in missing else "ok", tid, session_id, attempt)
    if not missing:
        return None
    cards = ", ".join(missing)
    if attempt < 1:
        it = "it" if len(missing) == 1 else "them"
        return {"hold": True, "nudge": core.VISIBILITY_NUDGE.format(tag=core.TAG, cards=cards, it=it)}
    return {"append": core.VISIBILITY_APPEND.format(cards=cards)}


def _promise_gate(session_id: str, final_response: str, attempt: int) -> Optional[dict]:
    promise = core.find_promise(final_response)
    if not promise or _gate_probe(session_id, "backed", lambda: _backed(session_id)):
        return None
    logger.info("chat-closeout: unbacked promise in %s (%r), attempt %d", session_id, promise, attempt)
    if attempt < 1:
        return {"hold": True, "nudge": core.LINT_NUDGE.format(tag=core.TAG, promise=promise)}
    return {"append": core.LINT_APPEND}


def pre_final_gate(session_id: str = "", platform: str = "", final_response: str = "",
                   turn_messages: list | None = None, attempt: int = 0, **_: Any) -> Optional[dict]:
    """Turn-end lint: a promise to report later must have a tracked thing behind it, and every card created this
    turn must show in the chat's own task list."""
    if not _eligible(session_id, platform) or not isinstance(final_response, str):
        return None
    results = []
    for check in (lambda: _promise_gate(session_id, final_response, attempt),
                  lambda: _visibility_gate(session_id, turn_messages, attempt)):
        try:
            if out := check():
                results.append(out)
        except Exception:
            logger.debug("chat-closeout pre_final_gate failed", exc_info=True)
    holds = [r["nudge"] for r in results if r.get("hold")]
    if holds:
        return {"hold": True, "nudge": "\n\n".join(holds)}
    appends = [r["append"] for r in results if r.get("append")]
    return {"append": "\n".join(appends)} if appends else None


pre_final_gate.needs_buffer = True

# ---- sidebar: a settled batch stays "waiting" until its close-out ----------------------------------------------
# ---- declared inputs (WAITING-INPUTS.md; design t_01a1d563324d7e8e row C) --------------------------------------
_wi_lock = threading.RLock()
_wi: dict[str, Any] = {}
_inputs_local = threading.local()
INPUTS_REUSE_S = 1.0  # a waiting pass reuses the inputs core read for its fingerprint at most this long ago


def _wi_reset() -> None:
    """Forget every input watcher and per-row answer (tests; a ledger/home switch is also caught by the keys)."""
    global _inputs_local
    with _wi_lock:
        _wi.clear()
        _inputs_local = threading.local()
    with _waiting_lock:
        _state.pop("waiting_cache", None)
        _state.pop("waiting_memo", None)
        _state.pop("waiting_rows", None)
        _state.pop("inputs_hit", None)
    _state.pop("host_memo", None)
    _state.pop("host_clock", None)
    _state.pop("host_until", None)


def _wi_get(name: str, factory: Callable[[], Any]) -> Any:
    with _wi_lock:
        if name not in _wi:
            _wi[name] = factory()
        return _wi[name]


def _pending_rows() -> list[dict]:
    """The ledger's pending rows, re-read only when the ledger's committed revision moved (copies: callers may
    update them)."""
    led = ledger()
    token = core.revision_token(led.path)
    with _wi_lock:
        hit = _wi.get("pending")
    if token is None or hit is None or hit[0] != (str(led.path), token):
        rows = led.pending()
        if token is not None and core.revision_token(led.path) == token:
            with _wi_lock:
                _wi["pending"] = ((str(led.path), token), rows)
    else:
        rows = hit[1]
    return [dict(r) for r in rows]


def _transcript_vouched(conn: sqlite3.Connection) -> bool:
    """core ``transcript_key``'s trigger check: the db's triggers bump ``transcript_revision`` on every in-place
    rewrite an ``AckIndex`` can read (else a watermark could miss one: no reuse)."""
    names = tuple(core.TRANSCRIPT_TRIGGERS)
    sql = dict(conn.execute(f"SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND name IN "
                            f"({','.join('?' for _ in names)})", names).fetchall())
    return all(core._trigger_vouches(sql.get(name), needs) for name, needs in core.TRANSCRIPT_TRIGGERS.items())


_lineage_lock = threading.Lock()  # the tips memo is shared by the waiting and host threads


def _lineages(sids: list[str]) -> Optional[dict[str, list]]:
    """``{sid: lineage watermark}`` (``wi.lineage_key`` of the chat and its compression tip) for every chat, None
    when a state.db can't be read. The tip is looked up again only when the chain's end markers moved."""
    with _lineage_lock:
        # Reuse the assembled projection as well as the SQL rows. The stat is
        # only a process-local probe gate, exactly as in LineageWatch; the
        # published key remains the per-lineage content watermark (R11).
        def probe():
            return tuple((str(p), wi.file_stat(p)) for p in state_dbs())
        before = probe()
        key = (tuple(sids), before)
        with _wi_lock:
            hit = _wi.get("lineage_projection")
        if hit is not None and hit[0] == key:
            return hit[1]
        result = _lineages_locked(sids)
        after = probe()
        with _wi_lock:
            if result is not None and after == before:
                _wi["lineage_projection"] = (key, result)
            else:
                _wi.pop("lineage_projection", None)
        return result


def _lineages_locked(sids: list[str]) -> Optional[dict[str, list]]:
    watch = _wi_get("lineage", lambda: wi.LineageWatch(vouch=_transcript_vouched))
    with _wi_lock:
        tips: dict[str, tuple] = _wi.setdefault("tips", {})
    paths = state_dbs()

    def ids_of(sid: str) -> list[str]:
        hit = tips.get(sid)
        return [sid] + ([hit[1]] if hit and hit[1] and hit[1] != sid else [])

    def marker(marks: dict, ids: list[str]) -> Any:
        return [[i, [[n, list(w)[3:]] for n, w in marks.get(i, ())]] for i in ids]  # end_reason, child count

    want = {i for s in sids for i in ids_of(s)}
    marks = watch.watermarks(paths, want, _ro)
    if marks is None:
        return None
    moved = [s for s in sids if s not in tips or tips[s][0] != marker(marks, ids_of(s))]
    if moved:
        for sid in moved:
            try:
                tip = _compression_tip(sid)
            except Exception:
                return None
            tips[sid] = (None, tip)
        want = {i for s in sids for i in ids_of(s)}
        marks = watch.watermarks(paths, want, _ro)
        if marks is None:
            return None
        for sid in moved:
            tips[sid] = (marker(marks, ids_of(sid)), tips[sid][1])
    for sid in [s for s in tips if s not in set(sids)]:
        tips.pop(sid, None)
    return {sid: wi.lineage_key(marks, ids_of(sid)) for sid in sids}


def _board_revision(path: Path) -> int:
    token = core.revision_token(path, board=True)
    if token is None:
        raise wi.Unportable("local board revision unavailable")
    return token


def _host_row(row: dict) -> list:
    """A host-pass row as an input key: the whole row, except the observation clocks of its active unlink entries.
    Those advance by design on every healthy pass (``core.track_unlinked``) and the clock-only tick
    (``_clock_tick``) reads them from the live row, so their motion alone is no reason to re-judge anything."""
    unlinked = row.get("unlinked")
    if not isinstance(unlinked, dict):
        return sorted(row.items())
    plain = {k: ({f: x for f, x in v.items() if f not in _CLOCK_FIELDS}
                 if isinstance(v, dict) and "removed" not in v else v) for k, v in unlinked.items()}
    return sorted({**row, "unlinked": plain}.items())


def _settle_fields(row: dict) -> list:
    """The row fields settlement reads (``core.SETTLE_ROW_FIELDS``) as a key. Of ``unlinked`` it reads only the
    removed entries (``core.unlinked_removed``): an entry still being observed carries clocks the waker advances on
    every healthy pass (``core.track_unlinked``), and their motion alone settles nothing."""
    out = []
    for f in core.SETTLE_ROW_FIELDS:
        v = row.get(f)
        if f == "unlinked" and isinstance(v, dict):
            v = {k: e for k, e in v.items() if isinstance(e, dict) and "removed" in e}
        out.append([f, v])
    return out


def _input_parts(rows: list[dict], now: float, *, host: bool = False) -> dict[str, Any]:
    """Read local board revisions and transcript inputs for one reconciliation pass."""
    sids = [row["session_id"] for row in rows]
    lineages = _lineages(sids)
    if lineages is None:
        raise LookupError("a state.db is unreadable")
    boards = [[str(path), _board_revision(path)] for path in board_paths()]
    parts = {
        "v": [wi.VERSION, "local-host" if host else "local-waiting"],
        "scope": _waiting_scope(),
        "ledger": str(ledger().path),
        "rows": [[r["session_id"], _host_row(r) if host else _settle_fields(r)] for r in rows],
        "boards": boards,
        "lineage": [[sid, lineages[sid]] for sid in sids],
        "floor": int(now // wi.FLOOR_S),
    }
    if host:
        unseen = _unseen_counts()
        if unseen is None:
            raise LookupError("unseen subscriptions unreadable")
        parts["healthy"] = False
        parts["unseen"] = sorted(unseen.items())
        parts["row_inputs"] = {}
        for row in rows:
            sid = row["session_id"]
            ids = [entry[0] for entry in lineages[sid]]
            parts["row_inputs"][sid] = wi.strict_digest([
                _host_row(row), lineages[sid], sum(unseen.get(i, 0) for i in ids),
                boards,
                parts["scope"], parts["ledger"], parts["floor"],
            ])
    return parts


def waiting_inputs() -> Any:
    """Local fingerprint for waiting diagnostics. An unreadable input invalidates reuse."""
    if _off():
        return ["off"]
    # A failed fingerprint must never leave a successful old hit or 3-second answer eligible.
    _inputs_local.hit = None
    _inputs_local.failed = True
    unportable: Optional[Exception] = None
    with wi.accounting_pass("chat-closeout.waiting_inputs") as acct:
        try:
            # Observe the same boundary as accounting, including reader setup/cleanup failures.
            with _proof_pass():
                rows = _pending_rows()
                parts = _input_parts(rows, time.time())
                # Parts built here from plain JSON data are digested as they are; only core's values go through portable.
                key = [wi.portable(parts[k]) if k == "scope" else wi.strict_digest(parts[k]) for k in sorted(parts)]
        except sqlite3.OperationalError as exc:
            # Class-only counters hide the failing query. Record code and source sites, never the
            # exception message, SQL parameters, source text or full paths (those may be private).
            sites, tb = [], exc.__traceback__
            while tb is not None:
                code = tb.tb_frame.f_code
                sites.append(f"{Path(code.co_filename).name}:{tb.tb_lineno}:{code.co_name}")
                tb = tb.tb_next
            logger.warning("chat-closeout: waiting_inputs SQLite failure %s at %s",
                           getattr(exc, "sqlite_errorname", "OperationalError"), " > ".join(sites[-8:]))
            raise
        except wi.Unportable as exc:
            # The designed no-adoption signal (e.g. a zero-budget BoardLifecycleBusy board key): core recomputes
            # through ``waiting_source``. A fallback, not an error; it is re-raised below, outside the pass. Any
            # other exception still escapes inside the pass and counts as an error (with its class on newer cores).
            acct.fallback()
            sites, tb = [], exc.__traceback__
            while tb is not None:
                code = tb.tb_frame.f_code
                sites.append(f"{Path(code.co_filename).name}:{tb.tb_lineno}:{code.co_name}")
                tb = tb.tb_next
            logger.warning("chat-closeout: waiting_inputs no-adoption %s at %s",
                           type(exc).__name__, " > ".join(sites[-8:]))
            unportable = exc
    if unportable is not None:
        raise unportable
    # Core runs ``waiting_source`` right after a fingerprint it could not adopt: that pass reuses these reads. They
    # were taken before its own reads, so a change in between only re-runs the next pass, never hides one. Per
    # thread: the fingerprint and the pass that follows it run on one thread, and another thread's (older) reads
    # must never label this thread's answer.
    _inputs_local.hit = (time.monotonic(), rows, parts)
    _inputs_local.failed = False
    return key


def _waiting_scope() -> Any:
    return (str(_kanban_root()), _aurora_kanban_selected())


def _waiting_slots(name: str, scope: Any) -> dict:
    """Bound each scope partition to 32 LRU entries; caller holds _waiting_lock."""
    slots = _state.setdefault(name, {})
    if scope in slots:
        slots[scope] = slots.pop(scope)
    else:
        if len(slots) >= 32:
            del slots[next(iter(slots))]
        slots[scope] = None
    return slots


def _own_inputs_hit(pop: bool) -> Optional[tuple]:
    """This thread's fresh ``inputs_hit`` (``(rows, parts)``), else None; ``pop`` consumes it."""
    hit = getattr(_inputs_local, "hit", None)
    if hit is None:
        return None
    if pop:
        _inputs_local.hit = None
    scope = _waiting_scope()
    expected = list(scope) if scope is not None else None
    return (hit[1], hit[2]) if (hit[2].get("scope") == expected
                              and time.monotonic() - hit[0] <= INPUTS_REUSE_S) else None


def _waiting_row_key(lineages: Optional[dict[str, list]], floor: Any) -> Callable[[dict, Any], Optional[str]]:
    """Key settlement on the row, card values and transcript watermark."""
    def key(row: dict, cards: Any) -> Optional[str]:
        settle = {f: v for f, v in _settle_fields(row)}
        return wi.row_key({"session_id": row["session_id"], **settle}, cards,
                          (lineages or {}).get(row["session_id"]), extra=floor)
    return key


def waiting_source() -> dict[str, list[str]]:
    """Local diagnostics for chats whose cards settled before their close-out ran.
    Cached for 3 s (the session list polls). Single-flight: polls that arrive while a pass runs wait for it and
    share its answer instead of each starting their own.

    Change-proportional (WAITING-INPUTS.md): the answer is reused while every declared input is unchanged, and a
    pass after an input moved re-reconciles only the rows whose own key moved. Accounted as P1
    ``chat-closeout.waiting`` (rows = rows re-reconciled)."""
    if _off():
        return {}
    with _waiting_lock:
        scope = _waiting_scope()
        answers = _waiting_slots("waiting_cache", scope)
        memos = _waiting_slots("waiting_memo", scope)
        row_caches = _waiting_slots("waiting_rows", scope)
        if row_caches[scope] is None:
            row_caches[scope] = wi.RowCache()
        hit = answers[scope]
        raw = getattr(_inputs_local, "hit", None)
        memo = memos[scope]
        # Age limits read reuse, never invalidation: core's counts read or this lock can take longer than
        # INPUTS_REUSE_S. An expired newer fingerprint still forbids returning an older cached answer.
        moved = raw is not None and (memo is None or memo[0] != raw[2])
        failed = getattr(_inputs_local, "failed", False)
        _inputs_local.failed = False
        if failed:
            memos[scope] = None
            row_caches[scope].clear()
        if hit and time.monotonic() - hit[0] < 3.0 and not moved and not failed:
            return hit[1]
        with wi.accounting_pass("chat-closeout.waiting") as acct, _proof_pass():
            # One proof pass for the inputs and the reconcile: the watermark seeks and the proofs share connections.
            now = time.time()
            reuse = _own_inputs_hit(pop=True)
            try:
                if reuse is not None:
                    rows, parts = [dict(r) for r in reuse[0]], reuse[1]
                else:
                    rows = _pending_rows()
                    parts = _input_parts(rows, now)
            except Exception:
                logger.debug("chat-closeout: waiting inputs unavailable; full pass", exc_info=True)
                rows, parts = None, None
                acct.fallback()
            memo = memos[scope]
            if parts is not None and memo is not None and memo[0] == parts:
                acct.skip()
                answers[scope] = (time.monotonic(), memo[1])
                return memo[1]
            input_moved = parts is not None
            acct.change(input_moved)
            category = "waiting_moved" if input_moved else "waiting_fallback"
            with wi.accounting_pass(f"chat-closeout.{category}") as detail:
                stats: dict[str, int] = {}
                try:
                    # Settlement only: no per-card handoff/ask subqueries.
                    reader = _pass_reader(light=True, rows=rows)
                    if parts is None:
                        out = core.pending_closeouts(ledger(), reader, proof=session_proof, fields=core.SETTLE_ROW_FIELDS)
                    else:
                        lineages = dict(parts["lineage"])
                        out = core.pending_closeouts(ledger(), reader, proof=session_proof, rows=rows,
                                                     row_key=_waiting_row_key(lineages, parts["floor"]),
                                                     cache=row_caches[scope], stats=stats,
                                                     fields=core.SETTLE_ROW_FIELDS)
                except Exception:
                    logger.debug("chat-closeout waiting source failed", exc_info=True)
                    out, parts = {}, None
                    acct.fallback()
                    detail.fallback()
                acct.rows(stats.get("recomputed", 0))
                detail.change(input_moved)
                if not input_moved:
                    detail.fallback()
                detail.rows(stats.get("recomputed", 0))
            memos[scope] = (parts, out) if parts is not None else None
        answers[scope] = (time.monotonic(), out)
        return out


# ---- the backend thread: close-out waker + watchdog -------------------------------------------------------------
def _server():
    """The tui_gateway server module when this process is a Desktop/TUI backend that can wake chats, else None."""
    mod = sys.modules.get("tui_gateway.server")
    return mod if mod is not None and hasattr(mod, "_wake_session_turn") else None


_wake_or_sideband = core.wake_or_sideband


def _lineage(sid: str) -> list[str]:
    ids = [sid]
    try:
        tip = _compression_tip(sid)
        if tip and tip not in ids:
            ids.append(tip)
    except ImportError:  # standalone logic has no persistence reader
        pass
    except Exception:
        logger.debug("chat-closeout: lineage unavailable", exc_info=True)
        return []
    return ids


def _unseen_counts() -> Optional[dict[str, int]]:
    """Pending notification evidence from the local notifier's event vocabulary."""
    if _aurora_kanban_selected():
        return None
    try:
        from tui_gateway.session_notifications import _KANBAN_NOTIFY_KINDS
        return core.unseen_counts(board_paths(), _KANBAN_NOTIFY_KINDS)
    except Exception:
        logger.debug("chat-closeout: unseen counts unavailable", exc_info=True)
        return None


def wake_tick(*, now: Optional[float] = None, wake: Optional[Callable[..., str]] = None,
              unseen: Optional[dict[str, int]] = None, last_user: Optional[Callable[[list[str]], float]] = None,
              read: Optional[Callable[[list[str]], dict]] = None,
              proof: Optional[Callable[[str, str, dict], bool]] = None, mono: Optional[float] = None,
              healthy: Optional[Callable[[], bool]] = None, only: Optional[set[str]] = None,
              live: Optional[set[str]] = None) -> list[dict]:
    """One close-out pass over the ledger. Returns what it did (for logs/tests). One remote-inventory read per
    tick, shared by every pending row, and one ``_proof_pass`` (state.db connections, compression tips and
    transcript proofs shared by every row, as the sidebar's waiting pass does). ``healthy`` (default: the pass
    reader's ``healthy``) says whether this pass observes missing entries (``core.track_unlinked``).

    ``only``: a residual pass (this process does not hold the host lease, see ``run_pass``): just the ledger rows
    of these chat ids (the ones live in this process), read by primary key, and nothing at all when none is
    pending. Such a pass may retry a chat another process's wake was refused for: that refusal said "not live
    there", and the chat is live here. ``live``: the chats live in this process during a full (host) pass. The
    same holds for them, so a lease holder that took over does not wait out the refusals its predecessor recorded
    for its own chats."""
    rows = None
    if only is not None:
        rows = ledger().pending_for(only)
        if not rows:
            return []
        if read is None:
            read = _pass_reader(rows=rows)
    with wi.accounting_pass("chat-closeout.wake_tick") as acct, _proof_pass():
        # Host keys (WAITING-INPUTS.md) only for a real full pass: injected readers/proofs/clocks (tests, the
        # residual pass's own rows) see no shortcut.
        keyed = (only is None and read is None and proof is None and now is None and unseen is None
                 and healthy is None and mono is None)
        parts = memo = None
        if keyed:
            t0 = time.time()
            try:
                rows = _pending_rows()
                parts = _input_parts(rows, t0, host=True)
                parts["live"] = sorted(live or ())
            except Exception:
                logger.debug("chat-closeout: host inputs unavailable; full pass", exc_info=True)
                rows, parts = None, None
                acct.fallback()
            _state["host_inputs"] = ({"mono": time.monotonic(), "parts": parts, "rows": rows}
                                     if parts is not None else None)  # the tick's owner wake and watchdog reuse them
            memo = _state.get("host_memo")
            if (parts is not None and memo is not None and memo == parts
                    and t0 < _state.get("host_until", float("inf"))):
                acct.skip()  # every row was quiet, or idle until a later deadline, under exactly these inputs
                return []
            clock = _state.get("host_clock")
            if parts is not None and clock is not None and clock["parts"] == parts and t0 < clock["until"]:
                wrote = _clock_tick(clock, rows or [], t0, time.monotonic(), healthy)
                if wrote is not None:
                    # Only the unlink observation clocks are active: they are written (they carry accrued healthy
                    # time across gaps and processes), nothing else runs. A skip, with its own pass for the live read.
                    acct.skip()
                    with wi.accounting_pass("chat-closeout.wake_tick_clock") as clk:
                        clk.rows(len(clock["cards"]))
                        clk.change(bool(wrote))
                    return []
        pre_keys = None
        pre_cache = None
        if parts is not None:
            pre_cache = _wi_get("host_pre_rows", dict)
            all_rows = rows or []
            keep = {r["session_id"] for r in all_rows}
            for sid in set(pre_cache) - keep:
                pre_cache.pop(sid)
            pre_keys = {sid: wi.strict_digest([key, sid in (live or set())])
                        for sid, key in parts["row_inputs"].items()}
            candidates = []
            clock_count = clock_writes = 0
            for row in all_rows:
                sid = row["session_id"]
                hit = pre_cache.get(sid)
                if hit is not None and hit[0] == pre_keys[sid] and t0 < hit[1]["until"]:
                    fact = hit[1]
                    if "cards" not in fact:
                        continue
                    wrote = _clock_tick({"cards": {sid: fact["cards"]}, "healthy": fact["healthy"]},
                                        [row], t0, time.monotonic(), healthy)
                    if wrote is not None:
                        clock_count += 1
                        clock_writes += wrote
                        continue
                pre_cache.pop(sid, None)
                candidates.append(row)
            if clock_count:
                with wi.accounting_pass("chat-closeout.wake_tick_clock") as clk:
                    clk.rows(clock_count)
                    clk.change(bool(clock_writes))
            if not candidates:
                acct.skip()
                return []
            rows = candidates
            read = _pass_reader(rows=rows)
        elif keyed and rows is not None:
            read = _pass_reader(rows=rows)
        stats: dict[str, Any] = {}
        done = _wake_tick(now=now, wake=wake, unseen=unseen, last_user=last_user, read=read, proof=proof,
                          mono=mono, healthy=healthy, rows=rows, live=only if only is not None else live,
                          lineages=dict(parts["lineage"]) if parts is not None else None, stats=stats,
                          pre_keys=pre_keys)
        if pre_cache is not None and stats.get("complete"):
            for sid, fact in stats.get("facts", {}).items():
                pre_cache[sid] = (pre_keys[sid], fact)
        acct.rows(stats.get("recomputed", 0))
        acct.change(bool(done) or bool(stats.get("wrote")))
        if not keyed:
            return done  # injected/residual passes never adopt or invalidate full-host memos
        clock_rows = stats.get("clock") or {}
        quiet = parts is not None and stats.get("complete") and not done \
            and stats.get("recomputed", 0) == stats.get("quiet", 0) + stats.get("idle", 0) + len(clock_rows) \
            and not stats.get("wrote")
        until = stats.get("until", float("inf"))
        _state["host_memo"] = parts if quiet and not clock_rows else None
        _state["host_until"] = until
        _state["host_clock"] = ({"parts": parts, "until": until, "cards": clock_rows,
                                 "healthy": bool(stats.get("healthy"))}
                                if quiet and clock_rows else None)
        if pre_cache is not None:
            # The full-host shortcut must include skipped clock siblings too, not just this tick's candidates.
            facts = {sid: pre_cache[sid][1] for sid in pre_keys
                     if sid in pre_cache and pre_cache[sid][0] == pre_keys[sid]}
            complete = len(facts) == len(pre_keys) and bool(stats.get("complete")) and not done
            until = min((f["until"] for f in facts.values()), default=float("inf"))
            clocks = {sid: f["cards"] for sid, f in facts.items() if "cards" in f}
            health = {f["healthy"] for f in facts.values() if "cards" in f}
            _state["host_memo"] = parts if complete and not clocks else None
            _state["host_until"] = until
            _state["host_clock"] = ({"parts": parts, "until": until, "cards": clocks,
                                      "healthy": next(iter(health))}
                                     if complete and clocks and len(health) == 1 else None)
        return done


def _clock_tick(clock: dict, rows: list[dict], now: float, mono: float, healthy: Optional[Callable[[], bool]]
                ) -> Optional[int]:
    """A host tick whose inputs equal the last judged pass's (``clock["parts"]``; every other row quiet or idle until
    its own deadline) and in which only the unlink observation clock of the rows in ``clock["cards"]`` is active:
    run ``core.track_unlinked`` on each against the cards as last read (same inputs, so the same cards) and write
    its clock. Nothing is queried, judged or proved. Returns the number of clock writes, or None when this is not
    such a tick (coverage is unavailable, an entry reached removal, or ``healthy`` was injected): the
    caller then runs the full pass and nothing was written here."""
    led = ledger()
    if healthy is not None or not clock["healthy"]:
        return None
    writes = []
    for row in rows:
        cards = clock["cards"].get(row["session_id"])
        if cards is None:
            continue
        fix = core.track_unlinked(row, cards, healthy=lambda: clock["healthy"], now=now, mono=mono)
        if set(fix) - {"unlinked"}:
            return None
        if fix:
            writes.append((row["session_id"], fix))
    for sid, fix in writes:
        led.write(sid, **fix)
    return len(writes)


def _idle_until(row: dict, last_user_at: float, now: float) -> float:
    """The next moment the clock alone can change a not-due row's verdict: the end of the chat's typing quiet
    period, or the oldest wake leaving the hourly cap's window (the earliest such moment: never late)."""
    until = float("inf")
    if last_user_at and 0 <= now - float(last_user_at) < core.USER_QUIET_S:
        until = float(last_user_at) + core.USER_QUIET_S
    wakes = [float(t) for t in row.get("wakes") or [] if 0 <= now - float(t) < 3600]
    if wakes:
        until = min(until, min(wakes) + 3600.0)
    return until


def _host_row_key(row: dict, cards: Any, lineages: Optional[dict[str, list]], now: float,
                  unseen: Optional[dict[str, int]] = None) -> Optional[str]:
    """A host-pass row's inputs: the whole ledger row, its cards as read (full read), its lineage watermark and
    the floor bucket (a missed input is re-judged within ``FLOOR_S``)."""
    if lineages is None:
        return None
    # Unseen notices may belong to subscribed cards outside the batch. A warm row must re-judge when delivery
    # clears them, even when its own cards and transcript did not move (the host memo alone is not sufficient).
    return wi.row_key(row, cards, lineages.get(row["session_id"]),
                      extra=[int(now // wi.FLOOR_S), sorted((unseen or {}).items())])


def _row_quiet(row: dict, cards: Any) -> bool:
    """Nothing time-judged can make this row act: no close-out or ask key (so no quiet period, wake cap or claim
    applies), no unlinked entry and no missing or stranded batch entry (whose clocks age every healthy pass)."""
    if row.get("unlinked") or row.get("closing") is not None:
        return False
    if core.pending_key(row, cards) or core.ask_relay_key(row, cards):
        return False
    uncertain = getattr(cards, "uncertain", frozenset())
    return not any((cards.get(k) is None and k not in uncertain) or core.is_stranded(cards.get(k))
                   for k in row.get("batch") or [])


def _wake_tick(*, now, wake, unseen, last_user, read, proof, mono=None, healthy=None, rows=None,
               live=None, lineages=None, stats=None, pre_keys=None) -> list[dict]:
    now = time.time() if now is None else now
    mono = time.monotonic() if mono is None else mono
    stats = {} if stats is None else stats
    read = read or _pass_reader()
    healthy = healthy or getattr(read, "healthy", None) or (lambda: False)
    if wake is None:
        srv = _server()
        if srv is None:
            return []
        wake = srv._wake_session_turn
    unseen = _unseen_counts() if unseen is None else unseen
    if unseen is None:
        return []
    last_user = last_user or (lambda ids: core.last_user_at(state_dbs(), ids, pool=_pass_pool()))
    led = ledger()
    live = live or set()  # chats live in this process: a refusal another process recorded does not hold them off
    done: list[dict] = []
    quiet_rows = _wi_get("host_rows", wi.RowCache)
    pending = led.pending() if rows is None else rows
    for row in pending:
        sid = row["session_id"]
        # A returned post hook may still own the strict stamp. Neither a
        # closeout nor an ask-relay claim may overtake it. This is unjudged:
        # do not cache a quiet/idle verdict, and retry on the next tick.
        if not _flush_turn_end(sid, timeout=0):
            continue
        # pending/rows may have been captured while the stamp was running.
        # If it finished just before the barrier, judge the committed row.
        row = led.get(sid)
        if row is None:
            continue
        cards = core.canonical_view(read(row["batch"]))
        hkey = _host_row_key(row, cards, lineages, now, unseen)
        hit = quiet_rows.get(sid, hkey) if pre_keys is None else None
        if hit is not None:
            # Quiet under exactly these inputs last pass: the same reads decide the same nothing. An idle row
            # (``hit[1]`` a deadline) decides nothing until its own clock says so.
            if hit[1] is True:
                continue
            if now < hit[1]:
                stats["until"] = min(stats.get("until", float("inf")), hit[1])
                continue
        quiet_rows.put(sid, None, None)
        dirty = False  # this row wrote something besides its unlink observation clock
        clock_only = False
        stats["recomputed"] = stats.get("recomputed", 0) + 1
        if _session_source(sid).lower() in SKIP_PLATFORMS:
            # A worker/cron transcript is not a chat: it cannot be resumed (resume is refused), so a ledger row for
            # it (stamped by a turn that ran without HERMES_KANBAN_TASK) would retry and raise ask-failed forever.
            led.write(sid, batch=[], open=[], failure_since=None, retry_after=0)
            stats["wrote"] = stats.get("wrote", 0) + 1
            logger.info("chat-closeout: dropped ledger row of non-chat session %s", sid)
            continue
        if _session_gone(sid):
            # A deleted chat (e.g. a worker's throwaway Desktop test chat) can never take a close-out turn, so its
            # row would sit pending and the watchdog would file a no-closeout card for nobody.
            led.write(sid, batch=[], open=[], failure_since=None, retry_after=0)
            stats["wrote"] = stats.get("wrote", 0) + 1
            logger.info("chat-closeout: dropped ledger row of deleted chat %s", sid)
            continue
        fix = core.reconcile(row, cards)
        fix.update(_reconcile_asks(sid, {**row, **fix}, cards))
        fix.update(core.track_unlinked({**row, **fix}, cards, healthy=healthy, now=now, mono=mono))
        fix.update(core.reconcile_done({**row, **fix}, cards,
                                       lambda t, c, sid=sid: (proof or session_proof)(sid, t, c)))
        fixed = {**row, **fix}
        if (row.get("failure_since") is not None and fixed.get("closing") is None
                and not core.pending_key(fixed, cards) and not core.ask_relay_key(fixed, cards)):
            # Nothing is left to deliver (the chat told the asks itself, or they were answered): the failure
            # episode is over. Kept, a later unrelated ask would inherit this age and the watchdog would file it
            # as undelivered for days within minutes of being asked (card t_01a1d95b5eae0f44).
            fix["failure_since"] = None
        if fix:
            led.write(sid, **fix)
            if set(fix) == {"unlinked"}:
                # Only the observation clock advanced (``core.track_unlinked``): it carries accrued healthy time, so
                # it is written every pass, but it is not a verdict (the next tick may replay it, ``_clock_tick``).
                clock_only = True
                stats["clock_wrote"] = stats.get("clock_wrote", 0) + 1
            else:
                dirty = True
                stats["wrote"] = stats.get("wrote", 0) + 1
            row = {**row, **fix}
            if not row["batch"] and not core.unlinked_removed(row):
                continue
        elif _row_quiet(row, cards):
            quiet_rows.put(sid, hkey, True)
            stats["quiet"] = stats.get("quiet", 0) + 1
            if pre_keys is not None:
                stats.setdefault("facts", {})[sid] = {"until": float("inf")}
            continue
        key = core.pending_key(row, cards)
        if key and key != row.get("settled_sig"):
            led.write(sid, settled_sig=key, settled_at=now)
            dirty = True
            stats["wrote"] = stats.get("wrote", 0) + 1
        ids = _lineage(sid)
        if key and core.wakes_last_hour(row, now) >= core.MAX_WAKES_PER_HOUR:
            if _state.setdefault("capped", {}).get(sid) != key:
                _state["capped"][sid] = key
                logger.warning("chat-closeout: %s hit the %d wakes/hour cap; close-out deferred", sid,
                               core.MAX_WAKES_PER_HOUR)
        n_unseen, user_at = sum(unseen.get(i, 0) for i in ids), last_user(ids)
        due = core.closeout_due(row, cards, unseen=n_unseen, last_user_at=user_at, now=now)
        if not due:
            relay = core.ask_relay_due(row, cards, unseen=n_unseen, last_user_at=user_at, now=now)
            if relay and led.claim(sid, relay, now, over_foreign_refusal=sid in live):
                done.append(_relay(led, sid, row, cards, relay, now, wake))
            elif not relay and not dirty and lineages is not None and hkey is not None:
                # Judged and nothing to do: not due, nothing claimed or written (beyond a clock). Under these
                # inputs the verdict holds until the quiet period or the wake-cap window ends.
                until = _idle_until(row, user_at, now) if (key or core.ask_relay_key(row, cards)) else float("inf")
                stats["until"] = min(stats.get("until", float("inf")), until)
                if clock_only:
                    stats.setdefault("clock", {})[sid] = cards
                    stats["healthy"] = bool(healthy())
                else:
                    quiet_rows.put(sid, hkey, until)
                    stats["idle"] = stats.get("idle", 0) + 1
                if pre_keys is not None:
                    fact = {"until": until}
                    if clock_only:
                        fact.update(cards=cards, healthy=bool(healthy()))
                    stats.setdefault("facts", {})[sid] = fact
            continue
        if not led.claim(sid, due, now, over_foreign_refusal=sid in live):
            continue
        new_ids = core.uncovered(row, cards)
        # Mark the batch covered and the turn as a close-out BEFORE it starts: the turn's own end (or a card it
        # creates) must never read as a fresh settled batch.
        wakes = [t for t in row.get("wakes") or [] if 0 <= now - float(t) < 3600] + [now]
        prompt = core.closeout_prompt(row, cards, now=now,  # names each unlinked entry
                                      named=_named_cards(read, row, cards))
        led.write(sid, covered=set(row.get("covered") or []) | set(new_ids), closing=sorted(row["batch"]),
                  wakes=wakes, wake_count=int(row.get("wake_count") or 0) + 1,
                  unlinked=core.briefed(row.get("unlinked"), now))
        wake_error = None
        try:
            result = _wake_or_sideband(
                wake, sid, prompt,
                event_kind="chat_closeout",
                display_metadata={"display_text": core.notice_text(row, cards), "closeout": True,
                                  "task_ids": sorted(row["batch"])},
                label="chat-closeout",
            )
        except Exception as exc:
            wake_error = exc
            logger.warning("chat-closeout: wake failed for %s", sid, exc_info=True)
            result = "error"
        if result == "started":
            led.write(sid, wake_result="started", failure_since=None, retry_after=0)
            logger.info("chat-closeout: woke %s for its close-out (%d cards settled, %d new; wake #%d)", sid,
                        len(row["batch"]), len(new_ids), int(row.get("wake_count") or 0) + 1)
        else:
            # busy/refused/error: undo the coverage + count; a later tick (or the owning backend) retries
            led.write(sid, covered=set(row.get("covered") or []), closing=None, wakes=row.get("wakes") or [],
                      wake_count=int(row.get("wake_count") or 0), unlinked=row.get("unlinked") or {})
            result, backoff = _failure_backoff(sid, result, now, error=wake_error)
            led.release(sid, due, result, now=now, backoff=backoff)
            logger.info("chat-closeout: close-out wake of %s deferred (%s)", sid, result)
        done.append({"session_id": sid, "result": result, "sig": due})
    stats["complete"] = True  # every pending row was judged (an early return leaves no host memo)
    return done


def _pass_pool() -> Optional["core.ReadPool"]:
    res = getattr(_pass_local, "res", None)
    return res["pool"] if res is not None else None


@contextlib.contextmanager
def _ro(path: Path):
    """A read-only connection: the running pass's pooled one (left open), else a fresh one closed after use."""
    pool = _pass_pool()
    if pool is not None:
        yield pool.get(path)
        return
    c = core.ro_connect(path)
    try:
        yield c
    finally:
        c.close()


def _session_scope(sid: str) -> tuple[Optional[Path], str]:
    for path in state_dbs():
        with _ro(path) as c:
            if c.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone():
                return path, path.parent.name if path.parent.parent.name == "profiles" else "default"
    return None, "default"


# Interactive ids (YYYYMMDD_HHMMSS_hex) and Desktop/worker local creation receipts
# (hermes_state_keys.local_identity: "local-" + sha256 hex).
_HERMES_SID = re.compile(r"^(?:\d{8}_\d{6}_[0-9a-f]{6,}|local-[0-9a-f]{64})$")


def _session_gone(sid: str) -> bool:
    """True only on positive evidence the chat was deleted: a Hermes-format chat id that no state DB holds, every
    store read cleanly (a failed read is unknown, never gone). Non-Hermes ids (remote/legacy keys) never count."""
    if not _HERMES_SID.match(sid or ""):
        return False
    paths = state_dbs()
    if not paths:
        return False
    for path in paths:
        try:
            with _ro(path) as c:
                if c.execute("SELECT 1 FROM sessions WHERE id=?", (sid,)).fetchone():
                    return False
        except Exception:
            return False
    return True


def _session_source(sid: str) -> str:
    """state.db ``sessions.source`` of ``sid`` ('' when unknown)."""
    path, _ = _session_scope(sid)
    if path is None:
        return ""
    try:
        with _ro(path) as c:
            r = c.execute("SELECT source FROM sessions WHERE id=?", (sid,)).fetchone()
        return (r[0] or "") if r else ""
    except Exception:
        return ""


QUOTA_RECHECK_S = 3600  # a quota-walled chat is re-tried at most hourly (the user may switch its model meanwhile)


def _quota_wall(sid: str, now: Optional[float] = None) -> Optional[float]:
    """Read the pinned profile's persisted OAuth cooldown without loading the live pool."""
    now = time.time() if now is None else now
    try:
        from agent.credential_pool import AUTH_TYPE_OAUTH, CredentialPool, PooledCredential
        from hermes_cli.auth import read_credential_pool
        from persistence import SessionId
        from persistence_assembly import open_persistence_reader, profile_scope, store_location

        scope = profile_scope()
        path, _ = _session_scope(sid)
        if path is None or path.resolve() != store_location(scope):
            return None
        with open_persistence_reader(scope.profile_dir) as reader:
            route = reader.sessions.get_model_config_value(SessionId(sid), "model_routing")
        if not isinstance(route, dict) or route.get("exact_pin") is not True or route.get("billing_group") != "subscription":
            return None
        provider, model = route.get("selected_provider"), route.get("selected_model")
        if not isinstance(provider, str) or not provider or not isinstance(model, str) or not model:
            return None
        entries = [
            PooledCredential.from_dict(provider, row) for row in read_credential_pool(provider)
            if isinstance(row, dict) and row.get("auth_type") == AUTH_TYPE_OAUTH
            and isinstance(row.get("id"), str) and row["id"]
        ]
        limit = CredentialPool(provider, entries).limit_state([model]) or {}
        reset = limit.get("resets_at") if limit.get("scope") == "account" else limit.get("models", {}).get(model)
        if isinstance(reset, (int, float)) and not isinstance(reset, bool) and math.isfinite(reset) and reset > now:
            return float(reset)
    except Exception:
        logger.debug("chat-closeout: quota-wall probe failed for %s", sid, exc_info=True)
    return None


def _wake_failure_reset(sid: str, now: float, error: Optional[Exception] = None) -> Optional[float]:
    """Prefer the recorded failure clock over an independent pool snapshot."""
    try:
        if error is not None:
            from agent.error_surface import build_error_surface_from_exception

            surface = build_error_surface_from_exception(error) or {}
            reset = surface.get("resets_at")
            if (surface.get("code") in ("rate_limit", "usage_window") and isinstance(reset, (int, float))
                    and not isinstance(reset, bool) and math.isfinite(reset) and reset > now):
                return float(reset)
            return None
        srv = _server()
        if srv is None:
            return None
        live = srv._find_live_session_by_key(sid)
        if live is None:
            tip = _canonical_session(sid)
            live = srv._find_live_session_by_key(tip) if tip != sid else None
        session = live[1] if live else {}
        failure = session.get("agent_failure") or {}
        reset = failure.get("failure_resets_at") if session.get("agent_error") else None
        if isinstance(reset, (int, float)) and not isinstance(reset, bool) and math.isfinite(reset) and reset > now:
            return float(reset)
    except Exception:
        logger.debug("chat-closeout: build-failure clock unavailable for %s", sid, exc_info=True)
    return None


def _quota_wait(row: dict, now: float) -> bool:
    """Persisted quota clocks are authoritative across processes until retry is due."""
    return row.get("wake_result") == "quota" and (
        float(row.get("retry_after") or 0) > now or bool(_quota_wall(row["session_id"], now)))


def _failure_backoff(sid: str, result: str, now: float, *, error: Optional[Exception] = None) -> tuple[str, float]:
    """(result, backoff) for a failed wake: ``quota`` with an hourly-capped wait to the reset when the chat's exact
    pin is quota-walled, else the plain result with the claim TTL (0 for busy)."""
    if result == "busy":
        return result, 0
    if result == "error" and (reset := _wake_failure_reset(sid, now, error) or _quota_wall(sid, now)):
        return "quota", max(1.0, min(reset - now, QUOTA_RECHECK_S))
    return result, owner_wake.CLAIM_TTL_S


def _moved_owner(sid: str) -> Optional[str]:
    path, _ = _session_scope(sid)
    return routing.moved_owner(sid, db_path=path)


def _handoff_ask(led, sid: str, gateway: str, key: str, prompt: str, now: float) -> str:
    _, profile = _session_scope(sid)
    return routing.handoff(led, sid, gateway, key, prompt, now, profile=profile)


def _quoted_now(sid: str, card: Optional[dict]) -> bool:
    """``core.quoted_ask`` on fresh connections (no pass pool): did a delivered reply after the card's block quote its
    ask? Any read failure is False (the ordinary relay)."""
    try:
        return bool(card) and core.quoted_ask(state_dbs(), _lineage(sid), card)
    except Exception:
        logger.debug("chat-closeout: pre-delivery quote check failed for %s", sid, exc_info=True)
        return False


def _relay(led, sid: str, row: dict, cards: dict, key: str, now: float, wake: Callable[..., str]) -> dict:
    """Ask relay: ONE turn telling the chat a batch card waits on the user while other batch cards still work. The
    asked cards are covered and their premises recorded BEFORE the turn (it is not a close-out: no ``closing``, the
    working cards keep their own close-out); a failed wake undoes both."""
    cands = core.ask_candidates(row, cards)
    # Re-prove right before delivery, with a fresh read (not the pass's pooled one): a relay deferred while the chat
    # was busy is delivered later, and the reply that ended that busy turn may already quote the ask verbatim (MacBook
    # chat ..bef6c6: a card's ask was relayed again 21 s after a reply quoted it). A quoted ask is learned exactly as
    # the pass's reconcile learns it; nothing left to tell is no turn at all.
    quoted = [(t, p) for t, p in cands if _quoted_now(sid, cards.get(t))]
    if quoted:
        learned = {"relayed": set(row.get("relayed") or []) | {p for _, p in quoted},
                   "covered": set(row.get("covered") or []) | {t for t, _ in quoted}}
        led.write(sid, **learned)
        row = {**row, **{k: sorted(v) for k, v in learned.items()}}
        cands = [c for c in cands if c not in quoted]
        logger.info("chat-closeout: ask relay to %s dropped for %s: a reply after the block already quoted it", sid,
                    ", ".join(t for t, _ in quoted))
        if not cands:
            led.write(sid, claim_sig=None, wake_result="quoted", retry_after=0, failure_since=None)
            return {"session_id": sid, "result": "quoted", "sig": key, "ask_relay": []}
    ids = [t for t, _ in cands]
    batch = set(row.get("batch") or [])
    before = {k: row.get(k) for k in ("covered", "relayed", "wakes", "wake_count")}
    wakes = [t for t in row.get("wakes") or [] if 0 <= now - float(t) < 3600] + [now]
    relayed = {p for p in row.get("relayed") or [] if p.rsplit("@", 1)[0] in batch} | {p for _, p in cands}
    led.write(sid, covered=set(row.get("covered") or []) | set(ids), relayed=relayed, wakes=wakes,
              wake_count=int(row.get("wake_count") or 0) + 1)
    wake_error = None
    try:
        gateway = _moved_owner(sid)
        prompt = core.ask_relay_prompt(row, cards, ids, now=now)
        for tid in ids:  # detection: the coach counts stale relays from these lines (self-heal agent-792a49aa96)
            age = core.ask_age_s(cards.get(tid) or {}, now)
            logger.info("chat-closeout: ask_relay aged=%s card=%s session=%s",
                        "unknown" if age is None else f"{age / 3600:.1f}", tid, sid)
        if gateway:
            result = _handoff_ask(led, sid, gateway, key, prompt, now)
        else:
            result = _wake_or_sideband(
                wake, sid, prompt,
                event_kind="ask_relay",
                display_metadata={"display_text": core.ask_notice_text(cards, ids), "ask_relay": True,
                                  "task_ids": ids},
                label="chat-closeout",
            )
    except Exception as exc:
        wake_error = exc
        logger.warning("chat-closeout: ask relay wake failed for %s", sid, exc_info=True)
        result = "error"
    if result in ("started", "forwarded"):
        led.write(sid, wake_result=result, failure_since=None, retry_after=0)
        logger.info("chat-closeout: relayed %d ask(s) to %s while %d card(s) still work (%s)", len(ids), sid,
                    sum(1 for t in batch if not core.is_settled(cards.get(t))), ", ".join(ids))
    else:
        led.write(sid, covered=set(before["covered"] or []), relayed=set(before["relayed"] or []),
                  wakes=before["wakes"] or [], wake_count=int(before["wake_count"] or 0))
        result, backoff = _failure_backoff(sid, result, now, error=wake_error)
        led.release(sid, key, result, now=now, backoff=backoff)
        logger.info("chat-closeout: ask relay to %s deferred (%s)", sid, result)
    return {"session_id": sid, "result": result, "sig": key, "ask_relay": ids}


def wake_log() -> "owner_wake.WakeLog":
    path = os.environ.get("CHAT_CLOSEOUT_OWNER_WAKE_DB") or str(_kanban_root() / "cache" / "chat-closeout" / "owner-wake.db")
    if _state.get("wake_log_path") != path:
        _state.update(wake_log_path=path, wake_log=owner_wake.WakeLog(Path(path)))
    return _state["wake_log"]


@contextlib.contextmanager
def _lineage_reader():
    """Yield a tip lookup while retaining its read-only store context (including across a proof pass)."""
    from persistence import SessionId
    from persistence_assembly import open_persistence_reader, profile_scope

    with open_persistence_reader(profile_scope().profile_dir) as store:
        yield lambda sid: store.lineage.tip(SessionId(sid))


def _compression_tip(sid: str) -> Optional[str]:
    """One read-only store and one lookup per session in a proof pass; always closed on pass exit."""
    res = getattr(_pass_local, "res", None)
    if res is not None:
        if sid not in res["tips"]:
            if res["db"] is None:
                res["db"] = res["reader_stack"].enter_context(_lineage_reader())
            res["tips"][sid] = res["db"](sid)
        return res["tips"][sid]
    with _lineage_reader() as tip:
        return tip(sid)


def owner_wake_tick(*, now: Optional[float] = None, cards: Optional[list[dict]] = None,
                    wake: Optional[Callable[..., str]] = None,
                    chat_info: Optional[Callable[[str], Optional[dict]]] = None,
                    supervise: Optional[Callable[[list[dict], str, str], str]] = None,
                    last_user: Optional[Callable[[str], float]] = None,
                    dependents: Optional[Callable[[dict], list[str]]] = None,
                    relay_refused: bool = False) -> list[dict]:
    """Run the owner-wake policy only with explicitly supplied execution observations."""
    # Local task status does not identify a qualified execution observation.
    # An unobserved park cannot authorize a supervise turn or card creation.
    if cards is None:
        return []
    if wake is None:
        srv = _server()
        wake = srv._wake_session_turn if srv is not None else None
    if dependents is None:
        dependents = owner_wake.dependents_from(board_paths)
    done = owner_wake.tick(
        dependents=dependents,
        cards=cards, wake=wake, log=wake_log(),
        chat_info=chat_info or owner_wake.chat_info_from(state_dbs, _compression_tip),
        supervise=supervise or owner_wake.supervise_on_board,
        last_user=last_user or (lambda sid: core.last_user_at(state_dbs(), _lineage(sid))), now=now,
        canonical=_canonical_session, relay_refused=relay_refused)
    return done


def _host_inputs(max_age_s: float = 20.0) -> Optional[dict]:
    """This tick's host-pass inputs (``wake_tick`` read them: rows and content keys), None when it did not or they
    are older than one tick's work. A pass that reuses them can only be a tick late to a change in between."""
    hi = _state.get("host_inputs")
    if hi is None or time.monotonic() - hi["mono"] > max_age_s:
        return None
    return hi


def owner_relay_tick(live: set[str], *, now: Optional[float] = None,
                     wake: Optional[Callable[..., str]] = None) -> list[dict]:
    """Residual owner wake: take the host pass's relays for chats live in this process (``owner_wake.take_relays``)."""
    if wake is None:
        srv = _server()
        wake = srv._wake_session_turn if srv is not None else None
    return owner_wake.take_relays(live=live, wake=wake, log=wake_log(), now=now)


def _canonical_session(sid: str) -> str:
    """The chat a session id belongs to now: its compression tip, else itself."""
    try:
        return _compression_tip(sid) or sid
    except Exception:
        return sid


MAX_POST_ATTEMPTS = 3  # failed card filings per incident key before one ERROR and no more retries


def _incident_session(key: str) -> Optional[str]:
    """The chat a watchdog incident key is about: named in the key, or (handoff keys) in its handoff row."""
    parts = key.split(":")
    if len(parts) == 4 and parts[1] in ("unseen", "no-closeout", "ask-failed", "stuck"):
        return parts[2] or None
    if len(parts) == 3 and parts[1] == "handoff":
        try:
            conn = routing._conn(ledger())
            try:
                row = conn.execute("SELECT session_id FROM handoffs WHERE id=?", (parts[2],)).fetchone()
            finally:
                conn.close()
            return (row[0] or None) if row else None
        except Exception:
            logger.debug("chat-closeout: handoff session lookup failed for %s", key, exc_info=True)
    return None


def file_card(title: str, body: str, key: str) -> str:
    """One Kanban card per stuck-chat incident on this gateway's default board (agent-fixable state belongs on the
    board, never the Inbox). ``key`` is the idempotency key, so a repeat of the same incident reuses the card."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    if _aurora_kanban_selected():
        raise RuntimeError("No verified home placement for a close-out watchdog card")
    assignee = "default"
    try:
        from hermes_cli.config import load_config_readonly
        assignee = (load_config_readonly().get("kanban") or {}).get("orchestrator_profile") or "default"
    except Exception:
        pass
    # A worker's cross_session send into a human chat is refused by core. The old text said "use cross_session
    # send into the chat" as if it delivered; the worker on t_01a18f20b8f29e9e followed it, was refused and parked
    # instead of verifying. The refusal only arms the card's FINAL SEND line (as ask-gate's chat_delivery says). [daveey]
    text = (f"{body}\n\nchat-closeout watchdog incident `{key}`.\n\nFix: first `cross_session read` the chat "
            "(retained compacted rows included) to check whether it already reported these cards' results; if it "
            "did, record that row as evidence. If not, inspect why the close-out waker / unseen-result sweeper did "
            "not deliver (gui.log, errors.log) and fix that path. To deliver text from a Kanban worker: a worker's "
            "cross_session send never reaches the chat (core refuses it); call it once only so the refusal "
            "subscribes the chat to your card, then kanban_complete with a line `FINAL SEND for <chat ref>: "
            "<text>`, which the chat receives when your card completes. "
            "This is agent work: do not block on the user to resume a chat. Complete this card once the "
            "chat has reported its cards' results; the watchdog also closes it when its condition clears.")
    text += "\n\n" + owner_wake.placement_evidence.home_pin_note(
        "the stuck chat's delivery and watchdog state must be repaired and checked on this gateway")
    session_id = _watchdog_session(key)
    with connect_closing(board="default") as conn, kb.write_txn(conn):
        # Preserve completed incident identities before creating a recurrence.
        conn.execute("UPDATE tasks SET idempotency_key=idempotency_key || ':resolved:' || id "
                     "WHERE idempotency_key=? AND created_by='chat-closeout' "
                     "AND status IN ('done','archived')", (key,))
        existing = conn.execute("SELECT created_by FROM tasks WHERE idempotency_key=? AND status!='archived'",
                                (key,)).fetchall()
        if any(row["created_by"] != "chat-closeout" for row in existing):
            raise RuntimeError("Close-out incident key is owned by another producer")
        return kb.create_task(conn, title=f"chat-closeout: {title}"[:200], body=text, assignee=assignee,
                              created_by="chat-closeout", idempotency_key=key, session_id=session_id)


def _watchdog_session(key: str) -> Optional[str]:
    """Attach a new incident only to a session verified in the current profile store."""
    from persistence import SessionId
    from persistence_assembly import open_persistence_reader, profile_scope

    sid = _incident_session(key)
    if sid is None:
        return None
    try:
        with open_persistence_reader(profile_scope().profile_dir) as store:
            tip = store.lineage.tip(SessionId(sid))
            session = store.sessions.get(tip)
            if session and session.source and session.source.lower() not in SKIP_PLATFORMS:
                return tip
    except Exception:
        logger.debug("chat-closeout: watchdog session association unavailable", exc_info=True)
    return None


_WATCHDOG_KEY = re.compile(r"^chat-closeout:(?:unseen|no-closeout|ask-failed|stuck):[^:]+:[^:]+$"
                           r"|^chat-closeout:handoff:[^:]+$")


def _cleared_evidence(key: str, unseen: dict[str, int], led) -> Optional[str]:
    parts = key.split(":")
    if parts[1] in ("unseen", "no-closeout") and _session_gone(parts[2]):
        return f"chat {parts[2]} was deleted (absent from every state.db); nothing can hand it results"
    if parts[1] == "unseen":
        return (f"unseen count 0 for {parts[2]}" if unseen.get(parts[2], 0) == 0
                else f"unseen episode {parts[3]} ended; a different episode is now observed")
    if parts[1] == "no-closeout":
        row = led.get(parts[2])
        if row is None:
            return f"ledger row absent for {parts[2]}"
        if row.get("done_sig") == parts[3]:
            return f"done_sig matched {parts[3]}; done_at={row.get('done_at')}"
        if row.get("settled_sig") != parts[3]:
            return f"batch moved on; settled_sig={row.get('settled_sig')!r}, batch={row.get('batch')!r}"
        return None  # unobserved/paused is not proof that this batch cleared
    if parts[1] == "stuck":
        row = led.get(parts[2]) or {}
        if not row.get("batch"):
            return f"batch of {parts[2]} cleared (closed out or every entry resolved)"
        return (f"a found entry is working again or every entry resolved for {parts[2]}; "
                f"batch={sorted(row.get('batch') or [])!r}")
    if parts[1] == "handoff":
        conn = routing._conn(led)
        try:
            row = conn.execute('SELECT receipt FROM handoffs WHERE id=?', (parts[2],)).fetchone()
            return f"delivery receipt for {parts[2]}: {row[0]}" if row else f"handoff row {parts[2]} absent"
        finally:
            conn.close()
    row = led.get(parts[2])
    if row is None:
        return f"ask relay ledger row absent for {parts[2]}"
    since = row.get("failure_since")
    if since is None or str(int(since)) != parts[3]:
        return f"ask relay failure_since changed for {parts[2]}"
    return f"ask relay no longer pending for {parts[2]}"


def resolve_card(key: str, resolution: dict) -> bool:
    """Close only this watchdog's own incident; never take over an active worker.

    Claim ready/review cards by CAS before completing, so even a dispatcher claim
    whose worker PID has not yet been published cannot be closed underneath it.
    A failed resolution resumes only its own named claim on the next tick.
    """
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    if _aurora_kanban_selected():
        return False

    summary = (f"Watchdog incident `{key}` cleared (first observed at Unix {resolution['at']}); "
               f"evidence: {resolution['evidence']}.")
    with connect_closing(board="default") as conn:
        row = conn.execute("SELECT id, status FROM tasks WHERE idempotency_key=? "
                           "AND created_by='chat-closeout' ORDER BY created_at DESC, id DESC LIMIT 1",
                           (key,)).fetchone()
        if row is None:
            return False  # unavailable/deleted card is not proof of a successful close
        tid, status = row['id'], row['status']
        if status in core.DONE_STATUSES:
            return True
        task = kb.get_task(conn, tid)
        if task is None:
            return False
        run_id = task.current_run_id
        own_claim = task.claim_lock == 'chat-closeout:resolution'
        if (task.claim_lock or run_id is not None) and not own_claim:
            note = summary + " A run is live; leaving it untouched and retrying on the next watchdog tick."
            # add_comment's nested savepoint keeps check + insert atomic across backends.
            with kb.write_txn(conn):
                if not conn.execute("SELECT 1 FROM task_comments WHERE task_id=? AND author=? AND body=?",
                                    (tid, 'chat-closeout', note)).fetchone():
                    kb.add_comment(conn, tid, 'chat-closeout', note)
            return False
        if status in ('blocked', 'scheduled', 'triage'):
            if not kb.unblock_task(conn, tid):
                return False
        if own_claim and run_id is None:
            return False
        if not own_claim:
            task = kb.get_task(conn, tid)
            if task is None:
                return False
            claim = kb.claim_review_task if task.status == 'review' else kb.claim_task
            claimed = claim(conn, tid, claimer='chat-closeout:resolution')
            if claimed is None:
                return False  # dispatcher won; never close its newly admitted run
            run_id = claimed.current_run_id
        return kb.complete_task(conn, tid, summary=summary, expected_run_id=run_id,
                                metadata={'watchdog_key': key, 'cleared_at': resolution['at'],
                                          'evidence': resolution['evidence']})


def _watch_unchanged(hi: dict) -> bool:
    """The watchdog's last full pass observed nothing (no unseen result, unreported settled batch, failed ask, stuck
    row, handoff or flag), and its inputs are the same: the host inputs, the unlink clocks it held out of ``stuck``
    still advancing, and still no flag or stalled handoff in the ledger (two small reads of the ledger itself)."""
    memo = _state.get("watch_memo")
    if memo is None or memo["parts"] != hi["parts"]:
        return False
    now = time.time()
    rows = {r["session_id"]: r for r in hi["rows"]}
    for sid, entries in memo["guard"].items():
        clocks = (rows.get(sid) or {}).get("unlinked") or {}
        if not all(core.unlink_clock_active(clocks.get(t), now) for t in entries):
            return False
    led = ledger()
    return not led.flags() and not routing.stalled(led, now, 0)


def _wd_scope(section: str):
    """A permanent per-section accounting scope inside ``watchdog_tick`` (``chat-closeout.watchdog.<section>``):
    attributes the tick's CPU to its parts in the live loop-accounting read. Behavior-neutral (no outcome, clock or
    threshold depends on it); its CPU is also inside ``chat-closeout.watchdog_tick``."""
    return wi.accounting_pass(f"chat-closeout.watchdog.{section}")


def _wd_session_gone(sid: str) -> bool:
    with _wd_scope("session_gone"):
        return _session_gone(sid)


def watchdog_tick(*, now: Optional[float] = None, mono: Optional[float] = None,
                  unseen: Optional[dict[str, int]] = None, post: Optional[Callable[[str, str, str], Any]] = None,
                  force: bool = False, read: Optional[Callable[[list[str]], dict]] = None) -> list[str]:
    """Flag stuck pipelines (once per chat+state): unseen kanban results > 30 min, or a settled batch with no
    close-out > 30 min. Conditions are observed every tick; flagging runs in one process per 15 min.

    Ages: the persisted wall-clock stamp must be > 30 min AND this process must have seen the condition for
    > 30 min of monotonic time, so a lid sleep (monotonic clock stops) or a restart never fakes a stale pipeline.
    The flag is recorded only after the Kanban card was filed, so a failed filing retries next run, up to
    MAX_POST_ATTEMPTS per key; then one ERROR and no more retries until the condition changes.
    Returns the flag keys raised. Pending rows share one local board read."""
    keyed = (post is None and now is None and mono is None and unseen is None and read is None and not force)
    with _wd_scope("inputs"):
        hi = _host_inputs() if keyed else None
        if hi is not None and _watch_unchanged(hi):
            _state["pass_skip"] = "watchdog_tick"
            return []
    post = post or file_card
    now = time.time() if now is None else now
    mono = time.monotonic() if mono is None else mono
    with _wd_scope("reader"):
        read = read or _pass_reader()
    led = ledger()
    with _wd_scope("unseen_counts"):
        unseen = _unseen_counts() if unseen is None else unseen
    if unseen is None:
        return []
    seen_mono: dict[str, float] = _state.setdefault("mono_seen", {})
    candidates: list[tuple[str, str, str]] = []
    observed: set[str] = set()  # detection predicates, before sleep-safe age gates
    uncertain: set[str] = set()
    with _wd_scope("ledger_reads"):
        flagged = set(led.flags())
        pending = led.pending()  # one ledger read for every check below (none of them writes the waiting rows)
    with _wd_scope("unseen"):
        for sid, since in led.unseen_since({s: n for s, n in unseen.items() if n > 0}, now).items():
            key = f"chat-closeout:unseen:{sid}:{int(since)}"
            if now - since >= core.STALE_S and _wd_session_gone(sid):
                continue  # a deleted chat: no route can ever hand it these notices (checked only once stale: cheap idle)
            observed.add(key)
            first = seen_mono.setdefault(key, mono)
            if now - since < core.STALE_S or mono - first < core.STALE_S:
                continue
            msg = (f"Chat {sid} has had {unseen[sid]} kanban result(s) nobody handed to it for "
                   f"{int((now - since) / 60)} min.")
            candidates.append((key, f"Kanban results stuck for chat {sid}", msg + " Check the "
                               "unloaded-session sweeper in gui.log and deliver the notices via an agent route."))
    with _wd_scope("closeout"):
        for row in pending:
            sig, at = row.get("settled_sig"), row.get("settled_at")
            if not sig or not at or sig == row.get("done_sig"):
                continue
            key = f"chat-closeout:no-closeout:{row['session_id']}:{sig}"
            cards = read(row["batch"])
            if any(core.is_unknown(cards.get(t)) for t in row['batch']):
                uncertain.add(key)
                continue  # a failed inventory read cannot prove the incident cleared
            if row.get("closing") is None and core.closeout_key(row, cards) != sig:
                continue  # reported since, or the batch moved on (a woken turn still in flight stays watched)
            if now - float(at) >= core.STALE_S and _wd_session_gone(row["session_id"]):
                continue  # positive deletion evidence wins even during a quota clock wait
            if _quota_wait(row, now):
                seen_mono.setdefault(key, mono)
                uncertain.add(key)
                continue  # paused, not cleared: retain the incident and its observation age
            observed.add(key)
            first = seen_mono.setdefault(key, mono)
            if now - float(at) < core.STALE_S or mono - first < core.STALE_S:
                continue
            msg = (f"Chat {row['session_id']}: its {len(row['batch'])} card(s) ({', '.join(row['batch'][:6])}) "
                   f"settled {int((now - float(at)) / 60)} min ago and no close-out turn ran "
                   f"(last wake: {row.get('wake_result') or 'none'}).")
            candidates.append((key, f"No close-out for chat {row['session_id']}", msg))
    with _wd_scope("ask"):
        for row in pending:
            since = row.get("failure_since")
            if since is None:
                continue
            sig = core.ask_relay_key(row, read(row["batch"]))
            if not sig:
                continue
            key = f"chat-closeout:ask-failed:{row['session_id']}:{int(since)}"
            if _quota_wait(row, now):
                seen_mono.setdefault(key, mono)
                uncertain.add(key)
                continue  # paused, not cleared
            observed.add(key)
            first = seen_mono.setdefault(key, mono)
            if now - since >= core.STALE_S and mono - first >= core.STALE_S:
                candidates.append((key, f"Ask relay stuck for chat {row['session_id']}",
                                   f"Chat {row['session_id']}: ask relay has not been delivered for "
                                   f"{int((now-since)/60)} min (last result: {row.get('wake_result')})."))
        # A row pending for a day with nothing found still working and something nobody can resolve (missing, or an
        # unknown/stale remote row): no close-out can ever run for it. One card per row episode (key = the persisted
        # first-seen time). Wall age >= STUCK_S plus STALE_S of this process's monotonic observation, so a lid sleep
        # alone never files it; a full day of uptime is not required (a backend restart would never let it fire).
        # An entry whose unlink clock (``core.track_unlinked``) is still advancing is owned by the automatic unlink: that
        # clock counts only healthy observed time, so on a sleeping laptop wall time passes STUCK_S first, and filing
        # then would report a row the unlink resolves on its own. A clock that stopped advancing (unhealthy inventory,
        # an uncertain entry, or none at all) still counts.
    stuck: dict[str, list[str]] = {}
    guard: dict[str, list[str]] = {}  # entries held out of ``stuck`` only because their unlink clock still advances
    with _wd_scope("stuck_cards"):
        for row in pending:
            cards = read(row["batch"])
            clocks = row.get("unlinked") or {}
            unresolved = [t for t in row["batch"] if core.is_unresolved(cards.get(t))]
            unknown = [t for t in unresolved if not core.unlink_clock_active(clocks.get(t), now)]
            working = [t for t in row["batch"] if core.is_working(cards.get(t))]
            if unknown and not working:
                stuck[row["session_id"]] = unknown
            elif len(unknown) < len(unresolved) and not working:
                guard[row["session_id"]] = [t for t in unresolved if t not in unknown]
    with _wd_scope("stuck_ledger"):
        for sid, since in led.stuck_since(stuck, now).items():
            key = f"chat-closeout:stuck:{sid}:{int(since)}"
            observed.add(key)
            first = seen_mono.setdefault(key, mono)
            if now - since < core.STUCK_S or mono - first < core.STALE_S:
                continue
            candidates.append((key, f"Chat {sid} waits on cards nothing can find",
                               f"Chat {sid} has waited {int((now - since) / 3600)} h on card(s) that no board or remote "
                               f"inventory resolves or settles ({', '.join(stuck[sid][:6])}: missing, stale, or done "
                               "without owner evidence such as an origin binding) and nothing it waits on is still "
                               "working, so no close-out can run. Check whether these cards moved, were deleted, "
                               "are on a gateway this one no longer syncs, or lack their owner's release; reconcile the "
                               "ledger row or restore the "
                               "link. Keep unresolved entries pending until their authoritative owner and status "
                               "can be verified."))
    with _wd_scope("handoffs"):
        for handoff in routing.stalled(led, now, 0):
            key = f"chat-closeout:handoff:{handoff['id']}"
            observed.add(key)
            first = seen_mono.setdefault(key, mono)
            if now - handoff['created_at'] < core.STALE_S or mono - first < core.STALE_S:
                continue
            candidates.append((key, f"Ask handoff unconfirmed for chat {handoff['session_id']}",
                               f"Courier request {handoff['id']} for chat {handoff['session_id']} has no "
                               "successful delivery receipt. Inspect the target before retrying; do not resend "
                               "an uncertain send automatically."))
    failures: dict[str, int] = _state.setdefault("post_failures", {})
    for k in [k for k in seen_mono if k not in observed and k not in uncertain]:
        seen_mono.pop(k, None)
        failures.pop(k, None)
    with _wd_scope("flags"):
        for key in flagged:
            if key in uncertain or not _WATCHDOG_KEY.match(key):
                continue  # only this watchdog's own well-formed incidents are reconciled
            if key in observed:
                led.reset_resolution(key)
                continue
            try:
                evidence = _cleared_evidence(key, unseen, led)
                if evidence is None:
                    led.reset_resolution(key)  # discard a prior, no-longer-valid positive observation
                    continue
                resolution = led.resolution(key, now, evidence)
                if resolve_card(key, resolution):
                    led.clear_flag(key)
            except Exception:
                logger.warning("chat-closeout: resolving watchdog incident %s failed; retrying next tick", key,
                               exc_info=True)
    candidates = [c for c in candidates if not led.has_flag(c[0]) and failures.get(c[0], 0) < MAX_POST_ATTEMPTS]
    if (keyed and hi is not None and not observed and not uncertain and not flagged and not candidates
            and not stuck):
        # Nothing is observed anywhere: nothing here can change by the clock alone, only by an input (``parts``) or
        # an unlink clock that stops advancing (``guard``), or a handoff / flag in the ledger (read on every tick).
        _state["watch_memo"] = {"parts": hi["parts"], "guard": guard}
    else:
        _state.pop("watch_memo", None)
    if not candidates or (not force and not led.lease("watchdog", core.WATCHDOG_EVERY_S, now)):
        return []
    raised: list[str] = []
    for key, title, msg in candidates:
        logger.warning("chat-closeout watchdog: %s", msg)
        try:
            post(title, msg, key)
        except Exception:
            failures[key] = failures.get(key, 0) + 1
            if failures[key] >= MAX_POST_ATTEMPTS:
                logger.error("chat-closeout: filing the Kanban card for %s failed %d times; giving up until the "
                             "condition changes", key, failures[key], exc_info=True)
            else:
                logger.warning("chat-closeout: Kanban card filing failed for %s (retrying next run)", key,
                               exc_info=True)
            continue
        failures.pop(key, None)
        led.flag_once(key, now)
        raised.append(key)
    return raised


LEASE_NAME = "chat-closeout"


def _lease_role() -> str:
    """This process's host-loop lease role (core ``host_loop_lease.ROLE_PRIORITY``): its ``hermes`` subcommand."""
    for tok in [a for a in sys.argv[1:] if not a.startswith("-")][:3]:
        if tok in ("gateway", "serve", "dashboard"):
            return tok
    return "serve"


def _host_lease():
    """Core's ``HostLoopLease`` for this loop (one per process), or None on a core without
    ``hermes_cli.host_loop_lease``: then every process runs the host pass, as before the lease (safe duplication:
    ledger claims are CAS, the watchdog's postings keep their own ``Ledger.lease``)."""
    if "lease" not in _state:
        lease = None
        try:
            from hermes_cli import host_loop_lease as hll
            cls = getattr(hll, "HostLoopLease", None)
            if cls is not None:
                lease = cls(LEASE_NAME, _lease_role(), interval=max(TICK_S, 1.0))
        except Exception:
            logger.debug("chat-closeout: host loop lease unavailable; this process runs the host pass",
                         exc_info=True)
            lease = None
        _state["lease"] = lease
    return _state["lease"]


def _lease_relays() -> bool:
    """A refused host-pass wake is posted for the chat's own process only while the lease really elects one holder
    (not under core's kill switch ``HERMES_HOST_LOOP_LEASE=0``, where every process runs the host pass)."""
    try:
        from hermes_cli import host_loop_lease as hll
        return bool(getattr(hll, "enabled", lambda: True)())
    except Exception:
        return False


def _live_ids() -> Optional[set[str]]:
    """Ids of the chats live in this process (core ``kanban_unloaded.live_session_ids``), None when unreadable."""
    try:
        from tui_gateway import kanban_unloaded as ku
        fn = getattr(ku, "live_session_ids", None)
        return None if fn is None else set(fn())
    except Exception:
        logger.debug("chat-closeout: live session ids unavailable", exc_info=True)
        return None


def _host_pass(relays: bool, live: Optional[set[str]] = None) -> None:
    """The full pass. ``live`` (the lease holder's own live chats, None when unknown): its ledger rows are retried
    over a refusal another process recorded, and the owner-wake relays posted for them are taken here, so a holder
    that took the lease over does not wait out what its predecessor recorded for its chats."""
    for name, call in (("wake_tick", lambda: wake_tick(live=live)),
                       ("owner_wake_tick", lambda: owner_wake_tick(relay_refused=relays)),
                       ("owner_relay_tick", lambda: owner_relay_tick(live) if live else None),
                       ("watchdog_tick", lambda: watchdog_tick())):
        try:
            if name == "wake_tick":
                call()  # accounts itself (``chat-closeout.wake_tick``, with its skips and rows)
            else:
                with wi.accounting_pass(f"chat-closeout.{name}") as acct:
                    _state.pop("pass_skip", None)
                    call()
                    if _state.pop("pass_skip", None) == name:
                        acct.skip()  # unchanged inputs: the pass said so itself
        except Exception:
            logger.warning("chat-closeout %s failed", name, exc_info=True)


def run_pass() -> str:
    """One background pass (design t_01a1d45d75851804 §2b). The lease holder (core ``host_loop_lease``, gateway >
    Desktop serve > dashboard) runs the host pass: the full ledger scan with reconcile and wakes, owner wake, the
    watchdog's candidate scan. Every other process runs only a residual pass for the chats live in it (only it can
    start their turns): their ledger rows by primary key, and the owner-wake relays the host pass posted for them.
    An older core (no lease) or unreadable live ids: the full pass, as before. Returns which pass ran (``stopped``:
    none, this module's lease was released by ``_unload`` or its stopped waker)."""
    if _state.get("lease_closed"):
        return "stopped"
    lease = _host_lease()
    if lease is None:
        _host_pass(False)
        return "full"
    if lease.held():
        if _state.get("lease_closed"):
            # ``_unload`` released the lease between ``_host_lease()`` and ``held()``: that ``held()`` re-acquired
            # it. Give it straight back, or it stays orphaned (and its fd open) until core's watchdog. The flag is
            # set before the release, so a re-acquire that follows the release always sees it here.
            _release_lease()
            return "stopped"
        try:
            _host_pass(_lease_relays(), _live_ids())
        finally:
            lease.beat()
        return "host"
    live = _live_ids()
    if live is None:
        _host_pass(False)
        return "full"
    if live:
        for name, call in (("wake_tick", lambda: wake_tick(only=live)),
                           ("owner_relay_tick", lambda: owner_relay_tick(live))):
            try:
                call()
            except Exception:
                logger.warning("chat-closeout %s (residual) failed", name, exc_info=True)
    return "residual"


def _loop(stop: threading.Event) -> None:
    try:
        stop.wait(float(os.environ.get("CHAT_CLOSEOUT_FIRST_S", "20")))
        while not stop.is_set():
            if _server() is not None and not _off():
                try:
                    run_pass()
                except Exception:
                    logger.warning("chat-closeout pass failed", exc_info=True)
            stop.wait(TICK_S)
    finally:
        # Stopped (a plugin reload's ``_stop_stale_threads`` or unload): give this module's host lease up now,
        # after its last pass, so the reloaded module can take it at once instead of after core's watchdog.
        _release_lease()


def _release_lease() -> None:
    """Give this module's host lease up for good (unload, or its stopped waker). The lease stays in ``_state`` and
    ``lease_closed`` is set first: a ``run_pass`` already past ``_host_lease()`` then drops what its ``held()``
    re-acquires, and no later pass builds a fresh lease. Idempotent."""
    _state["lease_closed"] = True
    lease = _state.get("lease")
    if lease is not None:
        try:
            lease.release()
            logger.info("chat-closeout: released the host loop lease")
        except Exception:
            logger.debug("chat-closeout: lease release failed", exc_info=True)


def _unload() -> None:
    """Plugin unload (core ``ctx.on_unload``): stop this module's waker and release its host lease."""
    stop = _state.get("stop")
    if stop is not None:
        stop.set()
    _release_lease()
    core._structural_reads.close()


def _stop_stale_threads() -> int:
    """A plugin reload re-executes this module with a fresh ``_state``, but the previous module's waker thread keeps
    running the OLD wake logic next to the new one. Stop every earlier chat-closeout thread in the process via its
    stop event (its first arg)."""
    stopped = 0
    for t in threading.enumerate():
        if t.name != "chat-closeout" or t is _state.get("thread") or not t.is_alive():
            continue
        ev = (getattr(t, "_args", None) or (None,))[0]
        if isinstance(ev, threading.Event):
            ev.set()
            stopped += 1
    if stopped:
        logger.info("chat-closeout: stopped %d waker thread(s) from a previous load", stopped)
    return stopped


def start_thread() -> Optional[threading.Event]:
    with _thread_lock:
        if _state.get("thread") or TICK_S <= 0:
            return None
        _stop_stale_threads()
        stop = threading.Event()
        t = threading.Thread(target=_loop, args=(stop,), daemon=True, name="chat-closeout")
        _state.update(thread=t, stop=stop)
        t.start()
        return stop


def register(ctx) -> None:
    logger.info("chat-closeout: loaded shepherd-settle-v7 module=%s core=%s", __file__, core.__file__)
    ctx.register_hook("post_llm_call", post_llm_call)
    ctx.register_hook("pre_llm_call", pre_llm_call)
    try:
        from hermes_cli.plugins import VALID_HOOKS
    except ImportError:
        VALID_HOOKS = ()
    if "pre_final_gate" in VALID_HOOKS:
        ctx.register_hook("pre_final_gate", pre_final_gate)
    on_unload = getattr(ctx, "on_unload", None)  # older core: no unload callbacks (the stopped thread releases)
    if callable(on_unload):
        on_unload(_unload)
    if not os.environ.get("HERMES_KANBAN_TASK"):
        start_thread()
