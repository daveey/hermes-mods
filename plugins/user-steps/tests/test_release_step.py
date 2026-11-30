"""A generic Done receipt is not an authenticated human release."""
import pytest
from test_withdrawal import core


@pytest.mark.parametrize('command', ['release t_abc123', 'hermes kanban release t_abc123',
                                    'release\nt_abc123', 'release `t_abc123`', 'release **t_abc123**',
                                    'release "t_abc123"', 'release: t_abc123', 'release <t_abc123>',
                                    'release card t_abc123', 'release the card t_abc123',
                                    'hermes kanban release --runs 5 t_abc123', 'RELEASE T_ABC123'])
def test_release_in_other_chat_never_becomes_done_tile(tmp_path, command):
    text = 'Type `' + command + '` in the owning chat, then click Done here.'
    reasons = []
    assert core.validate([dict(text=text, verbatim_span=text, kind='action')], text, [], reasons=reasons) == []
    assert reasons == [dict(reason='native_release_required', text=' '.join(text.split())[:120])]
    ledger = core.Ledger(tmp_path / 'steps')
    with pytest.raises(ValueError, match='native Release button'):
        core.add_step('session-b', text, ['Done', 'Blocked'], ledger=ledger)
    assert not ledger.read('session-b')['steps']


def test_real_physical_step_still_supported(tmp_path):
    ledger = core.Ledger(tmp_path / 'steps')
    result = core.add_step('session-b', 'Press the pairing button on the device.', ['Done', 'Blocked'], ledger=ledger)
    assert result['status'] == 'open'
