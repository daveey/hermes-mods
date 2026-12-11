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
    broadcast_plugin_event(PLUGIN_ID, 'aurora', {'topic': topic})


def _run_aurora(f, cfg):
    cp = _aurora_cp()
    mod = _load_helper_vars(Path(__file__).resolve().parents[1] / 'aurora_events.py')
    pending, lock, wake = set(), threading.Lock(), threading.Event()

    def receive(topic, entity):
        with lock:
            pending.add(topic)
        wake.set()

    stream = mod['EventStream'](*cfg, receive, refusal=cp['live_cp_refusal_message'](cfg[0]))
    f._aurora_stream = stream
    stream.start()
    try:
        while not f.stopped.is_set():
            if not wake.wait(.5):
                continue
            # Leading-edge bounded batching: continuous writes cannot postpone
            # delivery forever, and never dispatch more than one pass per 3s.
            wake.clear()
            with lock:
                topics = set(pending)
                pending.clear()
            try:
                _aurora_admit(f, topics)
            except Exception:
                log.warning('session-panel Aurora invalidation failed', exc_info=True)
            f.stopped.wait(3.0)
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
