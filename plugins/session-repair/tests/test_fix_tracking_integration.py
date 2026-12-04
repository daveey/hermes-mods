"""Fix annotation is bounded, same-owner and read-only, not a filing permit."""
import pytest
pytest.importorskip('hermes_cli.control_plane')
from sr_helpers import keyed_fix_case, current_wire_scan
from test_current_scan import NOW, iso


@pytest.mark.parametrize('change', ['foreign','terminal','day_suffix','held','failed_detail','changed_detail','future_history'])
def test_fix_annotation_cannot_expand_discovery_or_keep_partial_findings(change):
    rows, ds = keyed_fix_case()
    kwargs = {}
    if change == 'foreign': rows[1]['owning_session_id'] = 'foreign'
    if change == 'terminal':
        rows[1]['status'] = 'done'
        rows[1]['completed_at'] = iso(NOW-7200)
    if change == 'day_suffix': rows[1]['idempotency_key'] += 'wrong'  # still prefix match!
    if change == 'held': rows[1]['holds'] = [{'kind':'human_decision'}]
    if change == 'failed_detail': kwargs['failures'] = {'/v1/cards/t_fix':503}
    if change == 'changed_detail':
        ds['t_fix']['card'] = {**ds['t_fix']['card'], 'version': rows[1]['version']+1}
    if change == 'future_history': ds['t_fix']['events'] = [{'id':99,'kind':'card.updated','created_at':iso(NOW+1),'payload':{}}]
    out = current_wire_scan(rows,ds,['BS-unexplained-wait'],now=NOW,**kwargs)
    if change in ('failed_detail','changed_detail','future_history'):
        assert out['findings'] == [] and out['coverage']['BS-unexplained-wait'] == 'unavailable'
        assert out['error_count']
        return
    f, = out['findings']
    if change in ('foreign','terminal'):
        assert 'open_fix_card' not in f['fix']
    else:
        assert f['fix']['open_fix_card'] == 't_fix'
        assert f['evidence']['open_fix_card']['scope'] == 'same-owner keyed observation only'
    assert f['fix']['commands'] == []
