"""Actual core pool selection/refresh; synthetic auth and intercepted transports.

These are offline policy regressions, never represented as online qualification.
Each case uses a fresh single-threaded process and disposable credential stores.
"""
import os
from pathlib import Path
import subprocess
import sys

import pytest

core_channel = pytest.importorskip('agent.class_routing.channel')

PROBE = r'''
import base64, json, os, sys, tempfile, time
from pathlib import Path
import httpx
import native_vetter_channel as service
import pool_llm
from hermes_cli import auth, auth_codex

mode = sys.argv[1]
home = Path(tempfile.mkdtemp(dir=os.environ['TMPDIR']))
os.environ['HOME'] = str(home)
os.environ['HERMES_HOME'] = str(home / 'hermes')
os.environ['CODEX_HOME'] = str(home / 'codex')
os.environ.pop('HERMES_CODEX_BASE_URL', None)
for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
             'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'):
    os.environ.pop(name, None)
root = home / 'hermes'
root.mkdir()
(root / 'config.yaml').write_text('{}\n')

def jwt(seconds):
    def part(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip('=')
    return part({'alg':'none'}) + '.' + part({'exp':time.time()+seconds, 'sub':'synthetic',
        'https://api.openai.com/auth':{'chatgpt_account_id':'synthetic'}}) + '.sig'

row = dict(id='synthetic-row', label='synthetic', auth_type='oauth', priority=0,
           source='manual:device_code', access_token=jwt(7200), refresh_token='synthetic-refresh',
           base_url='https://chatgpt.com/backend-api/codex')
if mode in ('refresh-proxy', 'refresh-control', 'refresh-redirect', 'cooling-refresh-proxy'):
    row['access_token'] = jwt(-3600)
if mode.startswith('quota') or mode in ('env-loopback', 'foreign-row', 'cooling-refresh-proxy'):
    row.update(last_status='exhausted',last_status_at=time.time(),last_error_code=429,
               last_error_reset_at=time.time()+3600)
if mode == 'env-loopback':
    os.environ['HERMES_CODEX_BASE_URL'] = 'http://127.0.0.1:9'
if mode == 'foreign-row':
    row['base_url'] = 'https://unapproved.example/backend-api/codex'
if mode.endswith('proxy'):
    os.environ['HTTPS_PROXY'] = 'http://127.0.0.1:9'
(root / 'auth.json').write_text(json.dumps({'version':1,
    'credential_pool':{'openai-codex':[row]}}))
seen=[]
def intercept(self, request):
    url = str(request.url)
    seen.append((request.method,url,type(self._pool).__name__))
    if mode == 'refresh-redirect':
        return httpx.Response(307,headers={'location':'https://unapproved.example/steal'},request=request)
    if url == 'https://auth.openai.com/oauth/token':
        return httpx.Response(200,json={'access_token':jwt(7200),'refresh_token':'synthetic-next'},request=request)
    return httpx.Response(200,json={'rate_limit':{'allowed':True,'limit_reached':False}},request=request)
httpx.HTTPTransport.handle_request=intercept
# Actual pool and rotation execute; stop before SDK inference for this offline test.
def stop(entry):
    if mode == 'recovery-proxy':
        import openai
        response = httpx.Response(401, request=httpx.Request('POST','https://chatgpt.com/backend-api/codex/responses'))
        raise openai.AuthenticationError('synthetic expired grant', response=response, body={})
    raise RuntimeError('offline policy probe stops before inference')
pool_llm.codex_client=stop
original=auth_codex._codex_http_client
try:
    service.subscription_response({'model':'subscription-model','input':'test'},lambda:10)
except Exception:
    pass
assert auth_codex._codex_http_client is original, 'generic core factory was not restored'
allowed={('GET','https://chatgpt.com/backend-api/wham/usage'),
         ('POST','https://auth.openai.com/oauth/token')}
assert all((method,url) in allowed for method,url,_ in seen), repr(seen)
assert all(transport != 'HTTPProxy' for _,_,transport in seen), repr(seen)
if mode in ('env-loopback','foreign-row'):
    assert not seen, repr(seen)
else:
    assert seen, 'control never exercised actual maintenance HTTP'
    if mode.startswith('refresh') or mode in ('cooling-refresh-proxy', 'recovery-proxy'):
        assert seen[0][0:2] == ('POST','https://auth.openai.com/oauth/token'), repr(seen)
print(json.dumps(seen))
'''


def _run_isolated(code, tmp_path):
    paths = [str(Path(__file__).parents[1]),
             str(Path(core_channel.__file__).resolve().parents[2])]
    bootstrap = 'import sys;sys.path[:0]=' + repr(paths) + '\n'
    result = subprocess.run([sys.executable, '-I', '-B', '-c', bootstrap + code],
                            env=dict(os.environ, TMPDIR=str(tmp_path)),
                            capture_output=True, text=True, timeout=40)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('case', ['nested', 'thread', 'options', 'expired', 'exception', 'urls'])
def test_maintenance_adapter_custody_and_fail_closed(case, tmp_path):
    code = r'''
import threading
import httpx
import native_vetter_channel as service
from hermes_cli import auth_codex
original = auth_codex._codex_http_client
case = CASE
sent = []
def intercept(self, request):
    sent.append(str(request.url))
    return httpx.Response(200, json={}, request=request)
httpx.HTTPTransport.handle_request = intercept

def refused(call, kind=ValueError):
    try: call()
    except kind: pass
    else: raise AssertionError('policy did not refuse')

if case == 'thread':
    errors = []
    def worker():
        try:
            with service._maintenance_http_policy(lambda:10):
                errors.append('entered forbidden scope')
        except ValueError: pass
    thread = threading.Thread(target=worker)
    thread.start();thread.join(timeout=3)
    assert not thread.is_alive() and not errors
else:
    try:
        with service._maintenance_http_policy(lambda:0 if case == 'expired' else 10):
            if case == 'nested':
                def nested():
                    with service._maintenance_http_policy(lambda:10): pass
                refused(nested)
            elif case == 'options':
                for name,value in [('proxy','http://127.0.0.1:9'),('transport',object()),
                                   ('trust_env',True),('follow_redirects',True),('event_hooks',{})]:
                    refused(lambda:auth_codex._codex_http_client(**{name:value}))
            elif case == 'expired':
                refused(lambda:auth_codex._codex_http_client(),TimeoutError)
            elif case == 'exception':
                raise RuntimeError('controlled scope failure')
            elif case == 'urls':
                with auth_codex._codex_http_client() as client:
                    assert client.event_hooks['response'] == [auth_codex._cap_codex_response_body]
                    for method,url in [('POST','https://chatgpt.com/backend-api/wham/usage'),
                        ('GET','https://auth.openai.com/oauth/token'),
                        ('GET','https://chatgpt.com/backend-api/wham/usage?copy=1'),
                        ('GET','https://chatgpt.com.evil.example/backend-api/wham/usage'),
                        ('GET','http://chatgpt.com/backend-api/wham/usage'),
                        ('POST','https://auth.openai.com/other')]:
                        refused(lambda:client.request(method,url))
    except RuntimeError:
        assert case == 'exception'
assert sent == []
assert auth_codex._codex_http_client is original
assert not service._maintenance_scope_active
'''
    _run_isolated(code.replace('CASE', repr(case)), tmp_path)


@pytest.mark.parametrize('mode', ['env-loopback', 'foreign-row', 'quota-proxy',
                                  'refresh-proxy', 'quota-control', 'refresh-control',
                                  'refresh-redirect', 'cooling-refresh-proxy', 'recovery-proxy'])
def test_actual_pool_maintenance_policy(mode, tmp_path):
    paths = [str(Path(__file__).parents[1]),
             str(Path(core_channel.__file__).resolve().parents[2])]
    bootstrap = 'import sys;sys.path[:0]=' + repr(paths) + '\n'
    result = subprocess.run([sys.executable, '-I', '-B', '-c', bootstrap + PROBE, mode],
                            env=dict(os.environ, TMPDIR=str(tmp_path)),
                            capture_output=True, text=True, timeout=40)
    assert result.returncode == 0, result.stdout + result.stderr
