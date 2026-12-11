# CP push invalidations use existing publication lanes and revision fences.
_AURORA_INVALIDATION = 0


def _aurora_admit(f, topics):
    global _AURORA_INVALIDATION
    if f.stopped.is_set():
        return
    _AURORA_INVALIDATION += 1
    with f.lock:
        sessions = set(f.interest)
    f.queue_keyed(sessions)
    f._decide.set()
    f._board.set()
    from hermes_cli.plugin_events import broadcast_plugin_event
    # A mixed batch is a resync hint, not a synthetic canonical revision.
    topic = next(iter(topics)) if len(topics) == 1 else None
    broadcast_plugin_event(PLUGIN_ID, 'aurora', {'topic': topic, 'healthy': True})


def _run_aurora(f, cfg):
    cp = _aurora_cp()
    mod = _load_helper_vars(Path(__file__).resolve().parents[1] / 'aurora_events.py')
    pending, lock, wake = set(), threading.Lock(), threading.Event()
    health_lock = threading.Lock()
    health = [False]

    def publish_health(value=None):
        # Health packets never enter invalidation/read lanes or advance revisions.
        with health_lock:
            if f.stopped.is_set():
                return
            if value is not None:
                if health[0] == value:
                    return
                health[0] = value
            try:
                from hermes_cli.plugin_events import broadcast_plugin_event
                broadcast_plugin_event(PLUGIN_ID, 'aurora',
                                       {'healthy': health[0], 'topic': 'health'})
            except Exception:
                log.warning('session-panel Aurora health publication failed', exc_info=True)

    def receive(topic, entity):
        with lock:
            pending.add(topic)
        wake.set()

    stream = mod['EventStream'](*cfg, receive, refusal=cp['live_cp_refusal_message'](cfg[0]),
                                on_health=publish_health)
    f._aurora_stream = stream
    publish_health()
    next_health, next_admit = time.monotonic() + 10.0, 0.0
    stream.start()
    try:
        while not f.stopped.is_set():
            wake.wait(.5)
            wake.clear()
            now = time.monotonic()
            if now >= next_health:
                publish_health()
                next_health = now + 10.0
            if f.stopped.is_set() or now < next_admit:
                continue
            # Leading-edge bounded batching: continuous writes cannot postpone
            # delivery forever, and never dispatch more than one pass per 3s.
            with lock:
                topics = set(pending)
                pending.clear()
            if not topics:
                continue
            next_admit = now + 3.0
            try:
                _aurora_admit(f, topics)
            except Exception:
                # Acknowledge only admission; preserve concurrently queued topics
                # and retry without requiring another frame from the server.
                with lock:
                    pending.update(topics)
                wake.set()
                log.warning('session-panel Aurora invalidation failed', exc_info=True)
    finally:
        stream.close()
        stream.thread.join(21)


def _start_aurora(f):
    # feed() holds PROCESS_LOCK; taking _LOADER.lock here would invert
    # _load_feed()'s loader -> process lock order during a reload.
    with f.lock:
        if f.stopped.is_set() or getattr(f, '_aurora_thread', None) is not None:
            return
        state_db = getattr(f.readers, '_state_db', None)
        if state_db is None:
            return  # injected/legacy readers have no Aurora configuration scope
        try:
            cp = _aurora_cp()
            cfg = cp['config'](state_db.parent,
                               enable_keys=('HERMES_AURORA_PRIMARY', *cp['DEFAULT_ENABLE_KEYS']))
            if cfg is None or cp['live_cp_refusal_message'](cfg[0]):
                return
        except Exception:
            # Push is optional; configuration/helper failure must not prevent
            # startup of the existing canonical polling lanes.
            log.warning('session-panel Aurora stream configuration unavailable')
            return
        thread = threading.Thread(target=_run_aurora, args=(f, cfg),
                                  name='session-panel-aurora', daemon=True)
        f._aurora_thread = thread
        thread.start()
