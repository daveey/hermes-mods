# Publication scheduling and producer workers.
# Loaded in plugin_api's generation-local namespace (see its compatibility contract).

def _mitigation(name: str) -> bool:
    """Reversible urgent mitigation; unset means enabled."""
    return os.environ.get(name, '1').lower() not in ('0', 'false', 'off', 'no')


def _coalesce(f, last_start: float | None) -> None:
    # Called only after demand/events (or an existing retry), never on an idle timer.
    # Do not clear the wake here: arrivals during the run remain a trailing pass.
    if last_start is not None:
        f.stopped.wait(max(0.0, 3.0 - (time.monotonic() - last_start)))


# A full pass recomputes the watched chats whose inputs moved (about 2 s each on a busy host), and a write to any
# source file makes the next one due. Source files are written once or twice a second even when idle, so the feed
# thread ran back to back (41% of a core in the MacBook gateway, 2026-11-23): the 3 s floor above is measured from
# a pass's start and does nothing once a pass outlasts it. After a full pass that took T the next one now rests for
# DUTY_REST_RATIO * T, but never so long that a held bundle would pass its trust window. A bundle's age when the
# next pass replaces it is the pass that read it, the rest, and the next pass: T + rest + T. So the rest is bounded
# by full_every_s - DUTY_TRUST_MARGIN_S - 2T, and a pass of 25 s or more earns none at the default 60 s window.
# This holds for passes of similar length: the margin covers the 3 s floor grid and a next pass up to about 7 s
# longer; a much longer one can show a chat untrusted once, after which its own length earns no rest. Not held: keyed refreshes, a cold reader waiting for its first bundle, a
# pending retry (`_retry` or a deferred reconcile) while its budgeted retry clock is armed (`_recovery_due`), and
# the board and decision lanes. A chat that fails every pass spends its retries and then rests like the others:
# `timing.duty_deferrals` not rising under continuous writes shows a regression of that.
# HERMES_PANEL_DUTY=0 turns the rest off.
DUTY_REST_RATIO = 2.0
DUTY_TRUST_MARGIN_S = 10.0


def _duty_owed(f) -> float:
    """Seconds the next full pass still has to rest after the last one (0 when none is owed)."""
    if not _mitigation('HERMES_PANEL_DUTY'):
        return 0.0
    ended, took = f.__dict__.get('_full_pass', (None, 0.0))
    if ended is None:
        return 0.0
    window = float(getattr(f, 'full_every_s', 60.0))
    rest = min(DUTY_REST_RATIO * took, max(0.0, window - DUTY_TRUST_MARGIN_S - 2 * took))
    return max(0.0, rest - (time.monotonic() - ended))


_RETRY_CLOCKS = ('_admission_retry_at', '_hydrate_retry_at', '_reconcile_retry_at')


def _recovery_due(f) -> bool:
    """True while failed work still has a budgeted retry armed (`Feed._spend` / `Feed._backoff`): that retry
    skips the duty rest. A chat left in `_retry` or `_reconcile_deferred` after its retries ran out has no
    clock armed (`_spend` returns None) and is re-admitted by the next source write like any other chat, so it
    no longer skips the rest. Before, the non-empty set alone did: on the hub four chats whose remote
    reconciliation defers on every pass kept the rest off for the whole process (`duty_deferrals` stayed at 6
    over 100 back-to-back passes of 6-21 s, 2026-11-24)."""
    if not (getattr(f, '_retry', None) or getattr(f, '_reconcile_deferred', None)):
        return False
    return any(getattr(f, name, None) is not None for name in _RETRY_CLOCKS)


def _settle(f, last_start: float) -> None:
    """Before a pass: coalesce demand, without allowing cold readers to bypass the floor."""
    if _mitigation('HERMES_PANEL_COALESCE'):
        _coalesce(f, last_start or None)
    else:
        f._cold.wait(max(DEBOUNCE_S, MIN_GAP_S - (time.monotonic() - last_start)))


def _run_decisions(f) -> None:
    """A blocked board sweep must not delay a recorded decision's status line."""
    # Own current-generation readers: the existing Feed may have been constructed
    # through an older API whose readers do not implement the cheap decision path.
    readers = CoreReaders()
    try:
        first = True
        last = None
        while not f.stopped.is_set():
            started = time.monotonic()
            _event_driven(f)
            if not first:
                # Startup, explicit registration and source events only. A
                # refused watcher must never turn this lane into a poller.
                # Failed reads retry finitely. Only known live processes own a
                # timed kernel re-probe; idle chats remain event-driven.
                deadlines = [at for at in (getattr(f, '_decision_retry_at', None),
                                           getattr(f, '_runtime_retry_at', None)) if at is not None]
                retry_at = min(deadlines) if deadlines else None
                if retry_at is None:
                    f._decide.wait()
                else:
                    f._decide.wait(max(0.0, retry_at - f.clock()))
                    f._decision_retry_at = None  # consumed: the pass re-arms it while a read still fails
                if _mitigation('HERMES_PANEL_COALESCE'):
                    _coalesce(f, last)
                else:
                    f.stopped.wait(max(DEBOUNCE_S, MIN_GAP_S - (time.monotonic() - started)))
            if f.stopped.is_set():
                break
            f._decide.clear()
            first = False
            started = last = time.monotonic()
            try:
                f.refresh_decisions(readers=readers)
            except Exception:
                log.warning('session-panel decision refresh failed', exc_info=True)
            readers.release()  # no connection outlives one pass
    finally:
        getattr(readers, 'retire', readers.release)()


def _run_cold(f) -> None:
    """Fast-path hydration for newly focused uncached sessions without waiting behind full-board sweeps."""
    readers = CoreReaders()
    try:
        while not f.stopped.is_set():
            wake = getattr(f, '_cold_focus_wake', None)
            if wake is None:
                return
            wake.wait()
            if f.stopped.is_set():
                break
            wake.clear()
            try:
                f.hydrate_cold_focus(readers=readers)
            except Exception:
                log.warning('session-panel cold focus pass failed', exc_info=True)
            readers.release()
    finally:
        getattr(readers, 'retire', readers.release)()


def _run_board(f, lane_type) -> None:
    """Source admission stays responsive while reconciliation or another chat blocks."""
    lane = lane_type(f, CoreReaders)
    lane.start_service()
    first = True
    last = None
    try:
        while not f.stopped.is_set():
            if not first:
                at = lane.retry_at()
                f._board.wait(None if at is None else max(0, at - f.clock()))
                if _mitigation('HERMES_PANEL_COALESCE'):
                    _coalesce(f, last)
                else:
                    f.stopped.wait(DEBOUNCE_S)
            if f.stopped.is_set():
                break
            first = False
            last = time.monotonic()
            lane.step()
            write_timing(f)
    finally:
        lane.close()


def _tick_timeout_rest(f) -> float:
    # Source wakes and cold demand must not reset an outage cooldown. Wait on
    # stopped, not _wake (which is continuously set on an active gateway).
    return max(0.0, f.__dict__.get('_tick_timeout_until', 0.0) - time.monotonic())


def _run(f) -> None:
    saved = (None, None)  # (rev, watched chats) last written
    saved_at = 0.0
    try:
        last = 0.0
        _event_driven(f)
        f._cold.set()  # one startup pass, including when notifications are unavailable
        f._wake.set()
        while not f.stopped.is_set():
            # A timeout admits memory-only ageing, never database reads.
            idle = getattr(f, 'idle_wait', None)
            if not f._wake.wait(idle() if callable(idle) else getattr(f, 'heartbeat_s', 20.0)):
                try:
                    f.beat()
                except Exception:
                    log.warning('session-panel feed heartbeat failed', exc_info=True)
                continue
            if f.stopped.is_set():
                break
            rest = _tick_timeout_rest(f)
            while rest and not f.stopped.is_set():
                f.stopped.wait(min(rest, max(0.1, getattr(f, 'heartbeat_s', 20.0))))
                if not f.stopped.is_set():
                    try:
                        f.beat()  # memory-only ageing/registrations continue during I/O cooldown
                    except Exception:
                        log.warning('session-panel feed heartbeat failed', exc_info=True)
                rest = _tick_timeout_rest(f)
            if f.stopped.is_set():
                break
            _settle(f, last)
            if f.stopped.is_set():
                break
            started = last = time.monotonic()
            try:
                # Maintenance must not depend on an idle timeout: a steady stream
                # of keyed hints must still renew interest and publish heartbeats.
                f.beat()
                with f.lock:
                    pending = f.__dict__.setdefault('_keyed_pending', set())
                    keyed = set(sorted(pending)[:4])
                    pending.difference_update(keyed)
                    keyed_only = bool(keyed) and not (
                        getattr(f, '_legacy_wake', False) or f._cold.is_set() or f._retry)
                    f._legacy_wake = False
                    if keyed_only:
                        f._wake.clear()  # arrivals after this boundary retain a trailing wake
                if keyed:
                    f.refresh_keyed(keyed)
                if not keyed_only:
                    # getattr: the pacing tests' feed doubles carry only what their case needs.
                    urgent = getattr(f._cold, 'is_set', lambda: True)() or _recovery_due(f)
                    if not urgent and _duty_owed(f) > 0:
                        # The full pass stays due: the wake is still set (so the loop returns after the floor)
                        # and a keyed batch arriving meanwhile must not clear it as a keyed-only iteration.
                        with f.lock:
                            f._legacy_wake = True
                        timing = f.__dict__.setdefault('timing', {})
                        timing['duty_deferrals'] = timing.get('duty_deferrals', 0) + 1
                    else:
                        # The next floor is measured from tick dispatch, not the
                        # iteration's earlier heartbeat/lock/keyed maintenance.
                        # Variable prework must not shorten successive tick gaps.
                        tick_started = last = time.monotonic()
                        f.__dict__['_full_pass'] = (tick_started, 0.0)  # a pass that raises earns no rest
                        f.tick()
                        f.__dict__.pop('_tick_timeout_count', None)
                        f.__dict__.pop('_tick_timeout_until', None)
                        ended = time.monotonic()
                        f.__dict__['_full_pass'] = (ended, ended - tick_started)
            except TimeoutError as exc:
                count = min(6, f.__dict__.get('_tick_timeout_count', 0) + 1)
                f.__dict__['_tick_timeout_count'] = count
                f.__dict__['_tick_timeout_until'] = time.monotonic() + min(120.0, 6.0 * 2 ** (count - 1))
                log.warning('session-panel feed tick timed out: %s', exc)
            except Exception as exc:
                if _load_feed()._is_shutdown_futures_error(exc, f.stopped.is_set()):
                    break  # no next pass can submit work; finally releases the reader
                log.warning('session-panel feed tick failed', exc_info=True)
            with f.lock:
                if f.__dict__.get('_keyed_pending'):
                    f._wake.set()  # bounded batch yields; the remainder owns a trailing pass
            f.readers.release()  # no connection outlives one pass
            write_timing(f)  # after every loop iteration, a deferred pass included (at most one per MIN_GAP_S): the 1 s freshness target is read from it
            with f.lock:
                state = (f.rev, frozenset(f.interest))
            if state != saved and time.monotonic() - saved_at >= SNAPSHOT_EVERY_S:
                saved_at = time.monotonic()
                if save_snapshot(f):
                    saved = state
    finally:
        # A plugin reload's successor owns the revision space now (and saves it); a plain stop saves the last state.
        if getattr(f, '_successor', None) is None:
            save_snapshot(f)
        getattr(f.readers, 'retire', f.readers.release)()  # the feed owns these workers


def _save_at_exit() -> None:
    """Once per process: at interpreter exit (a restart for an update) save the running feed's last state."""
    if _LOADER.__dict__.setdefault('atexit_registered', False):
        return
    _LOADER.atexit_registered = True
    import atexit
    atexit.register(_save_running)
    _LOADER.atexit_hook = _save_running  # what was registered (tests check it)


def _save_running() -> bool:
    """The exit hook: save the running feed's last state (never hanging the exit on a stuck push)."""
    f = getattr(sys.modules.get(_FEED_KEY), 'PROCESS_FEED', None)
    return f is not None and not f.stopped.is_set() and save_snapshot(f, timeout=EXIT_SAVE_TIMEOUT_S)


# Legacy reload callbacks are excluded from the producer-only import.
_PRODUCER_ONLY = __name__ == '_session_panel_producer_api_v1'
if (not _HANDOFF_PREPARING and not _PRODUCER_ONLY
        and getattr(_LOADER, 'active_api', None) is None):
    _load_feed().RESTART = feed
    _load_feed().API_SHA = _GENERATIONS.digest(__file__)


