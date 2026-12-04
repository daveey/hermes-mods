"""PanelModel v1: pure presentation reducer. No stores, clocks, RPCs or authority writes.

The canonical outcome is consumed, never inferred from the section counts. Execution
observations use core's shared projector; the optional projector argument enables
core-free fixture tests without a second implementation of evidence semantics.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo


def _load_panel_part(mod_name: str, filename: str):
    import threading as _hermes_threading
    with sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
        spec = importlib.util.spec_from_file_location(mod_name, Path(__file__).with_name(filename))
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        mod._hermes_loading = True
        prev = sys.modules.get(spec.name)
        sys.modules[spec.name] = mod
        try:
            spec.loader.exec_module(mod)
        except BaseException:
            if prev is None:
                sys.modules.pop(spec.name, None)
            else:
                sys.modules[spec.name] = prev
            raise
        finally:
            mod.__dict__.pop('_hermes_loading', None)
    return mod


_brief = _load_panel_part('_panel_brief', 'brief.py')
parse_brief = _brief.parse_brief
_relative = _load_panel_part('_panel_relative_text', 'relative_text.py')
relative = _relative.relative
_hierarchy = _load_panel_part('_panel_hierarchy', 'hierarchy.py')
_actionability = _load_panel_part('_panel_actionability', 'actionability.py')
_ownership = _load_panel_part('_panel_ownership', 'ownership.py')
_failure_rows = _load_panel_part('_panel_failure_rows', 'failure_rows.py')
_control_asks = _load_panel_part('_panel_control_asks', 'control_asks.py')

SECTIONS = ('needs_you', 'stuck', 'running', 'waiting', 'ready', 'done')
TERMINAL = {'done', 'archived', 'cancelled', 'canceled', 'resolved', 'withdrawn'}
ACTIVE = {'running', 'review', 'ready', 'todo', 'blocked', 'scheduled', 'triage'}
STUCK_S = 7200
# A quiet session's board bundle is fully re-read only every QUIET_FULL_EVERY_S (300 s, dashboard/feed.py); card
# events recompute it at once. Within that cadence plus slack an older snapshot is still the current parked state, so a
# delivery wait (CI, deploy, clock) keeps its light-blue colour; past it the colour drops to the uncoloured default.
HISTORICAL_DELIVERY_S = 360
DELIVERY_KINDS = frozenset({'ci', 'deploy', 'clock', 'card'})  # light-blue/purple waits; 'agent' still drops when aged


def obj(value):
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or '{}')
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def published_status(outcome):
    """Validate the backend wire envelope; never derive a replacement from rows or legacy kind."""
    status = outcome.get('status')
    def wire_integer(value):
        # JSON has one number type: match Number.isSafeInteger after parsing in Desktop.
        return type(value) in (int, float) and 0 <= value <= 9007199254740991 and value == int(value)

    if not isinstance(status, dict) or not wire_integer(status.get('status_version')) or status['status_version'] != 1:
        return None
    for key in ('revision', 'generation'):
        if not wire_integer(status.get(key)):
            return None
    if not all(isinstance(status.get(k), dict) for k in ('identity', 'coverage', 'presentation')):
        return None
    identity, coverage, paint = (status[k] for k in ('identity', 'coverage', 'presentation'))
    if not all(isinstance(identity.get(k), str) and identity[k] for k in ('gateway', 'profile', 'session_id', 'owner_epoch')):
        return None
    if coverage.get('state') not in ('complete', 'unknown') or paint.get('stripe') not in ('attention', 'blocked', 'done', 'external', 'none', 'stuck', 'waiting'):
        return None
    for value in (coverage.get('reasons'), paint.get('reason_codes')):
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return None
    if status.get('kind') not in ('decision', 'done', 'muted', 'running', 'unresolved', 'waiting'):
        return None
    if paint['stripe'] == 'done' and (coverage['state'] != 'complete' or status['kind'] != 'done'):
        return None
    return status


def text(value):
    return value if isinstance(value, str) else ''


def flat(value):
    return ' '.join(text(value).split())


def number(value):
    try:
        return float(value or 0)
    except (ValueError, TypeError):
        return 0


def seconds(value):
    n = number(value)
    return n / 1000 if n > 1e11 else n


# Emoji-presentation symbols the Desktop fonts draw as tofu (a Hermes-bug title carried "⛔"). Plain text symbols
# such as ⚠ ✓ → stay: they render everywhere.
_EMOJI_RANGES = (
    (0x1F000, 0x1FAFF), (0x231A, 0x231B), (0x23E9, 0x23F3), (0x23F8, 0x23FA),
    (0x25FD, 0x25FE), (0x2614, 0x2615), (0x2648, 0x2653), (0x267F, 0x267F),
    (0x2693, 0x2693), (0x26A1, 0x26A1), (0x26AA, 0x26AB), (0x26BD, 0x26BE),
    (0x26C4, 0x26C5), (0x26CE, 0x26CE), (0x26D4, 0x26D4), (0x26EA, 0x26EA),
    (0x26F2, 0x26F3), (0x26F5, 0x26F5), (0x26FA, 0x26FA), (0x26FD, 0x26FD),
    (0x2705, 0x2705), (0x270A, 0x270B), (0x2728, 0x2728), (0x274C, 0x274C),
    (0x274E, 0x274E), (0x2753, 0x2755), (0x2757, 0x2757), (0x2795, 0x2797),
    (0x27B0, 0x27B0), (0x27BF, 0x27BF), (0x2B1B, 0x2B1C), (0x2B50, 0x2B50),
    (0x2B55, 0x2B55), (0xFE0F, 0xFE0F), (0x200D, 0x200D), (0x20E3, 0x20E3),
)


def clean(value):
    """Display text without emoji glyphs the fonts cannot draw, whitespace collapsed."""
    return flat(''.join(c for c in text(value) if not any(lo <= ord(c) <= hi for lo, hi in _EMOJI_RANGES)))


def short_dur(value):
    n = max(0, int(value))
    if n < 60:
        return f'{n}s'
    m, h, d = n // 60, n // 3600, n // 86400
    if d:
        return f'{d}d' + (f' {h % 24}h' if h % 24 else '')
    if h:
        return f'{h}h' + (f' {m % 60}m' if m % 60 else '')
    return f'{m}m'


def ago(at, now):
    n = max(0, int(now - at))
    return 'just now' if n < 60 else f'{n // 60} min ago' if n < 3600 else f'{n // 3600} h ago' if n < 86400 else f'{n // 86400} d ago'


def pacific(at):
    return datetime.fromtimestamp(at, ZoneInfo('America/Los_Angeles')).strftime('%Y-%m-%d %H:%M %Z')


QUIET_S = 20 * 60  # a running card with no event this long reads "quiet" (Stuck takes over at STUCK_S)


def where_text(row):
    """Where the run is, in one short word: a worker name, hub, pool, or the owning gateway."""
    m = text(row.get('run_machine'))
    if m == 'worker-pool':
        return 'pool'
    return m or (text(row.get('gateway')) if row.get('gateway') not in (None, '', 'local') else '')


def model_text(row):
    """`class:deep` -> `deep`, `claude-opus-5-5` -> `opus-5-5`; '' when unknown."""
    return ', '.join(p for p in (re.sub(r'^(class:|claude-)', '', s.strip()) for s in text(row.get('run_model')).split(',')) if p)


def failures_text(row):
    """`3 failures` when the card's failed-run count is a positive integer, else '' (missing/unreadable shows nothing)."""
    n = row.get('failed_runs')
    if type(n) is not int or n <= 0:
        return ''
    return f'{n} failure' + ('' if n == 1 else 's')


def money(usd):
    return f'${usd:.2f}' if usd < 100 else f'${usd:,.0f}'


def tokens_text(n):
    return f'{n / 1e9:.1f}B tokens' if n >= 1e9 else f'{n / 1e6:.1f}M tokens' if n >= 1e6 else f'{n // 1000}k tokens' if n >= 1000 else f'{n} tokens'


def done_meta(row):
    """Done row: `42m · 2 restarts · $3.10` (how long its runs took, restarts, dollars), or None without stats.

    Dollars are the worker-reported cost, else the run's tokens at its model's API list price; `~` marks a sum
    missing runs it could not price (a class-routed run records no concrete model). With no priced run at all
    the token count stands in, never a made-up dollar figure."""
    s = obj(row.get('run_stats'))
    whole = lambda v: v if type(v) is int and v > 0 else 0
    runs, secs, priced, reported, tokens = (whole(s.get(k)) for k in ('runs', 'run_seconds', 'priced_runs', 'usage_runs', 'tokens'))
    usd = s.get('cost_usd')
    usd = float(usd) if isinstance(usd, (int, float)) and not isinstance(usd, bool) and usd > 0 else 0.0
    if not runs:
        return None
    restarts = runs - 1
    cost = ('~' if priced < reported else '') + money(usd) if usd and priced else tokens_text(tokens) if tokens else ''
    detail = ' · '.join(p for p in [short_dur(secs) if secs else '',
                                    f'{restarts} restart' + ('' if restarts == 1 else 's') if restarts else '', cost] if p)
    spend = (f'{money(usd)} for {priced} of {reported} runs with usage (reported cost, else tokens at API list price)'
             if usd and priced else 'cost unknown')
    line = ' · '.join(p for p in [f'{runs} run' + ('' if runs == 1 else 's'), f'run time {short_dur(secs)}' if secs else '',
                                  tokens_text(tokens) if tokens else '', spend] if p)
    return {'detail': detail, 'details': [line]}


def run_meta(row, state, progress, now, *, wire=False):
    """Running/review row detail: `worker-a4 · opus-5-5 · 12m · 2 failures` (or `quiet 25m`), plus full-word details lines."""
    where, model = where_text(row), model_text(row)
    since = seconds(row.get('current_run_started_at')) or seconds(row.get('started_at'))
    quiet = bool(progress) and now - progress >= QUIET_S
    age = lambda at: relative(at, 'ago') if wire else ago(at, now)
    run_for = (relative(since, 'elapsed') if wire else short_dur(now - since)) if 0 < since <= now else ''
    last = (f'last event{" " + row["activity_kind"] if row.get("activity_kind") else ""} {age(progress)}' if progress else 'last event unknown')
    head = ['in review'] if state == 'review' else []
    detail = ' · '.join(p for p in [*head, where, model, f'quiet {relative(progress, "elapsed") if wire else short_dur(now - progress)}' if quiet else run_for or (age(progress) if progress else ''), failures_text(row)] if p) or 'running'
    details = [' · '.join(p for p in [f'card {row.get("id")}' if row.get('id') else '', f'assignee {row["assignee"]}' if row.get('assignee') else '',
                                      f'model {row["run_model"]}' if row.get('run_model') else '', f'on {where}' if where else '',
                                      f'board {row["board"]}' if row.get('board') not in (None, '', 'default') else ''] if p),
               ' · '.join(p for p in [f'started {age(since)}' if 0 < since <= now else '', last] if p)]
    return {'detail': detail, 'details': [d for d in details if d], 'quiet': quiet}


def key(row):
    return ':'.join(str(row.get(k) or ('default' if k in ('profile', 'board') else ''))
                    for k in ('gateway', 'profile', 'board', 'id'))


def target(row):
    return {k: row.get(k) for k in ('id', 'gateway', 'profile', 'board')}


def serving_row(raw, bundle):
    """A copy of one listed task with the identity the reducer keys it by.

    Only serving-gateway rows inherit serving coordinates. Replica/unknown
    ownership is never repaired into local decision authority.
    """
    row = dict(raw)
    if not row.get('remote') and row.get('source') != 'replica' and row.get('ownership_state') != 'unknown':
        for field in ('gateway', 'profile'):
            if not row.get(field) and bundle.get(field):
                row[field] = bundle[field]
    row.setdefault('board', 'default')
    return row


def session_target(row):
    """The chat that owns a card (its `session_id`), on the card's own gateway/profile; None when unknown."""
    sid = row.get('session_id')
    if not isinstance(sid, str) or not sid.strip():
        return None
    return {'session': sid.strip(), 'gateway': row.get('gateway') or '', 'profile': row.get('profile') or 'default'}


def row_view(row, kind='card'):
    actions = []
    if kind == 'card':
        actions.append({'kind': 'open_card', 'label': 'Open card', 'target': target(row)})
        session = session_target(row)
        if session:
            actions.append({'kind': 'open_session', 'label': 'Open session', 'target': session})
    return {'id': str(row.get('id') or ''), 'key': key(row), 'kind': kind,
            'gateway': row.get('gateway') or '', 'profile': row.get('profile') or 'default',
            'board': row.get('board') or 'default', 'title': clean(row.get('title')) or str(row.get('id') or 'task'),
            'detail': '', 'details': [], 'actions': actions}


SKEW_S = 120  # worker clocks run a little ahead of the hub's; core rejects `now < observed_at` outright
# Why a producer sent no usable execution evidence. The card is then described by its board status, never by a
# made-up liveness claim, but it is not "status unknown" either: nothing contradicts the board.
PRODUCER_GAPS = frozenset({'no_run_identity', 'producer_sent_no_observations', 'no_observation_for_card',
                           'hub_replica_not_source_evidence', 'missing_qualified_identity', 'no_observation'})


def _newest_observation(records):
    stamps = []
    for r in records:
        if isinstance(r, dict):
            stamps.append(r.get('observed_at'))
            stamps.extend(s.get('observed_at') for s in r.get('required_sources') or [] if isinstance(s, dict))
    return max([s for s in stamps if type(s) in (int, float) and 0 <= s < 8.64e12] or [0])


def observation(row, now, kind, projector=None):
    """Exact execution identity selection, same order as Desktop chipObservation.

    A worker clock a little ahead of the reading clock is not a contradiction: `now` is lifted to the newest
    observation when it is at most SKEW_S ahead (a larger lead stays core's `clock_inconsistent`).
    """
    records = row.get('execution_observations')
    if not isinstance(records, list):
        return {'state': 'unknown', 'unknown_reason': 'hub_replica_not_source_evidence' if row.get('replica') or row.get('source') == 'replica' else 'producer_sent_no_observations'}
    candidates = []
    for r in records:
        identity = obj(r.get('identity')) if isinstance(r, dict) else {}
        if identity.get('kind') != kind or identity.get('work_id') != row.get('work_id', row.get('id')):
            continue
        if any(row.get(k) and k in identity and row[k] != identity[k] for k in ('gateway', 'profile', 'board')):
            continue
        candidates.append(r)
    if not candidates:
        return {'state': 'unknown', 'unknown_reason': 'no_observation_for_card'}
    newest = _newest_observation(candidates)
    if now < newest <= now + SKEW_S:
        now = newest
    if projector is None:
        try:
            from hermes_cli.execution_observations import select, identity_key
        except ImportError:
            return {'state': 'unknown', 'unknown_reason': 'sdk_projector_unavailable'}
        identities = {identity_key(r.get('identity')) for r in candidates}
        if len(identities) > 1:
            return {'state': 'unknown', 'unknown_reason': 'ambiguous_execution_identity', 'sourced': True}
        out: dict = dict(select(candidates, identity=candidates[0]['identity'], now=now), sourced=True)
        # A replica row carries no run id, so its identity is no execution identity: the producer gave no run
        # evidence. That is a gap in what was sent, not an invalid request by the reader.
        if out.get('unknown_reason') == 'invalid_requested_identity' and identities == {None}:
            out['unknown_reason'] = 'no_run_identity'
        return out
    return projector(candidates, now=now)


_URL = re.compile(r'https?://[^\s)\]]+')
_HASHY = re.compile(r'\b(?:core|mods)?(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b(?:…|\.\.\.)?')
WAIT_MAX = 100  # one short phrase; the full text is a Details line
REASON_MIN = 32  # a clock row shows at least this much of its prerequisite, whatever the timer and location take
REASON_FULL = 500


def _recorded(wait):
    """The park's own structured facts (core `kanban_wait_info.park_semantics`), type-checked; absent on older cores."""
    def words(key):
        return flat(wait.get(key))[:REASON_FULL] if isinstance(wait.get(key), str) else ''
    watching = wait.get('watching')
    backstop = wait.get('backstop_at')
    return {'reason': words('prerequisite'), 'actor': words('next_actor'),
            'watching': [w for w in watching if isinstance(w, str)] if isinstance(watching, list) else [],
            'backstop': backstop if isinstance(backstop, (int, float)) and not isinstance(backstop, bool) and 0 < backstop < float('inf') else None}


def _withdraw_wait(v, *, preserve_category=True):
    """Withdraw a row's live producer authority (`wait_kind`, ETA) but keep its last-known wait category.

    `last_wait_kind` is colour only: the row box and the waiting pip keep the category the row last showed
    (a known CI wait stays blue), while the text says `status unknown · last known: …`. It never renders an
    ETA, never sets the header dot and never vouches that the producer is still live."""
    kind = v.pop('wait_kind', None) or v.get('last_wait_kind')
    v.pop('wait_eta', None)
    if kind and preserve_category:
        v['last_wait_kind'] = kind
    else:
        v.pop('last_wait_kind', None)


def wait_category(v):
    """The one colour category a waiting row or pip paints: its live wait kind, else its last-known one."""
    return v.get('wait_kind') or v.get('last_wait_kind')


# Row-box palette partitions (Desktop `pipCategory` paints the same pips): overdue triage red on any row,
# and waiting rows by wait category. Order is fixed so expiry recomputation and the hub agree.
_WAIT_PARTITION = {'agent': 'blue', 'ci': 'blue', 'clock': 'blue', 'card': 'blue', 'deploy': 'violet'}
_PARTITION_ORDER = ('red', 'blue', 'violet', 'plain')


def _partition(section, v):
    if v.get('attention') == 'triage_overdue':
        return 'red'
    return _WAIT_PARTITION.get(wait_category(v), 'plain') if section == 'waiting' else 'plain'


def section_pips(section, views):
    """One numbered square per row-box colour in a section, counting each displayed row exactly once.

    A waiting square carries `wait_kind` only when all of its rows hold live authority, else the
    last-known category (`last_wait_kind`, colour only). Mixed sections show several squares (two amber
    plus one blue, never three of one colour); their counts sum to the section count.
    """
    label = {'needs_you': 'needs you', 'running': 'running'}.get(section, section)
    parts = {}
    for v in views:
        parts.setdefault(_partition(section, v), []).append(v)
    pips = []
    for part in _PARTITION_ORDER:
        rows = parts.get(part)
        if not rows:
            continue
        pip = {'section': section, 'count': len(rows), 'label': label}
        if part == 'red':
            pip['attention'] = 'triage_overdue'
        elif part in ('blue', 'violet'):
            kinds = [wait_category(v) for v in rows]
            kind = 'agent' if 'agent' in kinds else kinds[0]
            pip['wait_kind' if all(v.get('wait_kind') for v in rows) else 'last_wait_kind'] = kind
        pips.append(pip)
    return pips


def _drop_park(v, park_lines):
    """Withdraw a row's current park attestation: exactly the park's own Details lines, never a diagnostic's."""
    v.pop('wait_reason', None)
    v.pop('wait_next_actor', None)
    v['details'] = [d for d in v['details'] if d not in park_lines]


def clock_line(clock, location=''):
    """`waiting on <reason> · <timer>`: the reason takes what the timer and location leave of WAIT_MAX (never
    under REASON_MIN); the timer and location are never clipped. No reason says so instead of naming a cause."""
    reason, tail = flat(_HASHY.sub('', _URL.sub('', clock['reason']))), clock['tail']
    if not reason:
        return f'waiting · reason unavailable · {tail}{location}'
    room = max(REASON_MIN, WAIT_MAX - len('waiting on  · ') - len(_relative._TOKEN.sub('00h 00m', tail)) - len(location))
    if len(reason) > room:
        reason = reason[:room - 1].rstrip() + '…'
    return f'waiting on {reason} · {tail}{location}'


def _pr_number(row, urls, on):
    """The PR a CI wait is about: the card's own pr_url, a /pull/N link in the wait, else the one PR its title names."""
    for blob in (text(row.get('pr_url')), *urls):
        m = re.search(r'/pull/(\d+)', blob)
        if m:
            return m[1]
    found = {g for m in re.finditer(r'\bPRs?\s*#?(\d+)|#(\d{3,6})\b', f'{on} {text(row.get("title"))}') for g in m.groups() if g}
    return found.pop() if len(found) == 1 else ''


def _deploy_target(row, urls, on):
    """` · <repo> PR #N` for a deploy wait on a PR, else ` · <the producer's named target>`, else ''.

    Hashes and URLs never inline (they stay in the Details `Waiting on:` line); the target is clipped short.
    """
    for blob in (*urls, text(row.get('pr_url'))):
        m = re.search(r'github\.com/[^/\s]+/([^/\s]+)/pull/(\d+)', blob)
        if m:
            return f' · {m[1]} PR #{m[2]}'
    pr = _pr_number(row, urls, on)
    if pr:
        return f' · PR #{pr}'
    body = flat(_HASHY.sub('', _URL.sub('', re.sub(r'^deploy\b', '', on, flags=re.I))))
    body = re.sub(r'\s{2,}', ' ', body.replace('…', ' ')).strip(' ·:;,')
    while (shorter := re.sub(r'\s+(?:for|and|/|·)$', '', body).strip(' ·:;,')) != body:
        body = shorter  # a removed hash leaves its connective dangling
    if len(body) > WAIT_MAX:
        body = body[:WAIT_MAX - 1].rstrip() + '…'
    return f' · {body}' if body else ''


def wait_info(row, now, *, wire=False):
    """What a parked card waits on, as one short human phrase.

    Returns `{text, raw, urls}`: `text` for the row line, `raw` the producer's own wording (a Details line, only
    when it differs), `urls` for an Open action. Never inlines a URL, commit hash or run reference.
    """
    wait = obj(row.get('wait'))
    eta = {k: wait.get(k) for k in ('waited_since', 'expected_s', 'estimate_source')}
    on = text(wait.get('waiting_on'))
    since = number(wait.get('waiting_since'))
    if not on:
        return {'text': '', 'raw': '', 'urls': []}
    match = re.match(r'the clock until (\d{4}-\d\d-\d\d) (\d\d:\d\d) UTC\b', on)
    recorded = _recorded(wait)
    if match:
        try:
            due = datetime.fromisoformat(f'{match[1]}T{match[2]}:00+00:00').timestamp()
        except (ValueError, OverflowError, OSError):
            return {'text': 'waiting · reason unavailable (invalid clock)', 'raw': on, 'urls': []}
        # The prerequisite is the producer's own `awaiting.why`; the clock is only when it is next checked.
        # Cores before `park_semantics` carry it inside balanced parentheses.
        rest = on[match.end():].strip()
        legacy, depth = '', 0
        for i, char in enumerate(rest if rest.startswith('(') else ''):
            depth += (char == '(') - (char == ')')
            if depth == 0:
                legacy = flat(rest[1:i])[:REASON_FULL]
                break
        reason = recorded['reason'] or legacy
        # Only core names who ends the wait. An older core's label cannot tell a plain timer from an event watch
        # with a clock backstop, so the actor stays unknown rather than defaulting to the clock.
        actor = recorded['actor']
        backstop = bool(recorded['backstop'])
        watched = recorded['watching']
        watch = (f'watching {len(watched)} card{"" if len(watched) == 1 else "s"}' if watched else
                 'watching ' + actor.split(' (')[0] if backstop and actor else '')
        age = f'{relative(since, "elapsed") if wire else short_dur(now - since)}' if 0 < since <= now else ''
        if due >= now:
            timer = f'{relative(due, "remaining") if wire else short_dur(due - now)} left ({"backstop" if backstop else "until"} {pacific(due)})'
        else:
            timer = f'{"⚠ " if now - due >= 1800 else ""}overdue by {relative(due, "elapsed") if wire else short_dur(now - due)} ({"backstop " if backstop else ""}was due {pacific(due)})'
        clock = {'reason': reason, 'tail': ' · '.join(p for p in (watch, age, timer) if p)}
        return {'text': clock_line(clock), 'clock': clock, 'raw': on if on != match[0] and not recorded['reason'] else '',
                'urls': [], 'kind': 'clock', 'eta': eta, 'prerequisite': reason, 'next_actor': actor,
                'next_check': f'{"clock backstop" if backstop else "the clock"} at {pacific(due)}'}
    urls = [u.rstrip('.,;') for u in _URL.findall(on)]
    age = f' · {relative(since, "elapsed") if wire else short_dur(now - since)}' if 0 < since <= now else ''
    head = re.match(r'(ci|deploy)\b', on, re.I)
    kind = head[1].lower() if head else ''
    if head and head[1].lower() == 'ci':
        pr = _pr_number(row, urls, on)
        phrase = 'waiting on CI' + (f' · PR #{pr}' if pr else '')
    elif head:
        # Name what is being deployed: "waiting on deploy" alone does not say which PR or service it is.
        phrase = ('waiting on hub deploy' if re.search(r'\bhub\b', on, re.I) else 'waiting on deploy') + _deploy_target(row, urls, on)
    elif primary := re.match(r'(?:producer\s+)?card\s+(t_[0-9a-f]+)\b', on, re.I):
        phrase = 'waiting on an update' if primary[1] == row.get('id') else 'waiting on parent card'
    elif re.search(r'\bt_[0-9a-f]+\b|\blocal:|\bPID\s*\d+|\S+\.service\b', on, re.I):
        phrase = 'waiting on external work' if re.match(r'external\b', on, re.I) else 'waiting on agent work'
    else:
        body = flat(_HASHY.sub('', _URL.sub('', on)))
        body = re.sub(r'\s+(?:for|and|/|·)\s*$', '', re.sub(r'\s{2,}', ' ', body)).strip()
        if len(body) > WAIT_MAX:
            body = body[:WAIT_MAX - 1].rstrip() + '…'
        phrase = f'waiting on {body}' if body else 'waiting'
    return {'text': phrase + age, 'raw': on, 'urls': urls[:1], **({'kind': kind, 'eta': eta} if kind else {}),
            **({'prerequisite': recorded['reason']} if recorded['reason'] else {}),
            **({'next_actor': recorded['actor']} if recorded['actor'] else {})}


def waiting_blocker(row, view, bundle, now, *, wire=False, chain=True, requests=None):
    """Display-only projection of accepted snapshots, after classification. Never reads a source."""
    wait = obj(row.get('wait'))
    external = obj(wait.get('external'))
    wi = wait_info(row, now, wire=wire)
    on = text(wait.get('waiting_on'))
    requests = requests if requests is not None else bundle.get('requests') or []
    aliases = frozenset(g for g in [bundle.get('gateway'), *(bundle.get('gateway_aliases') or [])] if g)
    matched = [r for r in requests if any(_matches(row, a, aliases) for a in _aliases(r))]
    current_human = human_owned(row) and (not matched or any(
        r.get('state') in ('open', 'needs_context') and not r.get('resolution') for r in matched))

    def known_time(value):
        # Unknown ages stay unknown; creation/read time is never a wait clock.
        at = seconds(value) if not isinstance(value, bool) else 0
        return at if 0 < at <= now else None

    since = known_time(wait.get('waiting_since'))
    status: dict = {'word': 'waiting'}
    if since is not None:
        status['since'] = since
    result = {'kind': 'UNKNOWN', 'target': {'label': 'unpublished blocker'}, 'status': status,
              'last_known': bool(row.get('stale') or row.get('partial_source_unknown')
                                 or view.get('last_wait_kind')
                                 or (view.get('evidence_state') == 'unknown' and not view.get('parked'))
                                 or any(isinstance(d, str) and d.startswith('Historical board status:')
                                        for d in view.get('details') or []))}
    detail = obj(row.get('_accepted_detail')) or obj(owned_card(row, bundle).get('detail'))
    dependency = wait_target(row, bundle, detail) if chain else None
    if (chain and not dependency and not on and obj(detail.get('links')).get('parents')
            and row.get('status') not in ('running', 'review') and row.get('kind') not in ('subagent', 'process')):
        parents = wait_parents(row, bundle)
        dependency = parents[0] if parents else None
    if dependency:
        result.update(kind='CARD', target={'label': clean(dependency.get('title')),
                      'card': {**target(dependency), 'title': clean(dependency.get('title'))}})
        status['word'] = text(dependency.get('status')) or 'unknown'
        status.pop('since', None)  # the dependent's park is not the parent's status clock
        leaf = wait_leaf(dependency, bundle)
        leaf_view = {'parked': True}
        projected, _ = waiting_blocker(leaf, leaf_view, bundle, now, wire=wire, chain=False, requests=requests)
        if projected['kind'] != 'UNKNOWN':
            result['then'] = {'kind': projected['kind'], 'label': projected['target']['label'],
                              'status': projected['status']}
        result['last_known'] |= projected['last_known']
    elif wi.get('kind') == 'clock':
        result.update(kind='TIMER', target={'label': wi.get('prerequisite') or 'scheduled check'})
        match = re.match(r'the clock until (\d{4}-\d\d-\d\d) (\d\d:\d\d) UTC\b', on)
        assert match is not None  # wait_info validated this same canonical clock
        due = datetime.fromisoformat(f'{match[1]}T{match[2]}:00+00:00').timestamp()
        status['word'] = 'left' if due >= now else 'overdue'
        status['since'] = due  # TIMER's status clock is its deadline, not the park's start
        status['text'] = ((relative(due, 'remaining') if wire else short_dur(due - now)) + ' left'
                          if due >= now else 'overdue by ' +
                          (relative(due, 'elapsed') if wire else short_dur(now - due)))
    elif wi.get('kind') in ('ci', 'deploy') or re.match(r'(?:pr|pull request)(?![-\w])', on, re.I):
        kind = wi.get('kind', 'pr').upper()
        urls = [text(external.get('url')), *wi['urls'], text(row.get('pr_url'))]
        url = next((u for u in urls if re.match(r'^https?://', u)), '')
        pr = _pr_number(row, urls, on)
        repo_match = next((m for u in urls if (m := re.search(r'github\.com/([^/\s]+/[^/\s]+)', u))), None)
        repo = repo_match[1] if repo_match else ''
        run = next((m[1] for u in urls if (m := re.search(r'/actions/runs/(\d+)', u))), '')
        label = (f'{repo + " " if repo else ""}PR #{pr}' if pr else
                 f'{repo + " " if repo else ""}run #{run}' if run else repo or kind)
        if kind == 'DEPLOY':
            label = _deploy_target(row, urls, on).removeprefix(' · ') or 'deployment'
        result.update(kind=kind, target={'label': label})
        for field, value in (('repo', repo), ('number', int(pr) if pr else None),
                             ('run_id', run), ('sha', text(external.get('sha')))):
            if value:
                result['target'][field] = value
        if url:
            result['url'] = url
        status['word'] = text(external.get('job')) or 'waiting'
        # A poll observation is not a job transition. Older adapters publish no
        # status clock; never label time since last poll as time spent running.
        status.pop('since', None)
        transitioned = known_time(external.get('state_since'))
        if transitioned is not None:
            status['since'] = transitioned
        checks = obj(external.get('checks'))
        if all(type(checks.get(k)) is int and checks[k] >= 0 for k in ('passed', 'failed', 'running', 'total')):
            result['checks'] = {k: checks[k] for k in ('passed', 'failed', 'running', 'total')}
    elif view.get('retained_disposition'):
        result.update(kind='UNKNOWN', target={'label': view['retained_disposition']['text']})
        status['word'] = 'stopped'
        status.pop('since', None)
    elif view.get('kind') == 'decision':
        result.update(kind='AGENT', target={'label': 'decision delivery'})
        status['word'] = 'pending'
    elif current_human:
        result.update(kind='YOU', target={'label': 'your decision'})
        status['word'] = 'pending'
    elif row.get('status') in ('running', 'review') or row.get('kind') in ('subagent', 'process'):
        result.update(kind='RUNNING', target={'label': where_text(row) or model_text(row) or 'worker'})
        status['word'] = 'review' if row.get('status') == 'review' else 'running'
        started = known_time(row.get('current_run_started_at')) or known_time(row.get('started_at'))
        status.pop('since', None)
        if started is not None:
            status['since'] = started
        if row.get('current_run_id'):
            result['target']['run_id'] = str(row['current_run_id'])
    elif agent_hold(row, bundle) or view.get('wait_kind') == 'agent' or view.get('last_wait_kind') == 'agent' or matched or re.match(r'owning chat\b', on, re.I):
        reason = re.sub(r'^asks origin:\s*', '', wait_reason(row, bundle))
        result.update(kind='AGENT', target={'label': ('this chat decides: ' + reason[:160]) if reason and not matched else 'agent continuation' if matched else clean(view.get('detail')) or 'agent decision'})
        status['word'] = 'deciding' if reason and not matched else 'pending'
        entered = known_time(triage_entry(row, bundle))
        if entered is not None:
            status['since'] = entered
    if result['kind'] == 'UNKNOWN' and not view.get('retained_disposition'):
        status['word'] = 'unknown'
        if on and 'did not publish' not in on and 'untyped block' not in on:
            # A published wait names its target even when no richer kind applies.
            result['target'] = {'label': clean(_HASHY.sub('', _URL.sub('', on)))[:160] or 'published wait'}
            status['word'] = 'waiting'
    return result, since


_HEALTH_SKIP_EVENTS = frozenset({'heartbeat', 'run_route', 'model_tier', 'lease_renewed'})
_HEALTH_FAIL_EVENTS = frozenset({'failed', 'run_failed', 'error', 'run_error', 'timed_out', 'timeout'})
_HEALTH_WARN_EVENTS = frozenset({'blocked', 'triage', 'spend_budget_triaged', 'decision_retained', 'decision_requested'})
_HEALTH_START_EVENTS = frozenset({'claimed', 'run_started', 'started'})


def _event_summary(event):
    kind = text(event.get('kind')).lower()
    payload = obj(event.get('payload'))
    detail = clean(
        payload.get('reason')
        or payload.get('error')
        or payload.get('message')
        or payload.get('summary')
        or payload.get('note')
        or payload.get('body')
        or event.get('summary')
        or event.get('detail')
    )
    label = kind.replace('_', ' ') if kind else 'event'
    if detail:
        clipped = detail if len(detail) <= 120 else detail[:119].rstrip() + '…'
        return f'{label}: {clipped}' if kind and not clipped.lower().startswith(label) else clipped
    return label


def row_health(row, view, bundle, section):
    """Additive structural health, loop, attempt and recent-event projection.
    Reads only already-hydrated row fields and clipped card events; never alters
    classification, custody, palette or hierarchy."""
    events = [e for e in card_events(row, bundle) if isinstance(e, dict)]
    attempts = []
    fail_events = 0
    start_events = 0
    ci_cycles = 0
    blocker = obj(view.get('blocker'))
    is_ci_or_deploy = (
        view.get('wait_kind') in ('ci', 'deploy')
        or blocker.get('kind') in ('CI', 'PR', 'DEPLOY')
    )
    recent = []
    for ev in events:
        kind = text(ev.get('kind')).lower()
        if not kind or kind in _HEALTH_SKIP_EVENTS:
            continue
        if kind in _HEALTH_FAIL_EVENTS:
            fail_events += 1
            attempts.append('fail')
        elif kind in _HEALTH_WARN_EVENTS:
            attempts.append('warn')
        elif kind == 'scheduled':
            if is_ci_or_deploy:
                ci_cycles += 1
            attempts.append('wait')
        elif kind == 'completed':
            attempts.append('ok')
        elif kind in _HEALTH_START_EVENTS:
            start_events += 1
        at = seconds(ev.get('created_at') or ev.get('at') or ev.get('ts'))
        recent.append({
            'at': at if at > 0 else None,
            'kind': 'warn' if kind in (_HEALTH_FAIL_EVENTS | _HEALTH_WARN_EVENTS) else ('ok' if kind in ('completed', 'unblocked', 'released', 'promoted') else 'info'),
            'summary': _event_summary(ev),
        })
    failed_runs = max(int(number(row.get('failed_runs'))), fail_events)
    run_stats = obj(row.get('run_stats'))
    run_count = max(int(number(run_stats.get('runs'))), start_events, failed_runs)
    if not attempts and failed_runs > 0:
        attempts = ['fail'] * min(6, failed_runs)
        if section == 'waiting':
            attempts.append('wait')
        elif section == 'running':
            attempts.append('ok')
    attempts = attempts[-8:]
    recent_events = list(reversed(recent[-3:]))
    blocker_status = obj(blocker.get('status'))
    probe_unknown = (
        section == 'waiting'
        and blocker_status.get('word') == 'unknown'
        and not blocker.get('last_known')
    )
    state, label = 'ok', None
    if section != 'done':
        if failed_runs >= 2:
            state, label = 'looping', f'Looping · {failed_runs} failed'
        elif ci_cycles >= 3:
            state, label = 'looping', f'Looping · {ci_cycles} cycles'
        elif run_count >= 4:
            state, label = 'looping', f'Looping · {run_count} runs'
        elif view.get('quiet'):
            state, label = 'quiet', 'Quiet run'
        elif probe_unknown:
            state, label = 'unknown', 'Probe unknown'
        elif view.get('attention') == 'triage_overdue':
            state, label = 'stuck', 'Overdue triage'
        elif section == 'stuck':
            state, label = 'stuck', 'Stuck'
    return {
        'state': state,
        'label': label,
        'run_count': run_count,
        'failed_runs': failed_runs,
        'ci_cycles': ci_cycles,
        'attempts': attempts,
        'recent_events': recent_events,
    }


def _first_epoch(*values):
    """Return the first valid finite positive epoch (normalizing ms) from numeric or ISO 8601 values."""
    for value in values:
        ts = _epoch(value)
        if ts is not None:
            return ts / 1000 if ts > 1e11 else ts
    return 0


def _dependency_progress_timestamps(v, rows_by_key, bundle):
    """Collect real execution/escalation timestamps from a waiting card's upstream CARD dependency."""
    b = obj(v.get('blocker'))
    if b.get('kind') != 'CARD':
        return []
    card_ref = obj(obj(b.get('target')).get('card'))
    dep_id = card_ref.get('id')
    if not dep_id:
        return []
    rec = owned_card(
        {
            'id': dep_id,
            'gateway': card_ref.get('gateway'),
            'board': card_ref.get('board'),
            'profile': card_ref.get('profile'),
        },
        bundle,
    )
    detail = obj(rec.get('detail'))
    task = obj(detail.get('task'))
    if not task:
        return []
    out = []
    if task.get('status') == 'running':
        ts = _first_epoch(task.get('activity_at'), task.get('current_run_started_at'), task.get('updated_at'))
        if ts > 0:
            out.append(ts)
    elif task.get('status') == 'blocked' and (
        task.get('red') is True or task.get('block_kind') in ('human', 'needs_input')
    ):
        ts = _first_epoch(task.get('blocked_at'), task.get('updated_at'))
        if ts > 0:
            out.append(ts)
    ts_done = _first_epoch(task.get('completed_at'))
    if ts_done > 0:
        out.append(ts_done)
    for run in detail.get('runs') or []:
        if isinstance(run, dict):
            ts_run = _first_epoch(run.get('ended_at'), run.get('started_at'))
            if ts_run > 0:
                out.append(ts_run)
    return out


def session_momentum(sections, rows_by_key, bundle, row_health_map=None):
    """Additive session-level progress & health summary for the panel header."""
    done_count = len(sections['done'])
    open_sections = ('needs_you', 'stuck', 'running', 'waiting', 'ready')
    open_rows = [v for s in open_sections for v in sections[s]]
    open_count = len(open_rows)
    hmap = row_health_map or {}
    looping = sum(1 for v in open_rows if obj(hmap.get(v['key']) or v.get('health')).get('state') == 'looping')
    stalled = sum(1 for v in open_rows if obj(hmap.get(v['key']) or v.get('health')).get('state') in ('quiet', 'unknown', 'stuck'))
    timestamps = []
    for row in bundle.get('done') or []:
        if isinstance(row, dict):
            ts = seconds(row.get('completed_at'))
            if ts > 0:
                timestamps.append(ts)
    for v in sections['running']:
        src = rows_by_key.get(v['key'], {})
        ts = seconds(src.get('activity_at') or src.get('current_run_started_at'))
        if ts > 0:
            timestamps.append(ts)
    for v in sections['waiting']:
        timestamps.extend(_dependency_progress_timestamps(v, rows_by_key, bundle))
    return {
        'done': done_count,
        'open': open_count,
        'total': done_count + open_count,
        'last_progress_at': max(timestamps) if timestamps else None,
        'looping': looping,
        'stalled': stalled,
        'needs_you': len(sections['needs_you']),
        'running': len(sections['running']),
    }


_WAIT_SUMMARY_ORDER = {'DEPLOY': 0, 'PR': 1, 'CI': 2, 'READY': 3, 'TIMER': 4, 'AGENT': 5, 'CARD': 6, 'UNKNOWN': 7}


def _short_phrase(value, limit=42):
    s = clean(value)
    if not s:
        return ''
    return s if len(s) <= limit else s[:limit - 1].rstrip() + '…'


def session_wait_summary(sections, rows_by_key, ref_now=None):
    """Additive at-a-glance wait summary + shortest next-wake ETA across root waiting/ready tasks.
    Strictly structural (reads blocker, wait_eta, ready_since, parent); zero prose regex."""
    all_keys = {v.get('key') for s in SECTIONS for v in sections.get(s) or [] if isinstance(v, dict) and v.get('key')}
    waiting = [v for v in sections.get('waiting') or [] if isinstance(v, dict)]
    ready = [v for v in sections.get('ready') or [] if isinstance(v, dict)]
    pool = [('waiting', v) for v in waiting] + [('ready', v) for v in ready]
    if not pool:
        return None
    roots = [(sec, v) for sec, v in pool if not v.get('parent') or v.get('parent') not in all_keys]
    if not roots:
        roots = pool
    candidates = []
    for sec, v in roots:
        short_title = _short_phrase(v.get('title'), 38)
        if sec == 'ready':
            src = rows_by_key.get(v.get('key'), {})
            ws = seconds(src.get('ready_since'))
            candidates.append({
                'kind': 'READY',
                'phrase': f'free worker ({short_title})' if short_title else 'free worker',
                'eta_at': None,
                'eta_exact': False,
                'waiting_since': ws if ws > 0 else None,
                'deferred': False,
                'url': None,
            })
            continue
        b = obj(v.get('blocker'))
        then = obj(b.get('then'))
        if b.get('kind') == 'CARD' and then.get('kind'):
            kind = str(then.get('kind')).upper()
            target_label = clean(then.get('label'))
            target = {}
            status = obj(then.get('status'))
        else:
            kind = str(b.get('kind') or 'UNKNOWN').upper()
            target = obj(b.get('target'))
            target_label = clean(target.get('label'))
            status = obj(b.get('status'))
        pr_num = target.get('number')
        if kind == 'DEPLOY':
            base = _short_phrase(target_label, 32) or 'hub'
            phrase = base if 'deploy' in base.lower() else f'{base} deploy'
        elif kind == 'PR':
            phrase = f'PR #{pr_num}' if pr_num else (_short_phrase(target_label, 36) or 'PR')
        elif kind == 'CI':
            if pr_num:
                phrase = f'CI · PR #{pr_num}'
            elif short_title:
                phrase = f'CI · {short_title}'
            else:
                phrase = _short_phrase(target_label, 36) or 'CI'
        elif kind == 'TIMER':
            phrase = short_title or _short_phrase(target_label, 36) or 'timer'
        elif kind == 'AGENT':
            phrase = _short_phrase(v.get('wait_next_actor') or target_label, 38) or 'agent decision'
        elif kind == 'CARD':
            phrase = _short_phrase(target_label or short_title, 38) or 'upstream card'
        else:
            phrase = short_title or _short_phrase(target_label, 38) or 'external wait'
        eta_at, eta_exact = None, False
        # Never resurrect withdrawn/last_known ETAs when source evidence is stale or expired.
        if not b.get('last_known'):
            if kind == 'TIMER':
                deadline = seconds(status.get('since'))
                if deadline > 0:
                    eta_at, eta_exact = deadline, True
            else:
                weta = obj(v.get('wait_eta'))
                src_wait = obj(rows_by_key.get(v.get('key'), {}).get('wait'))
                ws_eta = seconds(weta.get('waited_since')) or seconds(v.get('waiting_since')) or seconds(src_wait.get('waited_since'))
                exp_s = number(weta.get('expected_s')) or number(src_wait.get('expected_s'))
                if ws_eta > 0 and exp_s > 0:
                    eta_at, eta_exact = ws_eta + exp_s, False
        ws = seconds(v.get('waiting_since'))
        waiting_since = ws if ws > 0 else None
        base_clock = ref_now if (ref_now is not None and ref_now > 0) else waiting_since
        deferred = bool(v.get('is_deferred')) or (
            kind == 'TIMER' and eta_at is not None and base_clock is not None and (eta_at - base_clock) > 48 * 3600
        )
        raw_url = text(b.get('url'))
        url = raw_url if raw_url.startswith(('http://', 'https://')) else None
        candidates.append({
            'kind': kind,
            'phrase': phrase,
            'eta_at': eta_at,
            'eta_exact': eta_exact,
            'waiting_since': waiting_since,
            'deferred': deferred,
            'url': url,
        })
    active = [c for c in candidates if not c['deferred']] or candidates
    with_eta = [c for c in active if c['eta_at'] is not None]
    if with_eta:
        best = min(with_eta, key=lambda c: (c['eta_at'], _WAIT_SUMMARY_ORDER.get(c['kind'], 9)))
    else:
        best = min(active, key=lambda c: (_WAIT_SUMMARY_ORDER.get(c['kind'], 9), c['waiting_since'] if c['waiting_since'] is not None else float('inf')))
    others = [c['phrase'] for c in candidates if c is not best][:5]
    return {
        'kind': best['kind'],
        'label': best['phrase'],
        'eta_at': best['eta_at'],
        'eta_exact': best['eta_exact'],
        'waiting_since': best['waiting_since'],
        'more_count': max(0, len(candidates) - 1),
        'others': others,
        'url': best['url'],
    }


def panel_health(bundle, reduced):
    """Compute additive sidecar health & momentum from a bundle and its reduced PanelModel v1.
    Kept outside PanelModel v1's frozen wire shape so shadow/golden parity is untouched."""
    bundle = obj(bundle)
    sections = obj(obj(reduced).get('sections'))
    rows_by_key = {}
    for row in bundle.get('tasks') or []:
        if isinstance(row, dict) and row.get('id'):
            r = dict(row)
            r.setdefault('gateway', bundle.get('gateway') if not r.get('remote') and r.get('source') != 'replica' else None)
            r.setdefault('profile', bundle.get('profile'))
            r.setdefault('board', 'default')
            rows_by_key[key(r)] = r
    health_by_key = {}
    for sec in ('needs_you', 'stuck', 'running', 'waiting', 'ready'):
        for view in sections.get(sec) or []:
            if not isinstance(view, dict) or not view.get('key'):
                continue
            src = rows_by_key.get(view['key']) or view
            health_by_key[view['key']] = row_health(src, view, bundle, sec)
    norm_sections = {s: list(sections.get(s) or []) for s in SECTIONS}
    ref_now = seconds(bundle.get('computed_at')) or seconds(obj(obj(reduced).get('freshness')).get('computed_at')) or None
    return {
        'rows': health_by_key,
        'momentum': session_momentum(norm_sections, rows_by_key, bundle, health_by_key),
        'wait_summary': session_wait_summary(norm_sections, rows_by_key, ref_now=ref_now),
    }


def wait_target(row, bundle, detail):
    """Resolve the named dependency from already-hydrated evidence, never a new read."""
    if row.get('status') not in ('scheduled', 'todo', 'blocked', 'triage'):
        return None
    on = text(obj(row.get('wait')).get('waiting_on'))
    # A clock, CI, deploy or release-authority annotation is not a parent wait.
    if on and not (re.match(r'(?:producer\s+)?card\b', on, re.I) or
                   re.match(r'external\b', on, re.I) or 'did not publish' in on):
        return None
    named = re.findall(r'\bt_[0-9a-f]+\b', on)
    graph_refs = [obj(row.get(k)) for k in ('blocked_upstream', 'upstream') if obj(row.get(k)).get('id')]
    if named:
        # The published park owns its primary identity, including self-probes.
        # Graph ancestry is independent of that park and must never replace it.
        if named[0] == row.get('id'):
            return None
        refs = [next((ref for ref in graph_refs if ref.get('id') == named[0]), {'id': named[0]})]
    else:
        # Only absent/unpublished or explicitly parent-only waits use ancestry.
        if on and not ('did not publish' in on or re.fullmatch(r'(?:producer\s+)?card(?:\s+parent)?', on, re.I)):
            return None
        refs = graph_refs
    for ref in refs[:1]:
        cid = text(ref.get('id'))
        if not cid or cid == row.get('id'):
            continue
        linked = next((t for t in detail.get('link_tasks') or [] if isinstance(t, dict) and t.get('id') == cid), {})
        rec = owned_card({**linked, **ref}, bundle)
        hydration = obj(rec.get('detail'))
        task = obj(hydration.get('task'))
        dep = {**linked, **task, **ref}
        if hydration.get('source') and not dep.get('source'):
            dep['source'] = hydration['source']
        if not dep.get('title'):
            continue
        dep['board'] = dep.get('board') or rec.get('board') or row.get('board') or 'default'
        owner = hydration.get('owner')
        dep['gateway'] = (dep.get('home_gateway') or dep.get('gateway') or
                          (owner if isinstance(owner, str) else None) or
                          (bundle.get('gateway') if own_store(hydration) else None))
        dep['profile'] = dep.get('profile') or rec.get('profile') or row.get('profile') or bundle.get('profile')
        if dep.get('gateway') and dep.get('profile'):
            return dep
    return None


def wait_parents(dep, bundle, *, primary=True):
    """Hydrated next hops shared by the wait label and outline; no source reads."""
    # Reducer rows already crossed the listed-coordinate boundary. Rechecking
    # their presentation defaults would discard accepted legacy dependencies.
    hydration = obj(dep['_accepted_detail'] if '_accepted_detail' in dep else
                    owned_card(dep, bundle).get('detail'))
    if primary and text(obj(dep.get('wait')).get('waiting_on')):
        primary = wait_target(dep, bundle, hydration)
        return [primary] if primary else []
    parents = obj(hydration.get('links')).get('parents') or []
    if not parents:
        primary = wait_target(dep, bundle, hydration)
        return [primary] if primary else []
    linked = {t.get('id'): t for t in hydration.get('link_tasks') or [] if isinstance(t, dict)}
    result = []
    for pid in parents:
        rec = owned_card({'id': pid, **obj(linked.get(pid))}, bundle)
        detail = obj(rec.get('detail'))
        task = {**obj(linked.get(pid)), **obj(detail.get('task'))}
        if detail.get('source') and not task.get('source'):
            task['source'] = detail['source']
        if not task.get('title') or task.get('status') in TERMINAL:
            continue
        owner = detail.get('owner')
        task.update(id=pid, board=task.get('board') or rec.get('board') or dep.get('board'),
                    gateway=task.get('home_gateway') or task.get('gateway') or
                    (owner if isinstance(owner, str) else None) or
                    (bundle.get('gateway') if own_store(detail) else None),
                    profile=task.get('profile') or rec.get('profile') or dep.get('profile'))
        if task.get('gateway') and task.get('profile'):
            result.append(task)
    return sorted(result, key=key)


def wait_leaf(dependency, bundle):
    """Deepest unfinished hydrated parent; bounded, cycle-safe, and deterministic on ties."""
    best, best_depth = dependency, 0
    pending = [(dependency, 0, frozenset())]
    for _ in range(80):
        if not pending:
            break
        dep, depth, visited = pending.pop(0)
        identity = (dep.get('gateway'), dep.get('profile'), dep.get('board'), dep.get('id'))
        if identity in visited or dep.get('status') in TERMINAL:
            continue
        if depth > best_depth:
            best, best_depth = dep, depth
        pending.extend((task, depth + 1, visited | {identity}) for task in wait_parents(dep, bundle))
    return best


def own_store(detail):
    """Hydration read from the serving gateway's own authoritative board.

    `live` is its local SQLite board; `aurora` is its Aurora-primary board (the
    adapter's card detail carries no owner and no `link_tasks`). A replica or a
    remote detail is never equated to the serving gateway.
    """
    return obj(detail).get('source') in ('live', 'aurora')


def owned_card(row, bundle):
    """Reject contradictory owner coordinates before using id-keyed hydration.

    Older snapshots omit coordinates; keep that compatibility, but never let a
    known foreign gateway/board/profile lend its wait or event history to a row.
    """
    rec = obj(obj(bundle.get('cards')).get(str(row.get('id'))))
    detail = obj(rec.get('detail'))
    task = obj(detail.get('task'))
    owner = detail.get('owner')
    owner_gw = owner if isinstance(owner, str) else None
    gateway = (task.get('home_gateway') or task.get('gateway') or owner_gw or
               rec.get('gateway') or
               (bundle.get('gateway') if own_store(detail) else None))
    aliases = {bundle.get('gateway'), *(bundle.get('gateway_aliases') or [])} - {None, ''}
    actual_gw = row.get('gateway')
    if actual_gw:
        for candidate_gw in (task.get('home_gateway'), task.get('gateway'), owner_gw, rec.get('gateway')):
            if candidate_gw and candidate_gw != actual_gw and not (actual_gw in aliases and candidate_gw in aliases):
                return {}
    coordinates = {'gateway': gateway, 'board': task.get('board') or rec.get('board'),
                   'profile': task.get('profile') or rec.get('profile') or bundle.get('profile')}
    for field, value in coordinates.items():
        actual = row.get(field)
        if actual and value and actual != value:
            if field == 'gateway' and actual in aliases and value in aliases:
                continue
            return {}
    return rec


def card_events(row, bundle):
    """Listed/accepted history survives presentation-only serving defaults."""
    if 'events' in row:
        return row['events'] or []
    return obj(owned_card(row, bundle).get('detail')).get('events') or []


def wait_reason(row, bundle):
    """Only the current wait's owner text, never an older ask on running work."""
    if row.get('status') not in ('scheduled', 'blocked', 'triage', 'todo'):
        return ''
    for event in reversed(card_events(row, bundle)):
        if not isinstance(event, dict):
            continue
        kind, payload = event.get('kind'), obj(event.get('payload'))
        if kind == 'decision_retained':
            disposition = obj(payload.get('disposition'))
            return flat(obj(payload.get('next_action')).get('instruction') or disposition.get('next_step') or disposition.get('summary'))
        if kind == 'spend_budget_triaged':
            return flat(payload.get('reason')) or 'the stage allowance needs review'
        if kind == 'decision_requested':
            return 'asks origin: ' + flat(payload.get('why') or payload.get('reason'))
        if kind in ('scheduled', 'continued', 'blocked'):
            awaiting = obj(payload.get('awaiting'))
            reason = flat(awaiting.get('why') or payload.get('reason') or payload.get('checkpoint'))
            return ('asks origin: ' if awaiting.get('kind') == 'chat' else '') + reason
        if kind in ('claimed', 'unblocked', 'completed', 'archived'):
            break
    return flat(row.get('block_reason')) if row.get('status') in ('blocked', 'triage') else ''


def wait_phrase(row, now):
    return wait_info(row, now)['text']


def agent_hold(row, bundle):
    """Administrative custody, not a human ask or permission to resume execution."""
    if row.get('status') not in ('triage', 'blocked') or row.get('stale') or human_owned(row):
        return False
    if row.get('status') == 'triage':
        return True
    for event in reversed(card_events(row, bundle)):
        if not isinstance(event, dict):
            continue
        if event.get('kind') in ('decision_retained', 'spend_budget_triaged', 'decision_requested'):
            return True
        if event.get('kind') in ('claimed', 'unblocked', 'completed', 'archived', 'blocked', 'scheduled', 'continued'):
            break
    return False


def human_owned(row):
    """Use the shared attention contract only for readable card snapshots."""
    # Partial source coverage is panel-local evidence: an old mirror ask cannot
    # become current merely because core can still validate its stored request.
    if row.get('stale') or row.get('partial_source_unknown'):
        return False
    if row.get('source') == 'aurora':
        state = row.get('status')
        if state in TERMINAL:
            return False
        if row.get('red') is True or (state == 'blocked' and row.get('block_kind') in ('human', 'needs_input')):
            return True
    try:
        from hermes_cli.kanban_open_asks import needs_you
    except ImportError:
        # Core-free public fixtures and rolling older installs only. Keep their
        # legacy adapter until the companion core provides the shared predicate.
        return _legacy_human_owned(row)
    return needs_you(row)


def _legacy_human_owned(row):
    """Compatibility for cores predating the shared attention contract."""
    state = row.get('status')
    if state in TERMINAL or row.get('stale') or row.get('partial_source_unknown'):
        return False
    wait = obj(row.get('wait'))
    if wait.get('wait_state'):
        return wait['wait_state'] == 'human'
    hr = obj(row.get('human_request'))
    if state == 'scheduled':
        return bool(obj(row.get('wakes')).get('blocks_for_human') and hr.get('action'))
    try:
        from hermes_cli.kanban_open_asks import card_is_open_human_ask
    except ImportError:
        # Portable/core-free fixtures retain the narrow validated shape. Production
        # always consumes core's predicate, never a second block-kind authority.
        return state in ('blocked', 'triage') and bool(hr.get('action') and hr.get('why_human') and hr.get('interaction')) and row.get('block_kind') not in ('dependency', 'time', 'transient', 'assignment')
    return card_is_open_human_ask(state, row.get('block_kind'), hr)


def triage_clock(row, bundle):
    """Use core's lifecycle policy, including detached local/replica evidence."""
    detail = obj(owned_card(row, bundle).get('detail'))
    task = obj(detail.get('task'))
    return {**row, **({'events': detail['events']} if 'events' in detail else {}),
            **({'triage_entered_at': task['triage_entered_at']} if 'triage_entered_at' in task else {})}


def triage_entry(row, bundle):
    try:
        from hermes_cli.kanban_triage_attention import current_entry
    except ImportError:
        return None  # older core: explicitly unknown, never a second lifecycle policy
    return current_entry(triage_clock(row, bundle))


def triage_overdue(row, bundle, now):
    try:
        from hermes_cli.kanban_triage_attention import overdue
    except ImportError:
        return False
    return overdue(triage_clock(row, bundle), now=now)


def triage_deadlines(bundle, now):
    """Next overdue-triage crossings the held model has not painted yet (detached evidence only)."""
    return [at for entered, at in triage_clocks(bundle) if entered <= now]


def triage_clocks(bundle):
    """``(entered, crossing)`` for each shown card whose overdue-triage crossing is not yet painted.

    Keys use the reducer's own serving-gateway identity (``serving_row``), so a local row that the model has
    already painted overdue is covered and a crossed deadline never re-arms the feed's wake. Only cards the
    model shows (ordinary rows and dependency/shared-blocker groups) can change presentation. The result
    depends on the bundle alone (a future entry is filtered by the caller's clock), so the feed derives it
    once per held bundle instead of on every idle wait.
    """
    try:
        from hermes_cli.kanban_triage_attention import next_transition
    except ImportError:
        return []
    result = obj(bundle.get('model'))
    shown = {v['key']: v for views in obj(result.get('sections')).values() for v in views or ()
             if isinstance(v, dict) and v.get('key')}
    groups = {g['key']: g for g in result.get('groups') or () if isinstance(g, dict) and g.get('key')}

    def pending(view):
        return (view is not None and view.get('section') != 'needs_you'
                and view.get('attention') != 'triage_overdue')
    needs_you = {v['key'] for v in obj(result.get('sections')).get('needs_you') or () if isinstance(v, dict)}
    clocks = []
    for raw in bundle.get('tasks') or ():
        if isinstance(raw, dict) and raw.get('id'):
            row = serving_row(raw, bundle)
            if key(row) not in needs_you and pending(shown.get(key(row))):
                clocks.append(serving_row(triage_clock(raw, bundle), bundle))
    for group in groups.values():
        if group.get('status') == 'triage' and pending(group):
            clocks.append(triage_clock(group, bundle))
    return [(entered, at) for row in clocks if (entered := triage_entry(row, {})) is not None
            if (at := next_transition(row, now=entered)) is not None]


def triage_deadline(bundle, now):
    return min(triage_deadlines(bundle, now), default=None)


def triage_label(row, bundle, now, *, wire=False):
    entered = triage_entry(row, bundle)
    known = entered is not None and entered <= now
    age = (relative(entered, 'elapsed') if wire else short_dur(now - entered)) if known else 'entry time unavailable'
    return 'in triage · ' + age


def held_cause(row, bundle):
    for event in reversed(card_events(row, bundle)):
        if not isinstance(event, dict):
            continue
        payload = obj(event.get('payload'))
        if event.get('kind') == 'decision_retained':
            return {'scope_stopped': 'scope stopped', 'decision_pending': 'decision held',
                    'capability_unavailable': 'capability unavailable'}.get(text(obj(payload.get('disposition')).get('reason')), 'decision held')
        if event.get('kind') == 'spend_budget_triaged':
            return 'scope stopped' if payload.get('cause') == 'scope_stopped' else 'run cap used up' if payload.get('limit') == 'runs' else 'spend budget held'
        if event.get('kind') in ('claimed', 'unblocked', 'completed', 'archived'):
            break
    return ''


SPEND_ESCALATION_S = 1800
_REVIEW_PHASE = {'spend_review_queued': 'reviewing', 'spend_review_started': 'reviewing',
                 'spend_review_escalated': 'escalated'}


_REVIEW_ENDS = ('spend_budget_triaged', 'spend_review_granted', 'claimed', 'unblocked', 'completed', 'archived',
                'decision_retained', 'decision_requested', 'blocked', 'scheduled', 'continued')


def spend_review(row, bundle):
    """The current spend stop's review (core ``kanban_spend_reviewer``): `{phase, at, reason}` or None.

    `reviewing` while the reviewer judges the stop; `escalated` once it handed the stop to the owner. A later
    owner decision (`decision_retained`, ...) ends it. A routing notice after a queued or running review means the
    reviewer was turned off and the stop went to its usual owner: no review then."""
    routed = False
    for event in reversed(card_events(row, bundle)):
        if not isinstance(event, dict):
            continue
        kind = event.get('kind')
        if kind == 'spend_budget_decision_ready':
            routed = True
        elif kind in _REVIEW_PHASE:
            if routed and _REVIEW_PHASE[kind] == 'reviewing':
                return None
            value = event.get('created_at')
            return {'phase': _REVIEW_PHASE[kind], 'at': seconds(value) if type(value) in (int, float) else 0,
                    'reason': _row_reason(obj(event.get('payload')).get('reason'))}
        elif kind in _REVIEW_ENDS:
            return None
    return None


def _row_reason(value):
    """A producer's reason fit for a row line: no URL or hash, at most WAIT_MAX characters."""
    reason = flat(re.sub(r'https?://\S+|\b[0-9a-f]{12,64}\b', '', text(value)))
    return reason[:WAIT_MAX - 1].rstrip() + '…' if len(reason) > WAIT_MAX else reason


def spend_escalation_overdue(row, bundle, now):
    """An escalated stop nobody decided for SPEND_ESCALATION_S: the owner is not paying attention."""
    if row.get('stale') or row.get('partial_source_unknown'):
        return False  # unreadable evidence never turns a card red
    review = spend_review(row, bundle)
    return bool(review and review['phase'] == 'escalated' and 0 < review['at'] <= now - SPEND_ESCALATION_S)


def spend_overdue_text(row, bundle, now, *, wire=False):
    review = spend_review(row, bundle) or {}
    age = relative(review.get('at'), 'elapsed') if wire else short_dur(now - (review.get('at') or now))
    reason = review.get('reason') or 'no reason recorded'
    return f'out of budget · the reviewer escalated {age} ago and the owner has not decided yet: {reason}'


def agent_hold_text(row, bundle):
    record = owned_card(row, bundle)
    diagnostic = obj(obj(record.get('detail')).get('actionability'))
    # Queue diagnosis is independent of executor liveness on a PRIMARY mirror.
    # Read the hydrated board-qualified contract, not a guessed default-board
    # event or a block_kind alone; retain execution uncertainty at the caller.
    owner = obj(diagnostic.get('owner'))
    refs = owner.get('refs')
    if (row.get('block_kind') == 'lane_gate' and diagnostic.get('version') == 1
            and owner.get('kind') == 'assignee' and diagnostic.get('action') == 'wait_for_lane_admission'
            and diagnostic.get('task_id') == row.get('id') and diagnostic.get('status') == row.get('status')
            and record.get('board') == row.get('board') and not row.get('stale')
            and not row.get('partial_source_unknown') and isinstance(refs, list)
            and refs and all(isinstance(ref, str) and ref for ref in refs)):
        tenant = obj(obj(record.get('detail')).get('task')).get('tenant')
        lane = tenant.capitalize() + ' ' if isinstance(tenant, str) and re.fullmatch(r'[a-z][a-z0-9_-]{0,59}', tenant) else ''
        return 'waiting for ' + lane + 'lane admission (' + flat(', '.join(refs))[:100] + ')'
    wait = obj(row.get('wait'))
    if wait.get('next_actor') and wait.get('next_action') and wait.get('waiting_on'):
        # Preserve the authoritative wait producer's actor/action. A coordinating
        # chat turn does not establish that its own agent owns this recovery.
        return 'waiting on ' + flat(wait['waiting_on']) + ' · next: ' + flat(wait['next_action'])
    authority = obj(obj(obj(row.get('wait')).get('contained')).get('authority'))
    if authority.get('id'):
        task = obj(obj(owned_card(authority, bundle).get('detail')).get('task'))
        name = clean(task.get('title')) or authority['id']
        status = task.get('status') or authority.get('status') or 'status unknown'
        return f'waiting on the release-authority agent: {name} ({status})'
    reason = wait_reason(row, bundle) or 'review the held scope and choose the next step'
    reason = re.sub(r'^Administering owner(?: chat [\w-]+)?:\s*', '', reason, flags=re.I)
    reason = flat(re.sub(r'https?://\S+|\b[0-9a-f]{12,64}\b', '', reason))
    if len(reason) > WAIT_MAX:
        reason = reason[:WAIT_MAX - 1].rstrip() + '…'
    review = spend_review(row, bundle)
    if review and review['phase'] == 'reviewing':
        return 'out of budget · the spend reviewer is deciding now'
    cause = held_cause(row, bundle)
    if review:
        return ((cause + ' · ' if cause else '') +
                f"reviewer escalated: {review['reason'] or reason} · waiting on this chat's agent to decide")
    if not wait_reason(row, bundle) and not cause:
        return 'blocked · execution reason unknown · next actor/action not published'
    return (cause + ' · ' if cause else '') + "waiting on this chat's agent to decide: " + reason


RETAINED_TEXT = 'stopped · incomplete · evidence retained · no action needed'


def retained_disposition(row, detail):
    """Core's full-history, origin-ordered receipt, never the clipped/review event tail.

    This is a recorded non-success disposition, not a current execution lease.
    An available hydrated snapshot must explicitly carry the receipt; an older
    listed receipt cannot fill its absence after renewal or execution.
    """
    source = obj(detail.get('task')) if detail else row
    stop = obj(source.get('retained_stop'))
    if (row.get('status') != 'triage' or source.get('status') != 'triage'
            or stop.get('reason') != 'scope_stopped'
            or not all(isinstance(stop.get(k), str) and stop[k] for k in ('episode_uid', 'event_uid'))
            or any(row.get(k) or source.get(k) for k in ('current_run_id', 'claim_lock', 'claim_expires', 'human_request'))
            or human_owned(row)):
        return None
    return {'text': RETAINED_TEXT, 'episode_uid': stop['episode_uid'], 'event_uid': stop['event_uid']}


def _is_aurora_ask(row, request):
    return (
        obj(request).get('target') == 'aurora'
        or obj(request).get('source') == 'aurora'
        or obj(row).get('source') == 'aurora'
    )


def _legacy_ask(row, request=None):
    request = request or {}
    hr = obj(row.get('human_request'))
    step = text(obj(row.get('wait')).get('owner_step'))
    if not hr and not request and step:
        # Compatibility attention for a hidden physical wait, not a new consent request.
        # Pure/keyed by the card: no request is posted again on each probe tick.
        hr = {'action': step, 'why_human': 'Only you can: confirm device access or correct this wait.',
              'scope': 'The card was scheduled on device availability without a visible owner step.'}
    scope = obj(request.get('scope'))
    if not hr:
        markdown = text(scope.get('markdown'))
        why = re.search(r'(?:^|\n)(Tried:[\s\S]*?)(?=\n\s*\n|\n\s*Situation:|$)', markdown, re.I)
        hr = {'action': request.get('title'), 'scope': markdown, 'choices': request.get('choices') or [],
              'why_human': why[1] if why else ''}
    # Canonical choices control ordering/IDs; descriptions remain joined by their OWN letters.
    if request.get('choices'):
        hr = {**hr, 'choices': request['choices']}
    parsed = parse_brief(hr)
    out = row_view(row, 'card' if row.get('id') else 'question')
    if not row.get('id'):
        out['key'] = 'question:' + ':'.join(str(obj(request.get('owner')).get(k) or '') for k in ('gatewayId', 'profile', 'storedSessionId')) + ':' + str(request.get('requestId') or '')
    action = text(hr.get('action'))
    title = re.split(r'\b(?:unblock|yes)\s*(?:\([^)]*\))?\s*=', action, maxsplit=1, flags=re.I)[0].strip()
    out.update(source='card' if row.get('id') else 'question', id=row.get('id') or request.get('requestId'),
               title=clean(title or request.get('title')) or 'The exact step isn’t shown here.',
               situation=parsed['situation'], only_you=parsed['only_you'], options=[],
               details=[s for s in (parsed.get('tried'), text(hr.get('evidence')), text(hr.get('scope'))) if s])
    choices = request.get('choices') or hr.get('choices') or []
    for i, option in enumerate(parsed['options']):
        choice = choices[i] if i < len(choices) else {}
        recommended = option['letter'] == parsed['recommend_letter']
        out['options'].append({**option, 'recommended': recommended,
                               'reason': parsed['reason'] if recommended else '',
                               'choice_id': choice.get('id') if request else None})
    if request.get('state') == 'needs_context':
        # An approval asked without a written plan offers only "Request changes" (a text reply), and
        # nothing can be approved. Drawing that lone revise choice as "A · Request changes / Choose A" under an
        # "Approve ..." title read as a one-button approve/reject card. Show no choices and say what is missing.
        out['options'] = []
        parsed = {**parsed, 'recommend_letter': '', 'reason': ''}
        out['situation'] = ('The agent asked for your approval but posted no plan, so there is nothing to approve '
                            'yet. Ask it for the plan in the chat, or ignore this if the work no longer needs it.')
    out['recommend_letter'], out['reason'] = parsed['recommend_letter'], parsed['reason']
    out['request_id'] = request.get('requestId')
    out['request_revision'] = request.get('revision')
    if request:
        # The Desktop no longer renders a second full request. Preserve every
        # consent boundary in the single model, including card-backed requests
        # whose human_request.scope differs from the canonical plan.
        full_scope = text(scope.get('markdown'))
        if full_scope and full_scope not in out['details']:
            out['details'].append(full_scope)
        for limit in request.get('limits') or []:
            limit = obj(limit)
            flag = limit.get('permissionRequired')
            out['details'].append('Limit: ' + text(limit.get('key')) + ': ' + str(limit.get('value', '')) + (
                ' · permission: granted if you approve' if flag is True else
                ' · permissionRequired: ' + json.dumps(flag, ensure_ascii=False)))
        for exclusion in request.get('exclusions') or []:
            out['details'].append('Not included: ' + text(exclusion))
        for effect, outcome in obj(request.get('outcomes')).items():
            if text(outcome):
                out['details'].append(str(effect) + ': ' + text(outcome))
        for choice in choices:
            if text(obj(choice).get('explain')):
                out['details'].append(text(choice.get('label')) + ': ' + text(choice.get('explain')))
        out['gateway'] = obj(request.get('owner')).get('gatewayId') or out['gateway']
        out['actions'].append({'kind': 'decide', 'label': 'Answer', 'request_id': request['requestId'],
                               'revision': request.get('revision'), 'owner': request.get('owner'),
                               'admission': {'state': request.get('state'), 'resolved': bool(request.get('resolution')),
                                             'scope_complete': scope.get('complete') is True and bool(full_scope.strip()),
                                             'choices': [{k: obj(c).get(k) for k in ('id', 'effect', 'label')} for c in choices]}})
    return out


def ask(row, request=None):
    # Keep the shared core/SQLite presentation contract unchanged. The new
    # brief schema and direct Aurora decide binding apply only to Aurora asks.
    if not _is_aurora_ask(row, request):
        return _legacy_ask(row, request)
    request = request or {}
    row_hr = obj(row.get('human_request'))
    hr = dict(row_hr)
    stale_hr_scope = text(row_hr.get('scope'))
    step = text(obj(row.get('wait')).get('owner_step'))
    if not hr and not request and step:
        # Compatibility attention for a hidden physical wait, not a new consent request.
        # Pure/keyed by the card: no request is posted again on each probe tick.
        hr = {'action': step, 'why_human': 'Only you can: confirm device access or correct this wait.',
              'scope': 'The card was scheduled on device availability without a visible owner step.'}
    if not hr and not request and (row.get('blocking_question') or row.get('blocking_choices') or row.get('title')):
        hr = {'action': text(row.get('title') or row.get('blocking_question')),
              'scope': text(row.get('blocking_question') or row.get('last_error') or row.get('title')),
              'choices': row.get('blocking_choices') or [],
              'why_human': ''}
    scope = obj(request.get('scope'))
    if request:
        # Explicit Aurora CP request fields always take precedence over stale row.human_request.
        for k in (
            'ask_kind',
            'title',
            'question',
            'situation',
            'tried',
            'why_human',
            'if_skipped',
            'unblock_effect',
            'archive_effect',
            'recommended_choice_id',
            'recommendation_reason',
        ):
            val = request.get(k)
            if isinstance(val, str) and val.strip():
                hr[k] = val.strip()
        if isinstance(request.get('context'), dict) and request['context']:
            base_ctx = hr.get('context') if isinstance(hr.get('context'), dict) else {}
            hr['context'] = {**base_ctx, **request['context']}
    has_v1_struct = _brief._has_v1_structural(
        request if isinstance(request, dict) else {},
        hr if isinstance(hr, dict) else {},
        [c for c in (request.get('choices') or hr.get('choices') or []) if isinstance(c, dict)],
    )
    if request:
        markdown = text(scope.get('markdown') or request.get('question'))
        req_action = text(request.get('title') or request.get('question')).strip()
        if req_action:
            hr['action'] = req_action
        if markdown:
            hr['scope'] = markdown
        if not text(hr.get('why_human')).strip() and not has_v1_struct and markdown:
            why = re.search(r'(?:^|\n)(Tried:[\s\S]*?)(?=\n\s*\n|\n\s*Situation:|$)', markdown, re.I)
            if why:
                hr['why_human'] = why[1]
    # Canonical choices control ordering/IDs; descriptions remain joined by their OWN letters.
    if request.get('choices'):
        hr = {**hr, 'choices': request['choices']}
    elif row.get('blocking_choices') and not hr.get('choices'):
        hr = {**hr, 'choices': row['blocking_choices']}
    aurora_card_id = row.get('id') or request.get('card_id')
    is_card = bool(aurora_card_id)
    out = row_view(row, 'card' if is_card else 'question')
    if not row.get('id'):
        if aurora_card_id:
            own = obj(request.get('owner'))
            board = next((a.get('board') for a in _aliases(request) if a.get('board')), None) or 'default'
            out['key'] = 'card:' + ':'.join(str(x or '') for x in (own.get('gatewayId') or 'aurora', own.get('profile') or 'default', board, aurora_card_id))
            out['status'] = 'blocked'
            out['board'] = board
            out['profile'] = own.get('profile') or 'default'
            out['gateway'] = own.get('gatewayId') or 'aurora'
            if not any(a.get('kind') == 'open_card' for a in out['actions']):
                out['actions'].append({'kind': 'open_card', 'label': 'Open card', 'target': {
                    'id': aurora_card_id, 'gateway': out['gateway'], 'profile': out['profile'], 'board': board}})
        else:
            out['key'] = 'question:' + ':'.join(str(obj(request.get('owner')).get(k) or '') for k in ('gatewayId', 'profile', 'storedSessionId')) + ':' + str(request.get('requestId') or request.get('ask_id') or '')
    action = text(hr.get('action'))
    explicit_req_title = (
        clean(text(request.get('explicit_title')))
        if 'explicit_title' in request
        else (
            clean(text(request.get('title')))
            if clean(text(request.get('title'))) and flat(text(request.get('title'))) != flat(text(row.get('title')))
            else ''
        )
    )
    raw_req_question = text(request.get('question')).strip()
    clean_req_question = clean(raw_req_question)
    if has_v1_struct:
        title = text(explicit_req_title or request.get('title') or row_hr.get('title') or action or request.get('question')).strip()
    else:
        title = re.split(r'\b(?:unblock|yes)\s*(?:\([^)]*\))?\s*=', action, maxsplit=1, flags=re.I)[0].strip()
    if (
        is_card
        and not explicit_req_title
        and clean_req_question
        and '\n' not in raw_req_question
        and len(clean_req_question) <= 100
        and flat(clean_req_question).lower() != flat(title).lower()
    ):
        title = clean_req_question
    resolved_title = clean(title or request.get('title') or request.get('question')) or 'The exact step isn’t shown here.'
    # Pass choices via synthetic request shim when card-only Aurora row has blocking_choices
    # so brief.project_brief preserves real choice_ids on the projected options.
    brief_req = request if request else ({'choices': hr.get('choices') or []} if hr.get('choices') else {})
    projected = _brief.project_brief(brief_req, hr, title=resolved_title)

    situation = projected['situation']
    if raw_req_question and flat(clean_req_question).lower() != flat(resolved_title).lower():
        if has_v1_struct:
            q_prompt = _brief._flat(clean_req_question)
        else:
            q_prompt = _brief.synthesize_situation(
                raw_req_question,
                title=resolved_title,
                strip_questions=bool(projected.get('questions')),
            )
        if q_prompt and flat(q_prompt).lower() != flat(resolved_title).lower():
            if not situation:
                situation = q_prompt
            elif flat(q_prompt).lower() not in flat(situation).lower():
                situation = f'{q_prompt} — {situation}'

    tried = projected['tried']
    details: list[str] = []
    row_card_title = clean(text(row.get('title')))
    if is_card and row_card_title and flat(row_card_title).lower() != flat(resolved_title).lower():
        details.append(f'Card: {row_card_title}')
    if tried and (has_v1_struct or len(tried) > 160):
        details.append(f'Tried: {tried}' if has_v1_struct and not tried.lower().startswith('tried:') else tried)
    if projected.get('unblock_effect'):
        details.append(f"Unblock: {projected['unblock_effect']}")
    if projected.get('archive_effect'):
        details.append(f"Archive: {projected['archive_effect']}")
    evidence = text(hr.get('evidence'))
    if evidence:
        details.append(evidence)
    hr_scope = text(hr.get('scope'))
    if hr_scope and flat(hr_scope) != flat(situation) and flat(hr_scope) != flat(resolved_title):
        details.append(hr_scope)
    if (
        stale_hr_scope
        and stale_hr_scope not in details
        and flat(stale_hr_scope) != flat(hr_scope)
        and flat(stale_hr_scope) != flat(situation)
        and flat(stale_hr_scope) != flat(resolved_title)
    ):
        details.append(stale_hr_scope)

    choices = request.get('choices') or hr.get('choices') or []
    choices_by_id = {str(obj(c).get('id') or ''): obj(c) for c in choices if obj(c).get('id')}
    raw_options = [*projected['options'], *([projected['legacy_free_text_option']] if projected.get('legacy_free_text_option') else [])]
    enriched_options = []
    for opt in raw_options:
        entry = dict(opt)
        cid = str(entry.get('choice_id') or '')
        c_meta = choices_by_id.get(cid, {})
        c_action = entry.get('choice_action') or c_meta.get('choice_action') or c_meta.get('action')
        if c_action:
            entry['choice_action'] = c_action
        c_cost = entry.get('cost_estimate') or c_meta.get('cost_estimate')
        if c_cost:
            entry['cost_estimate'] = c_cost
        enriched_options.append(entry)

    synthesized_card_choices = False
    if (
        is_card
        and request.get('state') != 'needs_context'
        and request.get('kind') != 'input'
        and (
            not enriched_options
            or (
                len(enriched_options) == 1
                and _brief.is_free_text_choice({'id': enriched_options[0].get('choice_id'), 'label': enriched_options[0].get('name')})
            )
        )
    ):
        unblock_detail = projected.get('unblock_effect') or 'Unblocks and releases this card to continue'
        archive_detail = projected.get('archive_effect') or 'Archives this card without running again'
        enriched_options = [
            {
                'letter': 'A',
                'name': 'Done · Continue card',
                'detail': unblock_detail,
                'consequence': unblock_detail,
                'recommended': True,
                'reason': '',
                'choice_id': '__aurora_release__',
                'choice_action': 'release',
            },
            {
                'letter': 'B',
                'name': 'Skip · Archive card',
                'detail': archive_detail,
                'consequence': archive_detail,
                'recommended': False,
                'reason': '',
                'choice_id': '__aurora_archive__',
                'choice_action': 'archive',
            },
        ]
        if not projected.get('recommend_letter'):
            projected = {**projected, 'recommend_letter': 'A'}
        synthesized_card_choices = True

    brief_gaps = [text(g).strip() for g in (request.get('brief_gaps') or []) if isinstance(g, str) and text(g).strip()]
    out.update(
        source='card' if is_card else 'question',
        id=aurora_card_id or request.get('requestId') or request.get('ask_id'),
        title=resolved_title,
        ask_kind=projected['ask_kind'],
        situation=situation,
        only_you=projected['only_you'],
        why_you=projected['why_you'],
        tried=tried,
        if_skipped=projected['if_skipped'],
        questions=projected['questions'],
        allow_free_text=projected['allow_free_text'],
        free_text_choice_id=projected['free_text_choice_id'],
        free_text_label=projected['free_text_label'],
        brief_gaps=brief_gaps,
        needs_context=request.get('state') == 'needs_context',
        # Legacy desktop compatibility: keep the free-text choice as the trailing option (see brief.py).
        options=enriched_options,
        details=details,
    )
    if has_v1_struct:
        for extra_key in ('unblock_effect', 'archive_effect', 'recommended_choice_id', 'context'):
            if projected.get(extra_key):
                out[extra_key] = projected[extra_key]
    wsid = text(
        projected.get('worker_session_id')
        or request.get('worker_session_id')
        or obj(request.get('context')).get('worker_session_id')
        or hr.get('worker_session_id')
        or row.get('worker_session_id')
    ).strip()
    if wsid:
        out['worker_session_id'] = wsid
        for ws_key in ('wip_branch', 'wip_commit_sha', 'repo_url'):
            ws_val = text(
                projected.get(ws_key)
                or obj(request.get('context')).get(ws_key)
                or hr.get(ws_key)
                or obj(row.get('metadata')).get(ws_key)
            ).strip()
            if ws_val:
                out[ws_key] = ws_val
    if request.get('state') == 'needs_context':
        # Incomplete ask (plan-less approval, or hollow/contextless card or chat ask): hide misleading
        # fallback buttons (e.g. lone "Request changes" or generic Unblock/Archive when the text asks A/B/C)
        # and explain clearly what is missing.
        out['options'] = []
        projected = {**projected, 'recommend_letter': '', 'reason': ''}
        if request.get('kind') == 'approval' and not brief_gaps:
            out['situation'] = ('The agent asked for your approval but posted no plan, so there is nothing to approve '
                                'yet. Ask it for the plan in the chat, or ignore this if the work no longer needs it.')
        elif 'mismatched_fallback_choices' in brief_gaps or 'hollow_meta_reference' in brief_gaps:
            out['situation'] = ('This ask is missing its inline context and options (it points elsewhere instead of '
                                'stating the situation, options, and recommendation). Ask the agent to restate the '
                                'decision clearly in chat, or open the card details.')
        else:
            out['situation'] = ('This ask is missing the context or choices needed to answer from the panel. '
                                'Ask the agent to restate the question and options in chat, or dismiss it if no longer needed.')
    out['recommend_letter'], out['reason'] = projected['recommend_letter'], projected['reason']

    raw_ask_id = request.get('ask_id')
    if raw_ask_id is None and request.get('requestId') and not str(request.get('requestId')).startswith('card:'):
        raw_ask_id = request.get('requestId')
    aurora_session_id = (
        request.get('session_id')
        or obj(request.get('owner')).get('storedSessionId')
        or row.get('owning_session_id')
        or row.get('session')
        or ''
    )
    req_id = request.get('requestId') or raw_ask_id or (f'card:{aurora_card_id}' if aurora_card_id else None)
    req_rev = request.get('revision') if isinstance(request.get('revision'), int) and not isinstance(request.get('revision'), bool) else 1
    out['request_id'] = req_id
    out['request_revision'] = req_rev
    out['ask_id'] = raw_ask_id
    out['card_id'] = aurora_card_id
    out['session_id'] = aurora_session_id or None

    full_scope = text(scope.get('markdown') or request.get('question') or row.get('blocking_question'))
    if (full_scope and full_scope not in out['details']
            and flat(full_scope) != flat(out['situation'])
            and flat(full_scope) != flat(resolved_title)):
        out['details'].append(full_scope)
    for limit in request.get('limits') or []:
        limit = obj(limit)
        flag = limit.get('permissionRequired')
        out['details'].append('Limit: ' + text(limit.get('key')) + ': ' + str(limit.get('value', '')) + (
            ' · permission: granted if you approve' if flag is True else
            ' · permissionRequired: ' + json.dumps(flag, ensure_ascii=False)))
    for exclusion in request.get('exclusions') or []:
        out['details'].append('Not included: ' + text(exclusion))
    for effect, outcome in obj(request.get('outcomes')).items():
        if text(outcome):
            out['details'].append(str(effect) + ': ' + text(outcome))
    for choice in choices:
        if text(obj(choice).get('explain')):
            out['details'].append(text(obj(choice).get('label')) + ': ' + text(obj(choice).get('explain')))

    owner = obj(request.get('owner')) or {
        'gatewayId': row.get('gateway') or out.get('gateway') or 'aurora',
        'profile': row.get('profile') or out.get('profile') or 'default',
        'storedSessionId': aurora_session_id,
    }
    out['gateway'] = owner.get('gatewayId') or out['gateway']
    effective_choices = list(choices)
    if synthesized_card_choices:
        effective_choices = [
            {
                'id': '__aurora_release__',
                'label': 'Done · Continue card',
                'effect': 'approve',
                'action': 'release',
                'choice_action': 'release',
            },
            {
                'id': '__aurora_archive__',
                'label': 'Skip · Archive card',
                'effect': 'decline',
                'action': 'archive',
                'choice_action': 'archive',
            },
        ]
    action_choices = [
        {k: obj(c).get(k) for k in ('id', 'effect', 'label', 'action', 'choice_action') if obj(c).get(k) is not None}
        for c in effective_choices
    ]
    can_withdraw = (
        bool(raw_ask_id)
        and (request.get('state') or 'open') in ('open', 'needs_context')
        and not request.get('resolution')
        and not any(isinstance(a, dict) and a.get('type') == 'kanban' for a in (request.get('aliases') or []))
    )
    if wsid and aurora_card_id and not any(a.get('kind') == 'open_working_session' for a in out['actions']):
        ws_target = {
            'id': aurora_card_id,
            'session': wsid,
            'gateway': row.get('gateway') or out.get('gateway') or '',
            'profile': row.get('profile') or out.get('profile') or 'default',
        }
        if out.get('wip_branch'):
            ws_target['wip_branch'] = out['wip_branch']
        out['actions'].append({
            'kind': 'open_working_session',
            'label': 'Open working session',
            'target': ws_target,
        })
    if can_withdraw:
        out['actions'].append({
            'kind': 'withdraw',
            'label': 'Not needed',
            'target': 'aurora',
            'ask_id': raw_ask_id,
            'card_id': aurora_card_id,
            'session_id': aurora_session_id or None,
            'request_id': req_id,
            'revision': req_rev,
            'owner': owner,
        })
    out['actions'].append({
        'kind': 'decide',
        'label': 'Answer',
        'target': 'aurora',
        'ask_id': raw_ask_id,
        'card_id': aurora_card_id,
        'session_id': aurora_session_id or None,
        'choices': action_choices,
        'request_id': req_id,
        'revision': req_rev,
        'owner': owner,
        'source_owner': True,
        'admission': {
            'state': request.get('state') or 'open',
            'resolved': bool(request.get('resolution')),
            'scope_complete': True if (not request or scope.get('complete') is not False) else False,
            'choices': [{k: obj(c).get(k) for k in ('id', 'effect', 'label')} for c in effective_choices],
        },
    })
    return out


def overdue_request(request):
    """An overdue-triage card (no human ask), not a person's question."""
    return obj(obj(request).get('presentation')).get('kind') == 'kanban-overdue'


def overdue_card(row, request):
    """The red Stuck card for overdue triage: same bound choices as an ask, never a Needs-you row."""
    out = ask(row, request)
    info = obj(obj(request.get('presentation')).get('overdue'))
    out.update(kind='overdue', reason='triage-overdue', attention='triage_overdue',
               detail='overdue triage · needs a decision: release, archive or keep parked')
    if not row.get('id'):
        ref = next(iter(_aliases(request)), {})
        if ref.get('id'):
            out.update(id=ref['id'], source='card')
    if text(info.get('holder')):
        out['details'].insert(0, 'Parked by ' + text(info['holder']))
    target = next(iter(_aliases(request)), {})
    if target.get('id') and not any(a.get('kind') == 'open_card' for a in out['actions']):
        # The card is a link, never an id to type.
        out['actions'].insert(0, {'kind': 'open_card', 'label': 'Open card', 'target': {
            'id': target['id'], 'gateway': target.get('gatewayId'), 'profile': target.get('profile'),
            'board': target.get('board') or 'default'}})
    return out


def _aliases(request):
    return [a for a in [*(request.get('aliases') or []), *(obj(request.get('scope')).get('sourceRefs') or [])]
            if isinstance(a, dict) and a.get('type') == 'kanban']


def _matches(row, alias, same_gateway=()):
    """`same_gateway`: other names of the serving gateway (its `install:<id>` owner id). Local card
    refs may stamp the install id while board rows carry the hub gateway name; without this the card
    and its own mirrored request both show as separate asks."""
    if str(alias.get('id')) != str(row.get('id')):
        return False
    if row.get('source') == 'aurora' or alias.get('source') == 'aurora' or alias.get('target') == 'aurora':
        # Aurora card IDs are globally unique across lanes; match regardless of lane vs 'default'
        # or 'aurora' gateway label vs local hub gateway name.
        return bool(row.get('id'))
    def gw(value):
        return 'self' if value and value in same_gateway else value
    def board_matches(row_board, alias_board):
        if row_board == alias_board:
            return True
        # Aurora cards carry their lane (e.g. 'babybear') as board while mirrored refs may stamp
        # local kanban sourceRefs with board='default'. Aurora card IDs are globally unique across
        # lanes, so equate lane <-> 'default' on the same gateway/profile.
        if row.get('source') == 'aurora' and alias_board == 'default' and row_board:
            return True
        return False
    return (
        str(alias.get('id')) == str(row.get('id'))
        and bool(row.get('gateway')) and gw(row['gateway']) == gw(alias.get('gatewayId'))
        and bool(row.get('profile')) and row['profile'] == alias.get('profile')
        and bool(row.get('board')) and board_matches(row['board'], alias.get('board'))
    )


def _parked(row, on):
    state = row.get('status')
    up = obj(row.get('upstream'))
    unpublished = not on or 'did not publish' in on
    if not unpublished:
        return on
    if up.get('id'):
        return 'waiting on parent card'
    return f'{state or "status unknown"} · execution reason unknown'


def diagnostic(row, now):
    """A task-scoped diagnostic is independent of an execution generation.

    The acquisition path owns writer authentication. Selection here must never
    infer execution identity or turn a machine restriction into fleet authority.
    """
    try:
        from hermes_cli.kanban_nonrunning_reason import select
    except ImportError:
        return None  # older core; no invented reason or execution identity
    return select(row.get('execution_observations'), row, now=now)


def _epoch(value):
    if type(value) in (int, float) and math.isfinite(value) and value > 0:
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            ts = datetime.fromisoformat(value.strip().replace('Z', '+00:00')).timestamp()
            if math.isfinite(ts) and ts > 0:
                return float(ts)
        except ValueError:
            return None
    return None


def ready_entry(row, bundle, now):
    """Epoch timestamp when a ready card entered the ready state, or None."""
    detail = obj(owned_card(row, bundle).get('detail'))
    task = obj(detail.get('task'))
    for candidate in (
        row.get('ready_since'),
        row.get('ready_at'),
        task.get('ready_since'),
        task.get('ready_at'),
        row.get('status_changed_at'),
        task.get('status_changed_at'),
    ):
        ts = _epoch(candidate)
        if ts is not None and ts <= now:
            return ts
    for event in reversed(card_events(row, bundle)):
        if not isinstance(event, dict):
            continue
        kind = text(event.get('kind')).lower()
        payload = obj(event.get('payload'))
        to_state = text(payload.get('to') or payload.get('status') or payload.get('new_status')).lower()
        if (
            kind in ('ready', 'unblocked', 'released', 'promoted', 'requeued')
            or to_state == 'ready'
            or (kind == 'created' and to_state in ('', 'ready'))
        ):
            ts = _epoch(event.get('created_at') or event.get('at') or event.get('ts') or event.get('timestamp'))
            if ts is not None and ts <= now:
                return ts
    if text(row.get('activity_kind')).lower() in ('ready', 'unblocked', 'released', 'promoted', 'requeued'):
        ts = _epoch(row.get('activity_at'))
        if ts is not None and ts <= now:
            return ts
    for candidate in (row.get('updated_at'), task.get('updated_at'), row.get('created_at'), task.get('created_at')):
        ts = _epoch(candidate)
        if ts is not None and ts <= now:
            return ts
    return None


def _stamp_ready(view, row, bundle, now):
    if row.get('source') == 'aurora' and row.get('status') == 'ready':
        ts = ready_entry(row, bundle, now)
        if ts is not None:
            view['ready_since'] = ts
    return view


def _ready(row, detail, now, *, wire=False):
    # The board publishes the admission cause. Never replace lane/quota holds with capacity wording.
    note = flat(detail.get('queue_note') or detail.get('capacity_note') or row.get('queue_reason'))
    if row.get('block_kind') == 'lane_gate' or 'lane_gate' in note:
        return 'ready · Waiting for admission to lane'
    if note:
        return f'ready · {note}'
    # Ready is a stored lane, not evidence that worker capacity is the cause.
    # Also used by stale-replica and older-core paths without a diagnostic selector.
    return 'ready · execution reason unknown'


def route_model(row, detail):
    """The model a run was routed to, from the card's own events, when the run row carries none.

    `run_route` (what the dispatcher chose) beats `model_tier` (what the tier policy proposed); only the
    current run's events count, else the newest ones when the run id is unknown."""
    events = [e for e in detail.get('events') or [] if isinstance(e, dict) and e.get('kind') in ('run_route', 'model_tier')
              and text(obj(e.get('payload')).get('model'))]
    run = row.get('current_run_id')
    if run is not None:
        events = [e for e in events if e.get('run_id') == run]
    for kind in ('run_route', 'model_tier'):
        picked = [e for e in events if e['kind'] == kind]
        if picked:
            return text(obj(max(picked, key=lambda e: number(e.get('id')))['payload']).get('model'))
    return ''


def decision_text(request, now, *, wire=False):
    """One status line for an answered ask whose delivery has not been confirmed: `Done · delivers when this turn ends`."""
    if obj(request.get('delivery')).get('state') == 'delivering':
        return text(request['delivery'].get('text')) or 'Delivering…'
    resolution = obj(request.get('resolution'))
    choice = next((c for c in request.get('choices') or [] if isinstance(c, dict) and c.get('id') == resolution.get('choiceId')), {})
    label = clean(re.sub(r'\s*\(recommended\)\s*$', '', text(choice.get('label')), flags=re.I)) or 'Answered'
    try:
        at = datetime.fromisoformat(text(resolution.get('recordedAt'))).timestamp()
    except ValueError:
        at = 0
    # A decision that sat undelivered for long is no longer "waiting for the turn to end": say so.
    return f'{label} · not delivered yet, recorded {relative(at, "ago") if wire else ago(at, now)}' if at and now - at > RECORDED_STALE_S else f'{label} · delivers when this turn ends'


def recorded(request):
    """Answered but not yet delivered: the decision queue keeps the request open until delivery is confirmed."""
    return bool(obj(request.get('resolution'))) and (request.get('state') in ('open', 'needs_context')
            or obj(request.get('delivery')).get('state') == 'delivering')


RECORDED_STALE_S = 900
def header_label(state, status):
    """Backend wording for the reason, never collapse unavailable evidence into a failed turn."""
    reason = obj(status).get('reason')
    codes = obj(obj(status).get('presentation')).get('reason_codes') or []
    if reason == 'source_unknown' or 'linked_status_unknown' in codes:
        sources = obj(obj(status).get('coverage')).get('reasons') or []
        return "status unknown · couldn't read linked cards" if any(r.startswith('cards:') for r in sources) else 'status unknown · source unavailable'
    if state == 'unresolved':
        return {'interrupted': 'interrupted', 'empty': 'not started', 'turn_failed': 'turn failed',
                'linked_work_unsuccessful': 'linked work needs attention', 'turn_unsettled': 'turn outcome unknown',
                'notice_tail': 'reply pending'}.get(reason, 'status unknown')
    if state == 'running' and 'own_turn_active' in codes:
        return 'chat active · task execution shown below'
    return state.replace('needs-you', 'needs you')


def reduce_panel(bundle, *, now, requests=None, subagents=None, processes=None, rentals=None, projector=None, wire=False):
    """Return JSON-safe PanelModel v1. Inputs are snapshots, and are never mutated."""
    sections = {s: [] for s in SECTIONS}
    rows_by_key = {}
    runtime_rows_by_key = {}
    diagnostic_rows = {}
    dependency_prefixes = {}
    human_dependency_waits = {}
    requests = list(requests if requests is not None else bundle.get('requests') or [])
    used, seen = set(), set()
    # The serving gateway's own names (board name + install owner id). Only these are equated, never a foreign one.
    same_gateway = _ownership.gateway_aliases(bundle)
    def live_request(row):
        return any(r.get('state') in ('open', 'needs_context') and not r.get('resolution')
                   and any(_matches(row, a, same_gateway) for a in _aliases(r)) for r in requests)
    read_at = number(bundle.get('computed_at')) or now
    for raw in bundle.get('tasks') or []:
        if not isinstance(raw, dict) or not raw.get('id'):
            continue
        # The owner check reads the listed coordinates, before serving ones are inherited.
        rec = owned_card(raw, bundle)
        row = serving_row(raw, bundle)
        diagnostic_row = dict(row)
        detail = obj(rec.get('detail'))
        # Detail is supplementary only. Current list/wait wins over preserved block_kind and old ask text.
        # Carry only the already owner-checked history. Serving defaults must not
        # cause a second lookup to reject compatible legacy listed coordinates.
        row = {**obj(detail.get('task')), **({'events': detail['events']} if 'events' in detail else {}),
               **row, '_accepted_detail': detail}
        if row.get('status') in ('running', 'review') and not row.get('run_model'):
            row['run_model'] = route_model(row, detail)
        k = key(row)
        if k in seen:
            continue
        rows_by_key[k] = row
        diagnostic_rows[k] = diagnostic_row
        state = row.get('status')
        if row.get('unfinished') and state not in ACTIVE:
            state = 'unknown'
        row['status'] = state
        if state in TERMINAL and not (row.get('stale') or row.get('partial_source_unknown')):
            continue
        seen.add(k)
        v = row_view(row)
        # Request lifecycle and board execution freshness are independent. A
        # current owner-bound ask remains actionable when the board list is
        # stale; the owner revalidates it on submission. Never infer a button
        # from human_request alone on an unavailable board snapshot.
        current = next(((i, r) for i, r in enumerate(requests)
                        if r.get('release_binding_current') is True
                        and r.get('state') == 'open' and not r.get('resolution')
                        and any(_matches(row, a, same_gateway) for a in _aliases(r))), None)
        if current and (state in ('blocked', 'triage') or row.get('stale') or row.get('partial_source_unknown')):
            used.add(current[0])
            if overdue_request(current[1]):
                sections['stuck'].append(overdue_card(row, current[1]))
            else:
                sections['needs_you'].append(ask(row, current[1]))
            continue
        retained = retained_disposition(row, detail)
        if retained and not live_request(row):
            stale = row.get('stale') or row.get('partial_source_unknown')
            v.update(retained_disposition=retained, detail=retained['text'], evidence_state='unknown')
            v['details'].append('Recorded scope stop; original acceptance incomplete. Evidence retained; no pending decision or execution authorized.')
            if stale:
                v['detail'] += ' · last recorded disposition; current status unknown'
                v['details'].append('Task source freshness: stale or unavailable; this recorded disposition does not establish current execution.')
            sections['waiting'].append(v)
            continue
        parent = obj(row.get('upstream'))
        if parent.get('id'):
            v['details'].append(f'Parent card: {parent["id"]} ({parent.get("status") or "status unknown"})')
        progress = number(row.get('activity_at')) or number(row.get('current_run_started_at'))
        wi = wait_info(row, now, wire=wire)
        dependency = wait_target(row, bundle, detail)
        dependency = wait_leaf(dependency, bundle) if dependency else None
        if state in ('scheduled', 'todo', 'blocked', 'triage') and not text(obj(row.get('wait')).get('waiting_on')) and obj(detail.get('links')).get('parents'):
            leaf = wait_leaf(row, bundle)
            if leaf.get('id') != row['id']:
                dependency = leaf
        dependency_text = ''
        blocker = dependency or row
        # A parent's human ask belongs only to its own needs-you row. Its
        # block/event reason often repeats the imperative verbatim; do not copy
        # that into a dependent's summary, folded details or wire templates.
        dependency_human = bool(dependency and (human_owned(blocker) or live_request(blocker)))
        blocker_requests = [r for r in requests if dependency and
                            any(_matches(blocker, a, same_gateway) for a in _aliases(r))]
        dependency_check = dependency_human and (live_request(blocker) or not blocker_requests)
        # Diagnostics describe all direct parents, not only the selected wait
        # leaf. Keep their operational triggers while masking each human ask.
        human_waits = []
        for parent in wait_parents(row, bundle, primary=False):
            if not (human_owned(parent) or live_request(parent)):
                continue
            matched = [r for r in requests if any(_matches(parent, a, same_gateway) for a in _aliases(r))]
            check = live_request(parent) or not matched
            title = clean(parent['title'])[:WAIT_MAX]
            label = 'your check' if check else text(parent.get('status'))
            human_waits.append((parent, f'waiting on: {title} ({label})'))
        if human_waits:
            human_dependency_waits[k] = human_waits
        why = '' if dependency_human else wait_reason(blocker, bundle)
        if why:
            v['details'].append('Blocking reason: ' + why)
            why = flat(re.sub(r'https?://\S+|\b[0-9a-f]{12,64}\b', '', why))
            why = why if len(why) <= WAIT_MAX else why[:WAIT_MAX - 1].rstrip() + '…'
        gateway = text(blocker.get('gateway'))
        hostname = text(blocker.get('hostname'))
        location = f' on {gateway}' + (f' ({hostname})' if hostname else '') if gateway else ''
        if state in ('scheduled', 'todo', 'blocked', 'triage') and not dependency and (why or wi['text']):
            canonical = re.match(r'(?:the clock until|ci\b|deploy\b)', text(obj(row.get('wait')).get('waiting_on')), re.I)
            base = wi['text'] if canonical else why or wi['text']
            cap = max(24, WAIT_MAX - len(location))
            if canonical and wi.get('clock'):
                # A clock row budgets its reason, never its timer: the next-check time stays whole beside the location.
                wi['text'] = clock_line(wi['clock'], location)
            else:
                wi['text'] = (_relative.clip(base, cap) if wire else (base if len(base) <= cap else base[:cap - 1].rstrip() + '…')) + location
        if dependency:
            title = clean(dependency['title'])
            title = title if len(title) <= WAIT_MAX else title[:WAIT_MAX - 1].rstrip() + '…'
            since = number(obj(row.get('wait')).get('waiting_since'))
            age = f' · {relative(since, "elapsed") if wire else short_dur(now - since)}' if 0 < since <= now else ''
            # The awaited card is often not this chat's own (a worker made it), so it has no row of its
            # own here: its live status rides on this line, or a running dependency reads as idle.
            dep_status = text(dependency.get('status'))
            dep_label = ('your check' if dependency_check else
                         triage_label(dependency, bundle, now, wire=wire) if dep_status == 'triage' else dep_status)
            dep_state = f' ({dep_label})' if dep_label else ''
            dependency_prefix = f'waiting on: {title}{dep_state}{location}'
            dependency_prefixes[k] = (key(dependency), dependency_prefix)
            if dependency_human:
                waits = human_dependency_waits.setdefault(k, [])
                if not any(key(parent) == key(dependency) for parent, _ in waits):
                    waits.append((dependency, dependency_prefix))
            dependency_text = dependency_prefix + (f' · {why}' if why else '') + age
            v['details'].append(f'Blocking card: {dependency["id"]} ({dep_status or "status unknown"})')
            if not wi['text'].startswith(('waiting on CI', 'waiting on hub deploy', 'waiting on deploy')):
                wi['text'] = dependency_text
            v['actions'].append({'kind': 'open_card', 'role': 'dependency', 'label': 'Open dependency', 'target': target(dependency)})
        on = wi['text']
        if wi.get('kind') and (wi['kind'] == 'clock' or on.startswith(('waiting on CI', 'waiting on hub deploy', 'waiting on deploy'))):
            # Delivery waits (CI, deploy, clock) paint light blue.
            v['wait_kind'] = wi['kind']
            v['wait_eta'] = wi['eta']
        if wi['raw'] and wi['raw'] != on:
            v['details'].append(f'Waiting on: {wi["raw"]}')
        # The park's own recorded prerequisite and next actor, apart from the time it is next checked. A line a
        # dependency replaced still keeps them here: they describe this card's park, not the card it waits on.
        park_lines = []
        if state in ('scheduled', 'blocked') and (wi.get('prerequisite') or wi.get('kind') == 'clock'):
            park_lines.append(f'Waiting reason: {wi.get("prerequisite") or "unavailable (the park recorded none)"}')
            if wi.get('prerequisite'):
                v['wait_reason'] = wi['prerequisite']
        if state in ('scheduled', 'blocked') and (wi.get('next_actor') or wi.get('kind') == 'clock'):
            if wi.get('next_actor'):
                v['wait_next_actor'] = wi['next_actor']
            park_lines.append(f'Next actor: {wi.get("next_actor") or "unknown (the park recorded none)"}')
            if wi.get('next_check'):
                park_lines.append(f'Next check: {wi["next_check"]} (when it is looked at again, not what it waits for)')
        v['details'].extend(park_lines)
        # A CI wait links its first run from the word "CI" in the detail line (`inline`), not a separate button.
        ci = wi['text'].startswith('waiting on CI')
        v['actions'].extend({'kind': 'open_url', 'label': 'Open CI' if ci else 'Open link', 'url': u,
                             **({'inline': 'CI'} if ci and i == 0 else {})} for i, u in enumerate(wi['urls']))
        if state == 'unknown' and row.get('reported_status', raw.get('status')) in ('done', 'archived', 'done_pending_release'):
            v['detail'] = f'reported {row.get("reported_status") or "done"} by {row.get("gateway") or "another gateway"} · not confirmed by its owner'
            sections['waiting'].append(v)
            continue
        preserve_wait_category = (state in ('scheduled', 'blocked', 'triage', 'todo')
                                  and obj(row.get('wait')).get('wait_state') != 'stalled'
                                  and not spend_escalation_overdue(blocker, bundle, now)
                                  and not triage_overdue(row, bundle, now))
        synced_row = row.get('synced_at')
        replica_row = bool(row.get('remote') or row.get('source') in ('replica', 'origin-obligation'))
        # Retain the owner's last parked report and sync age as historical context,
        # never as current wait/attention authority. Even a recent sync timestamp
        # cannot override an explicit stale flag. Unreadable/absent/future clocks use
        # the generic unknown path below.
        if (row.get('stale') and not row.get('partial_source_unknown') and replica_row and not human_owned(row)
                and state in ('scheduled', 'blocked', 'triage', 'review', 'ready', 'todo')
                and type(synced_row) in (int, float) and 0 <= now - synced_row < 8.64e9):
            gw = row.get('gateway') or 'its owner'
            age_s = int(now - synced_row)
            queued = state == 'todo' and not on and not obj(row.get('upstream')).get('id')
            v['parked'] = True
            v['queued'] = queued
            v['evidence_state'] = 'unknown'
            v['reason'] = 'source-stale'
            _withdraw_wait(v, preserve_category=preserve_wait_category)
            historical = _ready(row, detail, now, wire=wire) if state == 'ready' else 'not started · execution reason unknown' if queued else _parked(row, on)
            v['detail'] = f'status unknown · last known: {historical}'
            v['details'].append('Task source freshness: stale; read current authoritative task state before acting.')
            if age_s <= 300:
                v['detail'] += f' · on {gw} (synced {age_s}s ago)'
            else:
                _drop_park(v, park_lines)
                v['detail'] += f' · as of {pacific(synced_row)}, {gw} not synced for {max(1, age_s // 60)} min'
                v['details'].append('Historical board status: the owner has not synced recently; this does not establish current execution.')
            v['details'].append(f"Reported by {gw}'s board; no live run evidence reached this gateway.")
            if state == 'ready' or queued:
                sections['ready'].append(_stamp_ready(v, row, bundle, now))
            else:
                sections['waiting'].append(v)
            continue
        if row.get('stale') or row.get('partial_source_unknown'):
            _withdraw_wait(v, preserve_category=preserve_wait_category)
            _drop_park(v, park_lines)  # a card that could not be re-read vouches for no current reason or actor
            v['evidence_state'] = 'unknown'
            v['detail'] = f'status unknown · last known: {state or "unknown"}; waiting for status from {row.get("gateway") or "the card’s owner"}'
            v['details'].append('The card could not be re-read. Its owner’s agent acts next; unavailable status is not a request for you.')
            sections['waiting'].append(v)
            continue
        matches = [(i, r) for i, r in enumerate(requests) if any(_matches(row, a, same_gateway) for a in _aliases(r))]
        live = next(((i, r) for i, r in matches if r.get('state') in ('open', 'needs_context') and not r.get('resolution')), None)
        if live and state == 'triage' and overdue_request(live[1]):
            # Overdue triage with no human ask: the actionable red card (Release / Archive / Keep parked).
            # Stuck, not Needs you: needs_you stays human-ask-only.
            used.add(live[0]); sections['stuck'].append(overdue_card(row, live[1]))
            continue
        if human_owned(row) or (state in ('blocked', 'triage') and live):
            if live:
                used.add(live[0]); sections['needs_you'].append(ask(row, live[1]))
            elif matches:
                # Retiring/Skip closes attention, not the blocked owner. No resurrected controls.
                used.update(i for i, _ in matches)
                answered = next((r for _, r in matches if recorded(r)), None)
                if answered:
                    # Answered, delivery pending: the card carries the one status line (`decision`), no ask card.
                    v['detail'] = 'blocked · answered'
                else:
                    v['detail'] = f'blocked · request {matches[0][1].get("state") or "dismissed"}'
                sections['waiting'].append(v)
            else:
                sections['needs_you'].append(ask(row))
            continue
        wait = obj(row.get('wait'))
        look = wait.get('wait_state')
        # Preserve primary producers. Otherwise name the administrative actor,
        # including when the held card is an off-list dependency on another home.
        blocker_wait = wait_info(blocker, now, wire=wire)
        if dependency and blocker_wait.get('kind') and not blocker.get('stale'):
            v['wait_kind'] = blocker_wait['kind']
            on = dependency_text + ' · ' + blocker_wait['text']
        elif dependency and dependency.get('status') in ('running', 'review') and not dependency.get('stale'):
            v['wait_kind'] = 'card'
        elif dependency_check:
            on = dependency_text
        elif not v.get('wait_kind') and agent_hold(blocker, bundle):
            v['wait_kind'] = 'agent'
            actor = agent_hold_text(blocker, bundle)
            if spend_escalation_overdue(blocker, bundle, now):
                actor, look = spend_overdue_text(blocker, bundle, now, wire=wire), 'stalled'
            elif look == 'stalled':
                look = 'waiting'
            on = dependency_text + ' · ' + actor if dependency else actor
        upstream = obj(row.get('blocked_upstream'))
        if upstream and look != 'stalled':
            contained = obj(upstream.get('contained'))
            v['details'].append(f'Parent card: {upstream.get("id")} ({upstream.get("status") or "status unknown"})')
            if contained:
                v['details'].append(f'Release by card: {obj(contained.get("authority")).get("id") or "unknown"}')
            v['detail'] = on or ('waiting on contained parent card' if contained else 'waiting on blocked parent card')
            sections['waiting'].append(v); continue
        if look == 'stalled':
            v.update(reason='stalled', detail=f'stalled: {on or "agent-owned wait over 2 h"}')
            sections['stuck'].append(v); continue
        why = diagnostic(row, now)
        if state == 'ready' and why is not None:
            v['non_running_reason'] = why
            v['evidence_state'] = 'unknown'  # diagnostic evidence is not execution proof
            v['details'].append(f'Reason freshness: {why.get("freshness") or "unknown"}')
            if why.get('observed_at') is not None:
                v['details'].append(f'Dispatcher evidence as of {pacific(why["observed_at"])}')
            v['details'].append(f'Next actor: {why.get("actor") or "unknown"}')
            v['details'].append(text(why.get('next_action')))
            if why.get('freshness') == 'current':
                blocked = why.get('disposition') == 'blocked'
                v.update(reason='admission-blocked' if blocked else 'admission-wait',
                         detail=f'{"blocked" if blocked else "ready"} · {why["summary"]}')
                sections['stuck' if blocked else 'ready'].append(v if blocked else _stamp_ready(v, row, bundle, now))
            else:
                v.update(reason='reason-unknown', detail='ready · execution reason unknown')
                sections['ready'].append(_stamp_ready(v, row, bundle, now))
            # Panel acquisition and dispatcher diagnosis have independent clocks.
            # Even a current diagnosis cannot make an old panel snapshot fresh.
            # Wire freshness is rendered from its source timestamp in the client;
            # adding text at an age threshold would publish clock-only revisions.
            if not wire and now > read_at + 60:
                age = short_dur(now - read_at)
                v['detail'] += f' · as of {pacific(read_at)} (panel data {age} old)'
                v['details'].append('Historical board status: the panel data is over 60 seconds old; this does not establish current execution or producer liveness.')
            continue
        ev = observation(row, now, 'card', projector)
        unknown = ev.get('state') == 'unknown'
        reason = ev.get('unknown_reason') or 'unknown'
        v['evidence_state'] = ev.get('state')
        reported = bool(row.get('remote') or row.get('source') in ('replica', 'origin-obligation'))
        fresh = 0 <= now - read_at <= 60
        # The owner's board says it is running and the producer sent no run evidence at all (a replica row has no
        # run id): that is the owner's report, shown as such, not a contradiction and not "status unknown".
        synced_at = row.get('synced_at')
        fresh_sync = type(synced_at) in (int, float) and 0 <= now - synced_at <= 300
        if unknown and state == 'running' and reported and reason in PRODUCER_GAPS and fresh and fresh_sync:
            unknown = False
            v.update(evidence_state='reported', reported=True)
        provenance = (f'Reported by {row.get("gateway") or "another gateway"}\'s board; no live run evidence reached this gateway.'
                      if reported else 'Board status; no live run evidence for this card.')
        # Aged board data still describes the last parked state; absence of a run
        # identity is expected there. Do not extend this to contradictory evidence
        # or future read clocks, and never imply the historical producer is live.
        aged_parked = now > read_at + 60 and reason in PRODUCER_GAPS
        if unknown and state in ('scheduled', 'blocked', 'triage', 'review', 'ready', 'todo') and (fresh or aged_parked):
            v['parked'] = True
            queued = state == 'todo' and not on and not obj(row.get('upstream')).get('id')
            v['detail'] = _ready(row, detail, now, wire=wire) if state == 'ready' else 'not started · execution reason unknown' if queued else _parked(row, on)
            v['details'].append(provenance)
            if aged_parked:
                _drop_park(v, park_lines)
                if now - read_at > HISTORICAL_DELIVERY_S or v.get('wait_kind') not in DELIVERY_KINDS:
                    _withdraw_wait(v)
                age = relative(read_at, 'elapsed') if wire else short_dur(now - read_at)
                v['detail'] += f' · as of {pacific(read_at)} (panel data {age} old)'
                v['details'].append('Historical board status: the panel data is over 60 seconds old; this does not establish current execution or producer liveness.')
            v['queued'] = queued
            if state == 'ready' or queued:
                sections['ready'].append(_stamp_ready(v, row, bundle, now))
            else:
                sections['waiting'].append(v)
            continue
        if unknown:
            _withdraw_wait(v)
            _drop_park(v, park_lines)
            v['detail'] = f'status unknown ({reason.replace("_", " ")}) · last known: {ev.get("last_known_state") or state or "unknown"}'
            sections['waiting'].append(v); continue
        if state == 'running' and progress and now - progress >= STUCK_S:
            v.update(reason='no-progress', last_at=progress, detail=f'running, no progress since {pacific(progress)} ({relative(progress, "ago") if wire else ago(progress, now)})' + (f' · last event: {row["activity_kind"]}' if row.get('activity_kind') else '') + (f' · {failures_text(row)}' if failures_text(row) else ''))
            sections['stuck'].append(v)
        elif state in ('running', 'review'):
            v.update(run_meta(row, state, progress, now, wire=wire))
            if v.get('reported'):
                v['details'].append(provenance)
            sections['running'].append(v)
        elif state in ('ready', 'todo'):
            v.update(detail=_ready(row, detail, now, wire=wire) if state == 'ready' else 'not started', queued=state == 'todo')
            sections['ready'].append(_stamp_ready(v, row, bundle, now))
        else:
            v['detail'] = on or state or 'status unknown'
            sections['waiting'].append(v)
    for i, r in enumerate(requests):
        if i not in used and r.get('state') in ('open', 'needs_context') and not r.get('resolution'):
            # A linked card no longer waiting for a person cannot revive an obsolete mirror ask.
            aliases = _aliases(r)
            linked = [t for t in bundle.get('tasks') or [] if any(_matches({**t, 'gateway': t.get('gateway') or (bundle.get('gateway') if not t.get('remote') and t.get('source') != 'replica' else None), 'profile': t.get('profile') or bundle.get('profile'), 'board': t.get('board') or 'default'}, a, same_gateway) for a in aliases)]
            if linked and not any(human_owned(t) for t in linked):
                continue
            if overdue_request(r):
                sections['stuck'].append(overdue_card({}, r))
                continue
            sections['needs_you'].append(ask({}, r))
    for view in sections['needs_you'] + [v for v in sections['stuck'] if v.get('kind') == 'overdue']:
        for action in view['actions']:
            if action.get('kind') in ('decide', 'withdraw'):
                if action.get('target') == 'aurora':
                    action['source_owner'] = True
                    continue
                # The adapter supplies install-id aliases from trusted local identity.
                # Never equate a foreign request owner to the serving connection.
                if same_gateway:
                    action['source_owner'] = obj(action.get('owner')).get('gatewayId') in same_gateway
                elif action.get('kind') == 'decide':
                    # Unenrolled/older readers have no trusted route identity.
                    # Keep their existing verified owner GET, not an ambient route.
                    action.pop('admission', None)
    views = {x['key']: x for s in SECTIONS for x in sections[s]}
    for r in requests:
        if not recorded(r):
            continue
        # One status line next to the card the answer unblocks (or as its own row for a card-less ask), never a
        # second block: it disappears when the request resolves, i.e. once delivery is confirmed.
        info = {'request_id': r.get('requestId'), 'text': decision_text(r, now, wire=wire)}
        owner = next((views[k] for k, row in rows_by_key.items() if k in views and any(_matches(row, a, same_gateway) for a in _aliases(r))), None)
        if owner is not None and 'decision' not in owner:
            owner['decision'] = info
            # Suppress only the redundant answered-ask placeholder. Delivery is a
            # separate line, never a replacement for the owner's execution status.
            if owner['detail'] == 'blocked · answered':
                owner['detail'] = ''
        elif owner is None:
            own = obj(r.get('owner'))
            v = row_view({'id': r.get('requestId'), 'title': r.get('title'), 'gateway': own.get('gatewayId'), 'profile': own.get('profile')}, 'decision')
            v['key'] = 'decision:' + str(r.get('requestId'))
            v['decision'] = info
            sections['waiting'].append(v)
    for kind, rows in (('subagent', subagents if subagents is not None else bundle.get('subagents') or []),
                       ('process', processes if processes is not None else bundle.get('processes') or []),
                       ('machine', rentals if rentals is not None else bundle.get('rentals') or [])):
        for raw in rows:
            row = dict(raw)
            row['id'] = row.get('id') or row.get('subagent_id') or row.get('session_id')
            row['title'] = row.get('title') or row.get('goal') or row.get('command') or row.get('name') or row['id']
            v = row_view(row, kind)
            v['key'] = kind + ':' + v['key']
            if v['key'] in seen:
                continue
            seen.add(v['key'])
            runtime_rows_by_key[v['key']] = row
            ev = observation(row, now, kind, projector) if kind != 'machine' else {'state': 'running'}
            if kind == 'process' and row.get('work_id') and bundle.get('session') and row.get('gateway') and row.get('profile'):
                v['actions'].append({'kind': 'open_process', 'label': 'Open process',
                    'target': {'id': row['work_id'], 'session': bundle['session'],
                               'gateway': row['gateway'], 'profile': row['profile']}})
            v.update(evidence_state=ev.get('state'), detail='rented machine' if kind == 'machine' else ev.get('state', 'unknown').replace('_', ' ') + (f' ({ev["unknown_reason"].replace("_", " ")})' if ev.get('unknown_reason') else ''))
            sections['running' if ev.get('state') == 'running' else 'waiting'].append(v)
    outcome = obj(bundle.get('outcome_json') or bundle.get('outcome'))
    status = published_status(outcome)
    status_ident = obj(status.get('identity')) if status else {}
    extracted_failures = _failure_rows.extract(
        status, bundle, same_gateway,
        matches_status_identity=_ownership.matches_status_identity,
    )
    failed_cards = extracted_failures['cards']
    done_seen = set()
    surfaced_failed_cards = set()
    for row in sorted(bundle.get('done') or [], key=lambda r: number(r.get('completed_at')), reverse=True):
        if row.get('status') not in ('done', 'archived') or row.get('unfinished') or row.get('stale') or row.get('partial_source_unknown'):
            continue
        k = key(row)
        if k in done_seen or k in seen:
            continue
        done_seen.add(k)
        v = row_view(row)
        result = clean(row.get('result'))
        meta = done_meta(row)
        finished = seconds(row.get('completed_at'))
        done_age = (relative(finished, 'ago') if wire else ago(finished, now)) if finished > 0 else ''
        clipped = ''
        if meta:
            v['detail'] = ' · '.join(p for p in [done_age, meta['detail']] if p)
            v['details'] = [*meta['details'], *([result] if result else [])]
        else:
            clipped = result if len(result) <= 80 else result[:79].rstrip() + '…'
            v['detail'] = ' · '.join(p for p in [done_age, clipped] if p)
        if done_age:
            v['details'].insert(0, f'completed {pacific(finished)}')
        cid = str(row.get('id') or '')
        if cid in failed_cards and _ownership.matches_owner(row, status_ident, same_gateway):
            fstate = failed_cards[cid]
            v['reason'] = 'unsuccessful_outcome'
            v['completion_outcome'] = fstate
            # Put done_age last so wire=True relative-token stripping leaves no double separator.
            tail = meta['detail'] if meta else clipped
            v['detail'] = ' · '.join(p for p in [f'completed · {fstate}', tail, done_age] if p)
            v['details'].insert(0, f'Unresolved completion outcome: {fstate}')
            sections['stuck'].append(v)
            surfaced_failed_cards.add(cid)
        else:
            sections['done'].append(v)
        diagnostic_rows[k] = row
    _failure_rows.project_missing(
        extracted_failures,
        status=status,
        bundle=bundle,
        same_gateway=same_gateway,
        sections=sections,
        rows_by_key=rows_by_key,
        seen=seen,
        surfaced_cards=surfaced_failed_cards,
        owned_card=owned_card,
        matches_owner=_ownership.matches_owner,
        row_view=row_view,
        diagnostic_rows=diagnostic_rows,
        terminal=TERMINAL,
    )
    aged_keys = set()
    for section, views in sections.items():
        if section != 'needs_you':
            for view in views[:]:
                if view.get('kind') == 'overdue':
                    aged_keys.add(view['key'])  # the card carries its own overdue attention and wording
                    continue
                source_row = rows_by_key.get(view['key'], {})
                if triage_overdue(source_row, bundle, now):
                    view['attention'] = 'triage_overdue'
                    view['detail'] = (view.get('detail', '') + ' · overdue triage' if view.get('retained_disposition')
                                      else 'overdue triage · ' + view.get('detail', ''))
                    aged_keys.add(view['key'])
                    if section != 'stuck':
                        views.remove(view)
                        sections['stuck'].append(view)
    for views in sections.values():
        for view in views:
            source_row = rows_by_key.get(view['key'], {})
            if source_row.get('status') == 'triage':
                age = triage_label(source_row, bundle, now, wire=wire)
                view['detail'] = (view.get('detail', '') + ' · ' + age).strip(' ·')
                view['details'].append(age)
    groups = _hierarchy.project(sections, rows_by_key, bundle, key=key, row_view=row_view,
                                successors=lambda row: wait_parents(row, bundle),
                                terminal=TERMINAL, prefixes=dependency_prefixes)
    for group in groups:
        detail = obj(owned_card(group, bundle).get('detail'))
        card = {**obj(detail.get('task')), **({'events': detail['events']} if 'events' in detail else {}), **group}
        matches = [r for r in requests if any(_matches(card, a, same_gateway) for a in _aliases(r))]
        # Canonical retirement outranks a preserved board human_request, just as
        # for ordinary rows. Groups must never revive dismissed attention.
        if live_request(card) or (human_owned(card) and not matches):
            group.update(section='needs_you', detail='waiting on you to answer the current request')
        elif human_owned(card) and matches:
            state = matches[0].get('state') or 'dismissed'
            group.update(section='waiting', wait_kind='agent',
                         detail=f"request {state} · waiting on this chat's agent to continue")
        elif not card.get('stale') and wait_info(card, now, wire=wire).get('kind'):
            group.update(section='waiting', wait_kind=wait_info(card, now, wire=wire)['kind'],
                         detail=wait_info(card, now, wire=wire)['text'])
        elif agent_hold(card, bundle) and spend_escalation_overdue(card, bundle, now):
            group.update(section='stuck', reason='stalled',
                         detail='stalled: ' + spend_overdue_text(card, bundle, now, wire=wire))
        elif agent_hold(card, bundle):
            group.update(section='waiting', wait_kind='agent',
                         detail=agent_hold_text(card, bundle))
        if group.get('status') == 'triage':
            if group.get('section') != 'needs_you' and triage_overdue(card, bundle, now):
                group.update(section='stuck', attention='triage_overdue',
                             detail='overdue triage · ' + group.get('detail', ''))
                aged_keys.add(group['key'])
            age = triage_label(card, bundle, now, wire=wire)
            group['detail'] += ' · ' + age
            group['details'].append(age)
    # After all row/ask/group construction: no diagnostic can influence any
    # classifier, decision binding, action, wait palette or hierarchy.
    for view in [v for values in sections.values() for v in values] + groups:
        if view.get('kind') == 'card':
            source_row = diagnostic_rows.get(view['key'], view)
            _actionability.present(view, source_row, obj(obj(bundle.get('cards')).get(view['id'])),
                                   now=now, terminal=TERMINAL, serving=same_gateway,
                                   human_dependency=human_dependency_waits.get(view['key']))
    # Open session names the card's own chat; the chat this panel already shows (any compression ancestor) is not one.
    here = {str(s) for s in [bundle.get('session'), *(bundle.get('lineage') or [])] if s}
    for view in [v for values in sections.values() for v in values] + groups:
        view['actions'] = [a for a in view.get('actions') or [] if not (a.get('kind') == 'open_session' and str(obj(a.get('target')).get('session')) in here)]
    # Additive waiting-row presentation only, after every classifier and hierarchy pass.
    # Include non-card fallbacks and shared waiting groups; never alter their custody/palette.
    # Running rows carry the same facts for a later client-side last-known demotion.
    for view in sections['waiting'] + sections['running'] + [g for g in groups if g.get('section') == 'waiting']:
        source_row = rows_by_key.get(view['key'])
        if source_row is None and view['key'] in runtime_rows_by_key:
            source_row = {**runtime_rows_by_key[view['key']], **view}
        if source_row is None:
            detail = obj(owned_card(view, bundle).get('detail')) if view.get('kind') == 'blocker' else {}
            source_row = {**obj(detail.get('task')), **view}
        view['blocker'], view['waiting_since'] = waiting_blocker(source_row, view, bundle, now, wire=wire, requests=requests)
    sections['needs_you'].extend(_control_asks.project(
        status, bundle, requests, now=now,
        matches_status_identity=_ownership.matches_status_identity,
    ))
    counts = {s: len(sections[s]) for s in SECTIONS}
    pips = [pip for s in SECTIONS for pip in section_pips(s, sections[s])]
    # Every waiting row waits on CI or a deploy: the header dot paints light blue (live authority only).
    delivery = counts['waiting'] > 0 and all(v.get('wait_kind') for v in sections['waiting'])
    wait_kind = 'agent' if any(v.get('wait_kind') == 'agent' for v in sections['waiting']) else next((v.get('wait_kind') for v in sections['waiting']), None)
    # Presentation fallback only: legacy outcome.kind is never a status envelope.
    # An unavailable outcome does not make otherwise readable panel rows unknown.
    row_errors = [e for e in bundle.get('input_errors') or [] if e != 'session outcome unavailable']
    derived = ('unknown' if row_errors else
               'needs-you' if counts['needs_you'] else
               'stuck' if counts['stuck'] else
               'running' if counts['running'] else
               'waiting' if counts['waiting'] or counts['ready'] else 'idle')
    state = status['kind'] if status else derived
    label = header_label(state, status)
    source = 'canonical' if status else 'derived'
    header = {'state': state, 'status': status, 'source': source, 'label': label, 'counts': counts, 'pips': pips}
    if aged_keys:
        header['attention'] = 'triage_overdue'
        header['label'] = 'overdue triage · ' + label
    if delivery and state == 'waiting' and not (counts['needs_you'] or counts['stuck'] or counts['running']):
        header['wait_kind'] = wait_kind
        # Every waiting row waits on running/review card work: say so, not a bare "waiting".
        if all(v.get('wait_kind') == 'card' for v in sections['waiting']) and header['label'] == 'waiting':
            header['label'] = 'waiting on card'
    result = {'version': 1, 'header': header, 'sections': sections,
              'groups': groups, 'diagnostics': list(bundle.get('input_errors') or [])}
    if wire:
        result = _relative.encode(result)
    result['revision'] = hashlib.sha256(json.dumps(result, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
    return result
