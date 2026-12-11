"""cross_task comment ``relays_user_message``: the origin-side proof that a chat is passing on the user's reply.

kanban-d1b921f32e: a card asks David (``needs_input``), he answers in a chat, and the chat relays the
answer with ``cross_task action=comment``. The courier records every such comment as ``writer_kind='agent'``
(correctly), so the card's no-progress budget saw answered asks as idle runs and stopped the card. With
``relays_user_message=true`` this gateway (the origin, which holds the chat's transcript) verifies the relay
and sends ``relayed_human = {session, message_id, at}``; the receiving core stores it as sent and its
budget counts it as a human answer. ``writer_kind`` stays ``agent``: no operator authority is gained.

Verified here: an interactive chat (not a Kanban worker, not a delegate_task child), whose newest message a
person typed is in this gateway's Control Plane transcript, and that message not already relayed to the same target (one
relay per user turn per card; ledger under the relay root). Only a plain or ``steer`` user row counts, with
the same filter as core ``hermes_cli/kanban_relayed_human._latest_user_message`` (its synthetic openings and
running ``/loop`` tick read from core when importable, else mirrored): never a synthetic ``role='user'`` row (the
card's own ``kanban_notice``, hidden scaffolding, process/delegation completions, internal notifications,
compaction summaries, the held-draft notice, ``[System:``/``[System note:`` notices or cross-session deliveries).
On top of core's filter it skips the rows hermes-mods writes (``[coach]`` nudges, the coach's restart brief) and
refuses a ``[selfheal-probe]`` session outright (scripted prompts, never a person's reply). Core cannot know those
openings, so the plugin's ``pre_tool_call`` guard (``core_relay_refusal``) refuses core's own
``kanban_comment relays_user_message`` when core's pick would be one of them.

The ledger is written only after the card's gateway accepted the comment (``record``): a failed delivery
leaves the user message relayable. The receiving core is the authority (it refuses a replayed
``(session, message_id)`` and a message older than the card's ask with HTTP 400 ``relayed_human refused:``);
this ledger is a courtesy check that saves the round trip. A receiver whose core predates the field ignores
it.
"""
from __future__ import annotations

import json
import math
import os

import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import quote

LEDGER = "relayed-human.json"
LEDGER_KEEP_SECONDS = 30 * 86400
# Same as core kanban_relayed_human: display kinds of a user row a person typed (NULL/'' = a plain prompt).
_TYPED_KINDS = ("steer",)
# Core's openings of untyped synthetic user rows (``kanban_relayed_human._synthetic_prefixes()``), mirrored for a
# core without that module: compaction/runtime scaffolding, the pre-final gate's held-draft notice, the ``/loop``
# wakeup and ``/heartbeat`` frames, gateway ``[System:``/``[System note:`` notices and the session-mentions
# courier. With core present core's own list is used, so a nudge registered there is excluded here too.
_CORE_SYNTHETIC_PREFIXES = (
    "[System: Your previous response was truncated", "[System: The previous response was cut off",
    "[System: Your previous tool call", "[Your active task list was preserved across context compression]",
    "[IMPORTANT: Background process ", "[runtime] Your draft above was NOT shown to the user.", "[/loop wakeup #",
    "[Heartbeat — recurring instruction, fires every ", "[System:", "[System note:",
    "[Message from another Hermes session",
)
# Untyped user rows hermes-mods writes that core does not know: the coach's `[coach] ...` nudges (stored as user
# rows by older cores) and its restart brief, the first prompt of a "restart clean" session, which ends with a
# `---\n[coach] restarted clean from @session:...` trailer (plugins/coach/core.brief).
MODS_SYNTHETIC_PREFIXES = ("[coach]",)
MODS_SYNTHETIC_MARKERS = ("\n---\n[coach] restarted clean from ", "\n---\n[coach] moved to the board from ")
# A deliberate live probe of a detector (coach self_heal.PROBE_RE): an agent-launched session whose prompts are
# scripted. Nothing in it is a person's reply, so no relay from it is verified.
PROBE_PREFIX = "[selfheal-probe]"
# The receiving core's HTTP 400 detail for a relay it will not store.
REFUSED_MARKER = "relayed_human refused:"
UNAVAILABLE_REFUSAL = "relays_user_message refused: Control Plane relay provenance is unavailable"


class ProvenanceUnavailable(RuntimeError):
    """The transcript or loop state could not be authoritatively observed."""


def requested(args: dict) -> bool:
    flag = (args or {}).get("relays_user_message")
    return flag is True or str(flag).strip().lower() == "true"


def _delegated_child() -> bool:
    try:
        from tools.kanban_tools import _is_delegated_child_context
        return bool(_is_delegated_child_context())
    except Exception:  # an older core without the helper: the env worker check still applies
        return False


def _core() -> Any:
    """Core's ``hermes_cli.kanban_relayed_human`` (the filter core's own ``verify()`` uses), or None."""
    try:
        from hermes_cli import kanban_relayed_human as krh  # type: ignore
        return krh
    except Exception:
        return None


def core_synthetic_prefixes() -> tuple[str, ...]:
    """Core's openings of untyped synthetic user rows: its live registry when importable (one list, no drift),
    else the mirror ``_CORE_SYNTHETIC_PREFIXES``."""
    fn = getattr(_core(), "_synthetic_prefixes", None)
    if callable(fn):
        try:
            got = tuple(str(p) for p in fn() if p)
            if got:
                return got
        except Exception:
            pass
    return _CORE_SYNTHETIC_PREFIXES


def is_mods_synthetic(content: object) -> bool:
    """A user row hermes-mods wrote (a coach nudge or restart brief), not the user's words."""
    text = str(content or "")
    return text.lstrip().startswith(MODS_SYNTHETIC_PREFIXES) or any(m in text for m in MODS_SYNTHETIC_MARKERS)


def is_probe(content: object) -> bool:
    return str(content or "").lstrip().lower().startswith(PROBE_PREFIX)


@contextmanager
def cp_reader(scope, *, loop_provenance: bool = False):
    """Bind the selected profile to explicit Aurora repositories, never a file reader."""
    from persistence_assembly import store_location

    if store_location(scope) is not None:
        raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
    from persistence.aurora import AuroraBackend

    backend = AuroraBackend(read_only=True)
    try:
        if loop_provenance:
            # Loop metadata remains in its dedicated owner-scoped CP domain;
            # current core no longer exposes it through cell-reader selection.
            from types import SimpleNamespace
            yield SimpleNamespace(state_meta=backend.physical(scope).repositories['state_meta'])
        else:
            yield backend.open(scope)
    finally:
        backend.close()


def _loop_state(state_db: Path, session_id: str) -> dict:
    """Read loop provenance from the canonical CP store, never local SQL."""
    from persistence_assembly import profile_scope

    scope = profile_scope(home=state_db.parent.resolve())
    with cp_reader(scope, loop_provenance=True) as store:
        value = store.state_meta.get(f'loop:{session_id}')
    state = json.loads(value) if value is not None else {}
    if not isinstance(state, dict) or (value is not None and type(state.get('awaiting_response')) is not bool):
        raise ValueError('malformed loop provenance')
    return state


def _checked_loop_state(state_db: Path, session_id: str) -> dict:
    state = _loop_state(state_db, session_id)
    if (not isinstance(state, dict) or (state and 'awaiting_response' not in state)
            or type(state.get('awaiting_response', False)) is not bool):
        raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
    if state.get('awaiting_response'):
        if not isinstance(state.get('prompt'), str) or not state['prompt'].strip():
            raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
        raw = state.get('last_fired_at')
        if not isinstance(raw, (int, float, str)) or isinstance(raw, bool):
            raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
        fired = float(raw)
        if not math.isfinite(fired) or fired <= 0:
            raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
    return state


def _message_page(session_id: str, *, profile_name: str, limit: int, offset: int,
                  order: str, include_ancestors: bool, include_inactive: bool,
                  include_compacted: bool) -> dict:
    """Validate wire identity before core's display adapter coerces IDs with int().

    Reuse the canonical authenticated CP client and row adapter, but not the
    lossy get_messages wrapper: a display-compatible ID is not relay evidence.
    """
    try:
        from hermes_cli import aurora_sessions as sessions
    except ImportError as exc:
        raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL) from exc

    params = dict(channel='all', limit=limit, offset=offset, order=order,
        include_ancestors=str(include_ancestors).lower(),
        include_inactive=str(include_inactive).lower(),
        include_compacted=str(include_compacted).lower())
    if profile_name and profile_name != 'all':
        params['profile_name'] = profile_name
    response = sessions._get_client().get(
        f'/v1/sessions/{quote(session_id, safe="")}/messages', params=params)
    response.raise_for_status()
    data = response.json()
    if (not isinstance(data, dict) or data.get('session_found') is False
            or data.get('session_id', session_id) != session_id
            or not isinstance(data.get('messages'), list) or len(data['messages']) > limit):
        raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
    messages = []
    for row in data['messages']:
        if (not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] <= 0
                or row.get('session_id', session_id) != session_id
                or row.get('role') not in ('system', 'developer', 'user', 'assistant', 'tool', 'function')
                or not isinstance(row.get('created_at'), str)
                or not isinstance(row.get('metadata'), dict)):
            raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
        meta = row['metadata']
        for key in ('active', 'compacted', '_compressed_summary'):
            if key in meta and not (type(meta[key]) in (bool, int) and meta[key] in (0, 1)):
                raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
        if meta.get('display_kind') is not None and not isinstance(meta['display_kind'], str):
            raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
        message = sessions.aurora_message_to_desktop_row(row, session_id=session_id)
        # The display adapter defaults an unparseable/missing timestamp to zero.
        # That is useful for rendering, but cannot establish relay provenance.
        if not math.isfinite(message['timestamp']) or message['timestamp'] <= 0:
            raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
        messages.append(message)
    return dict(session_id=session_id, messages=messages)


def _user_evidence(state_db: Path, session_id: str, *, mods: bool = True) -> tuple[Optional[tuple[int, float, str]], bool]:
    """Classify canonical CP rows; core's legacy SQL helper is never called.

    Keep synthetic/coach filtering and slash-loop custody independent of the
    transport. Failed loop observations refuse rather than guessing a human row.
    """
    try:
        from hermes_cli import aurora_sessions as sessions
        if not sessions.is_aurora_primary_enabled():
            raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
        state = _checked_loop_state(state_db, session_id)
        prefixes = core_synthetic_prefixes()
        # The opener can be inactive or compacted, but it still identifies a
        # scripted session. Page through this session's full canonical history.
        rows = []
        offset = 0
        last_id = 0
        profile = sessions.profile_name_for_state_path(state_db)
        for _ in range(16):
            page = _message_page(session_id,
                profile_name=profile, limit=1000, offset=offset, order='oldest',
                include_ancestors=False, include_inactive=True, include_compacted=True)
            if (not isinstance(page, dict) or not isinstance(page.get("messages"), list)
                    or page.get("session_id", session_id) != session_id):
                raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
            batch = page["messages"]
            if len(batch) > 1000:
                raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
            for row in batch:
                if not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] <= last_id:
                    raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
                last_id = int(row['id'])
            # State and transcript are separate CP reads. Never certify rows
            # under an observation that changed while paging the transcript.
            if _checked_loop_state(state_db, session_id) != state:
                raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
            rows.extend(batch)
            if len(batch) < 1000:
                break
            offset += len(batch)
        else:
            raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
        first_user = next((r for r in rows if r.get("role") == "user"), None)
        probe = first_user is not None and is_probe(first_user.get("content"))
        # Historical rows establish the opener, not a relayable reply or tick.
        active_rows = [r for r in rows if r.get('active', True) and not r.get('compacted')]
        candidates = [r for r in active_rows if r.get('role') == 'user'
            and not r.get('_compressed_summary')
            and r.get('display_kind') in (None, '', *_TYPED_KINDS)]
        tick_id = None
        if state.get('awaiting_response') and str(state.get('prompt') or '').lstrip().startswith('/'):
            raw_since = state.get('last_fired_at')
            since = float(raw_since) if not isinstance(raw_since, bool) else float('nan')
            if not math.isfinite(since) or since <= 0:
                raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
            if any(not math.isfinite(float(r.get('timestamp'))) for r in active_rows):
                raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
            typed_tick = any(r.get('role') == 'user' and r.get('display_kind') == 'loop_tick'
                and float(r.get('timestamp') or 0) >= since - 1 for r in active_rows)
            if since and not typed_tick:
                ticks = [r for r in candidates if not r.get('display_kind')
                    and float(r.get('timestamp') or 0) >= since - 1
                    and not str(r.get('content') or '').lstrip().startswith(prefixes)]
                if ticks:
                    tick_id = min(int(r['id']) for r in ticks)
        for row in sorted(candidates, key=lambda r: int(r['id']), reverse=True):
            text = str(row.get('content') or '')
            if int(row['id']) == tick_id or text.lstrip().startswith(prefixes):
                continue
            if mods and is_mods_synthetic(text):
                continue
            timestamp = float(row['timestamp'])
            if isinstance(row['timestamp'], bool) or not math.isfinite(timestamp):
                raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL)
            return (row['id'], timestamp, text), probe or is_probe(text)
        return None, probe
    except ProvenanceUnavailable:
        raise
    except Exception as exc:
        raise ProvenanceUnavailable(UNAVAILABLE_REFUSAL) from exc


def latest_user_message(state_db: Path, session_id: str) -> Optional[tuple[int, float]]:
    row, _ = _user_evidence(state_db, session_id)
    return (row[0], row[1]) if row else None


def _probe_refusal(sid: str) -> str:
    return (f"relays_user_message refused: session {sid} is a [selfheal-probe] session; its prompts are "
            "scripted, not a person's reply")


def core_relay_refusal(state_db: Path, session_id: Optional[str]) -> Optional[str]:
    """Why core's own ``relays_user_message`` (``kanban_comment``) must not run from this session, else None:
    core's ``verify()`` would name a row hermes-mods wrote (a ``[coach]`` nudge, a restart brief) or a
    ``[selfheal-probe]`` prompt. Core cannot know these mods openings, so the session-mentions ``pre_tool_call``
    guard refuses the call before core verifies it."""
    sid = str(session_id or "").strip()
    if not sid or os.environ.get("HERMES_KANBAN_TASK", "").strip():
        return None  # core refuses these itself
    try:
        picked, probe = _user_evidence(state_db, sid, mods=False)
    except ProvenanceUnavailable:
        return UNAVAILABLE_REFUSAL
    if probe:
        return _probe_refusal(sid)
    if picked is None:
        return None  # core finds no user message and refuses
    if is_mods_synthetic(picked[2]):
        return (f"relays_user_message refused: the newest user row in session {sid} (message {picked[0]}) is a "
                "coach nudge or brief, not the user's words. Post the comment without the flag; relay with it "
                "once the user has typed their reply.")
    return None


def _ledger(base: Path) -> dict:
    try:
        data = json.loads((base / LEDGER).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _key(target: str, relayed: dict) -> str:
    return f"{target.strip()}|{relayed['session']}|{int(relayed['message_id'])}"


def _live(base: Path, now: float) -> dict:
    return {k: v for k, v in _ledger(base).items() if isinstance(v, (int, float)) and now - v < LEDGER_KEEP_SECONDS}


def stamp(target: str, session_id: Optional[str], *, base: Path, state_db: Path,
          now: Optional[float] = None) -> tuple[Optional[dict], Optional[str]]:
    """``(relayed_human, None)`` for a verified relay, else ``(None, refusal)``. Writes nothing: call
    ``record`` once the card's gateway accepted the comment."""
    if os.environ.get("HERMES_KANBAN_TASK", "").strip():
        return None, ("relays_user_message is for a chat passing on the user's reply; a Kanban worker has no "
                      "user turn to relay")
    if _delegated_child():
        return None, "relays_user_message refused: a delegate_task child has no user turn to relay"
    sid = str(session_id or "").strip()
    if not sid:
        return None, "relays_user_message needs an interactive chat session (no session id here)"
    try:
        msg, probe = _user_evidence(state_db, sid)
    except ProvenanceUnavailable:
        return None, UNAVAILABLE_REFUSAL
    if probe:
        return None, _probe_refusal(sid)
    if msg is None:
        return None, f"relays_user_message refused: session {sid} has no user message to relay"
    message_id, at, _text = msg
    relayed = {"session": sid, "message_id": int(message_id), "at": int(at)}
    now = time.time() if now is None else now
    if _key(target, relayed) in _live(base, now):
        return None, (f"relays_user_message refused: user message {message_id} was already relayed to {target}; "
                      "one relay per user turn. Post it without the flag if it is not a new reply.")
    return relayed, None


def record(target: str, relayed: dict, *, base: Path, write: Callable[[Path, Any], None],
           now: Optional[float] = None) -> None:
    """Mark ``relayed`` as used for ``target``; call only after a successful delivery."""
    now = time.time() if now is None else now
    ledger = _live(base, now)
    ledger[_key(target, relayed)] = now
    write(base / LEDGER, ledger)


def refusal_of(result: Any) -> Optional[str]:
    """The receiving core's reason when a delivery result is its HTTP 400 ``relayed_human refused: ...``
    (every Desktop version passes the error text through), else None."""
    if not isinstance(result, dict) or result.get("ok") is not False:
        return None
    text = str(result.get("error") or "")
    try:  # a raw '400: {"detail": "relayed_human refused: ..."}' error from the Desktop's REST call
        body = json.loads(text[text.index("{"):])
        if isinstance(body, dict):
            text = str(body.get("detail") or body.get("error") or text)
    except ValueError:
        pass
    at = text.find(REFUSED_MARKER)
    if at < 0:
        return None
    return text[at + len(REFUSED_MARKER):].strip() or "refused"
