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
_health_momentum = _load_panel_part('_panel_health_momentum', 'health_momentum.py')

SECTIONS = _health_momentum.SECTIONS
number = _health_momentum.number
seconds = _health_momentum.seconds
parse_epoch = _health_momentum.parse_epoch
_epoch = _health_momentum.parse_epoch
_first_epoch = _health_momentum.first_epoch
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


# Timestamp / numeric helpers (`number`, `seconds`, `parse_epoch`, `_epoch`, `_first_epoch`) live in `health_momentum.py`.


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


# Run the closed glyph-range scan in the regex engine rather than a Python
# generator for every character/range. Long completion receipts are common in
# panel bundles; the nested scan otherwise monopolizes their reducer threads.
_EMOJI_PATTERN = re.compile('[' + ''.join(
    re.escape(chr(lo)) + ('-' + re.escape(chr(hi)) if lo != hi else '')
    for lo, hi in _EMOJI_RANGES
) + ']')


def clean(value):
    """Display text without emoji glyphs the fonts cannot draw, whitespace collapsed."""
    return flat(_EMOJI_PATTERN.sub('', text(value)))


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
            'detail': '', 'details': [], 'actions': actions,
            **({'lane': row['lane']} if isinstance(row.get('lane'), str) and row['lane'] else {}),
            **({'unacked_directive_count': row['unacked_directive_count']}
               if type(row.get('unacked_directive_count')) is int and row['unacked_directive_count'] >= 0 else {})}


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


