"""Overdue-triage cards: a red session gets a card it can act on.

Core turns a chat red when a card it links sits in triage past the overdue threshold
(``hermes_cli.kanban_triage_attention``), deliberately without a human_request. Nothing
was drawn for that red: no ask, nothing to click. This module mirrors such a card into
the chat's decision queue as one bound request with three choices:

* **Release** — a person's release: core ``kanban_release.release`` with a human writer
  (spend/scope stops, reviewer allowances included), else core promotion for a plain park.
  Never offered while a provider-safety restriction holds the card; the card says why.
* **Archive** — stops the card for good (core ``archive_task``).
* **Keep parked** — leaves it in triage and writes core's ``triage_park_acknowledged``
  event, which quiets the red for 24 h or until the card's next lifecycle event.

The snapshot is frozen into the immutable binding; delivery rechecks it under the board
write transaction exactly as ordinary card asks are rechecked. The card is never minted
from age alone without core support: an older core without the acknowledgement kind or
the overdue predicate publishes nothing.
"""

import json
import re
import sqlite3
import time

VERSION = 1
CHOICES = ('release', 'replan', 'archive', 'keep_parked')
_REASON_KEYS = ('summary', 'reason', 'next_step', 'message', 'error')
_MAX_REASON = 220
_STOP_ON_RE = re.compile(r'\[stop_on=([a-z_]+)\]')
_SAFETY_CAUSES = frozenset({'safety_refusal', 'provider_safety_refusal'})
_NON_CONVERGING_STOP_KINDS = frozenset({
    'decision_retained',
    'spend_budget_triaged',
    'scope_stopped',
    'gave_up',
    'safety_refused',
    'blocked',
})
_CONVERGENCE_RESET_KINDS = frozenset({
    'done',
    'completed',
    'replan_completed',
    'replan_applied',
    'replan_requested',
    'auto_replan_requested',
})


def _attention():
    try:
        from hermes_cli import kanban_triage_attention as attention
    except ImportError:
        return None
    return attention if hasattr(attention, 'PARK_ACK') and hasattr(attention, 'quiet_until') else None


def _plain(value, limit=_MAX_REASON):
    """One plain line: no card ids to type, no markdown, bounded."""
    text = re.sub(r'\s+', ' ', str(value or '')).strip()
    text = re.sub(r'\bt_[0-9a-f]{8,}\b', 'another card', text)
    text = re.sub(r'\bcomment\s*\d+\b', 'a comment', text)
    if len(text) > limit:
        text = text[:limit - 1].rstrip() + '…'
    return text


def _payload(raw):
    try:
        value = json.loads(raw or '{}')
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _reason_from_payload(payload):
    """Extract the best human-readable reason string, including nested ``disposition`` from kanban_retain."""
    disposition = payload.get('disposition')
    if isinstance(disposition, dict):
        for key in _REASON_KEYS:
            val = disposition.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    for key in _REASON_KEYS:
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ''


def _stop_on_from_payload(payload, text=''):
    """Extract stop_on category (e.g. ``needs_david_physically``) from payload fields or ``[stop_on=...]`` tag."""
    disposition = payload.get('disposition') if isinstance(payload.get('disposition'), dict) else {}
    for candidate in (payload.get('stop_on'), disposition.get('stop_on')):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip().lower()
    for blob in (text, disposition.get('summary'), payload.get('summary'), payload.get('reason')):
        if isinstance(blob, str):
            m = _STOP_ON_RE.search(blob)
            if m:
                return m.group(1).lower()
            if 'needs_david_physically' in blob:
                return 'needs_david_physically'
    return None


def _cause_from_event(event_kind, payload):
    """Extract structured stop cause (``scope_stopped``, ``provider_safety_refusal``, etc.)."""
    disposition = payload.get('disposition') if isinstance(payload.get('disposition'), dict) else {}
    for candidate in (payload.get('cause'), disposition.get('reason')):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip().lower()
    if event_kind in ('scope_stopped', 'safety_refused'):
        return event_kind
    return None


def _consecutive_non_converging_stops(c, task):
    """Count distinct consecutive non-converging stop episodes since the last done/replan boundary."""
    cols = {r[1] for r in c.execute('PRAGMA table_info(task_events)').fetchall()}
    run_col = 'run_id' if 'run_id' in cols else 'NULL AS run_id'
    ts_col = 'created_at' if 'created_at' in cols else 'NULL AS created_at'
    rows = c.execute(
        f"SELECT id, kind, payload, {run_col}, {ts_col} FROM task_events "
        "WHERE task_id=? ORDER BY id DESC LIMIT 100",
        (task,),
    ).fetchall()
    episodes = []
    seen_keys = set()
    last_ts = None
    for row in rows:
        eid, kind, raw, run_id, ts = row[0], row[1], row[2], row[3], row[4]
        if kind in _CONVERGENCE_RESET_KINDS:
            break
        if kind not in _NON_CONVERGING_STOP_KINDS:
            continue
        payload = _payload(raw)
        if kind == 'blocked' and (payload.get('block_kind') == 'lane_gate' or 'lane admission' in str(payload.get('reason') or '').lower()):
            continue
        ep_key = payload.get('episode_uid') or payload.get('episode')
        if not ep_key and run_id is not None:
            ep_key = f'run:{run_id}'
        if ep_key:
            if ep_key in seen_keys:
                continue
            seen_keys.add(ep_key)
            episodes.append(ep_key)
        else:
            # Deduplicate paired spend_budget_triaged + decision_retained emitted together without episode/run_id.
            if last_ts is not None and ts is not None and abs(float(last_ts) - float(ts)) <= 5.0:
                continue
            episodes.append(f'event:{eid}')
        last_ts = ts
    return len(episodes)


def _hold_reason(c, task, attention):
    """``(event kind, plain reason)`` of the newest lifecycle event that parked the card."""
    kind, reason, _cause, _stop_on = _hold_details(c, task, attention)
    return kind, reason


def _hold_details(c, task, attention):
    """``(event kind, plain reason, cause, stop_on)`` of the newest lifecycle event(s) that parked the card."""
    rows = c.execute(
        "SELECT kind, payload FROM task_events WHERE task_id=? AND kind IN (SELECT value FROM json_each(?)) "
        "ORDER BY id DESC LIMIT 20", (task, json.dumps(attention.LIFECYCLE_KINDS))).fetchall()
    kind = None
    reason = ''
    cause = None
    stop_on = None
    for event_kind, raw in rows:
        payload = _payload(raw)
        if attention.landing(event_kind, payload) is None:
            continue
        kind = kind or event_kind
        raw_text = _reason_from_payload(payload)
        if not reason and raw_text:
            reason = _plain(raw_text)
        cause = cause or _cause_from_event(event_kind, payload)
        stop_on = stop_on or _stop_on_from_payload(payload, raw_text)
        if reason and (cause or stop_on):
            break
    return kind, reason, cause, stop_on


def _classify_recommendation(kind, cause, stop_on, consecutive_stops, *, route, block_kind=None):
    """Determine recommendation mode: never blindly recommend Release when physical action or replanning is needed."""
    if (route is None or cause in _SAFETY_CAUSES or stop_on in _SAFETY_CAUSES
            or kind == 'safety_refused'):
        return 'safety_hold', ('It stopped on a provider safety refusal, so it cannot be released from here; '
                               'archive it or keep it parked.')
    if stop_on == 'needs_david_physically':
        return 'needs_david_physically', (
            'The next step needs David physically (a device in hand or login only he can do), '
            'so blindly releasing another agent run will only stall again.')
    if cause == 'scope_stopped' or kind == 'scope_stopped' or block_kind == 'scope_stopped':
        return 'replan', (
            'It stopped at a scope boundary (scope_stopped); replanning writes a bounded plan '
            'instead of repeating the same stop.')
    if consecutive_stops >= 2:
        return 'replan', (
            f'It has stopped {consecutive_stops} times in a row without converging; replanning '
            'diagnoses the loop instead of burning more runs.')
    return 'release', ''


def _route(c, task, *, cause=None, stop_on=None, kind=None):
    """``('release'|'promote'|None, why-not)``: what Release does on this card."""
    if cause in _SAFETY_CAUSES or stop_on in _SAFETY_CAUSES or kind == 'safety_refused':
        return None, ('It stopped on a provider safety refusal, so it cannot be released from here; '
                      'archive it or keep it parked.')
    try:
        from hermes_cli.kanban_refusal_receipt import restricted
        if restricted(c, task):
            return None, ('It stopped on a provider safety refusal, so it cannot be released from here; '
                          'archive it or keep it parked.')
    except ImportError:
        return None, 'This gateway cannot check its safety restrictions, so Release is not offered.'
    try:
        from hermes_cli import kanban_release
        if kanban_release.held(c, task) is not None:
            return 'release', ''
    except ImportError:
        pass
    return 'promote', ''


def _holder(kind, block_kind):
    if kind in ('decision_retained', 'scope_stopped') or block_kind == 'scope_stopped':
        return "its agent, which stopped the work and asked for no further approach"
    if kind and kind.startswith('spend_') or block_kind == 'spend':
        return 'its run budget, which ran out'
    if block_kind == 'lane_gate':
        return 'the lane planner, which has not admitted it'
    if block_kind == 'needs_input':
        return 'its agent, which asked for input in another chat'
    if block_kind == 'dependency':
        return 'its agent, which is waiting on other work'
    return 'its agent'


def _when(ts):
    try:
        return time.strftime('%b %d %H:%M UTC', time.gmtime(float(ts)))
    except (TypeError, ValueError, OverflowError):
        return 'an unknown time'


def _runs():
    try:
        from hermes_cli.kanban_release import default_runs
        return default_runs()
    except Exception:  # config unreadable: the release itself still applies the real default
        return 10


def _gateway(mirror):
    # Chat links use the courier name, not ActionStore's install:<id> namespace.
    return mirror.remote.gateway()


def _session(mirror, c, row, task, owner):
    """Select this presentation's qualified membership, not the first linked chat."""
    candidates = []
    creator = mirror._ask_session(c, row, task, owner)
    if creator:
        candidates.append((creator, None))
    try:
        gateway = _gateway(mirror)
        rows = c.execute(
            "SELECT chat_session FROM task_chat_links WHERE task_id=? AND kind='created' "
            "AND chat_gateway=? AND chat_profile=? AND COALESCE(released, 0)=0 ORDER BY chat_session",
            (task, gateway, owner['profile'])).fetchall()
        candidates.extend((r[0], dict(gateway=gateway, profile=owner['profile'], session=r[0]))
                          for r in rows if r[0] and mirror.session_exists(r[0]))
    except (OSError, ValueError, sqlite3.OperationalError):
        pass  # unavailable courier identity never authorizes a bare-session link
    for sid, link in candidates:
        if mirror.tip(sid) == owner['storedSessionId']:
            return sid, link
    return None, None


def snapshot(mirror, c, row, task, owner, *, presentation=True, now=None):
    """The frozen overdue-triage snapshot for ``task`` in ``owner``'s chat, else None."""
    attention = _attention()
    if attention is None or row.get('status') != 'triage' or row.get('human_request') not in (None, ''):
        return None
    annotated = attention.annotate(c, [{'id': task, 'status': 'triage'}])[0]
    if not attention.overdue(annotated, now=time.time() if now is None else now):
        return None
    sid, link = _session(mirror, c, row, task, owner)
    if not sid:
        return None
    generation = c.execute(
        "SELECT MAX(id) FROM task_events WHERE task_id=? AND kind IN (SELECT value FROM json_each(?))",
        (task, json.dumps(attention.ATTENTION_KINDS))).fetchone()[0]
    kind, reason, cause, stop_on = _hold_details(c, task, attention)
    consecutive_stops = _consecutive_non_converging_stops(c, task)
    route, no_release = _route(c, task, cause=cause, stop_on=stop_on, kind=kind)
    recommend_mode, mode_note = _classify_recommendation(
        kind, cause, stop_on, consecutive_stops, route=route, block_kind=row.get('block_kind'))
    if recommend_mode == 'safety_hold':
        route = None
        no_release = no_release or mode_note
    title = _plain(row.get('title') or 'Untitled card', 120)
    holder = _holder(kind, row.get('block_kind'))
    entered = annotated['triage_entered_at']
    info = dict(
        version=VERSION,
        entered_at=entered,
        route=route,
        holder=holder,
        reason=reason,
        recommend_mode=recommend_mode,
        mode_note=mode_note,
        stop_on=stop_on,
        cause=cause,
        consecutive_stops=consecutive_stops,
    )
    return dict(task=task, session=sid, chat_link=link, generation=generation, overdue=info, title=title,
                ask=ask(title, info, no_release, _runs()))


def ask(title, info, no_release, runs):
    """The card text David reads: what it is, why it stopped, what each button does and costs."""
    since = _when(info['entered_at'])
    why = info['reason'] or 'no reason was recorded'
    mode = info.get('recommend_mode') or ('release' if info.get('route') else 'safety_hold')
    mode_note = info.get('mode_note') or ''
    situation = (f'“{title}” has been parked since {since} by {info["holder"]}: {why}. '
                 'Nothing is scheduled to move it, so this chat stays red until someone decides.')
    extra_note = no_release or (mode_note if mode != 'release' else '')

    def _release_opt(letter):
        if info['route'] == 'release':
            text = (f'{letter}) Release: the card resumes on its original goal with up to {runs} more agent runs; '
                    'counts as your release on the Board; park it again to undo.')
            choice = dict(label=f'{letter}: Release', value='release',
                          explain=f'Resumes the card with up to {runs} more agent runs.')
        else:
            text = (f'{letter}) Release: the card goes back to the ready queue and an agent picks it up; '
                    'normal agent runs; park it again to undo.')
            choice = dict(label=f'{letter}: Release', value='release',
                          explain='Puts the card back in the queue for an agent.')
        return text, choice

    options, choices = [], []
    if mode == 'safety_hold' or not info.get('route'):
        options.append('A) Archive: stops the card for good; no more runs or cost; reopen the card to undo.')
        choices.append(dict(label='A: Archive', value='archive', explain='Stops the card; nothing more runs.'))
        options.append('B) Keep parked: changes nothing and hides this red for 24 h or until the card changes; free.')
        choices.append(dict(label='B: Keep parked (recommended)', value='keep_parked', recommended=True,
                            explain='Leaves it parked; the red returns in 24 h if nothing changes.'))
        recommend = 'B - it cannot be released here; keeping it parked costs nothing while its owner resolves it.'
    elif mode == 'needs_david_physically':
        options.append('A) Keep parked until human step done: leaves it parked while you complete the physical step '
                       'and hides this red for 24 h; free.')
        choices.append(dict(label='A: Keep parked until done (recommended)', value='keep_parked', recommended=True,
                            explain='Keeps it parked while you do the physical step; hides red for 24 h.'))
        options.append('B) Replan: spawns a replan pass to split out or work around the physical blocker.')
        choices.append(dict(label='B: Replan', value='replan',
                            explain='Creates a replan task to adjust the plan around the physical step.'))
        options.append('C) Archive: stops the card for good; no more runs or cost; reopen the card to undo.')
        choices.append(dict(label='C: Archive', value='archive', explain='Stops the card; nothing more runs.'))
        rel_text, rel_choice = _release_opt('D')
        rel_choice['explain'] = 'Only use if you already completed the physical step and an agent can now proceed.'
        options.append(rel_text)
        choices.append(rel_choice)
        recommend = ('A - this card stopped for a physical step only David can do; releasing an agent before it is '
                     'done will only stop again.')
    elif mode == 'replan':
        options.append('A) Replan: creates a replan task to diagnose why it stopped and write a bounded plan before '
                       'running again.')
        choices.append(dict(label='A: Replan (recommended)', value='replan', recommended=True,
                            explain='Diagnoses the stall and writes a new bounded plan instead of repeating the loop.'))
        options.append('B) Archive: stops the card for good; no more runs or cost; reopen the card to undo.')
        choices.append(dict(label='B: Archive', value='archive', explain='Stops the card; nothing more runs.'))
        options.append('C) Keep parked: changes nothing and hides this red for 24 h or until the card changes; free.')
        choices.append(dict(label='C: Keep parked', value='keep_parked',
                            explain='Leaves it parked; the red returns in 24 h if nothing changes.'))
        rel_text, rel_choice = _release_opt('D')
        options.append(rel_text)
        choices.append(rel_choice)
        recommend = 'A - replan with a bounded approach; releasing unchanged after this stop is unlikely to converge.'
    else:
        rel_text, rel_choice = _release_opt('A')
        rel_choice['label'] += ' (recommended)'
        rel_choice['recommended'] = True
        options.append(rel_text)
        choices.append(rel_choice)
        options.append('B) Archive: stops the card for good; no more runs or cost; reopen the card to undo.')
        choices.append(dict(label='B: Archive', value='archive', explain='Stops the card; nothing more runs.'))
        options.append('C) Keep parked: changes nothing and hides this red for 24 h or until the card changes; free.')
        choices.append(dict(label='C: Keep parked', value='keep_parked',
                            explain='Leaves it parked; the red returns in 24 h if nothing changes.'))
        recommend = 'A - it was parked, not finished; releasing lets it finish, and you can stop it again any time.'

    scope = '\n'.join([f'Situation: {situation}' + (f' {extra_note}' if extra_note else ''), 'Options:', *options,
                       f'Recommend: {recommend}'])
    tried = ('Tried: nothing acts on a parked card by itself; its holder has not moved it since it was parked. '
             'Only you can: decide whether to replan, archive, keep parked, or release it.')
    return dict(action=f'Decide what happens to the parked card “{title}”.', interaction='approval',
                why_human=tried, scope=scope, choices=[dict(c) for c in choices], overdue=True)


def _encoded(value):
    # Byte-identical to kanban_mirror.encoded: bindings and receipts compare these strings.
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def committed(api, c, binding, op):
    """Read exact durable release evidence; never issue a transition while reconciling."""
    snap = json.loads(binding['snapshot'])
    if not snap.get('overdue'):
        return None
    request = json.loads(binding['request'])
    choice = next((i for i, ch in enumerate(request['choices'])
                   if ch['id'] == op.get('decision', {}).get('choiceId')), None)
    if choice is None or snap['ask']['choices'][choice]['value'] != 'release':
        return None
    note = 'Desktop Release, operation ' + op['operationId']
    release = getattr(api, 'release', None)
    done = release.released_by(c, binding['task'], note) if release is not None else None
    if done is not None:
        return dict(released=done, outcome='released')
    if c.execute("SELECT 1 FROM task_events WHERE task_id=? AND kind='promoted_manual' "
                 "AND json_extract(payload,'$.reason')=?", (binding['task'], note)).fetchone():
        return dict(released=binding['task'], outcome='promoted')
    return None


def deliver(mirror, api, c, binding, op):
    """Release / Archive / Keep parked on an overdue-triage card, as the person's act the click is.

    Release goes through core ``kanban_release.release`` with a human writer first, so it counts as a
    person's release on the Board (spend/scope stops and an exhausted reviewer allowance included); only a
    card no stop holds (``not_held``) is promoted instead. Every write is fenced on the exact frozen
    snapshot. A refusal leaves the card as it is, says why on the card and fails the operation."""
    import hashlib
    core, encoded = mirror.core, _encoded
    snap = json.loads(binding['snapshot'])
    request = json.loads(binding['request'])
    choice = next((i for i, ch in enumerate(request['choices']) if ch['id'] == op['decision']['choiceId']), None)
    if choice is None:
        raise core.ActionError('Unknown card choice', 409)
    value = snap['ask']['choices'][choice]['value']
    if value not in CHOICES or (value == 'release' and not snap['overdue']['route']):
        raise core.ActionError('Unknown card choice', 409)
    operation = op['operationId']
    task = binding['task']
    label = {'release': 'Release', 'replan': 'Replan', 'archive': 'Archive', 'keep_parked': 'Keep parked'}[value]
    comment = f'{label} chosen in Desktop for this overdue parked card.\nOperation: {operation}'
    receipt = dict(destination='kanban_ask', board=binding['board'], task=task,
                   operationId=operation, value=value, executionStarted=False,
                   fingerprint=hashlib.sha256(encoded([op['intent'], op['decision']]).encode()).hexdigest())

    def fence(conn):
        if mirror._receipt(conn, binding, op):
            return 'already recorded'
        current = mirror._snapshot(conn, task, op['owner'], presentation=False)
        return None if current is not None and encoded(current) == binding['snapshot'] else 'changed ask'

    def changed():
        return core.ActionError('Source card ask changed or transition refused', 409)

    def record(extra, text):
        with api.write_txn(c):
            old = mirror._receipt(c, binding, op)
            if old:
                return old
            api.add_comment(c, task, 'user-steps', text)
            c.execute('INSERT INTO task_events(task_id,kind,payload,created_at) VALUES (?,?,?,?)',
                      (task, 'user_steps_answer', encoded(dict(user_steps_projection=dict(receipt, **extra))),
                       int(time.time())))
        return mirror._receipt(c, binding, op)

    def refuse(reason):
        if not c.execute("SELECT 1 FROM task_comments WHERE task_id=? AND author='user-steps' AND body=?",
                         (task, reason)).fetchone():  # a redelivery says it once
            api.add_comment(c, task, 'user-steps', reason)
        raise core.ActionError(reason.split('\n', 1)[0], 409)

    if value == 'archive':
        api.archive_task(c, task, precondition=fence, comment=('user-steps', comment),
                         event_extra={'user_steps_projection': receipt})
    elif value == 'replan':
        replan_task = None
        if fence(c):
            raise changed()
        try:
            from hermes_cli import kanban_db as kb
            src = kb.get_task(c, task)
            replan_title = f'Replan: {(src.title if src else snap.get("title") or task)[:100]}'
            replan_body = (
                f'Diagnose why {task} stopped ({snap["overdue"].get("reason") or "non-converging stop"}) '
                f'and write a bounded replacement plan back onto {task}, split into child cards, '
                f'or archive if obsolete.\nOperation: {operation}'
            )
            replan_task = kb.create_task(
                c,
                title=replan_title,
                body=replan_body,
                assignee=(src.assignee if src and src.assignee else 'default'),
                idempotency_key=f'replan:desktop:{task}:{operation}',
                session_id=(src.session_id if src else None),
            )
            kb.link_tasks(c, replan_task, task)
            with api.write_txn(c):
                c.execute("UPDATE tasks SET status='todo' WHERE id=? AND status='triage'", (task,))
                c.execute('INSERT INTO task_events(task_id,kind,payload,created_at) VALUES (?,?,?,?)',
                          (task, 'replan_requested',
                           encoded(dict(by='desktop', operation=operation, replan_task=replan_task)),
                           int(time.time())))
        except Exception:
            replan_task = None
            with api.write_txn(c):
                c.execute('INSERT INTO task_events(task_id,kind,payload,created_at) VALUES (?,?,?,?)',
                          (task, 'replan_requested', encoded(dict(by='desktop', operation=operation)), int(time.time())))
        extra = dict(outcome='replan_requested', **({'replan_task': replan_task} if replan_task else {}))
        return record(extra, comment + (f'\nReplan card: {replan_task}' if replan_task else '\nReplan requested.'))
    elif value == 'keep_parked':
        attention = _attention()
        with api.write_txn(c):
            if not mirror._receipt(c, binding, op):
                if fence(c):
                    raise changed()
                api.add_comment(c, task, 'user-steps', comment)
                c.execute('INSERT INTO task_events(task_id,kind,payload,created_at) VALUES (?,?,?,?)',
                          (task, attention.PARK_ACK, encoded(dict(by='desktop', quiet_s=attention.PARK_QUIET_S,
                                                                  user_steps_projection=receipt)),
                           int(time.time())))
    else:
        release = getattr(api, 'release', None)
        note = 'Desktop Release, operation ' + operation
        done = committed(api, c, binding, op)
        if done is not None:  # a crash after the release, before its receipt: record it now
            return record(done, comment + '\nReleased.')
        if fence(c):
            raise changed()
        if release is not None:
            out = release.release(c, task, writer=release.human_writer('desktop-operation:' + operation),
                                  author='user-steps', note=note, precondition=fence)
            if out['outcome'] == 'refused' and out['refusal'] == 'ask_changed':
                raise changed()
            if out['outcome'] != 'refused':
                return record(dict(released=out['target'], outcome=out['outcome']), comment + '\nReleased.')
            if out['refusal'] != 'not_held':
                refuse(f"Desktop Release did not release this card ({out['refusal']}): {out['message']}"
                       f'\nOperation: {operation}')
        from hermes_cli.kanban_db_promote import promote_task
        ok, why = promote_task(c, task, actor='user-steps', reason=note, precondition=fence)
        if not ok:
            if why in ('already recorded', 'changed ask') or 'changed during promotion' in str(why):
                raise changed()
            refuse(f'Desktop Release did not move this card: {why}\nOperation: {operation}')
        return record(dict(released=task, outcome='promoted'), comment)
    recorded = mirror._receipt(c, binding, op)
    if not recorded:
        raise changed()
    return recorded
