"""CP owner membership, not the retired local notify-subscriber graph."""
from test_reader_batch import graph


def test_cp_lineage_membership_is_deduplicated_and_foreign_owners_cannot_bind(graph):
    reader, first, second, cp = graph
    assert reader.linked(['foreign']) == []
    rows = reader.linked(['S1', 'S0', 'S0'])
    assert {row['id'] for row in rows} == {first, second}
    assert len(rows) == 2
    assert {row['session'] for row in rows} == {'S0'}
