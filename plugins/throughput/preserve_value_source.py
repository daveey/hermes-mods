"""Preserve a historical value source generation, never merge operational history.

Default is validation-only. --commit adds an immutable receipt; full readback is
mandatory. Does not move sources, claim operational parity or authorize retirement.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
from urllib.request import Request, urlopen

if __package__:
    from . import sqlite_cp, value_generation as codec
else:
    import sqlite_cp
    import value_generation as codec

PREFIX = '/v1/stores/value-source/generations'


def call(url, token, path, body=None):
    guard = sqlite_cp._load('aurora_cp.py')
    refusal = guard.live_cp_refusal_message(url)
    if refusal:
        raise RuntimeError(refusal)
    request = Request(url + path, data=None if body is None else codec.canonical(body),
                      headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    with urlopen(request, timeout=120) as response:
        return json.load(response)


def preserve(path, *, identity_home, source_id, host, url, token, expected_sha256, commit=False):
    payload, document = codec.capture(path, host=host, home=str(identity_home), source_id=source_id)
    if document['files']['']['sha256'] != expected_sha256:
        raise RuntimeError('main source SHA256 differs from approved original')
    result = call(url, token, PREFIX, dict(payload, commit=commit))
    if result.get('generation_id') != payload['generation_id'] or result.get('committed') is not commit:
        raise RuntimeError('invalid preservation receipt')
    if result.get('operational_parity') is not False or result.get('operational_imported_rows') != 0:
        raise RuntimeError('unexpected operational authority claim')
    if commit:
        remote = call(url, token, PREFIX + '/' + payload['generation_id'])
        if (remote.get('identity') != payload['identity'] or remote.get('bundle') != payload['bundle']
                or remote.get('document') != document or remote.get('generation_id') != payload['generation_id']):
            raise RuntimeError('complete source readback differs')
        result['full_readback_verified'] = True
        result['comparison'] = call(url, token, PREFIX + '/' + payload['generation_id'] + '/comparison')
    result['files'] = document['files']
    result['retirement_authorized'] = False
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', type=Path, required=True)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--source-id', required=True, help='stable operator-assigned physical source identity')
    parser.add_argument('--host', default=socket.gethostname())
    parser.add_argument('--expect-main-sha256', required=True)
    parser.add_argument('--receipt', type=Path, required=True, help='new private receipt file (never overwrites)')
    parser.add_argument('--commit', action='store_true')
    args = parser.parse_args()
    home = args.home.resolve(strict=True)
    cfg = sqlite_cp.config(home / 'cache/throughput/value.sqlite', 'cache/throughput/value.sqlite', 'HERMES_AURORA_VALUE')
    if cfg is None:
        parser.error('home is not a selected CP home')
    # Reserve private output BEFORE any external write. A failed run leaves a
    # private empty file, not an unrecorded committed operation. Retry is idempotent.
    fd = os.open(args.receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as output:
        result = preserve(args.source, identity_home=home, source_id=args.source_id, host=args.host,
                          url=cfg[0], token=cfg[1], expected_sha256=args.expect_main_sha256, commit=args.commit)
        json.dump(result, output, sort_keys=True, indent=2)
        output.write('\n')
    print(json.dumps({'generation_id': result['generation_id'], 'committed': args.commit,
                      'full_readback_verified': result.get('full_readback_verified', False),
                      'operational_parity': False, 'retirement_authorized': False,
                      'receipt': str(args.receipt.resolve())}, sort_keys=True))


if __name__ == '__main__':
    main()
