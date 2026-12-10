# Filesystem and Control Plane change observation.
# Loaded in plugin_api's generation-local namespace (see its compatibility contract).
class FileWatch:
    """Kernel notification of writes to a set of files: Linux inotify on their directories, kqueue elsewhere.
    Nothing here polls: `wait` sleeps in select until the kernel reports a write (or `timeout`). `ok` is False
    where neither exists; source freshness then remains unavailable, without a DB polling fallback."""
    _IN = 0x2 | 0x40 | 0x80 | 0x100 | 0x200 | 0x400 | 0x800  # plus DELETE_SELF | MOVE_SELF
    _Q_OVERFLOW, _IGNORED = 0x4000, 0x8000   # the kernel dropped events | a watch ended (its directory is gone)

    def __init__(self):
        self.ok, self._fd, self._kq, self._libc = False, -1, None, None
        self.stale = False  # a watch ended under us: the owner re-lists (set_paths) before it sleeps again
        self._dirs: dict[str, int] = {}      # inotify: directory -> watch descriptor
        self._names: dict[int, set] = {}     # inotify: watch descriptor -> file names wanted in it
        self._fds: dict[str, int] = {}       # kqueue: path -> descriptor
        self._file_inodes: dict[str, tuple[int, int]] = {}  # kqueue: wanted file -> (st_dev, st_ino)
        self._seen_missing: set[str] = set()  # kqueue: wanted files observed missing in an earlier arm
        self._wanted: list[str] = []
        self._interrupt_lock = threading.Lock()
        self._interrupt = None
        self.coverage_changed = False
        try:
            if sys.platform.startswith('linux'):
                import ctypes
                self._libc = ctypes.CDLL(None, use_errno=True)
                self._fd = self._libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
                self.ok = self._fd >= 0
                if self.ok:
                    self._interrupt = socket.socketpair()
                    for sock in self._interrupt:
                        sock.setblocking(False)
            else:
                import select
                if hasattr(select, 'kqueue'):
                    self._kq = select.kqueue()
                    self._interrupt = socket.socketpair()
                    for sock in self._interrupt:
                        sock.setblocking(False)
                    self._kq.control(
                        [select.kevent(self._interrupt[0].fileno(), select.KQ_FILTER_READ, select.KQ_EV_ADD)],
                        0,
                        0,
                    )
                    self.ok = True
        except Exception:
            self.ok = False

    @staticmethod
    def _files(paths) -> list[str]:
        out = []
        for p in paths:
            out += [str(p), f'{p}-wal']
        return list(dict.fromkeys(out))

    def set(self) -> None:
        """Interrupt an idle Linux wait; the watcher alone closes its descriptors."""
        with self._interrupt_lock:
            if self._interrupt is not None:
                try:
                    self._interrupt[1].send(b'!')
                except BlockingIOError:
                    pass  # already readable

    def set_paths(self, paths, *, directories=()) -> None:
        """Watch source files, and entry changes in inventory directories.

        Missing parents are watched through the nearest existing ancestor. The
        next path component's creation immediately rearms coverage; no 20-second
        discovery gap is allowed for a newly created profile or source store.
        """
        files = self._files(paths)
        self._inventory_dirs = {str(p) for p in directories}
        if self._kq is not None:
            self.stale = False
            self._wanted = files
            self._arm()
            return
        want: dict[str, set] = {}
        rearm: dict[str, set] = {}
        for f in files:
            parent, name = Path(f).parent, Path(f).name
            while not parent.is_dir() and parent != parent.parent:
                name, parent = parent.name, parent.parent
                rearm.setdefault(str(parent), set()).add(name)
            want.setdefault(str(parent), set()).add(name)
        for directory in self._inventory_dirs:
            parent = Path(directory)
            if parent.is_dir():
                want.setdefault(str(parent), set()).add('*')
            else:
                name = parent.name
                parent = parent.parent
                while not parent.is_dir() and parent != parent.parent:
                    name, parent = parent.name, parent.parent
                want.setdefault(str(parent), set()).add(name)
                rearm.setdefault(str(parent), set()).add(name)
        # Bind lexical ancestors AND every symlink target's ancestors. Merely
        # resolving the final target misses replacement of an intermediate link.
        guards: dict[str, set] = {}
        # Start from original lexical paths too: collapsing a missing parent
        # above a dangling symlink must not discard its target dependencies.
        pending = list(want) + [str(Path(f).parent) for f in files] + list(self._inventory_dirs)
        seen = set()
        while pending:
            child = Path(os.path.abspath(pending.pop()))
            while child != child.parent and str(child) not in seen:
                seen.add(str(child))
                parent = child.parent
                if child.is_symlink():
                    target = Path(os.readlink(child))
                    pending.append(str(target if target.is_absolute() else parent / target))
                if parent.is_dir():
                    guards.setdefault(str(parent), set()).add(child.name)
                    want.setdefault(str(parent), set())
                child = parent
        self._guards = guards
        self._rearm = rearm
        self.stale = False
        import ctypes
        registered = getattr(self, '_registered_wds', set(self._dirs.values()))
        self._registered_wds = registered
        new_dirs, aliases, names_by_wd = {}, {}, {}
        for d, names in want.items():
            wd = self._libc.inotify_add_watch(self._fd, os.fsencode(d), self._IN)
            if wd < 0:
                err = ctypes.get_errno()
                # A partial registration is never certified. The owner retries
                # topology races; permission/resource failures stay unavailable.
                raise OSError(err, f'inotify_add_watch refused: {os.strerror(err)}', d)
            registered.add(wd)
            old = self._dirs.get(d)
            if old is not None and old != wd:
                self.coverage_changed = True
            new_dirs[d] = wd
            aliases.setdefault(wd, set()).add(d)
            names_by_wd.setdefault(wd, set()).update(names)
        # A descriptor belongs to an inode, not a lexical alias. Removing one
        # alias must not remove a watch retained by another source/guard path.
        for wd in registered - set(new_dirs.values()):
            self._libc.inotify_rm_watch(self._fd, wd)
        self._registered_wds = set(new_dirs.values())
        self._dirs, self._names, self._aliases = new_dirs, names_by_wd, aliases
        self._path_names = want

    def _arm(self) -> set[str]:
        import select
        flags = select.KQ_NOTE_WRITE | select.KQ_NOTE_EXTEND | select.KQ_NOTE_DELETE | select.KQ_NOTE_RENAME
        dirs = list(dict.fromkeys([os.path.dirname(f) for f in self._wanted] +
                                  list(getattr(self, '_inventory_dirs', ()))))
        for directory in list(dirs):
            parent = Path(directory)
            while not parent.is_dir() and parent != parent.parent:
                parent = parent.parent
            if str(parent) not in dirs:
                dirs.append(str(parent))
        self._directory_fds = set(dirs)
        wanted_set = set(self._wanted)
        for p in [p for p in list(self._fds) if p not in wanted_set and p not in self._directory_fds]:
            os.close(self._fds.pop(p))
            self._file_inodes.pop(p, None)
        self._seen_missing.intersection_update(wanted_set)
        newly_armed: set[str] = set()
        for p in self._wanted:
            try:
                st = os.stat(p)
                ident = (st.st_dev, st.st_ino)
            except OSError:
                if p in self._fds:
                    os.close(self._fds.pop(p))
                    self.coverage_changed = True
                self._file_inodes.pop(p, None)
                self._seen_missing.add(p)
                continue
            prev_ident = self._file_inodes.get(p)
            if p in self._fds and prev_ident == ident:
                continue
            if prev_ident is not None or p in self._seen_missing:
                self.coverage_changed = True
            self._seen_missing.discard(p)
            if p in self._fds:
                os.close(self._fds.pop(p))
            try:
                fd = os.open(p, getattr(os, 'O_EVTONLY', os.O_RDONLY))
            except OSError:
                self._file_inodes.pop(p, None)
                continue
            self._fds[p] = fd
            self._file_inodes[p] = ident
            self._kq.control([select.kevent(fd, select.KQ_FILTER_VNODE, select.KQ_EV_ADD | select.KQ_EV_CLEAR, flags)], 0, 0)
            newly_armed.add(p)
        for p in dirs:
            if p in self._fds:
                continue
            try:
                fd = os.open(p, getattr(os, 'O_EVTONLY', os.O_RDONLY))
            except OSError:
                continue
            self._fds[p] = fd
            self._kq.control([select.kevent(fd, select.KQ_FILTER_VNODE, select.KQ_EV_ADD | select.KQ_EV_CLEAR, flags)], 0, 0)
        return newly_armed

    def wait(self, timeout: Optional[float]) -> bool:
        """Sleep until a watched file is written; False after `timeout` seconds without one."""
        import math
        import select
        import struct
        # select() rejects valid Linux descriptors >= FD_SETSIZE (usually 1024).
        # Core-backed processes can legitimately exceed that; poll has no such cap.
        poller = None
        if self._kq is None:
            poller = select.poll()
            poller.register(self._fd, select.POLLIN)
            if self._interrupt is not None:
                poller.register(self._interrupt[0], select.POLLIN)
        until = None if timeout is None else time.monotonic() + timeout
        self.changed_paths = set()
        self.source_changed = False
        while True:
            left = None if until is None else max(0.0, until - time.monotonic())
            if self._kq is not None:
                events = self._kq.control(None, 8, left)
                if not events:
                    return False
                int_fd = self._interrupt[0].fileno() if self._interrupt is not None else -1
                if any(e.ident == int_fd and e.filter == select.KQ_FILTER_READ for e in events):
                    try:
                        self._interrupt[0].recv(65536)
                    except BlockingIOError:
                        pass
                    return False
                by_fd = {fd: p for p, fd in self._fds.items()}
                wanted_set = set(self._wanted)
                inv_dirs = getattr(self, '_inventory_dirs', set())
                file_hit = any(by_fd.get(e.ident) in wanted_set for e in events)
                inv_hit = any(by_fd.get(e.ident) in inv_dirs for e in events)
                dir_deleted = any(
                    by_fd.get(e.ident) in self._directory_fds
                    and (e.fflags & (select.KQ_NOTE_DELETE | select.KQ_NOTE_RENAME))
                    for e in events
                )
                gone = [by_fd[e.ident] for e in events if e.ident in by_fd
                        and (e.fflags & (select.KQ_NOTE_DELETE | select.KQ_NOTE_RENAME))]
                for p in gone:
                    os.close(self._fds.pop(p))
                    self._file_inodes.pop(p, None)
                old_dirs = set(self._directory_fds)
                newly_armed = self._arm()
                if set(self._directory_fds) != old_dirs or inv_hit or dir_deleted:
                    self.stale = True
                if file_hit or newly_armed or inv_hit or dir_deleted:
                    self.changed_paths = None  # directory/overflow ambiguity stays legacy
                    self.source_changed = True
                    return True
                continue
            assert poller is not None  # Linux branch; kqueue returned above
            events = poller.poll(None if left is None else math.ceil(left * 1000))
            if not events:
                return False
            if self._interrupt is not None and any(fd == self._interrupt[0].fileno() for fd, _ in events):
                try:
                    self._interrupt[0].recv(65536)
                except BlockingIOError:
                    pass
                return False
            try:
                data = os.read(self._fd, 65536)
            except BlockingIOError:
                continue
            hit, at = False, 0
            while at + 16 <= len(data):
                wd, mask, _cookie, size = struct.unpack_from('iIII', data, at)
                name = data[at + 16:at + 16 + size].split(b'\0', 1)[0]
                at += 16 + size
                if mask & self._Q_OVERFLOW:
                    self.stale = True
                    self.source_changed = True
                    self.changed_paths = None
                    hit = True  # events were dropped: any of ours may be among them
                elif mask & self._IGNORED:
                    if wd in self._names:  # a watched directory went away (not our own rm_watch): its files with it
                        self._names.pop(wd)
                        self._dirs = {d: w for d, w in self._dirs.items() if w != wd}
                        self.stale = hit = self.source_changed = True
                        self.changed_paths = None
                else:
                    decoded = os.fsdecode(name)
                    names = self._names.get(wd, ())
                    entry = mask & (0x40 | 0x80 | 0x100 | 0x200)
                    inventory = '*' in names and entry
                    self.source_changed |= decoded in names
                    parents = getattr(self, '_aliases', {}).get(wd, ())
                    topology = (entry and any(decoded in self._guards.get(p, ()) for p in parents)) or bool(mask & (0x400 | 0x800))
                    if topology:
                        self.stale = hit = self.source_changed = True
                        self.changed_paths = None
                    if inventory or any(decoded in self._rearm.get(p, ()) for p in parents):
                        self.stale = True
                    if self.changed_paths is not None and (decoded in names or inventory):
                        if not parents:
                            self.changed_paths = None
                        else:
                            self.changed_paths.update(Path(p) / decoded for p in parents
                                if decoded in self._path_names[p] or (entry and '*' in self._path_names[p]))
                    hit = hit or decoded in names or bool(inventory)
            if hit:
                return True  # anything else in those directories (logs, locks) is not ours

    def close(self) -> None:
        with self._interrupt_lock:
            if self._interrupt is not None:
                for sock in self._interrupt:
                    sock.close()
                self._interrupt = None
        for fd in [self._fd, *self._fds.values()]:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
        if self._kq is not None:
            self._kq.close()
        self._fd, self._fds, self.ok = -1, {}, False


def _watch(f, watch: FileWatch, paths) -> None:
    """Admit feed work on native checkpoint notifications."""
    try:
        listed = None
        listed_paths = None

        native = getattr(watch, '_libc', None) is not None
        if getattr(watch, '_interrupt', None) is not None:
            # Publish before checking stop: stop-before-publication is observed
            # by the loop, stop-after-publication makes the descriptor readable.
            f._native_stop = watch

        def rearm():
            nonlocal listed_paths
            readers = f.readers
            invalidate = getattr(readers, 'invalidate_inventory', None)
            roots = getattr(readers, 'watch_directories', None)
            initial = listed_paths
            current = ()
            watch.coverage_changed = False
            # Scan once after coverage is armed as well. Creations before
            # registration are seen by that scan; later ones stay queued in the
            # kernel. A missing checkpoint remains an explicit wanted pathname.
            for _ in range(2 if native else 1):
                while not f.stopped.is_set():
                    if callable(invalidate):
                        invalidate()
                    current = tuple(paths())
                    if initial is None:
                        initial = current
                    try:
                        if callable(roots):
                            watch.set_paths(current, directories=roots())
                        else:
                            watch.set_paths(current)
                        break
                    except OSError as exc:
                        if not native or exc.errno not in (errno.ENOENT, errno.ENOTDIR):
                            raise
                        # Failed coverage, not an idle inventory timer. Retry a
                        # disappearing pathname through its surviving ancestor.
                        f.stopped.wait(.05)
                else:
                    return False
            changed = set(current) != set(initial or ()) or watch.coverage_changed
            listed_paths = current
            return changed

        while not f.stopped.is_set():
            inventory_due = False
            if listed is None or watch.stale or (not native and time.monotonic() - listed >= WATCH_REFRESH_S):
                inventory_due = rearm()
                listed = time.monotonic()
            if f.stopped.is_set():
                break
            deadline = None if native else listed + WATCH_REFRESH_S
            if inventory_due:
                hit = watch.source_changed = True
                watch.changed_paths = None
            else:
                hit = watch.wait(None if deadline is None else max(0.0, deadline - time.monotonic()))
            if hit and not f.stopped.is_set():
                if watch.stale:
                    inventory_changed = rearm()
                    listed = time.monotonic()
                    # Directory inventory hints only rediscover sources. Our own
                    # Unrelated files are not application changes.
                    # Exact source writes, lost coverage and new/removed sources
                    # still own a trailing pass (never clear an existing wake).
                    if not getattr(watch, 'source_changed', True) and not inventory_changed:
                        continue
                f._wake.set()
                f._decide.set()
                board = getattr(f, '_board', None)
                if board is not None:
                    board.set()
                f.stopped.wait(DEBOUNCE_S)  # one wake per burst; what is written meanwhile wakes the next round
    except Exception:
        log.warning('session-panel feed: file watch failed; source freshness unavailable (no polling)', exc_info=True)
        f._watching = False
    finally:
        watch.close()


def _event_driven(f) -> bool:
    """Start (once per feed) the file watch that replaces the timed loops; False when this feed, its readers or
    this platform cannot be event-driven (the timed loop stays)."""
    with _LOADER.lock:
        state = getattr(f, '_watching', None)
        if state is not None:
            return state
        paths = getattr(f.readers, 'watch_paths', None)
        watch = FileWatch() if callable(paths) and all(hasattr(f, n) for n in ('_wake', '_cold', '_decide', 'beat')) else None
        f._watching = bool(watch is not None and watch.ok)
        if f._watching:
            f._watch_thread = threading.Thread(target=_watch, args=(f, watch, paths), name='session-panel-watch', daemon=True)
            f._watch_thread.start()
        return f._watching

