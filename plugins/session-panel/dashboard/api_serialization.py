# Wire serialization, timing, and feed snapshots.
# Loaded in plugin_api's generation-local namespace (see its compatibility contract).
def _diagnostic_refs(detail):
    """Only source-named immediate parents and administrative task owners, not a graph scan."""
    refs = list(detail.get('links', {}).get('parents', ()))
    diagnostic = detail.get('actionability')
    if isinstance(diagnostic, dict):
        owners = [diagnostic.get('owner')]
        dependencies = diagnostic.get('dependencies')
        owners += [dep.get('administrative_owner') for dep in dependencies if isinstance(dep, dict)] if isinstance(dependencies, (list, tuple)) else []
        for owner in owners:
            if isinstance(owner, dict) and owner.get('kind') in ('task', 'unknown', 'unavailable'):
                named = owner.get('refs')
                if isinstance(named, (list, tuple)):
                    refs.extend(named)
    return {ref for ref in refs if isinstance(ref, str) and ref}


_KEEP_CARD_METADATA_KEYS = ('wip_branch', 'wip_commit_sha', 'repo_url')
_DROP_TASK_KEYS = frozenset({'last_heartbeat_at', 'body', 'comments', 'attachments'})
_DROP_NESTED_TASK_KEYS = frozenset({'events', 'runs'})
_TERMINAL_RESULT_STATUSES = frozenset({'done', 'archived'})
_MAX_RESULT_CHARS = 500


def _slim_task_row(row, *, keep_result_max: int = _MAX_RESULT_CHARS, drop_nested: bool = False):
    """Strip large unused card fields (`body`, verbose `metadata`, duplicate nested arrays, oversized `result`)."""
    if not isinstance(row, dict):
        return row
    drop = _DROP_TASK_KEYS | _DROP_NESTED_TASK_KEYS if drop_nested else _DROP_TASK_KEYS
    needs_copy = False
    for k in drop:
        if k in row:
            needs_copy = True
            break
    if not needs_copy:
        meta = row.get('metadata')
        if isinstance(meta, dict) and any(k not in _KEEP_CARD_METADATA_KEYS for k in meta):
            needs_copy = True
    if not needs_copy and 'result' in row:
        res = row.get('result')
        if not drop_nested and row.get('status') not in _TERMINAL_RESULT_STATUSES and res is not None:
            needs_copy = True
        elif isinstance(res, str) and len(res) > keep_result_max:
            needs_copy = True
    if not needs_copy:
        return row
    out = {k: v for k, v in row.items() if k not in drop}
    meta = out.get('metadata')
    if isinstance(meta, dict):
        slim_meta = {k: meta[k] for k in _KEEP_CARD_METADATA_KEYS if k in meta}
        if slim_meta:
            out['metadata'] = slim_meta
        else:
            out.pop('metadata', None)
    if 'result' in out:
        res = out.get('result')
        if not drop_nested and out.get('status') not in _TERMINAL_RESULT_STATUSES:
            out.pop('result', None)
        elif isinstance(res, str) and len(res) > keep_result_max:
            out['result'] = res[:keep_result_max] + '…'
    return out


def _calm(rows):
    """Card rows without `last_heartbeat_at` and large unused blobs (`body`, oversized `result`, verbose `metadata`)."""
    return [_slim_task_row(r) if isinstance(r, dict) else r for r in rows or []]


def json_safe(v):
    """`v` as plain JSON: non-finite floats become null, unknown types their str(), keys strings."""
    if isinstance(v, float):
        return v if v == v and v not in (float('inf'), float('-inf')) else None
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, dict):
        return {str(k): json_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [json_safe(x) for x in v]
    return str(v)


PUSH_MAX_BYTES = 512 * 1024  # a bigger batch is announced by name only: clients fetch it with POST /changes


def push_payload(payload: dict, max_bytes: int = PUSH_MAX_BYTES) -> dict:
    """The frame body for one batch: JSON-safe (a client's JSON.parse would drop a frame with NaN), and within
    `max_bytes`, else `bundles` is replaced by `sessions` (names only)."""
    body = json_safe({'feed': FEED_ID, 'profile': LAUNCH_PROFILE, **payload})
    if len(json.dumps(body)) > max_bytes:
        body['sessions'] = sorted(body.pop('bundles', {}) or {})
        body['bundles'] = {}
    return body


def _emit(payload: dict) -> None:
    from hermes_cli.plugin_events import broadcast_plugin_event
    broadcast_plugin_event(PLUGIN_ID, 'changed', push_payload(payload))


def _launch_profile() -> str:
    """The profile this process serves when no request scopes it: read on a fresh thread (no request context)."""
    out = ['default']

    def read():
        try:
            from hermes_cli.profiles import get_active_profile_name
            out[0] = get_active_profile_name() or 'default'
        except Exception:
            pass
    t = threading.Thread(target=read, daemon=True)
    t.start()
    t.join(5)
    return out[0]


def _request_profile() -> str:
    try:
        from hermes_cli.profiles import get_active_profile_name
        return get_active_profile_name() or 'default'
    except Exception:
        return 'default'


_GLOBAL_FLAGS_WITH_VALUE = {'-p', '--profile'}  # hermes flags before the subcommand that take the next argument


def _feed_role(argv: Optional[list[str]] = None) -> str:
    """Which backend of this host this process is, stable across its restarts: the hermes subcommand (`serve`,
    `dashboard`, ...) and, for a Desktop's ssh-launched backend, that Desktop's slot (the directory of its session
    token file; the token itself changes per launch). Two Desktops on one hub are two roles."""
    args = list(sys.argv[1:] if argv is None else argv)
    sub, i = 'proc', 0
    while i < len(args):
        a = args[i]
        if a in _GLOBAL_FLAGS_WITH_VALUE:
            i += 2
            continue
        if a and not a.startswith('-'):
            sub = a
            break
        i += 1
    slot = ''
    for i, a in enumerate(args):
        if a == '--ssh-session-token-file' and i + 1 < len(args):
            slot = Path(args[i + 1]).parent.name
        elif a.startswith('--ssh-session-token-file='):
            slot = Path(a.split('=', 1)[1]).parent.name
    return re.sub(r'[^A-Za-z0-9_.-]', '_', f'{sub}-{slot}' if slot else sub)[:80]


FEED_ROLE = _feed_role()
# Stable across restarts (not the pid): clients match pushes by it, so a restarted backend's pushes count at once.
FEED_ID = f'{socket.gethostname()}:{FEED_ROLE}'
LAUNCH_PROFILE = _launch_profile()
SNAPSHOT_EVERY_S = 30.0        # a changed feed is saved at most this often (and on stop / exit)
RESTORE_MAX_AGE_S = 15 * 60.0  # an older snapshot starts a new revision space instead
SNAPSHOT_PRUNE_S = 7 * 86400.0  # snapshots of backends not seen for this long are deleted
WARN_EVERY_S = 600.0            # a repeated snapshot warning is logged at most this often
EXIT_SAVE_TIMEOUT_S = 5.0       # the exit save waits at most this long for a push in flight
_CLAIMS = _LOADER.__dict__.setdefault('snapshot_claims', {})  # snapshot path -> this process's claim generation
_WARNED = _LOADER.__dict__.setdefault('snapshot_warned', {})  # warning key -> when last logged


def _warn(key: str, msg: str, *args, exc_info: bool = False) -> None:
    now = time.monotonic()
    if now - _WARNED.get(key, -WARN_EVERY_S) >= WARN_EVERY_S:
        _WARNED[key] = now
        log.warning(msg, *args, exc_info=exc_info)


def timing_path() -> Path:
    """Tick duration and last publish time, readable from a shell without the Desktop session token."""
    return _snapshot_path().with_name('timing-' + _snapshot_path().name)


def _mkdir_live(path: Path) -> None:
    """mkdir that never resurrects a deleted/tombstoned named profile; only a missing core falls back."""
    try:
        from hermes_constants import mkdir_under_hermes_home
    except ImportError:  # no core on the path (plugin-only test runs)
        path.mkdir(parents=True, exist_ok=True)
        return
    mkdir_under_hermes_home(path)


def write_timing(f, path: Optional[Path] = None) -> bool:
    """Atomically write the feed's wall-clock timing (`Feed.timing`) as JSON. Best effort: never raises."""
    try:
        path = path or timing_path()
        with f.lock:
            body = {'feed': FEED_ID, 'profile': LAUNCH_PROFILE, 'pid': os.getpid(), 'written_at': time.time(),
                    'rev': f.rev, 'watched': len(f.interest), **dict(getattr(f, 'timing', {}))}
        _mkdir_live(path.parent)
        tmp = path.with_name(path.name + f'.{os.getpid()}.{threading.get_ident()}.tmp')
        tmp.write_text(json.dumps(json_safe(body)), encoding='utf-8')
        os.replace(tmp, path)
        return True
    except Exception:
        log.debug('session-panel timing write failed', exc_info=True)
        return False
def _snapshot_path() -> Path:
    try:
        from hermes_constants import get_hermes_home
        home = Path(get_hermes_home())
    except ImportError:  # no core on the path (plugin-only test runs)
        home = Path(os.environ.get('HERMES_HOME') or Path.home() / '.hermes')
    safe = re.sub(r'[^A-Za-z0-9_.-]', '_', f'{FEED_ROLE}-{LAUNCH_PROFILE}')
    return home / 'session-panel' / f'feed-{safe}.json'


@contextmanager
def _locked(path: Path, timeout: float = 5.0):
    """An exclusive lock on `path`'s sibling .lock file, across processes (no-op where fcntl is missing)."""
    try:
        import fcntl
    except ImportError:
        yield
        return
    _mkdir_live(path.parent)
    fd = os.open(path.with_name(path.name + '.lock'), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f'{path} is locked by another process')
                time.sleep(0.02)
        yield
    finally:
        os.close(fd)  # closing releases the flock


def _read_header(path: Path) -> Optional[dict]:
    """A snapshot file is two lines: a small JSON header (who wrote it, its claim generation, which revision) and
    the JSON snapshot."""
    try:
        with path.open('r', encoding='utf-8') as fh:
            head = json.loads(fh.readline())
        return head if isinstance(head, dict) else None
    except Exception:
        return None


def _prune(directory: Path, keep: Path) -> None:
    now = time.time()
    for p in directory.glob('feed-*.json'):
        with contextlib.suppress(OSError):
            if p != keep and now - p.stat().st_mtime > SNAPSHOT_PRUNE_S:
                p.unlink()  # its .lock stays: a process still saving to it keeps its mutual exclusion
    for p in directory.glob('.feed-*.tmp'):
        with contextlib.suppress(OSError):
            if now - p.stat().st_mtime > 86400:
                p.unlink()


def save_snapshot(f, path: Optional[Path] = None, *, claim: bool = False, timeout: Optional[float] = None) -> bool:
    """Write `f`'s snapshot atomically (temp file, owner-only, then replace), under a cross-process lock.
    Ownership is a claim generation in the file, never a clock: a process claims the file when its feed starts
    (`claim`: the generation goes up by one) and from then on saves only while the file still carries its claim.
    So the process a restart replaces, still running for a while, never overwrites its successor's snapshot.
    False when the file has a newer claim, the feed was busy past `timeout`, or the write failed (logged)."""
    tmp = None
    try:
        path = path or _snapshot_path()
        snap = f.snapshot(timeout=timeout)
        if snap is None:
            return False
        snap = json_safe(snap)
        with _locked(path):
            held = _read_header(path) or {}
            # The generation also lives in the .lock file (never pruned): a deleted snapshot does not reset it, so
            # an older process cannot re-take the file from a newer one after it vanished.
            gen_file = path.with_name(path.name + '.lock')
            try:
                lock_gen = int(gen_file.read_text(encoding='utf-8').strip() or 0)
            except (OSError, ValueError):
                lock_gen = 0
            held_gen = max(int(held.get('gen') or 0), lock_gen)
            mine = _CLAIMS.get(str(path))
            if claim or mine is None:
                mine = held_gen + 1  # recorded once it is on disk
            elif held_gen > mine:  # generations only go up, under this lock: a newer process claimed the file
                _warn(f'claimed:{path}', 'session-panel feed: snapshot not saved; a newer process (claim %s, pid %s) '
                      'carries this feed on', held_gen, held.get('owner_pid'))
                return False
            head = {'version': snap['version'], 'feed': FEED_ID, 'profile': LAUNCH_PROFILE, 'epoch': snap['epoch'],
                    'rev': snap['rev'], 'saved_at': snap['saved_at'], 'gen': mine, 'owner_pid': os.getpid()}
            tmp = path.with_name(f'.{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
            fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)  # chat and card content: owner only
            with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                fh.write(json.dumps(head, separators=(',', ':')) + '\n' + json.dumps(snap, separators=(',', ':')))
            os.replace(tmp, path)
            tmp = None
            if mine > lock_gen:
                with contextlib.suppress(OSError):
                    gen_file.write_text(str(mine), encoding='utf-8')
            # A claim counts once written. A file that vanished (or never got our claim) is simply written again.
            _CLAIMS[str(path)] = max(mine, _CLAIMS.get(str(path), 0))
        if claim:
            _prune(path.parent, path)
        return True
    except Exception:
        _warn(f'save:{path}', 'session-panel feed: snapshot not saved', exc_info=True)
        if tmp is not None:
            with contextlib.suppress(OSError):
                tmp.unlink()
        return False


def load_snapshot(path: Optional[Path] = None, *, now: Optional[float] = None, readers=None) -> Optional[dict]:
    """This backend's last snapshot when it can be carried on: same feed id, profile and epoch in header and body,
    at most RESTORE_MAX_AGE_S old. None otherwise (missing, stale, unreadable, another backend's)."""
    del readers
    try:
        path = path or _snapshot_path()
        head_line, _, body = path.read_text(encoding='utf-8').partition('\n')
        head, snap = json.loads(head_line), json.loads(body)
    except FileNotFoundError:
        return None
    except Exception:
        _warn('load', 'session-panel feed: snapshot unreadable; starting a new revision space', exc_info=True)
        return None
    now = time.time() if now is None else now
    if not (isinstance(head, dict) and isinstance(snap, dict)) or head.get('feed') != FEED_ID \
            or head.get('profile') != LAUNCH_PROFILE or head.get('epoch') != snap.get('epoch'):
        return None
    try:
        if now - float(head.get('saved_at')) > RESTORE_MAX_AGE_S:
            return None
    except (TypeError, ValueError):
        return None
    return snap

