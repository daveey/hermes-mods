"""PanelModel v1 reduction over detached input snapshots."""
from __future__ import annotations

from _panel_model_asks import (
    ask,
    overdue_card,
    overdue_request,
)
from _panel_model_attention import (
    _cp_panel_bucket,
    agent_hold,
    agent_hold_text,
    human_owned,
    retained_disposition,
    spend_escalation_overdue,
    spend_overdue_text,
    triage_label,
    triage_overdue,
)
from _panel_model_blockers import (
    stuck_waiting_roots,
    waiting_blocker,
)
from _panel_model_cards import (
    _aliases,
    _matches,
    _parked,
    owned_card,
    wait_leaf,
    wait_parents,
    wait_reason,
    wait_target,
)
from _panel_model_common import (
    ACTIVE,
    DELIVERY_KINDS,
    HISTORICAL_DELIVERY_S,
    PRODUCER_GAPS,
    SECTIONS,
    STUCK_S,
    TERMINAL,
    _actionability,
    _control_asks,
    _failure_rows,
    _hierarchy,
    _ownership,
    _relative,
    ago,
    clean,
    done_meta,
    failures_text,
    flat,
    hashlib,
    json,
    key,
    number,
    obj,
    observation,
    pacific,
    published_status,
    re,
    relative,
    row_view,
    run_meta,
    seconds,
    serving_row,
    short_dur,
    target,
    text,
)
from _panel_model_diagnostics import (
    _ready,
    _stamp_ready,
    decision_text,
    diagnostic,
    header_label,
    recorded,
    route_model,
)
from _panel_model_waits import (
    WAIT_MAX,
    _drop_park,
    _withdraw_wait,
    clock_line,
    section_pips,
    wait_info,
)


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
        cp_bucket = _cp_panel_bucket(row)
        if cp_bucket in ('done', 'terminal'):
            continue
        if state in TERMINAL and cp_bucket not in ('stuck', 'failed_done') and not (row.get('stale') or row.get('partial_source_unknown')):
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
        if look == 'stalled':
            v.update(reason='stalled', detail=f'stalled: {on or "agent-owned wait over 2 h"}')
            sections['stuck'].append(v); continue
        if cp_bucket in ('stuck', 'failed_done'):
            if cp_bucket == 'failed_done' or state == 'done':
                fstate = text(row.get('completion_outcome')) or 'failed'
                v.update(reason='unsuccessful_outcome', completion_outcome=fstate, detail=f'completed · {fstate}')
                v['details'].insert(0, f'Unresolved completion outcome: {fstate}')
            else:
                v.update(
                    reason=v.get('reason') or text(row.get('block_kind')) or 'stuck',
                    detail=on or text(row.get('last_error')) or _parked(row, on),
                )
            sections['stuck'].append(v); continue
        upstream = obj(row.get('blocked_upstream'))
        if upstream:
            contained = obj(upstream.get('contained'))
            v['details'].append(f'Parent card: {upstream.get("id")} ({upstream.get("status") or "status unknown"})')
            if contained:
                v['details'].append(f'Release by card: {obj(contained.get("authority")).get("id") or "unknown"}')
            v['detail'] = on or ('waiting on contained parent card' if contained else 'waiting on blocked parent card')
            sections['waiting'].append(v); continue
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
        if cp_bucket == 'running':
            if state == 'running' and progress and now - progress >= STUCK_S:
                v.update(reason='no-progress', last_at=progress, detail=f'running, no progress since {pacific(progress)} ({relative(progress, "ago") if wire else ago(progress, now)})' + (f' · last event: {row["activity_kind"]}' if row.get('activity_kind') else '') + (f' · {failures_text(row)}' if failures_text(row) else ''))
                sections['stuck'].append(v)
            else:
                v.update(run_meta(row, state or 'running', progress, now, wire=wire))
                sections['running'].append(v)
            continue
        if cp_bucket == 'ready':
            v.update(detail=_ready(row, detail, now, wire=wire), queued=(state == 'todo'))
            sections['ready'].append(_stamp_ready(v, row, bundle, now)); continue
        if cp_bucket == 'waiting':
            queued = state == 'todo' and not on and not obj(row.get('upstream')).get('id')
            if state == 'ready' or queued:
                v.update(detail=_ready(row, detail, now, wire=wire) if state == 'ready' else 'not started', queued=queued)
                sections['ready'].append(_stamp_ready(v, row, bundle, now))
            else:
                v['detail'] = on or _parked(row, on)
                sections['waiting'].append(v)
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
        if row.get('source') == 'local-board' or row.get('status') not in ('done', 'archived') or row.get('unfinished') or row.get('stale') or row.get('partial_source_unknown'):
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
        done_bucket = _cp_panel_bucket(row)
        if (cid in failed_cards and _ownership.matches_owner(row, status_ident, same_gateway)) or done_bucket in ('stuck', 'failed_done'):
            fstate = failed_cards.get(cid) or text(row.get('completion_outcome')) or 'failed'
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
    waiting_views = {id(v) for v in sections['waiting']}
    stuck_roots = stuck_waiting_roots(list(rows_by_key.values()), bundle)
    for view in sections['waiting'] + sections['running'] + [g for g in groups if g.get('section') == 'waiting']:
        source_row = rows_by_key.get(view['key'])
        if source_row is None and view['key'] in runtime_rows_by_key:
            source_row = {**runtime_rows_by_key[view['key']], **view}
        if source_row is None:
            detail = obj(owned_card(view, bundle).get('detail')) if view.get('kind') == 'blocker' else {}
            source_row = {**obj(detail.get('task')), **view}
        view['blocker'], view['waiting_since'] = waiting_blocker(source_row, view, bundle, now, wire=wire, requests=requests)
        if id(view) in waiting_views or view.get('section') == 'waiting':
            if isinstance(source_row.get('effectively_deferred'), bool):
                view['effectively_deferred'] = source_row['effectively_deferred']
            if isinstance(source_row.get('transitively_stuck'), bool):
                view['transitively_stuck'] = source_row['transitively_stuck']
            if source_row.get('transitively_stuck') is True:
                view['stuck_roots'] = stuck_roots.get(view['key'], [])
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
