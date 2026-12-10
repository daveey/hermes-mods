"""Read-only attributed burn proxy; monetary and token coverage stay independent."""
import asyncio
from fastapi import HTTPException

def payload(services, control_plane, state):
    sampler, _ = services()
    cp = control_plane(sampler, state['root'])
    if cp is None:
        raise HTTPException(status_code=503, detail='Attributed spend source unavailable')
    try:
        body = cp('/v1/usage/spend')
        if (not isinstance(body, dict) or body.get('source') != 'cp_run_usage'
                or not isinstance(body.get('lanes'), list) or not isinstance(body.get('total'), dict)):
            raise ValueError('invalid attributed spend source')
        # Existing CP rolling lane projection; never distribute fleet tokens by spend.
        # This API does not expose lane token coverage: label these as estimates.
        try:
            lanes = cp('/v1/lanes').get('lanes', [])
            body = dict(body, lane_token_estimates={
                row['name']: row['live_tokens_per_min'] for row in lanes
                if isinstance(row, dict) and isinstance(row.get('name'), str)
                and isinstance(row.get('live_tokens_per_min'), (int, float))
                and not isinstance(row.get('live_tokens_per_min'), bool)
                and row['live_tokens_per_min'] >= 0
            })
        except Exception:
            body = dict(body, lane_token_estimates={})
        return body
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail='Attributed spend source unavailable') from exc


def register(router, namespace):
    def build():
        return payload(namespace['_services'], namespace['_control_plane'], namespace['_state'])

    @router.get('/v1/spend')
    async def spend():
        return await asyncio.to_thread(build)

    return build, spend
