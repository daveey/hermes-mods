import importlib.util
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('latency_api_fixture', ROOT/'dashboard/plugin_api.py')
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)


class API(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        package = api.pkg()
        import importlib
        self.sampler = importlib.import_module(package.__name__+'.sampler')
        self.mock = patch.object(self.sampler, 'home', return_value=self.root)
        self.mock.start()
        api._cache.clear()
        app = FastAPI()
        app.include_router(api.router)
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.mock.stop()
        self.temp.cleanup()

    def test_cached_pg_query_failure_is_503(self):
        import importlib
        from unittest.mock import Mock
        store = importlib.import_module(api.pkg().__name__+'.store')
        backend = Mock()
        backend.meta_get.side_effect = store.StoreUnavailable()
        with patch.object(store, 'open_store', return_value=backend):
            response = self.client.get('/v1/series')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.headers.get('retry-after'), '60')

    def test_lifespan_does_not_open_database(self):
        import importlib
        store = importlib.import_module(api.pkg().__name__+'.store')
        app = FastAPI()
        app.include_router(api.router)
        with patch.object(store, 'open_store', side_effect=RuntimeError('private')), \
             patch.object(self.sampler, 'start') as start, patch.object(self.sampler, 'stop') as stop:
            with TestClient(app) as client:
                self.assertEqual(client.get('/ping').status_code, 200)
                self.assertEqual(client.get('/v1/series').status_code, 503)
            start.assert_called_once_with(self.root)
            stop.assert_called_once()

    def test_pg_unavailable_is_retryable_503_without_sqlite_fallback(self):
        import importlib
        store = importlib.import_module(api.pkg().__name__+'.store')
        with patch.object(store, 'open_store', side_effect=RuntimeError('private DSN')):
            for route in ('/v1/series', '/v1/ledger', '/v1/metrics'):
                response = self.client.get(route)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.headers.get('retry-after'), '60')
                self.assertNotIn('private', response.text)
        self.assertFalse((self.root/'cache/latency/series.sqlite').exists())

    def test_all_registry_metrics_nulls_post_and_retry(self):
        response = self.client.get('/v1/series?range=7d')
        self.assertEqual(response.status_code,200,response.text)
        metrics = response.json()['metrics']
        self.assertEqual(len(metrics),20)
        self.assertTrue(all(m['p90'] is None and m['n']==0 and m['measured_since'] for m in metrics))
        body = {'spans':[dict(metric='ui.session_switch',start=time.time()-60,dur_ms=123,host='desktop',gateway='gateway',attrs={'session':'s'})]}
        response = self.client.post('/v1/spans',json=body)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['inserted'],1)
        self.assertEqual(self.client.post('/v1/spans',json=body).json()['inserted'],0)
        metric = self.client.get('/v1/series?metric=ui.session_switch').json()['metrics'][0]
        self.assertEqual(metric['n'],1)
        self.assertGreaterEqual(metric['p90'],123)
        self.assertLess(metric['p90'],124)
        for value in ('10m','1h','24h','7d','30d','90d'):
            r = self.client.get('/v1/series?range='+value)
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.json()['range'], value)
        # Default range is 1h, and sub-hour ranges (10m, 1h) return minute-bucketed series
        default_series = self.client.get('/v1/series').json()
        self.assertEqual(default_series['range'], '1h')
        self.assertEqual(default_series['bucket_seconds'], 60)
        default_ledger = self.client.get('/v1/ledger').json()
        self.assertEqual(default_ledger['range'], '1h')
        m10 = self.client.get('/v1/series?range=10m&metric=ui.session_switch').json()
        self.assertEqual(m10['bucket_seconds'], 60)
        self.assertEqual(m10['metrics'][0]['n'], 1)
        self.assertEqual(len(m10['metrics'][0]['minutes']), 1)

    def test_malformed_spans_are_400_and_write_nothing(self):
        for body in ({},[],{'spans':[]},{'spans':[{}]}, {'spans':[{'metric':'turn_first'}]}, {'spans':[{'metric':'ui.session_switch','body':'private'}]}):
            response = self.client.post('/v1/spans',json=body)
            self.assertEqual(response.status_code,400,response.text)
        self.assertEqual(self.client.post('/v1/spans',content='{').status_code,400)
        self.assertEqual(self.client.post('/v1/spans',content=' '*300000).status_code,400)
        self.assertEqual(list(self.root.glob('cache/latency/spans*')),[])
        self.assertEqual(self.client.get('/v1/series?range=forever').status_code,400)
        self.assertEqual(self.client.get('/v1/series?metric=unknown').status_code,400)

    def test_body_cap_metric_allowlist_and_nested_json(self):
        good = dict(metric='ui.session_switch',start=time.time()-1,dur_ms=1,host='desktop',gateway='gateway',attrs={})
        raw = json.dumps({'spans':[good]}) + ' '*api.MAX_BODY
        self.assertEqual(self.client.post('/v1/spans',content=raw).status_code,400)
        for metric in ('unknown', 'turn_first'):
            self.assertEqual(self.client.post('/v1/spans',json={'spans':[dict(good,metric=metric)]}).status_code,400)
        self.assertEqual(self.client.post('/v1/spans',content='['*130000+'0'+']'*130000).status_code,400)

    def test_watch_post_validation_cache_and_instrumentation_failure(self):
        import importlib
        watch = importlib.import_module(api.pkg().__name__+'.watch')
        definition = watch.propose(describe='decision_requested -> unblocked')['definition']
        self.client.get('/v1/series') # warm old inventory
        for body in ({}, [], {'definition':{**definition,'extra':'private'}}, {'definition':{**definition,'target_p90':False}}):
            self.assertEqual(self.client.post('/v1/watch',json=body).status_code,400)
        self.assertEqual(self.client.post('/v1/watch',content='['*4200).status_code,400)
        response=self.client.post('/v1/watch',json={'definition':definition})
        self.assertEqual(response.status_code,200,response.text)
        self.assertTrue(response.json()['added'])
        self.assertFalse(self.client.post('/v1/watch',json={'definition':definition}).json()['added'])
        self.assertIn(definition['id'],{d['id'] for d in self.client.get('/v1/series').json()['metrics']})
        self.assertEqual(self.client.post('/v1/watch',json={'definition':{**definition,'target_p90':3}}).status_code,400)
        span=watch.propose(describe='decision.submit -> unblocked')['definition']
        with patch.object(watch,'instrumentation_card',side_effect=RuntimeError('private failure')):
            response=self.client.post('/v1/watch',json={'definition':span})
        self.assertEqual(response.status_code,503)
        self.assertNotIn('private',response.text)
        self.assertNotIn(span['id'],{d['id'] for d in self.client.get('/v1/series').json()['metrics']})

    def test_watch_target_boundaries_are_400_without_registry_mutation(self):
        import importlib
        watch = importlib.import_module(api.pkg().__name__+'.watch')
        good = watch.propose(describe='decision_requested -> unblocked')['definition']
        path = self.root/'latency/metrics.local.yaml'
        invalid = (10**1000, -(10**1000), True, False, float('nan'),
                   float('inf'), -float('inf'), 0, -1, 90*86400000+1)
        for seeded in (False, True):
            if seeded:
                self.assertEqual(self.client.post('/v1/watch',json={'definition':good}).status_code,200)
            before = path.read_bytes() if path.exists() else None
            for target in invalid:
                with self.subTest(seeded=seeded, target=repr(target)):
                    # Raw JSON also exercises nonfinite values disallowed by httpx's encoder.
                    raw = json.dumps({'definition':{**good, 'target_p90':target}})
                    self.assertLess(len(raw.encode()),4096)
                    response = self.client.post('/v1/watch',content=raw,
                                                headers={'Content-Type':'application/json'})
                    self.assertEqual(response.status_code,400,response.text)
                    self.assertEqual(path.read_bytes() if path.exists() else None,before)
        for index,target in enumerate((1,1.5,90*86400000,float(90*86400000))):
            definition = {**good,'id':'watch.boundary.'+str(index),'target_p90':target}
            response = self.client.post('/v1/watch',json={'definition':definition})
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()['definition']['target_p90'],target)

    def test_span_post_finishes_while_ledger_build_is_blocked(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        entered, release = threading.Event(), threading.Event()
        original = api.build
        def build(*args):
            entered.set()
            if not release.wait(5):
                raise TimeoutError('test did not release build')
            return original(*args)
        body = {'spans': [dict(metric='ui.session_switch', start=time.time()-60,
                              dur_ms=123, host='desktop', gateway='gateway', attrs={})]}
        with patch.object(api, 'build', side_effect=build), ThreadPoolExecutor(2) as pool:
            ledger = pool.submit(self.client.get, '/v1/ledger?range=7d')
            try:
                self.assertTrue(entered.wait(2))
                response = pool.submit(self.client.post, '/v1/spans', json=body).result(2)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()['inserted'], 1)
                self.assertFalse(ledger.done())
            finally:
                release.set()
                self.assertEqual(ledger.result(5).status_code, 200)

    def test_writes_during_build_do_not_publish_stale_cache(self):
        import importlib
        import threading
        from concurrent.futures import ThreadPoolExecutor
        watch = importlib.import_module(api.pkg().__name__+'.watch')
        for entry in ('spans', 'watch'):
            with self.subTest(entry=entry):
                api._cache.clear()
                entered, release = threading.Event(), threading.Event()
                calls = []
                def build(*args):
                    calls.append(args)
                    if len(calls) == 1:
                        entered.set()
                        if not release.wait(5):
                            raise TimeoutError('test did not release build')
                        return {'snapshot': 'old'}
                    return {'snapshot': 'new'}
                with patch.object(api, 'build', side_effect=build), ThreadPoolExecutor(2) as pool:
                    first = pool.submit(api.cached, '7d')
                    try:
                        self.assertTrue(entered.wait(2))
                        if entry == 'spans':
                            body = {'spans': [dict(metric='ui.session_switch', start=time.time()-1,
                                dur_ms=1, host='desktop', gateway='gateway', attrs={})]}
                            write = pool.submit(self.client.post, '/v1/spans', json=body)
                        else:
                            definition = watch.propose(describe='decision_requested -> unblocked')['definition']
                            write = pool.submit(self.client.post, '/v1/watch', json={'definition': definition})
                        response = write.result(2)
                        self.assertEqual(response.status_code, 200, response.text)
                    finally:
                        release.set()
                        self.assertEqual(first.result(5), {'snapshot': 'old'})
                    self.assertEqual(api.cached('7d'), {'snapshot': 'new'})
                    self.assertEqual(len(calls), 2)

    def test_warm_key_remains_readable_during_another_cold_build(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        entered, release = threading.Event(), threading.Event()
        with patch.object(api, 'build', return_value={'warm': True}):
            api.cached('24h')
        def build(*args):
            entered.set()
            if not release.wait(5):
                raise TimeoutError('test did not release build')
            return {'cold': True}
        with patch.object(api, 'build', side_effect=build), ThreadPoolExecutor(2) as pool:
            cold = pool.submit(api.cached, '7d')
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(pool.submit(api.cached, '24h').result(2), {'warm': True})
                self.assertFalse(cold.done())
            finally:
                release.set()
                self.assertEqual(cold.result(5), {'cold': True})

    def test_warm_ledger_route_does_not_wait_for_unrelated_cold_range(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        warm = self.client.get('/v1/ledger?range=7d')
        self.assertEqual(warm.status_code, 200, warm.text)
        entered, release = threading.Event(), threading.Event()
        original = api.build
        def build(*args):
            entered.set()
            if not release.wait(5):
                raise TimeoutError('test did not release build')
            return original(*args)
        with patch.object(api, 'build', side_effect=build), ThreadPoolExecutor(2) as pool:
            cold = pool.submit(self.client.get, '/v1/ledger?range=90d')
            try:
                self.assertTrue(entered.wait(2))
                response = pool.submit(self.client.get, '/v1/ledger?range=7d').result(2)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), warm.json())
                self.assertFalse(cold.done())
            finally:
                release.set()
                self.assertEqual(cold.result(5).status_code, 200)

    def test_concurrent_cold_readers_share_build_and_failure_can_retry(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        entered, release = threading.Event(), threading.Event()
        def build(*args):
            entered.set()
            if not release.wait(5):
                raise TimeoutError('test did not release build')
            return {'result': True}
        with patch.object(api, 'build', side_effect=build) as mocked, ThreadPoolExecutor(2) as pool:
            first = pool.submit(api.cached, '7d')
            try:
                self.assertTrue(entered.wait(2))
                second = pool.submit(api.cached, '7d')
            finally:
                release.set()
            self.assertEqual(first.result(5), second.result(5))
            self.assertEqual(mocked.call_count, 1)
        api._cache.clear()
        with patch.object(api, 'build', side_effect=[ValueError('bad input'), {'retry': True}]) as mocked:
            with self.assertRaises(ValueError):
                api.cached('7d')
            self.assertEqual(api.cached('7d'), {'retry': True})
            self.assertEqual(mocked.call_count, 2)

    def test_events_websocket_uses_real_async_report_builder(self):
        import types
        import sys
        auth = types.ModuleType('hermes_cli.web_server_chat')
        setattr(auth, '_ws_auth_ok', lambda ws: True)
        with patch.dict(sys.modules, {'hermes_cli.web_server_chat': auth}):
            with self.client.websocket_connect('/v1/events?range=7d') as ws:
                payload = ws.receive_json()
                self.assertEqual(payload['range'], '7d')
                self.assertTrue(payload['metrics'])
        self.assertFalse(api._pending_builds)

    def test_report_waiters_do_not_starve_span_executor_even_after_cancel(self):
        import asyncio
        import httpx
        import threading
        from concurrent.futures import ThreadPoolExecutor

        async def check(route, cancel_first):
            api._cache.clear()
            loop = asyncio.get_running_loop()
            loop.set_default_executor(ThreadPoolExecutor(2))
            entered, release = threading.Event(), threading.Event()
            original, original_cached = api.build, api.cached
            calls = []
            def build(*args):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError('test did not release build')
                return original(*args)
            def cached(*args):
                calls.append(args)
                return original_cached(*args)
            async def until(predicate):
                async def poll():
                    while not predicate():
                        await asyncio.sleep(.001)
                await asyncio.wait_for(poll(), 2)
            app = FastAPI()
            app.include_router(api.router)
            with patch.object(api, 'build', side_effect=build), patch.object(api, 'cached', side_effect=cached):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://fixture') as client:
                    first = asyncio.create_task(client.get(route+'?range=7d'))
                    second = span = None
                    try:
                        await until(entered.is_set)
                        if cancel_first:
                            first.cancel()
                            with self.assertRaises(asyncio.CancelledError):
                                await first
                        second = asyncio.create_task(client.get(route+'?range=90d'))
                        # New implementation waits asynchronously. Old code enters
                        # cached in a second occupied executor slot instead.
                        await until(lambda: len(calls) >= 2 or len(api._pending_builds) >= 2)
                        body = {'spans': [dict(metric='ui.session_switch', start=time.time()-1,
                            dur_ms=1, host='desktop', gateway='gateway', attrs={})]}
                        span = asyncio.create_task(client.post('/v1/spans', json=body))
                        response = await asyncio.wait_for(asyncio.shield(span), 2)
                        self.assertEqual(response.status_code, 200, response.text)
                        self.assertFalse(release.is_set())
                        self.assertEqual(len(calls), 1)
                    finally:
                        release.set()
                        await asyncio.gather(*(t for t in (first, second, span) if t), return_exceptions=True)
                        await until(lambda: not api._pending_builds)
            self.assertFalse(api._pending_builds)

        for route in ('/v1/ledger', '/v1/series'):
            for cancel in (False, True):
                with self.subTest(route=route, cancel=cancel):
                    asyncio.run(check(route, cancel))

    def test_15_second_cache_has_single_build(self):
        with patch.object(api,'build',return_value={'metrics':[]}) as build:
            self.assertEqual(api.cached('7d'),api.cached('7d'))
            self.assertEqual(build.call_count,1)


if __name__ == '__main__':
    unittest.main()
