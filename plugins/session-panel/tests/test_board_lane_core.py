"""CP refusal must never seek alternate local authority."""
import pytest
from test_core_readers import api


def test_primary_remote_refusal_never_reads_native_board(api, tmp_path, monkeypatch):
    aurora_kanban = pytest.importorskip('hermes_cli.aurora_kanban')
    reader = api.CoreReaders(state_db=tmp_path / 'state.db')
    monkeypatch.setattr(aurora_kanban, 'is_primary', lambda: True)
    def refused(*args, **kwargs):
        raise RuntimeError('primary capture refused')
    monkeypatch.setattr(aurora_kanban, 'session_card_detail_for_panel', refused)
    monkeypatch.setattr(reader, 'boards', lambda: pytest.fail('local board discovery after CP refusal'))
    with pytest.raises(RuntimeError, match='primary capture refused'):
        reader.card('cp-card', 'default')
    assert not (tmp_path / 'state.db').exists()
    reader.release()
