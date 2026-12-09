"""Execution-claim broker: real RS256 tokens from a throwaway test key, fictional ids.

No test contacts GitHub, the network or a real ledger; JWKS is injected.
"""
import base64
import hashlib
import json
import os
import random
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

from plugins.runners.broker import claims as cb

REPO = 'example/app'
WORKFLOW = '.github/workflows/canary-macos.yml'
REF = 'refs/heads/main'
AUD = 'hermes-runners-claims-example'
SHA = 'a' * 40
WSHA = 'b' * 40
REQ = 'request_' + '1' * 32
NOW = 1_800_000_000


# Cryptographic and policy algorithms remain tested directly. The removed
# durable local ledger cannot be substituted by a permissive fake authority.

def _probable_prime(bits, rng):
    small = [p for p in range(3, 2000, 2) if all(p % q for q in range(3, int(p ** 0.5) + 1, 2))]
    while True:
        candidate = rng.getrandbits(bits) | (1 << (bits - 1)) | 1
        if any(candidate % p == 0 for p in small):
            continue
        d, s = candidate - 1, 0
        while d % 2 == 0:
            d, s = d // 2, s + 1
        for _ in range(24):
            x = pow(rng.randrange(2, candidate - 2), d, candidate)
            if x in (1, candidate - 1):
                continue
            for _ in range(s - 1):
                x = pow(x, 2, candidate)
                if x == candidate - 1:
                    break
            else:
                break
        else:
            return candidate


class Key:
    def __init__(self, seed, kid):
        rng = random.Random(seed)
        self.e, self.kid = 65537, kid
        while True:
            p, q = _probable_prime(1024, rng), _probable_prime(1024, rng)
            phi = (p - 1) * (q - 1)
            if p != q and phi % self.e:
                break
        self.n, self.d = p * q, pow(self.e, -1, phi)

    def jwk(self):
        enc = lambda i: base64.urlsafe_b64encode(i.to_bytes((i.bit_length() + 7) // 8, 'big')).rstrip(b'=').decode()
        return dict(kty='RSA', use='sig', alg='RS256', kid=self.kid, n=enc(self.n), e=enc(self.e))

    def sign(self, message):
        k = (self.n.bit_length() + 7) // 8
        digest = cb._SHA256_DIGEST_INFO + hashlib.sha256(message).digest()
        em = b'\x00\x01' + b'\xff' * (k - 3 - len(digest)) + b'\x00' + digest
        return pow(int.from_bytes(em, 'big'), self.d, self.n).to_bytes(k, 'big')


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()


@pytest.fixture(scope='module')
def key():
    return Key(7, 'kid-example')


@pytest.fixture(scope='module')
def other_key():
    return Key(11, 'kid-example')


def claims(**overrides):
    base = dict(iss=cb.ISSUER, aud=AUD, iat=NOW - 10, nbf=NOW - 10, exp=NOW + 290, repository=REPO,
                repository_owner='example', workflow_ref='%s/%s@%s' % (REPO, WORKFLOW, REF),
                job_workflow_ref='%s/%s@%s' % (REPO, WORKFLOW, REF), ref=REF, sha=WSHA, event_name='workflow_dispatch',
                runner_environment='self-hosted', run_id='4242', run_attempt='1')
    base.update(overrides)
    return {k: v for k, v in base.items() if v is not None}


def token(key, payload=None, header=None):
    header = header or dict(alg='RS256', kid=key.kid, typ='JWT')
    signing = b64(json.dumps(header).encode()) + '.' + b64(json.dumps(payload or claims()).encode())
    return signing + '.' + b64(key.sign(signing.encode()))


def policy(**overrides):
    raw = dict(version=1, audience=AUD, clients=[dict(uid=os.getuid())],
               workflows=[dict(repository=REPO, workflow_path=WORKFLOW, refs=[REF])],
               rate=dict(per_source_per_minute=1000, global_per_minute=1000, intents_per_minute=1000))
    raw.update(overrides)
    return cb.load_policy(raw)


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def refused(fn, code):
    with pytest.raises(cb.Refused) as exc:
        fn()
    assert exc.value.code == code
    return exc.value


@pytest.mark.parametrize('mutate,code', [
    (lambda k, o: token(o), 'token_signature_invalid'),
    (lambda k, o: token(k)[:-4] + 'AAAA', 'token_signature_invalid'),
    (lambda k, o: token(k, header=dict(alg='none', kid=k.kid)), 'token_algorithm_refused'),
    (lambda k, o: token(k, header=dict(alg='HS256', kid=k.kid)), 'token_algorithm_refused'),
    (lambda k, o: token(k, header=dict(alg='RS256', kid=k.kid, jku='https://example.com/keys')), 'token_header_refused'),
    (lambda k, o: token(k, header=dict(alg='RS256', kid='other-kid')), 'signing_key_unknown'),
    (lambda k, o: token(k, claims(iss='https://example.com')), 'token_issuer_invalid'),
    (lambda k, o: token(k, claims(aud='someone-else')), 'token_audience_invalid'),
    (lambda k, o: token(k, claims(aud=[AUD])), 'token_audience_invalid'),
    (lambda k, o: token(k, claims(exp=NOW - 120)), 'token_expired'),
    (lambda k, o: token(k, claims(nbf=NOW + 600)), 'token_time_invalid'),
    (lambda k, o: token(k, claims(iat=NOW - 7200, nbf=NOW - 7200, exp=NOW + 60)), 'token_time_invalid'),
    (lambda k, o: 'not.a.jwt.token', 'token_malformed'),
    (lambda k, o: 'abc', 'token_malformed'),
])
def test_invalid_oidc_is_refused(key, other_key, mutate, code):
    jwks = cb.JWKS(lambda: dict(keys=[key.jwk()]), clock=lambda: NOW)
    refused(lambda: cb.verify_token(mutate(key, other_key), jwks=jwks, audience=AUD, now=NOW), code)


def test_jwks_refresh_is_bounded(key):
    calls = []
    clock = Clock()
    jwks = cb.JWKS(lambda: calls.append(1) or dict(keys=[key.jwk()]), clock=clock)
    for _ in range(5):
        with pytest.raises(cb.Refused):
            jwks.key('unknown')
    assert len(calls) == 1
    clock.now += 61
    with pytest.raises(cb.Refused):
        jwks.key('unknown')
    assert len(calls) == 2


def test_rsa_verify_rejects_short_keys_and_bad_lengths(key):
    msg = b'payload'
    sig = key.sign(msg)
    assert cb.rsa_sha256_verify(key.n, key.e, msg, sig)
    assert not cb.rsa_sha256_verify(key.n, key.e, msg + b'x', sig)
    assert not cb.rsa_sha256_verify(key.n, key.e, msg, sig[1:])
    assert not cb.rsa_sha256_verify(key.n, 17, msg, sig)
    assert not cb.rsa_sha256_verify(2 ** 1023 + 1, 65537, msg, b'\x01' * 128)


def test_policy_validation_rejects_wildcards():
    for bad in (dict(audience='x'), dict(clients=[]), dict(workflows=[dict(repository='*', workflow_path=WORKFLOW, refs=[REF])]),
                dict(workflows=[dict(repository=REPO, workflow_path='../x.yml', refs=[REF])]),
                dict(workflows=[dict(repository=REPO, workflow_path=WORKFLOW, refs=['refs/tags/*'])]),
                dict(rate=dict(unknown=1))):
        with pytest.raises(ValueError):
            policy(**bad)


def test_claims_module_holds_no_management_authority():
    source = open(cb.__file__, encoding='utf-8').read()
    for forbidden in ('operations', 'credentials', 'systemctl', 'subprocess', 'GITHUB_TOKEN'):
        assert forbidden not in source.split('"""', 2)[2]


@pytest.mark.parametrize('source', ['missing', 'existing', 'corrupt'])
def test_local_claim_authority_is_retired_without_opening_or_writing(tmp_path, key, monkeypatch, source):
    import sqlite3
    path = tmp_path / 'ledger.sqlite'
    if source == 'existing':
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE claims(request_id TEXT)')
    elif source == 'corrupt':
        path.write_bytes(b'not a database')
    before = path.read_bytes() if path.exists() else None
    def veto(*a, **kw):
        raise AssertionError('retired claim ledger opened a SQLite engine')
    monkeypatch.setattr(sqlite3, 'connect', veto)
    for _ in range(2):
        with pytest.raises(RuntimeError, match='Local claim ledger retired'):
            cb.Ledger(path, policy(), jwks=cb.JWKS(lambda: dict(keys=[key.jwk()])))
    assert (path.read_bytes() if path.exists() else None) == before


def test_valid_signature_does_not_restore_local_claim_authority(tmp_path, key):
    jwks = cb.JWKS(lambda: dict(keys=[key.jwk()]), clock=lambda: NOW)
    assert cb.verify_token(token(key), jwks=jwks, audience=AUD, now=NOW)['run_id'] == '4242'
    with pytest.raises(RuntimeError, match='Aurora CP claim authority'):
        cb.Ledger(tmp_path / 'ledger.sqlite', policy(), jwks=jwks)
    assert not list(tmp_path.iterdir())


def test_rate_algorithm_is_bounded_and_recovers_after_window():
    clock = Clock()
    rate = cb.RateLimiter(clock=clock)
    assert rate.allow('source', 2)
    assert rate.allow('source', 2)
    assert not rate.allow('source', 2)
    assert rate.allow('other', 2)
    clock.now += 61
    assert rate.allow('source', 2)
