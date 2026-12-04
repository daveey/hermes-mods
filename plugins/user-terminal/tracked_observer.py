"""Thread-owned real public tracked reader for the bounded sweep cache.

The public opener intentionally creates a thread-affine SQLite connection. Keep
that connection AND its cursors on one owner thread; never disable SQLite's
thread check or return a raw cursor. Eviction/unload wait for its real close.
"""
import queue
import sqlite3
import threading


class _Rows:
    def __init__(self, rows):
        self._rows = iter(rows)

    def fetchone(self):
        return next(self._rows, None)

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return self._rows


class TrackedObserver:
    """A synchronous reader, not a persistence handle or authority adapter."""

    def __init__(self, path, timeout):
        from hermes_cli.plugin_session import connect_tracked_readonly
        self._requests = queue.Queue()
        self._lock = threading.Lock()
        self._closed = False
        ready = queue.Queue(maxsize=1)

        def own():
            con = None
            try:
                con = connect_tracked_readonly(path, timeout=timeout)
                con.isolation_level = None
                con.execute('PRAGMA query_only=ON').close()
            except BaseException as exc:
                if con is not None:
                    con.close()
                ready.put(exc)
                return
            ready.put(None)
            try:
                while True:
                    op, args, reply = self._requests.get()
                    try:
                        if op == 'close':
                            con.close()
                            reply.put((True, None))
                            return
                        if op == 'transaction':
                            result = con.in_transaction
                        else:
                            cursor = con.execute(*args)
                            try:
                                # The observer only serves bounded read queries. Finish
                                # and close their cursors before returning any row.
                                result = cursor.fetchall()
                            finally:
                                cursor.close()
                        reply.put((True, result))
                    except BaseException as exc:
                        reply.put((False, exc))
                        if op == 'close':
                            return
            finally:
                con.close()

        self._thread = threading.Thread(target=own, name='user-terminal-observer', daemon=True)
        self._thread.start()
        error = ready.get()
        if error is not None:
            self._closed = True
            self._thread.join()
            raise error

    def _call(self, op, *args):
        with self._lock:
            if self._closed:
                if op == 'close':
                    return None
                raise sqlite3.ProgrammingError('Cannot operate on a closed database.')
            reply = queue.Queue(maxsize=1)
            self._requests.put((op, args, reply))
            ok, result = reply.get()
            if op == 'close':
                self._closed = True
                self._thread.join()
            if not ok:
                raise result
            return result

    def execute(self, sql, parameters=()):
        return _Rows(self._call('execute', sql, parameters))

    @property
    def in_transaction(self):
        return self._call('transaction')

    def close(self):
        self._call('close')
