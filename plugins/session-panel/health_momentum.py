"""Structural health, loop, momentum, wait-summary, and strict epoch parsing for Session Panel."""
from __future__ import annotations

from datetime import datetime
import math


SECTIONS = ('needs_you', 'stuck', 'running', 'waiting', 'ready', 'done')

_HEALTH_SKIP_EVENTS = frozenset({'heartbeat', 'run_route', 'model_tier', 'lease_renewed'})
_HEALTH_FAIL_EVENTS = frozenset({'failed', 'run_failed', 'error', 'run_error', 'timed_out', 'timeout'})
_HEALTH_WARN_EVENTS = frozenset({'blocked', 'triage', 'spend_budget_triaged', 'decision_retained', 'decision_requested'})
_HEALTH_START_EVENTS = frozenset({'claimed', 'run_started', 'started'})

_WAIT_SUMMARY_ORDER = {'DEPLOY': 0, 'PR': 1, 'CI': 2, 'READY': 3, 'TIMER': 4, 'AGENT': 5, 'CARD': 6, 'UNKNOWN': 7}


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ''


def _obj(value) -> dict:
    return value if isinstance(value, dict) else {}


def _default_clean(value) -> str:
    return ' '.join(str(value).split()) if isinstance(value, str) else ''


def _normalize_epoch(n: float) -> float | None:
    if not math.isfinite(n) or n <= 0:
        return None
    return n / 1000 if n > 1e11 else n


def number(value):
    """Parse finite int/float/numeric string, rejecting bool, NaN, and inf."""
    if isinstance(value, bool) or value is None:
        return 0
    try:
        n = float(value)
    except (ValueError, TypeError):
        return 0
    return n if math.isfinite(n) else 0


def parse_epoch(value) -> float | None:
    """Return finite positive Unix seconds (normalizing ms > 1e11) from numbers or ISO 8601 strings."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return _normalize_epoch(float(value))
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            return _normalize_epoch(float(s))
        except ValueError:
            try:
                return _normalize_epoch(datetime.fromisoformat(s.replace('Z', '+00:00')).timestamp())
            except ValueError:
                return None
    return None


def seconds(value) -> float | int:
    """Return finite positive Unix seconds (normalizing ms and ISO 8601), or 0."""
    ts = parse_epoch(value)
    return ts if ts is not None else 0


def first_epoch(*values) -> float | int:
    """Return the first valid finite positive epoch (in seconds) from numeric or ISO 8601 values, else 0."""
    for value in values:
        ts = parse_epoch(value)
        if ts is not None:
            return ts
    return 0


def _short_phrase(value, limit=42, *, clean_fn=_default_clean):
    s = clean_fn(value)
    if not s:
        return ''
    return s if len(s) <= limit else s[:limit - 1].rstrip() + '…'


def event_summary(event, *, clean_fn=_default_clean):
    kind = _text(event.get('kind')).lower()
    payload = _obj(event.get('payload'))
    detail = clean_fn(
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


def row_health(row, view, bundle, section, *, card_events_fn, clean_fn=_default_clean):
    """Additive structural health, loop, attempt and recent-event projection.
    Reads only already-hydrated row fields and clipped card events; never alters
    classification, custody, palette or hierarchy."""
    events = [e for e in card_events_fn(row, bundle) if isinstance(e, dict)]
    attempts = []
    fail_events = 0
    start_events = 0
    ci_cycles = 0
    blocker = _obj(view.get('blocker'))
    is_ci_or_deploy = (
        view.get('wait_kind') in ('ci', 'deploy')
        or blocker.get('kind') in ('CI', 'PR', 'DEPLOY')
    )
    recent = []
    for ev in events:
        kind = _text(ev.get('kind')).lower()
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
            'summary': event_summary(ev, clean_fn=clean_fn),
        })
    failed_runs = max(int(number(row.get('failed_runs'))), fail_events)
    run_stats = _obj(row.get('run_stats'))
    run_count = max(int(number(run_stats.get('runs'))), start_events, failed_runs)
    if not attempts and failed_runs > 0:
        attempts = ['fail'] * min(6, failed_runs)
        if section == 'waiting':
            attempts.append('wait')
        elif section == 'running':
            attempts.append('ok')
    attempts = attempts[-8:]
    recent_events = list(reversed(recent[-3:]))
    blocker_status = _obj(blocker.get('status'))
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


def dependency_progress_timestamps(v, rows_by_key, bundle, *, owned_card_fn):
    """Collect real execution/escalation timestamps from a waiting card's upstream CARD dependency."""
    b = _obj(v.get('blocker'))
    if b.get('kind') != 'CARD':
        return []
    card_ref = _obj(_obj(b.get('target')).get('card'))
    dep_id = card_ref.get('id')
    if not dep_id:
        return []
    rec = owned_card_fn(
        {
            'id': dep_id,
            'gateway': card_ref.get('gateway'),
            'board': card_ref.get('board'),
            'profile': card_ref.get('profile'),
        },
        bundle,
    )
    detail = _obj(rec.get('detail'))
    task = _obj(detail.get('task'))
    if not task:
        return []
    out = []
    if task.get('status') == 'running':
        ts = first_epoch(task.get('activity_at'), task.get('current_run_started_at'), task.get('updated_at'))
        if ts > 0:
            out.append(ts)
    elif task.get('status') == 'blocked' and (
        task.get('red') is True or task.get('block_kind') in ('human', 'needs_input')
    ):
        ts = first_epoch(task.get('blocked_at'), task.get('updated_at'))
        if ts > 0:
            out.append(ts)
    ts_done = first_epoch(task.get('completed_at'))
    if ts_done > 0:
        out.append(ts_done)
    for run in detail.get('runs') or []:
        if isinstance(run, dict):
            ts_run = first_epoch(run.get('ended_at'), run.get('started_at'))
            if ts_run > 0:
                out.append(ts_run)
    return out


def session_momentum(sections, rows_by_key, bundle, row_health_map=None, *, owned_card_fn):
    """Additive session-level progress & health summary for the panel header."""
    done_count = len(sections['done'])
    open_sections = ('needs_you', 'stuck', 'running', 'waiting', 'ready')
    open_rows = [v for s in open_sections for v in sections[s]]
    open_count = len(open_rows)
    hmap = row_health_map or {}
    looping = sum(1 for v in open_rows if _obj(hmap.get(v['key']) or v.get('health')).get('state') == 'looping')
    stalled = sum(1 for v in open_rows if _obj(hmap.get(v['key']) or v.get('health')).get('state') in ('quiet', 'unknown', 'stuck'))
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
        timestamps.extend(dependency_progress_timestamps(v, rows_by_key, bundle, owned_card_fn=owned_card_fn))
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


def session_wait_summary(sections, rows_by_key, ref_now=None, *, clean_fn=_default_clean):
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
        short_title = _short_phrase(v.get('title'), 38, clean_fn=clean_fn)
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
        b = _obj(v.get('blocker'))
        then = _obj(b.get('then'))
        if b.get('kind') == 'CARD' and then.get('kind'):
            kind = str(then.get('kind')).upper()
            target_label = clean_fn(then.get('label'))
            target = {}
            status = _obj(then.get('status'))
        else:
            kind = str(b.get('kind') or 'UNKNOWN').upper()
            target = _obj(b.get('target'))
            target_label = clean_fn(target.get('label'))
            status = _obj(b.get('status'))
        pr_num = target.get('number')
        if kind == 'DEPLOY':
            base = _short_phrase(target_label, 32, clean_fn=clean_fn) or 'hub'
            phrase = base if 'deploy' in base.lower() else f'{base} deploy'
        elif kind == 'PR':
            phrase = f'PR #{pr_num}' if pr_num else (_short_phrase(target_label, 36, clean_fn=clean_fn) or 'PR')
        elif kind == 'CI':
            if pr_num:
                phrase = f'CI · PR #{pr_num}'
            elif short_title:
                phrase = f'CI · {short_title}'
            else:
                phrase = _short_phrase(target_label, 36, clean_fn=clean_fn) or 'CI'
        elif kind == 'TIMER':
            phrase = short_title or _short_phrase(target_label, 36, clean_fn=clean_fn) or 'timer'
        elif kind == 'AGENT':
            phrase = _short_phrase(v.get('wait_next_actor') or target_label, 38, clean_fn=clean_fn) or 'agent decision'
        elif kind == 'CARD':
            phrase = _short_phrase(target_label or short_title, 38, clean_fn=clean_fn) or 'upstream card'
        else:
            phrase = short_title or _short_phrase(target_label, 38, clean_fn=clean_fn) or 'external wait'
        eta_at, eta_exact = None, False
        # Never resurrect withdrawn/last_known ETAs when source evidence is stale or expired.
        if not b.get('last_known'):
            if kind == 'TIMER':
                deadline = seconds(status.get('since'))
                if deadline > 0:
                    eta_at, eta_exact = deadline, True
            else:
                weta = _obj(v.get('wait_eta'))
                src_wait = _obj(rows_by_key.get(v.get('key'), {}).get('wait'))
                ws_eta = seconds(weta.get('waited_since')) or seconds(v.get('waiting_since')) or seconds(src_wait.get('waited_since'))
                exp_s = number(weta.get('expected_s')) or number(src_wait.get('expected_s'))
                if ws_eta > 0 and exp_s > 0:
                    eta_at, eta_exact = ws_eta + exp_s, False
        ws = seconds(v.get('waiting_since'))
        waiting_since = ws if ws > 0 else None
        base_clock = ref_now if (ref_now is not None and ref_now > 0) else waiting_since
        src = rows_by_key.get(v.get('key'), {})
        deferred = bool(
            v.get('is_deferred')
            or v.get('effectively_deferred')
            or src.get('is_deferred')
            or src.get('effectively_deferred')
        ) or (
            kind == 'TIMER' and eta_at is not None and base_clock is not None and (eta_at - base_clock) > 48 * 3600
        )
        raw_url = _text(b.get('url'))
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


def panel_health(bundle, reduced, *, card_key_fn, card_events_fn, owned_card_fn, clean_fn=_default_clean):
    """Compute additive sidecar health & momentum from a bundle and its reduced PanelModel v1.
    Kept outside PanelModel v1's frozen wire shape so shadow/golden parity is untouched."""
    bundle = _obj(bundle)
    sections = _obj(_obj(reduced).get('sections'))
    rows_by_key = {}
    for row in bundle.get('tasks') or []:
        if isinstance(row, dict) and row.get('id'):
            r = dict(row)
            r.setdefault('gateway', bundle.get('gateway') if not r.get('remote') and r.get('source') != 'replica' else None)
            r.setdefault('profile', bundle.get('profile'))
            r.setdefault('board', 'default')
            rows_by_key[card_key_fn(r)] = r
    health_by_key = {}
    for sec in ('needs_you', 'stuck', 'running', 'waiting', 'ready'):
        for view in sections.get(sec) or []:
            if not isinstance(view, dict) or not view.get('key'):
                continue
            src = rows_by_key.get(view['key']) or view
            health_by_key[view['key']] = row_health(
                src,
                view,
                bundle,
                sec,
                card_events_fn=card_events_fn,
                clean_fn=clean_fn,
            )
    norm_sections = {s: list(sections.get(s) or []) for s in SECTIONS}
    ref_now = seconds(bundle.get('computed_at')) or seconds(_obj(_obj(reduced).get('freshness')).get('computed_at')) or None
    return {
        'rows': health_by_key,
        'momentum': session_momentum(norm_sections, rows_by_key, bundle, health_by_key, owned_card_fn=owned_card_fn),
        'wait_summary': session_wait_summary(norm_sections, rows_by_key, ref_now=ref_now, clean_fn=clean_fn),
    }
