"""Private current-CP read boundary for repair rules; never a mutation or SQLite fallback.

Protocol pinned by CP routes/cards.py: paged GET /v1/cards; exact GET /v1/cards/{id}
returns actionability_fence_version=1, complete runs, events and dependencies.
Callers must supply verified local owning-session identities, not a gateway guess.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Callable
from datetime import datetime
import math
import json
import time
from types import MappingProxyType
from collections.abc import Mapping
from urllib.parse import quote


class SourceUnavailable(RuntimeError):
    pass


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(v) for v in value)
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    raise SourceUnavailable('non-JSON or non-finite evidence')


def _timestamp(value):
    if not isinstance(value, str):
        raise SourceUnavailable('missing timestamp')
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            raise ValueError('unqualified timestamp')
        return dt.timestamp()
    except ValueError as exc:
        raise SourceUnavailable('malformed timestamp') from exc


@dataclass(frozen=True)
class CanonicalCardEvidence:
    card: Mapping
    holds: tuple
    waits: tuple
    budget: Mapping
    circuit_breaker: Mapping
    unmet_dependencies: int
    owning_session_id: str
    observed_at: float
    runs: tuple = ()
    events: tuple = ()
    dependencies: tuple = ()
    histories_complete: bool = False
    comments: tuple = ()

    def refusal(self, now: float, *, ttl_s: float = 30.0):
        """Read-side refusal only. None is not a mutation permit or wake receipt."""
        if not math.isfinite(now) or not 0 <= now - self.observed_at <= ttl_s:
            return 'source_stale'
        if not self.histories_complete:
            return 'history_unavailable'
        if self.holds:
            return 'held'
        if self.budget['exceeded']:
            return 'budget'
        if self.circuit_breaker['tripped']:
            return 'circuit_breaker'
        if self.unmet_dependencies:
            return 'dependency'
        if self.card.get('admission_hold'):
            return 'admission_hold'
        # Unknown metadata may carry legacy spend/stop/no-followup constraints.
        # No comment/status heuristic may explain it away as permission.
        if any(k != 'aurora_native' for k in self.card['metadata']):
            return 'metadata_uninterpreted'
        if self.card.get('blocking_question') or self.card.get('blocking_choices'):
            return 'decision'
        if self.card.get('current_run_id') or self.card.get('lease_owner'):
            return 'execution_owned'
        return None


class CanonicalSources:
    """One bounded acquisition scope over the authenticated core CP client.

    No caller receives a writable CP facade, raw connection or SQL executor.
    Failures remain unavailable; partial inventory is never a complete scan.
    """
    def __init__(self, owning_sessions=None, *, client=None, clock=time.time,
                 max_cards=1000, max_pages=4, detail_budget=20, owner_verifier=None,
                 owner_check_budget=256, acquisition_s=15.0, monotonic: Callable[[], float]=time.monotonic):
        # Cooperative elapsed bound: a repository/HTTP read already in flight
        # cannot be cancelled here. Check both sides and never publish its late
        # result or begin another read after expiry. Core owns transport waits.
        for name, value in (('max_cards', max_cards), ('max_pages', max_pages),
                            ('detail_budget', detail_budget), ('owner_check_budget', owner_check_budget)):
            if type(value) is not int or value < 0:
                raise SourceUnavailable('invalid ' + name)
        if (isinstance(acquisition_s, bool) or not isinstance(acquisition_s, (int, float))
                or not math.isfinite(acquisition_s) or acquisition_s <= 0 or not callable(monotonic)):
            raise SourceUnavailable('invalid acquisition deadline')
        self._monotonic = monotonic
        self._started = float(monotonic())
        self._acquisition_s = acquisition_s
        self._owner_check_budget = owner_check_budget
        self._owner_checks = 0
        if owner_verifier is not None:
            if owning_sessions is not None or not callable(owner_verifier):
                raise SourceUnavailable('exactly one owning-session scope required')
            owning_sessions = ()
        elif (not isinstance(owning_sessions, (set, frozenset, tuple, list)) or not owning_sessions
                or any(not isinstance(s, str) or not s for s in owning_sessions)):
            raise SourceUnavailable('verified owning-session scope required')
        self._owner_verifier = owner_verifier
        if client is None:
            from hermes_cli.control_plane import ControlPlaneClient, configured_url, configured_token
            from hermes_cli.config import load_config_readonly
            config = load_config_readonly()
            client = ControlPlaneClient(configured_url(config), token=configured_token(config), timeout=5)
        self._client = client
        self._owners = frozenset(owning_sessions)
        self._clock = clock
        self._max_cards = max_cards
        self._max_pages = max_pages
        self._detail_budget = detail_budget
        self._details = 0
        self._rows = {}
        self._closed = False
        self.complete = False
        self.errors = []

    def close(self):
        self._closed = True
        self._rows.clear()
        self.complete = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _check_elapsed(self):
        elapsed = float(self._monotonic()) - self._started
        if not math.isfinite(elapsed) or not 0 <= elapsed < self._acquisition_s:
            self.complete = False
            self._rows.clear()
            raise SourceUnavailable('acquisition elapsed budget exhausted')

    def _get(self, path, query=None):
        if self._closed:
            raise SourceUnavailable('source scope closed')
        self._check_elapsed()
        try:
            result = self._client.request('GET', path, query=query)
        except Exception as exc:
            raise SourceUnavailable('canonical CP GET unavailable') from exc
        self._check_elapsed()
        return result

    def _in_scope(self, owner):
        if not isinstance(owner, str) or not owner:
            return False
        if self._owner_verifier is None:
            return owner in self._owners
        self._check_elapsed()
        if self._owner_checks >= self._owner_check_budget:
            self.complete = False
            self._rows.clear()
            raise SourceUnavailable('owning-session read budget exhausted')
        self._owner_checks += 1
        try:
            result = self._owner_verifier(owner)
        except Exception as exc:
            raise SourceUnavailable('owning-session custody unavailable') from exc
        self._check_elapsed()
        if type(result) is not bool:
            raise SourceUnavailable('unqualified owning-session custody')
        return result

    def _evidence(self, row, *, detail=None):
        required = ('id', 'status', 'version', 'owning_session_id', 'holds', 'waits',
                    'budget', 'circuit_breaker', 'unmet_dependencies', 'metadata',
                    'current_run_id', 'lease_owner', 'updated_at', 'block_kind',
                    'blocking_question', 'blocking_choices', 'idempotency_key', 'title',
                    'lease_expires_at')
        if not isinstance(row, dict) or any(k not in row for k in required):
            raise SourceUnavailable('incomplete canonical card projection')
        if (not isinstance(row['id'], str) or not row['id'] or
                not isinstance(row['status'], str) or type(row['version']) is not int or
                row['version'] < 0 or not isinstance(row['owning_session_id'], str) or
                not self._in_scope(row['owning_session_id'])):
            raise SourceUnavailable('malformed or foreign-scope card')
        if row['status'] == 'blocked' and row['block_kind'] is None:
            # The current canonical projection never emits this: raw NULL is
            # projected as dependency (unmet > 0) or human. Accepting it would
            # invent an unowned state, losing the real human-custody fallback.
            raise SourceUnavailable('unqualified blocked-card custody projection')
        if row['status'] not in {'triage', 'todo', 'scheduled', 'ready', 'running', 'blocked', 'review', 'done', 'archived', 'cancelled'}:
            raise SourceUnavailable('unknown canonical status')
        if not isinstance(row['blocking_choices'], list):
            raise SourceUnavailable('unknown decision coverage')
        for key in ('block_kind', 'blocking_question', 'idempotency_key', 'current_run_id', 'lease_owner', 'title'):
            if row[key] is not None and not isinstance(row[key], str):
                raise SourceUnavailable('malformed ' + key)
        if row['lease_expires_at'] is not None:
            _timestamp(row['lease_expires_at'])
        if type(row['unmet_dependencies']) is not int or row['unmet_dependencies'] < 0:
            raise SourceUnavailable('unknown dependency coverage')
        for key in ('holds', 'waits'):
            if not isinstance(row[key], list) or any(not isinstance(x, dict) for x in row[key]):
                raise SourceUnavailable('malformed ' + key)
        for key, flag in (('budget', 'exceeded'), ('circuit_breaker', 'tripped')):
            if not isinstance(row[key], dict) or type(row[key].get(flag)) is not bool:
                raise SourceUnavailable('unknown ' + key)
        if not isinstance(row['metadata'], dict):
            raise SourceUnavailable('malformed authority metadata')
        observed = self._clock()
        if not math.isfinite(observed) or _timestamp(row['updated_at']) > observed:
            raise SourceUnavailable('future or unknown observation')
        histories = detail is not None
        if histories:
            if detail.get('actionability_fence_version') != 1 or detail.get('runs_complete') is not True:
                raise SourceUnavailable('unqualified history completeness')
            for key in ('runs', 'events', 'dependencies', 'comments'):
                if not isinstance(detail.get(key), list):
                    raise SourceUnavailable('missing ' + key + ' history')
            if any(not isinstance(x, dict) for x in detail['runs'] + detail['events']):
                raise SourceUnavailable('malformed history row')
            if (any(not isinstance(x, str) or not x for x in detail['dependencies'])
                    or len(set(detail['dependencies'])) != len(detail['dependencies'])):
                raise SourceUnavailable('malformed or duplicate dependency identity')
            # Qualify histories at acquisition, BEFORE any rule/authority refusal.
            # A later bad history must invalidate earlier candidates too, even
            # if that later card is held or irrelevant to the selected rule.
            # get_card orders events by id ASC; run chronology is per run (its
            # producer orders starts DESC, not timestamps across both lists).
            last_event = 0
            for event in detail['events']:
                if (type(event.get('id')) is not int or event['id'] <= last_event
                        or not isinstance(event.get('kind'), str) or not event['kind']
                        or not isinstance(event.get('payload'), dict)):
                    raise SourceUnavailable('malformed or unordered event history')
                if _timestamp(event.get('created_at')) > observed:
                    raise SourceUnavailable('future event history')
                last_event = event['id']
            run_ids = set()
            for run in detail['runs']:
                rid = run.get('id')
                status = run.get('status')
                if (not isinstance(rid, str) or not rid or rid in run_ids
                        or not isinstance(status, str) or not status):
                    raise SourceUnavailable('malformed or duplicate run history')
                run_ids.add(rid)
                start = _timestamp(run.get('started_at'))
                if start > observed:
                    raise SourceUnavailable('future run history')
                end = run.get('ended_at')
                if end is None:
                    if status != 'running':
                        raise SourceUnavailable('unterminated non-running run')
                else:
                    ended = _timestamp(end)
                    if not start <= ended <= observed:
                        raise SourceUnavailable('invalid run end chronology')
                beat = _timestamp(run.get('last_heartbeat_at'))
                expiry = _timestamp(run.get('lease_expires_at'))
                if not start <= beat <= observed:
                    raise SourceUnavailable('invalid run heartbeat chronology')
                if expiry < start:
                    raise SourceUnavailable('invalid run lease chronology')
            # get_card selects the complete comment history separately from
            # card_events. A missing list is NOT a proof of board silence.
            # Validate here so failure invalidates the entire acquisition, not
            # just whichever later rule happens to read a malformed comment.
            last_id = 0
            for comment in detail['comments']:
                if (not isinstance(comment, dict) or type(comment.get('id')) is not int
                        or comment['id'] <= last_id
                        or any(not isinstance(comment.get(k), str) for k in ('author', 'author_kind', 'body'))):
                    raise SourceUnavailable('malformed or unordered comment history')
                if _timestamp(comment.get('created_at')) > observed:
                    raise SourceUnavailable('future comment history')
                last_id = comment['id']
        frozen = _freeze(row)
        return CanonicalCardEvidence(frozen, frozen['holds'], frozen['waits'],
            frozen['budget'], frozen['circuit_breaker'], row['unmet_dependencies'],
            row['owning_session_id'], observed,
            _freeze(detail['runs']) if histories else (),
            _freeze(detail['events']) if histories else (),
            _freeze(detail['dependencies']) if histories else (), histories,
            _freeze(detail['comments']) if histories else ())

    def load(self):
        self.complete = False
        self._rows.clear()
        try:
            offset = 0
            seen = set()
            for _ in range(self._max_pages):
                page = self._get('/v1/cards', {'include_terminal': 'true', 'limit': 500, 'offset': offset})
                if (not isinstance(page, dict) or not isinstance(page.get('cards'), list)
                        or type(page.get('has_more')) is not bool):
                    raise SourceUnavailable('unqualified inventory completeness')
                rows = page['cards']
                if len(rows) > 500 or (page['has_more'] and not rows):
                    raise SourceUnavailable('invalid inventory page')
                for row in rows:
                    self._check_elapsed()
                    if not isinstance(row, dict) or not isinstance(row.get('id'), str) or not row['id']:
                        raise SourceUnavailable('malformed inventory identity')
                    if row['id'] in seen:
                        raise SourceUnavailable('inventory changed or duplicate card')
                    seen.add(row['id'])
                    if len(seen) > self._max_cards:
                        raise SourceUnavailable('inventory capture bound exceeded')
                    owner = row.get('owning_session_id')
                    if owner is not None and not isinstance(owner, str):
                        raise SourceUnavailable('malformed owning-session identity')
                    if self._in_scope(owner):
                        self._rows[row['id']] = self._evidence(row)
                offset += len(rows)
                if not page['has_more']:
                    self._check_elapsed()
                    self.complete = True
                    return tuple(self._rows.values())
            raise SourceUnavailable('inventory page budget exhausted')
        except SourceUnavailable as exc:
            self._rows.clear()
            self.errors.append({'where': 'canonical inventory', 'error': str(exc)})
            return ()

    def detail(self, card_id):
        try:
            if not self.complete or card_id not in self._rows:
                raise SourceUnavailable('card outside complete owning-session inventory')
            if self._details >= self._detail_budget:
                raise SourceUnavailable('history read budget exhausted')
            self._details += 1
            detail = self._get('/v1/cards/' + quote(card_id, safe=''))
            if not isinstance(detail, dict) or not isinstance(detail.get('card'), dict):
                raise SourceUnavailable('missing exact-card detail')
            prior = self._rows[card_id]
            if _freeze(detail['card']) != prior.card:
                raise SourceUnavailable('card/hold/owner changed between inventory and history')
            result = self._evidence(detail['card'], detail=detail)
            self._check_elapsed()
            return result
        except SourceUnavailable as exc:
            self.errors.append({'where': 'canonical detail ' + str(card_id), 'error': str(exc)})
            return None


@contextmanager
def open_canonical_sources(target=None, *, client=None, clock=time.time, **bounds):
    """Profile-scoped GET source using exact, current owning-session reads.

    Session listings are not an identity inventory: compression/reset projections
    can hide earlier segments. Verify each bounded CP owner ID directly instead.
    Keep the public reader context alive through both inventory and detail reads;
    never open an explicit SQLite filename (which overrides provider selection).
    These observations confer no mutation permit and are re-read for detail.
    """
    from persistence_assembly import open_persistence_reader, store_location
    if target is None:
        from hermes_constants import get_hermes_home
        target = Path(get_hermes_home())
    elif isinstance(target, Path) and (target.name == 'state.db' or target.is_file()):
        raise SourceUnavailable('profile home required, not a SQLite file')
    with open_persistence_reader(target) as reader:
        # Aurora's owns_session is profile-only, not gateway-local. A shared
        # 'default' profile cannot prove which gateway owns an arbitrary CP ID.
        # Never force a local SQLite fallback to manufacture that proof.
        if store_location(reader.scope) is None:
            raise SourceUnavailable('gateway-local custody unavailable from shared profile store')
        # Eagerly establish read-only availability even for an empty CP inventory.
        # An unopenable profile is not a successful scan of zero local cards.
        reader.ready()
        marker = reader.scope.profile_dir / 'session-repair' / 'chat.json'

        def excluded_owner():
            try:
                saved = json.loads(marker.read_text())
            except FileNotFoundError:
                return None
            except (OSError, ValueError) as exc:
                raise SourceUnavailable('repair-chat exclusion unavailable') from exc
            if not isinstance(saved, dict) or not isinstance(saved.get('session'), str) or not saved['session']:
                raise SourceUnavailable('malformed repair-chat exclusion')
            return saved['session']

        excluded_owner()  # Bad exclusion coverage also refuses an empty inventory.

        def owner_here(owner):
            if owner == excluded_owner():
                return False
            record = reader.sessions.get(owner)
            if record is None:
                return False
            if str(record.session_id) != owner:
                raise SourceUnavailable('inexact owning-session resolution')
            if record.archived or record.hidden or record.title in ('Session repair', 'Session repair (routed)'):
                return False
            return reader.sessions.owns_session(owner)

        with CanonicalSources(client=client, clock=clock, owner_verifier=owner_here, **bounds) as source:
            yield source
