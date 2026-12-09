"""CP repair reads enforce current disk authority and historical ownership."""

import pytest
import yaml

from plugins.runners.config import normalize
from plugins.runners.repairs import domain_for
from plugins.runners.tests.test_repairs import cp_row, env, core_types, PRINCIPAL, reserve


@pytest.mark.parametrize('change,error,message', [
    ('disabled', RuntimeError, 'feature_disabled'),
    ('revision', ValueError, 'owner_conflict'),
    ('epoch', ValueError, 'owner_conflict'),
    ('gateway', ValueError, 'owner_conflict'),
    ('profile', ValueError, 'owner_conflict'),
    ('missing', ValueError, 'configuration_unavailable'),
    ('invalid', ValueError, None),
])
def test_reconcile_reloads_disk_authority_before_cp_access(env, runners_cp, change, error, message):
    e = env
    current = normalize(dict(schema_version=1,
        **{k: v for k, v in e.service.config.items() if k.startswith('owner_') or k in ('features', 'config_revision')}))
    e.service.path = e.service.path.parent / 'runners' / 'state.sqlite'
    path = e.service.path.parent.parent / 'runners.yaml'
    path.write_text(yaml.safe_dump(current))
    e.domain = domain_for(e.service)
    row = reserve(e)
    try:
        with pytest.raises(RuntimeError, match='^repair_core_unavailable$'):
            e.domain.reconcile(row['id'], principal=PRINCIPAL)
        before = cp_row(e, row['id'])
        if change == 'disabled':
            current['features']['repair_sessions'] = False
        elif change not in ('missing', 'invalid'):
            key = {'revision': 'config_revision', 'epoch': 'owner_epoch',
                   'gateway': 'owner_gateway_id', 'profile': 'owner_profile'}[change]
            current[key] = current[key] + 1 if isinstance(current[key], int) else (
                '00000000-0000-4000-8000-000000000099' if change == 'gateway' else 'changed')
        if change == 'missing':
            path.unlink()
        elif change == 'invalid':
            path.write_text('invalid: [')
        else:
            path.write_text(yaml.safe_dump(current))
        calls = list(runners_cp.calls)
        # The service's cached config is unchanged, and domain_for isn't called again.
        with pytest.raises(error, match=message):
            e.domain.reconcile(row['id'], principal=PRINCIPAL)
        assert runners_cp.calls == calls
        assert cp_row(e, row['id']) == before
    finally:
        e.domain.close()


@pytest.fixture
def historical(env):
    row = reserve(env)
    env.service.config['config_revision'] += 1
    env.inventory['meta']['owner']['config_revision'] += 1
    return row


@pytest.mark.parametrize('field,value', [('owner_epoch', 2), ('owner_gateway_id', 'other'), ('owner_profile', 'other')])
def test_history_never_crosses_owner_transfer(env, historical, runners_cp, field, value):
    before = cp_row(env, historical['id'])
    env.service.config[field] = value
    offset = len(runners_cp.calls)
    assert env.domain.reconcile_all() == []
    assert [data['mode'] for _, _, _, data in runners_cp.calls[offset:]] == ['active']
    with pytest.raises(ValueError, match='owner_conflict'):
        env.domain.reconcile(historical['id'], principal=PRINCIPAL)
    assert cp_row(env, historical['id']) == before


def test_history_principal_fence(env, historical):
    before = cp_row(env, historical['id'])
    with pytest.raises(PermissionError, match='unauthorized'):
        env.domain.reconcile(historical['id'], principal='other')
    assert cp_row(env, historical['id']) == before


def test_historical_reservation_stays_locked_across_sweeps(env, historical, runners_cp):
    before = cp_row(env, historical['id'])
    for now in (1900000000, 1900000061):
        env.service.clock = lambda: now
        offset = len(runners_cp.calls)
        with pytest.raises(RuntimeError, match='^repair_core_unavailable$'):
            env.domain.reconcile_all()
        assert [(method, path.rsplit('/', 1)[1]) for _, method, path, _ in runners_cp.calls[offset:]] == [
            ('POST', 'query'), ('GET', historical['id'])]
        assert cp_row(env, historical['id']) == before
        with pytest.raises(ValueError, match='owner_conflict'):
            reserve(env, idempotency_key='request_0000000000000002')
