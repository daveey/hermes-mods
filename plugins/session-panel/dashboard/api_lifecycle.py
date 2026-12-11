# Feed startup, shutdown, and worker coordination.
# Loaded in plugin_api's generation-local namespace (see its compatibility contract).
@_producer_entry
def feed():
    """The process's one feed, started on first use (its thread ticks every TICK_S until stopped)."""
    while True:
        core = _load_feed()
        with core.PROCESS_LOCK:
            if sys.modules.get(_FEED_KEY) is not core:
                continue  # a reload swapped the module (under this same lock) after we loaded it: use the new one
            if core.PROCESS_FEED is None or core.PROCESS_FEED.stopped.is_set():
                readers = CoreReaders()
                prev, new = core.PROCESS_FEED, core.Feed(readers, emit=_emit)
                if prev is not None:  # a plugin reload stopped it: carry its revisions on, so clients see no reset
                    try:
                        new.resume(prev)
                    except Exception:
                        # The predecessor owns any failed release/retirement
                        # custody. Keep its held publication; never reset epoch.
                        log.warning('session-panel feed: resume preparation failed; retaining predecessor', exc_info=True)
                        raise
                else:  # this process's first feed: carry on the one its previous process saved
                    snap = load_snapshot()
                    if snap is not None:
                        try:
                            new.restore(snap)
                            log.info('session-panel feed: restored epoch %s at rev %s (%d bundles)',
                                     new.epoch, new.rev, len(new.bundles))
                        except Exception:
                            log.warning('session-panel feed: snapshot not restored; starting a new revision space',
                                        exc_info=True)
                            new = core.Feed(readers, emit=_emit)
                    save_snapshot(new, claim=True)  # claim it now: the process this one replaces no longer saves
                    _save_at_exit()
                new._feed_thread = threading.Thread(target=_run, args=(new,), name='session-panel-feed', daemon=True)
                core.PROCESS_FEED = new
                new._feed_thread.start()
            # An older API's saved RESTART may already have resumed a current Feed
            # with only its board thread. Ensure this lane for existing feeds too.
            lane = getattr(core.PROCESS_FEED, '_decision_thread', None)
            if lane is None or not lane.is_alive():
                lane = threading.Thread(target=_run_decisions, args=(core.PROCESS_FEED,),
                                        name='session-panel-decisions', daemon=True)
                core.PROCESS_FEED._decision_thread = lane
                lane.start()
            lane = getattr(core.PROCESS_FEED, '_board_thread', None)
            if lane is None or not lane.is_alive():
                lane = threading.Thread(target=_run_board, args=(core.PROCESS_FEED, core.BoardLane),
                                        name='session-panel-board', daemon=True)
                core.PROCESS_FEED._board_thread = lane
                lane.start()
            lane = getattr(core.PROCESS_FEED, '_cold_thread', None)
            if lane is None or not lane.is_alive():
                lane = threading.Thread(target=_run_cold, args=(core.PROCESS_FEED,),
                                        name='session-panel-cold-focus', daemon=True)
                core.PROCESS_FEED._cold_thread = lane
                lane.start()
            with core.PROCESS_FEED.lock:
                core.PROCESS_FEED._board_service_required = True
                board = getattr(core.PROCESS_FEED, '_board_lane', None)
                if board is not None:
                    board.start_service()
            _start_aurora(core.PROCESS_FEED)
            return core.PROCESS_FEED


def _quiesce(f, timeout=25.0):
    """Fence and drain all worker threads on reload/unload."""
    end = time.monotonic() + timeout
    f.stopped.set()
    threads = set()

    def remaining():
        return max(0.0, end - time.monotonic())

    def capture():
        if not f.lock.acquire(timeout=remaining()):
            return False
        try:
            if getattr(f, '_resume_unused_readers', ()):
                return False
            threads.update(getattr(f, name, None) for name in
                           ('_feed_thread', '_decision_thread', '_board_thread', '_cold_thread', '_watch_thread', '_aurora_thread'))
            owner = getattr(f, '_board_lane', None)
            stream = getattr(f, '_aurora_stream', None)
            if stream is not None:
                threads.add(stream.thread)
        finally:
            f.lock.release()
        # The owner may already have died while its socket reader survived.
        # Retain independent custody and interrupt it before proving retirement.
        if stream is not None:
            stream.close()
        if owner is not None:
            lock = getattr(owner, 'lock', f.lock)
            if not lock.acquire(timeout=remaining()):
                return False
            try:
                if hasattr(owner, 'closed'):
                    owner.closed = True
                threads.update(getattr(owner, 'active', {}).values())
                threads.update(getattr(owner, 'acquiring', {}).values())
                threads.update(getattr(owner, 'workers', ()))
                threads.add(getattr(owner, 'service_worker', None))
                for name in ('service_stop', 'service_wake'):
                    event = getattr(owner, name, None)
                    if event is not None:
                        event.set()
            finally:
                lock.release()
        return True

    def join():
        for thread in threads:
            if thread is not None and thread is not threading.current_thread():
                thread.join(remaining())
        return not any(t is not None and t.is_alive() for t in threads)

    return capture() and join() and capture() and join()


def stop() -> None:
    """Stop the feed thread (plugin unload / disable)."""
    f = _load_feed().PROCESS_FEED
    if f is not None:
        f.stopped.set()


MIN_PAUSE_S = 0.2
MAX_PAUSE_S = 5.0


def _pause(elapsed: float, tick_s: Optional[float] = None) -> float:
    """How long a loop rests after a pass that took `elapsed` seconds. A pass inside the tick keeps the tick
    period. A slower one rests as long as it ran (at most MAX_PAUSE_S): the old fixed 0.2 s floor turned every
    overrunning pass into a near-continuous loop that took the interpreter from the request threads."""
    tick_s = TICK_S if tick_s is None else tick_s
    return max(MIN_PAUSE_S, tick_s - elapsed, min(elapsed, MAX_PAUSE_S))


DEBOUNCE_S = 0.15        # a write burst is one pass
MIN_GAP_S = 0.5          # under continuous writes, passes start at least this far apart (a waiting reader skips it)
WATCH_REFRESH_S = 20.0   # legacy kqueue inventory recovery; Linux uses topology notifications


