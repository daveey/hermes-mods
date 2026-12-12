"""The ledger bridge buffers a transaction and sends it as ONE stateless exec batch."""
from test_ownership import load


def _conn(monkeypatch):
    bridge = load('pg_bridge')
    sent = []
    conn = bridge.CPPostgresConnection('http://127.0.0.1:1', 'fixture', 'worker_scaler')

    def post(path, payload):
        sent.append((path, payload))
        return {'results': [{} for _ in payload['statements']]}

    monkeypatch.setattr(conn, '_post', post)
    return conn, sent


def test_transaction_is_one_exec_batch_without_tx_routes(monkeypatch):
    conn, sent = _conn(monkeypatch)
    conn.execute('BEGIN IMMEDIATE')
    conn.execute("INSERT OR REPLACE INTO slot VALUES ('slot', ?)", ['x'])
    conn.execute('SAVEPOINT journal')
    conn.execute('INSERT INTO events VALUES (?)', [1])
    conn.execute('ROLLBACK TO journal')
    conn.execute('RELEASE journal')
    conn.execute('INSERT INTO events VALUES (?)', [2])
    assert sent == []
    conn.commit()
    assert len(sent) == 1 and sent[0][0].endswith('/worker_scaler/exec')
    assert [s['params'] for s in sent[0][1]['statements']] == [['x'], [2]]
    assert not conn.in_transaction


def test_rollback_sends_nothing_and_unbuffered_writes_are_single_requests(monkeypatch):
    conn, sent = _conn(monkeypatch)
    with conn:
        conn.execute('BEGIN')
        conn.execute('DELETE FROM slot')
        conn.rollback()
    assert sent == []
    conn.execute('DELETE FROM slot')
    assert len(sent) == 1 and '/tx/' not in sent[0][0]
