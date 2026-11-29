"""Late source failures invalidate observations, not ordinary lanes data."""
import pytest
import test_projector as helpers
from test_governor_observation import native

actual_board = helpers.actual_board


@pytest.mark.parametrize('variants', [False, True])
def test_publication_owner_aba_preserves_ordinary_data(actual_board, monkeypatch, variants):
    api, config = native(actual_board, monkeypatch)
    baseline = api._current_view(api.core(), 6., '6h', False)
    assert baseline['totals']['open'] == 1
    assert baseline['governors']['scope'][0]['observation']['available'], str(baseline['governors'])
    original = api._project_evidence

    def project_then_aba(*args, **kwargs):
        result = original(*args, **kwargs)
        if not kwargs.get('sources'):
            from hermes_cli.kanban_dispatch_owner import set_dispatch_owner
            set_dispatch_owner(config['local'], 'other-owner')
            set_dispatch_owner(config['local'], 'project-owner')
        return result

    monkeypatch.setattr(api, '_project_evidence', project_then_aba)
    result = api._current_view(api.core(), 6., '6h', False, variants=variants)
    for view in result.values() if variants else [result]:
        assert view['totals']['open'] == baseline['totals']['open'], str(view)
        assert baseline['totals']['open'] == 1, str(baseline)
        scope = view['governors']['scope'][0]
        assert not scope['available'] and not scope['accounting_available']
        if scope.get('observation'):
            assert not scope['observation']['available']
        assert view['governors']['idle_total'] is None


def test_serving_child_late_failure_preserves_both_variants(actual_board, monkeypatch):
    api, config = native(actual_board, monkeypatch)
    prefix = ("from hermes_cli import kanban_sync_client as sc; "
              "sc.load_identity = lambda: sc.Identity('http://127.0.0.1:9','fixture-only','fixture-gateway'); "
              "from hermes_cli import kanban_governor_lanes as gl; "
              "gl.revalidate = lambda *a, **k: (_ for _ in ()).throw(ValueError('late canonical failure')); ")
    child = helpers.start_process(api, config, prefix=prefix)
    try:
        reply = helpers.project(api, child, config)
        for view in [reply['view'], *reply['views'].values()]:
            assert view['totals']['open'] == 1
            assert not view['governors']['scope'][0]['available']
            assert not view['governors']['scope'][0]['observation']['available']
    finally:
        child.close()


def test_revalidation_isolates_sibling_scope(actual_board, monkeypatch):
    from types import SimpleNamespace
    api, _ = native(actual_board, monkeypatch)
    from hermes_cli import kanban_governor_lanes as source
    seen = []

    def validate(prepared, *, board):
        seen.append(board)
        if board == 'bad':
            raise ValueError('late failure')

    monkeypatch.setattr(source, 'revalidate', validate)
    failures = api._sibling('governor_observation').revalidate(
        {'bad': {'prepared': SimpleNamespace(document={})},
         'healthy': {'prepared': SimpleNamespace(document={})}})
    assert failures == {'bad': 'late failure'}
    assert seen == ['bad', 'healthy']
