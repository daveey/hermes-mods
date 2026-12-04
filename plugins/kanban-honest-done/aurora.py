"""Fresh Aurora reads for enforcement; unknown is a refusal, not missing SQLite.

The CP detail endpoint returns all comments, events and outgoing dependencies.
It does not expose the complete reverse/creator graph or scoped notification
receipts. Do not manufacture that evidence from owning_session_id or local DBs.
"""
from datetime import datetime
import os
import math
import time

TRUTH = {'1', 'true', 'yes', 'on'}
REFUSAL = ('[kanban-honest-done] Refused: authoritative Aurora evidence is unavailable or '
           'unsupported for this check. No stale SQLite fallback was used. Restore the '
           'control-plane reader/evidence and retry; do not weaken consent or acceptance.')


class Unavailable(RuntimeError):
    pass


def enabled(env=None):
    src = os.environ if env is None else env
    if any(str(src.get(k, '')).strip().lower() in TRUTH
           for k in ('HERMES_AURORA_PRIMARY', 'HERMES_AURORA_KANBAN')):
        return True
    # Respect runtime env-file selection too, without requiring core in no-core installs.
    if env is None:
        try:
            from hermes_cli import aurora_kanban
            return aurora_kanban.is_primary() or aurora_kanban.is_enabled()
        except ImportError:
            pass
    return False


def active(env=None):
    src = os.environ if env is None else env
    return not src.get('HERMES_KANBAN_DB') and enabled(env)


class _CpCardClient:
    def __init__(self, cp_mod, base_url: str, token: str, timeout: float = 3.0):
        self._cp = cp_mod
        self._base_url = base_url
        self._token = token
        self._timeout = timeout

    def get_card(self, task_id: str):
        return self._cp["get_card"](self._base_url, self._token, task_id, timeout=self._timeout)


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


DEFAULT_CP_TIMEOUT_S = 10.0
DETAIL_RETRY_SLEEP_S = 0.5


def _is_transient_cp_error(exc: Exception) -> bool:
    status = getattr(exc, "status", None) or getattr(exc, "code", None)
    if isinstance(status, int):
        return status >= 500 or status in (408, 429)
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return True
    name = type(exc).__name__.lower()
    if "timeout" in name or "urlerror" in name or "connection" in name:
        return True
    return False


def _refusal_with_cause(exc: Exception) -> str:
    root = exc.__cause__ if isinstance(exc, Unavailable) and exc.__cause__ is not None else exc
    if isinstance(root, Unavailable) and str(root).startswith(REFUSAL):
        return str(root)
    msg = " ".join(str(root).split())
    if len(msg) > 160:
        msg = msg[:157] + "..."
    detail_str = f"{type(root).__name__}: {msg}" if msg else type(root).__name__
    return f"{REFUSAL} (cause: {detail_str})"


def client():
    try:
        from hermes_cli.aurora_kanban import AuroraKanbanClient
        # get_card is uncached outside core's explicitly scoped poller reads.
        return AuroraKanbanClient(timeout_s=int(DEFAULT_CP_TIMEOUT_S))
    except ImportError:
        from pathlib import Path
        cp_path = Path(__file__).resolve().parents[1] / "aurora_cp.py"
        cp_mod = _load_helper_vars(str(cp_path))
        home = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))
        cfg = cp_mod["config"](home, enable_keys=("HERMES_AURORA_KANBAN", "HERMES_AURORA_PRIMARY"))
        if cfg is None:
            raise Unavailable("Aurora control plane is not configured")
        return _CpCardClient(cp_mod, cfg[0], cfg[1], timeout=DEFAULT_CP_TIMEOUT_S)


def detail(task_id):
    try:
        cli = client()
        try:
            raw = cli.get_card(task_id)
        except Exception as first_exc:
            if not _is_transient_cp_error(first_exc):
                raise
            time.sleep(DETAIL_RETRY_SLEEP_S)
            raw = cli.get_card(task_id)
        card = raw['card']
        if not isinstance(card, dict) or card.get('id') != task_id:
            raise ValueError('wrong card')
        if not all(k in card for k in ('body', 'title', 'status', 'owning_session_id')):
            raise ValueError('incomplete card')
        if not all(card[k] is None or isinstance(card[k], str)
                   for k in ('body', 'title', 'status', 'owning_session_id')):
            raise ValueError('invalid card fields')
        for key in ('comments', 'events', 'dependencies'):
            if not isinstance(raw.get(key), list):
                raise ValueError('incomplete detail')
        if not all(isinstance(c, dict) and isinstance(c.get('body'), str) for c in raw['comments']):
            raise ValueError('invalid comments')
        if not all(isinstance(d, str) for d in raw['dependencies']):
            raise ValueError('invalid dependencies')
        if not all(isinstance(e, dict) and isinstance(e.get('payload'), dict) for e in raw['events']):
            raise ValueError('invalid events')
        for event in raw['events']:
            if not isinstance(event.get('kind'), str) or not event['kind'].strip():
                raise ValueError('invalid event kind')
            if 'body' in event['payload'] and event['kind'] not in ('card.created', 'card.updated'):
                raise ValueError('unknown body event')
        return raw
    except Unavailable:
        raise
    except Exception as exc:
        raise Unavailable(_refusal_with_cause(exc)) from exc


def timestamp(value):
    try:
        if isinstance(value, bool):
            raise ValueError('boolean timestamp')
        if isinstance(value, (int, float)):
            result = float(value)
        elif isinstance(value, str):
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if parsed.tzinfo is None:
                raise ValueError('timezone missing')
            result = parsed.timestamp()
        else:
            raise ValueError('invalid timestamp type')
        # Keep authority cutoffs finite and within the supported UTC calendar.
        # NaN comparisons and overflow must never escape into Gate F's fail-open handler.
        if not math.isfinite(result) or not 0 <= result <= 253402300799:
            raise ValueError('timestamp out of range')
        return result
    except (ValueError, TypeError, OverflowError, OSError) as exc:
        raise Unavailable(REFUSAL) from exc


def task_with_body_time(task_id):
    raw = detail(task_id)
    card = dict(raw['card'])
    times = [timestamp(card.get('created_at'))]
    for ev in raw['events']:
        if ev.get('kind') == 'card.updated' and 'body' in ev['payload']:
            times.append(timestamp(ev.get('created_at')))
    card['body_set_at'] = max(times)
    return card


def origins(core, task_id):
    raw = detail(task_id)
    card = raw['card']
    text = '\n'.join([card['body'] or ''] + [c['body'] for c in raw['comments']])
    sessions = [card['owning_session_id']] if card['owning_session_id'] else []
    for event in raw['events']:
        if event.get('kind') == 'card.created':
            original = event['payload'].get('owning_session_id')
            if isinstance(original, str) and original:
                sessions.append(original)
    return list(dict.fromkeys(sessions + core.origin_sessions(text)))


def related(left_id, left, right_id, right):
    # CP stores dependent -> prerequisite; either direction counts, as with Gate B.
    return right_id in left['dependencies'] or left_id in right['dependencies']


def check_handoff(core, task_id, summary, metadata, title=None, receipt_hits=()):
    try:
        raw = detail(task_id)
        card = raw['card']
        handoff = '\n'.join([summary or '', core.metadata_text(metadata) if metadata else ''])
        hits = list(receipt_hits) + core.dropped_work_in_handoff(handoff, title or card['title'])
        named = [t for t in dict.fromkeys(core.TASK_ID_RE.findall(handoff)) if t != task_id]
        others = {}
        def read(tid):
            if tid not in others:
                if len(others) >= 8:
                    raise Unavailable(REFUSAL + ' Cross-card evidence read budget reached.')
                others[tid] = detail(tid)
            return others[tid]
        if hits:
            valid = False
            for t in named:
                try:
                    candidate = read(t)
                except Unavailable as exc:
                    if getattr(exc.__cause__, 'status', None) == 404:
                        continue  # a historical/missing id cannot hide a later real follow-up
                    raise
                if (candidate['card']['status'] in core.ACCEPTED_STATUSES
                        and related(task_id, raw, t, candidate)):
                    valid = True
                    break
            if not valid:
                return core.complete_refusal(task_id, hits, named)
        delivery = core._sibling('delivery')
        for target, sentence in delivery.claimed_deliveries(handoff, task_id):
            dest = read(target)
            since = timestamp(card.get('created_at'))
            if not (related(task_id, raw, target, dest)
                    or any(timestamp(c.get('created_at')) >= since for c in dest['comments'])):
                return REFUSAL + f' Delivery to {target} is not verified by a CP comment or dependency; '
                # Supervisor receipts are not exposed by this endpoint. Do not
                # claim they do not exist, or advise removing a truthful claim.

        why = core._thresholds_mod().check_thresholds(task_id, summary, metadata, card['body'] or '')
        if why:
            return why
        text = '\n'.join([card['body'] or ''] + [c['body'] for c in raw['comments']])
        wanted = core.origin_refs(text)
        # A bare owning SID is supported. Scoped refs need authenticated scoped
        # binding evidence not supplied by this API; hold rather than infer scope.
        if any(gw or profile or sid != card['owning_session_id'] for gw, profile, sid in wanted):
            return REFUSAL + ' Scoped origin notification binding cannot be verified by this endpoint.'
        return None
    except Unavailable as exc:
        return _refusal_with_cause(exc)
    except Exception as exc:
        return _refusal_with_cause(exc)


def check_review(core, task_id, summary, metadata):
    try:
        raw = detail(task_id)
        return core._thresholds_mod().check_thresholds(task_id, summary, metadata, raw['card']['body'] or '')
    except Exception as exc:
        return _refusal_with_cause(exc)


def needs_attention(core, card):
    # The detail API has no complete reverse/creator graph. Even a successful
    # read cannot prove *absence* of a live unmentioned follow-up. Unknown must
    # not paint an amber false positive. Never trust a stale card['board_path'].
    # No network N+1 for a display verdict that cannot be established. The
    # file/deadline declarations still allow core to refresh storage selection.
    return False


def next_deadline():
    # Remote changes have no filesystem event. Bound freshness without an
    # always-on watcher or per-card network polling loop.
    return time.time() + 30
