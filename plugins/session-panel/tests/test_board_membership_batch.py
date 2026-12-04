"""Current local membership is scoped to the requested lineage and profile."""
from test_core_readers import api, board
from test_reader_batch import graph


def test_creator_precedes_subscriber_and_a_foreign_profile_cannot_bind(graph, board):
    reader, first, second, _ = graph
    _, conn = board
    conn.execute(
        "INSERT INTO kanban_notify_subs(task_id,platform,chat_id,created_at) VALUES (?,'tui','S0',1)",
        (first,),
    )
    conn.execute(
        "INSERT INTO kanban_notify_subs(task_id,platform,chat_id,created_at,notifier_profile) "
        "VALUES (?,'tui','foreign',1,'other-profile')", (second,),
    )
    assert reader.linked(['foreign']) == []
    rows = reader.linked(['S1', 'S0'])
    assert {row['id'] for row in rows} == {first, second}
    assert len(rows) == 2
    assert all(row['via'] == 'created' and row['session'] == 'S0' for row in rows)
