"""Source projections. Never store transcript bodies or tool arguments.

Each source commits its cursor together with derived samples. Session sources
revisit changed sessions, including pending calls/turns; board sources revisit
changed tasks, including old tasks that finish after the initial backfill.
"""
from collections import defaultdict
from contextlib import closing
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import urllib.parse
import urllib.request

NOTICES = {'kanban_notice', 'internal_notification', 'process_complete',
           'async_delegation_complete', 'loop_tick', 'auto_continue'}


def ro_connect(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
    db.execute('PRAGMA query_only=ON')
    db.row_factory = sqlite3.Row
    return db


def sample(metric, key, start, end, host='local', gateway='local', **attrs):
    if start is None or end is None or end < start:
        return None
    event_id = hashlib.sha256((metric + ':' + str(key)).encode()).hexdigest()
    return dict(id=event_id, metric=metric, start=start, dur_ms=(end-start)*1000,
                host=host, gateway=gateway, attrs={k: str(v) for k, v in attrs.items()})


def text_content(row):
    text = row.get('content') or ''
    if text.startswith('\x00json:'):
        try:
            text = '\n'.join(b.get('text', '') for b in json.loads(text[6:]) if b.get('type') == 'text')
        except (ValueError, TypeError, AttributeError):
            return '[Undecodable structured content]'
    if row['role'] == 'user':
        text = re.split(r'\n(?:\[|<memory-context>|@image:)', text, 1)[0].strip()
        if text.startswith(('Canonical user decision.', 'Message from another Hermes session', 'This comes from an agent')):
            return '[Runtime notice]'
    return text


def state_samples(rows, definitions, source_id='state', host='local', gateway='local', profile=None):
    """Independent pure projection, matching research's earliest-message UID dedup."""
    by_session = defaultdict(list)
    for row in rows:
        by_session[row['session_id']].append(dict(row))
    for sid, messages in by_session.items():
        seen, clean = set(), []
        for m in sorted(messages, key=lambda r: (r['timestamp'], r['id'])):
            key = m.get('message_uid') or (m['timestamp'], m['role'], m.get('tool_call_id'), m.get('content'), m.get('tool_calls'))
            if key in seen:
                continue
            seen.add(key)
            m['content'] = text_content(m)
            clean.append(m)
        pending = {}
        for m in clean:
            if m['role'] == 'assistant' and m.get('tool_calls'):
                raw_calls = m['tool_calls']
                if isinstance(raw_calls, list):
                    calls = raw_calls
                else:
                    try:
                        calls = json.loads(raw_calls)
                    except (TypeError, ValueError):
                        calls = []
                for call in calls if isinstance(calls, list) else []:
                    if not isinstance(call, dict):
                        continue
                    function = call.get('function') or {}
                    if not isinstance(function, dict):
                        continue
                    for key in ('id', 'call_id'):
                        if call.get(key):
                            pending[call[key]] = (m['timestamp'], function.get('name', call.get('name', 'unknown')))
            if m['role'] == 'tool':
                call = pending.pop(m.get('tool_call_id'), None)
                if call:
                    name = m.get('tool_name') or call[1]
                    for definition in definitions:
                        if definition['end'] == 'tool_result' and definition['start'] == name:
                            result = sample(definition['id'], (source_id, sid, m.get('tool_call_id')), call[0], m['timestamp'], host, gateway, session=sid, **({'profile': profile} if profile else {}))
                            if result:
                                yield result
        for i, user in enumerate(clean):
            if user['role'] != 'user' or user.get('display_kind') in NOTICES:
                continue
            text = user['content'].strip()
            if not text or re.match(r'^[\[<]|^[^\w\s]+\s*\[', text):
                continue
            boundary = next((j for j in range(i+1, len(clean)) if clean[j]['role'] == 'user'), len(clean))
            assistants = [m for m in clean[i+1:boundary] if m['role'] == 'assistant']
            finals = [m for m in assistants if not m.get('tool_calls') and m.get('finish_reason') in ('stop', 'end_turn') and m['content'].strip()]
            for definition in definitions:
                if definition['start'] != 'typed_user':
                    continue
                end = assistants[0] if definition['end'] == 'first_assistant' and assistants else (finals[-1] if definition['end'] == 'explicit_final' and finals else None)
                if end:
                    key = (source_id, sid, user.get('message_uid') or user['id'])
                    extra = {'profile': profile} if profile else {}
                    result = sample(definition['id'], key, user['timestamp'], end['timestamp'], host, gateway, session=sid, **extra)
                    if result:
                        yield result
                        if definition['end'] == 'explicit_final':
                            yield from turn_components(definition['id'], key, clean[i:boundary], end, host, gateway, sid, extra)


def turn_components(metric, key, turn, end, host, gateway, sid, extra):
    """Split one turn into time waiting on the model and time running tools.

    Each gap between consecutive messages ends in either an assistant message
    (model) or a tool result (that tool). Gaps partition the turn exactly, so
    model + tools equals the turn duration. Parallel tool results are counted
    in arrival order, never twice. Only metric names and durations are kept.
    """
    totals = {'model': 0.0, 'tools': 0.0}
    tools = {}
    previous = turn[0]
    for m in turn[1:]:
        gap = max(0.0, m['timestamp'] - previous['timestamp'])
        if m['role'] == 'tool':
            name = (m.get('tool_name') or 'unknown')[:80]
            totals['tools'] += gap
            tools[name] = tools.get(name, 0.0) + gap
        else:
            totals['model'] += gap
        previous = m
        if m is end:
            break
    start = turn[0]['timestamp']
    parts = [*totals.items(), *(('tool:' + n, d) for n, d in tools.items())]
    for part, seconds in parts:
        result = sample(metric + '~' + part, key + (part,), start, start + seconds, host, gateway, session=sid, **extra)
        if result:
            yield result


def collect_state(path, store, definitions, since, until, host='local', gateway='local', profile=None):
    source = 'state:' + str(Path(path).resolve())
    from .registry import fingerprint
    # components-v1: replay retained sessions once so existing turns gain their
    # model/tool split; parent samples are deduplicated by identity.
    cursor_key = source + ':' + fingerprint(definitions) + ':components-v1'
    previous = store.cursor(cursor_key) or {}
    with closing(ro_connect(path)) as db:
        ceiling = db.execute('SELECT COALESCE(MAX(id),0) FROM messages').fetchone()[0]
        # Restrict to Desktop: these are interactive proxies, not autonomous jobs.
        sessions = db.execute('''SELECT DISTINCT m.session_id FROM messages m JOIN sessions s ON s.id=m.session_id
            WHERE s.source='desktop' AND m.id>? AND m.id<=? AND m.timestamp>=?''',
                              (previous.get('id', 0), ceiling, since)).fetchall()
        samples = []
        for (sid,) in sessions:
            rows = [dict(r) for r in db.execute('''SELECT id,session_id,role,
                CASE WHEN role='user' THEN content WHEN role='assistant' THEN substr(content,1,400) ELSE NULL END content,
                tool_call_id,tool_calls,tool_name,timestamp,finish_reason,display_kind,message_uid
                FROM messages WHERE session_id=? AND timestamp>=? AND timestamp<=? ORDER BY timestamp,id''', (sid, since, until))]
            samples.extend(state_samples(rows, definitions, source, host, gateway, profile))
    from . import exporter
    return exporter.ingest(store, samples, cursor_key, {'id': ceiling, 'at': until})


def board_samples(tasks, events, definitions, source_id='board', host='local', gateway='local', profile=None, board=None):
    owner = {k: v for k, v in dict(profile=profile, board=board).items() if v}
    grouped = defaultdict(list)
    for event in events:
        grouped[event['task_id']].append(event)
    for task in tasks:
        history = sorted(grouped[task['id']], key=lambda e: e['id'])
        for definition in definitions:
            start_kind, end_kind = definition['start'], definition['end']
            if start_kind == 'created':
                start = next((e['created_at'] for e in history if e['kind'] == 'created'), None)
                ends = [e['created_at'] for e in history if e['kind'] == end_kind]
                end = (ends[-1] if end_kind == 'completed' else ends[0]) if ends else None
                result = sample(definition['id'], (source_id, task['id']), start, end, host, gateway, card=task['id'], **owner)
                if result:
                    yield result
            else:
                pending = None
                for event in history:
                    if event['kind'] == start_kind:
                        pending = event
                    elif event['kind'] == end_kind and pending is not None:
                        result = sample(definition['id'], (source_id, pending['id'], event['id']), pending['created_at'], event['created_at'], host, gateway, card=task['id'], **owner)
                        if result:
                            yield result
                        pending = None


def collect_board(path, store, definitions, since, until, host='local', gateway='local', profile=None, board=None):
    source = 'kanban:' + str(Path(path).resolve())
    from .registry import fingerprint
    cursor_key = source + ':' + fingerprint(definitions) + ':events-v2'
    previous = store.cursor(cursor_key) or {}
    with closing(ro_connect(path)) as db:
        ceiling = db.execute('SELECT COALESCE(MAX(id),0) FROM task_events').fetchone()[0]
        tasks = [dict(r) for r in db.execute('''SELECT DISTINCT t.id FROM tasks t
             JOIN task_events e ON e.task_id=t.id WHERE e.id>? AND e.id<=?
             AND e.created_at>=? AND e.created_at<=?''',
                                           (previous.get('id', 0), ceiling, since, until))]
        events = []
        for task in tasks:
            events.extend(dict(r) for r in db.execute('''SELECT id,task_id,kind,created_at FROM task_events
                WHERE task_id=? AND created_at<=? ORDER BY created_at,id''', (task['id'], until)))
    from .store import RETENTION_SECONDS
    samples = [s for s in board_samples(tasks, events, definitions, source, host, gateway, profile, board)
               if min(since,until-RETENTION_SECONDS) <= s['start'] <= until]
    # Board events are append-only: incoming observations revise existing values.
    # A recently archived old card is not an authoritative deletion of its retained
    # observation merely because its creation falls outside this backfill window.
    return store.reconcile(samples, [d['id'] for d in definitions], cursor_key,
                           {'id': ceiling, 'at': until}, [], now=until)


def _iso_to_epoch(val):
    if val is None or val == '' or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        ts = float(val)
        if not math.isfinite(ts):
            return None
        return ts / 1000.0 if ts > 1e12 else ts
    if isinstance(val, str):
        raw = val.strip()
        if not raw:
            return None
        try:
            ts = datetime.fromisoformat(raw.replace('Z', '+00:00')).timestamp()
            return float(ts) if math.isfinite(ts) else None
        except ValueError:
            return None
    return None


def _aurora_get(cp_url, cp_token, path, timeout=10.0):
    from .store import _aurora_guard
    guard = _aurora_guard()
    if guard['is_real_urlopen'](urllib.request.urlopen):
        refusal = guard['live_cp_refusal_message'](cp_url)
        if refusal:
            raise RuntimeError(refusal)
    url = cp_url.rstrip('/') + path
    headers = {'Accept': 'application/json'}
    if cp_token:
        headers['Authorization'] = 'Bearer ' + str(cp_token)
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode('utf-8'))


def collect_aurora_state(cp_url, cp_token, store, definitions, since, until,
                         host='local', gateway='local', profile=None,
                         source_id=None, fetch=None):
    """Collect interactive desktop turn/tool latencies from Aurora control-plane."""
    base = str(cp_url).rstrip('/')
    source = source_id or ('aurora-state:' + base)
    from .registry import fingerprint
    cursor_key = 'aurora-state:' + base + ':' + fingerprint(definitions) + ':components-v1'
    previous = store.cursor(cursor_key) or {}
    prev_sessions = previous.get('sessions') if isinstance(previous.get('sessions'), dict) else {}
    get = fetch or (lambda path: _aurora_get(base, cp_token, path))

    listing = get('/v1/sessions?source=desktop&order=recent&min_messages=1&limit=200&include_archived=true')
    sessions = listing.get('sessions') if isinstance(listing, dict) else []
    next_sessions = dict(prev_sessions)
    samples = []

    for sess in sessions if isinstance(sessions, list) else []:
        if not isinstance(sess, dict):
            continue
        sid = sess.get('id') or sess.get('session_id')
        if not sid:
            continue
        activity_at = _iso_to_epoch(
            sess.get('last_activity_at') or sess.get('updated_at') or sess.get('last_active') or sess.get('started_at')
        )
        if activity_at is not None and activity_at < since:
            continue
        msg_count = int(sess.get('message_count') or 0)
        mark = [activity_at, msg_count]
        prev_mark = prev_sessions.get(sid)
        # Skip completely unchanged sessions once already captured past their last activity.
        if prev_mark == mark and activity_at is not None and until - activity_at > 120:
            continue
        qs = urllib.parse.urlencode({'order': 'latest', 'limit': 2000, 'channel': 'chat'})
        payload = get(f'/v1/sessions/{urllib.parse.quote(str(sid), safe="")}/messages?{qs}')
        raw_msgs = payload.get('messages') if isinstance(payload, dict) else []
        rows = []
        for m in raw_msgs if isinstance(raw_msgs, list) else []:
            if not isinstance(m, dict):
                continue
            ts = _iso_to_epoch(m.get('created_at') or m.get('timestamp'))
            if ts is None or ts < since or ts > until:
                continue
            role = m.get('role')
            content = m.get('content')
            if role == 'assistant' and isinstance(content, str):
                content = content[:400]
            elif role == 'tool':
                content = None
            meta = m.get('metadata') if isinstance(m.get('metadata'), dict) else {}
            rows.append({
                'id': m.get('id') or 0,
                'session_id': m.get('session_id') or sid,
                'role': role,
                'content': content,
                'tool_call_id': m.get('tool_call_id'),
                'tool_calls': m.get('tool_calls'),
                'tool_name': m.get('tool_name'),
                'timestamp': ts,
                'finish_reason': m.get('finish_reason'),
                'display_kind': m.get('display_kind') or meta.get('display_kind'),
                'message_uid': m.get('message_uid'),
            })
        if rows:
            samples.extend(state_samples(rows, definitions, source, host, gateway, profile))
        next_sessions[sid] = mark

    # Keep cursor bounded to the 500 most recently active sessions.
    if len(next_sessions) > 500:
        ordered = sorted(
            next_sessions.items(),
            key=lambda kv: kv[1][0] if isinstance(kv[1], list) and kv[1] and kv[1][0] is not None else 0,
            reverse=True,
        )[:500]
        next_sessions = dict(ordered)
    from . import exporter
    return exporter.ingest(store, samples, cursor_key, {'sessions': next_sessions, 'at': until})


def collect_aurora_board(cp_url, cp_token, store, definitions, since, until,
                         host='local', gateway='local', profile=None, board=None,
                         source_id=None, use_reconcile=True, fetch=None):
    """Collect kanban card_queue and card_create_done latencies from Aurora control-plane."""
    base = str(cp_url).rstrip('/')
    source = source_id or ('aurora-kanban:' + base)
    from .registry import fingerprint
    cursor_key = 'aurora-kanban:' + base + ':' + fingerprint(definitions) + ':events-v2'
    get = fetch or (lambda path: _aurora_get(base, cp_token, path))

    payload = get('/v1/cards?include_terminal=true&limit=500')
    cards = payload.get('cards') if isinstance(payload, dict) else []
    tasks, events = [], []
    ev_id = 1
    for card in cards if isinstance(cards, list) else []:
        if not isinstance(card, dict):
            continue
        cid = card.get('id') or card.get('card_id')
        if not cid:
            continue
        created_at = _iso_to_epoch(card.get('created_at'))
        if created_at is None or created_at > until:
            continue
        started_at = _iso_to_epoch(card.get('started_at'))
        completed_at = _iso_to_epoch(card.get('completed_at'))
        tasks.append({'id': cid})
        events.append({'id': ev_id, 'task_id': cid, 'kind': 'created', 'created_at': created_at})
        ev_id += 1
        if started_at is not None and started_at <= until:
            events.append({'id': ev_id, 'task_id': cid, 'kind': 'claimed', 'created_at': started_at})
            ev_id += 1
        if completed_at is not None and completed_at <= until:
            events.append({'id': ev_id, 'task_id': cid, 'kind': 'completed', 'created_at': completed_at})
            ev_id += 1

    from .store import RETENTION_SECONDS
    samples = [
        s for s in board_samples(tasks, events, definitions, source, host, gateway, profile, board)
        if min(since, until - RETENTION_SECONDS) <= s['start'] <= until
    ]
    if use_reconcile:
        return store.reconcile(samples, [d['id'] for d in definitions], cursor_key,
                               {'at': until}, [], now=until)
    from . import exporter
    return exporter.ingest(store, samples, cursor_key, {'at': until})


def collect_journals(paths, store, definitions, until, host='local', gateway='local'):
    """Persist unfinished stage pairs across files, rotation and process restarts."""
    from . import turn_stages
    inserted = 0
    pairs = [d for d in definitions if d.get('source') == 'request-stages']
    metrics = {d['id'] for d in definitions}
    from .registry import fingerprint
    revision = fingerprint(definitions)
    for path in sorted(map(Path, paths)):
        stat = path.stat()
        source = 'journal:' + str(path.resolve()) + ':' + revision
        old = store.cursor(source) or {}
        offset = old.get('offset', 0) if old.get('inode') == stat.st_ino and old.get('offset', 0) <= stat.st_size else 0
        if old.get('inode') == stat.st_ino and offset == stat.st_size:
            continue
        # Native trace discovery must not build the unrelated HTTP pair blob.
        pending = store.meta_get('stage_pending', {}) if pairs else {}
        samples = []
        turn_samples = []
        with path.open('rb') as stream:
            stream.seek(offset)
            while True:
                line = stream.readline()
                if not line or not line.endswith(b'\n'):
                    break  # partial writes are retried, never consumed
                offset = stream.tell()
                try:
                    row = json.loads(line)
                    if 'metric' in row:
                        if row['metric'] in turn_stages.METRICS:
                            from .store import _sample
                            turn = _sample(row)
                            # The producer may append after cycle.now was taken;
                            # only expired rows are excluded before cursor advance.
                            if turn_stages.valid(turn) and turn['start'] >= until-turn_stages.RETENTION:
                                turn_samples.append(turn)
                        if row['metric'] in metrics:
                            from .store import _sample
                            samples.append(_sample(row))
                        continue
                    if not pairs:
                        continue
                    key = str(row.get('boot')) + ':' + str(row['id'])
                    stages = pending.setdefault(key, {})
                    stages[row['stage']] = {k: row.get(k) for k in ('utc_ns', 'mono_ns', 'path', 'method')}
                    for d in definitions:
                        a, b = stages.get(d['start']), stages.get(d['end'])
                        if not a or not b or (d.get('path') and d['path'] != a.get('path')):
                            continue
                        if a.get('mono_ns') is None or b.get('mono_ns') is None or not a.get('utc_ns'):
                            continue
                        start = a['utc_ns'] / 1e9
                        dur = (b['mono_ns'] - a['mono_ns']) / 1e9
                        result = sample(d['id'], key, start, start+dur, host, gateway)
                        if result:
                            samples.append(result)
                except (ValueError, TypeError, KeyError):
                    continue
        # Pending rows are a recoverable projection: save before cursor commit.
        if pairs:
            pending = {key: stages for key, stages in pending.items() if any((s.get('utc_ns') or 0)/1e9 >= until-3600 for s in stages.values())}
            store.meta_set('stage_pending', dict(list(pending.items())[-10000:]))
        # Commit projection before the cursor: interruption replays safely.
        from . import exporter
        if exporter.ingest_turns(store, turn_samples, until):
            exporter.enqueue(turn_samples)
        inserted += exporter.ingest(store, samples, source, {'inode': stat.st_ino, 'offset': offset, 'at': until})
    return inserted
