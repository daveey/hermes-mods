"""Trace plugin-owned observers without changing their lifetime."""


def trace_readers(monkeypatch, core):
    statements, opens = [], []
    original = core.ro_connect
    seen = set()

    def record(path, conn):
        if conn not in seen:
            seen.add(conn)
            opens.append(path)
        conn.set_trace_callback(statements.append)

    def connect(path, *args, **kwargs):
        conn = original(path, *args, **kwargs)
        record(path, conn)
        return conn

    monkeypatch.setattr(core, 'ro_connect', connect)
    return statements, opens
