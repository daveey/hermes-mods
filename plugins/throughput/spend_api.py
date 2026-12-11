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

    @router.get('/v1/burn-tokens')
    async def burn_tokens():
        from .pool_rates import fetch
        from .store import Store
        sampler, _ = namespace['_services']()
        root = namespace['_state']['root']
        cp = namespace['_control_plane'](sampler, root)
        return await asyncio.to_thread(fetch, cp, Store(sampler.series_path(root)))

    return build, spend
