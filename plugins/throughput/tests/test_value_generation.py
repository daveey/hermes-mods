"""Protocol-only fixtures; never contact a configured CP or open live SQLite."""
import base64
import copy
import hashlib
import sqlite3

import pytest
from throughput_under_test import value_generation as codec
from throughput_under_test import preserve_value_source as operator


def source(tmp_path):
    path = tmp_path/'value.sqlite'
    with sqlite3.connect(path) as db:
        for table,key in codec.KEYS.items():
            db.execute('CREATE TABLE '+table+'('+key+',payload)')
        db.execute('INSERT INTO value_items VALUES (?,?)',('literal\x00identity',b'\xff\x00'))
        db.execute('INSERT INTO value_meta VALUES (?,CAST(X\'ff00\' AS TEXT))',('raw-text',))
    return path


def test_original_bytes_raw_cells_identity_and_hashes(tmp_path):
    path=source(tmp_path)
    before=path.read_bytes(),path.stat().st_mtime_ns
    payload,doc=codec.capture(path,host='fixture',home='/fixture',source_id='original')
    assert (path.read_bytes(),path.stat().st_mtime_ns)==before
    assert base64.b64decode(payload['bundle'][''])==before[0]
    assert payload['generation_id']==codec.digest(doc)
    cells=doc['tables']['value_items']['rows'][0]['cells']
    assert cells==[['text',codec.b64(b'literal\x00identity')],['blob',codec.b64(b'\xff\x00')]]
    assert doc['tables']['value_meta']['rows'][0]['cells'][1]==['text',codec.b64(b'\xff\x00')]
    assert codec.reconstruct(payload['bundle'],payload['identity'])==doc
    assert doc['operational_parity'] is False


def test_changed_source_refuses_without_operator_call(tmp_path,monkeypatch):
    path=source(tmp_path)
    original=codec.reconstruct
    def mutate(bundle,identity):
        result=original(bundle,identity)
        with sqlite3.connect(path) as db:
            db.execute("INSERT INTO value_meta VALUES ('late','row')")
        return result
    monkeypatch.setattr(codec,'reconstruct',mutate)
    with pytest.raises(RuntimeError,match='source changed'):
        codec.capture(path,host='fixture',home='/fixture',source_id='original')


def test_wrong_approved_original_hash_never_posts(tmp_path,monkeypatch):
    path=source(tmp_path)
    def forbidden(*args,**kwargs): pytest.fail('must not contact CP')
    monkeypatch.setattr(operator,'call',forbidden)
    with pytest.raises(RuntimeError,match='approved original'):
        operator.preserve(path,identity_home='/fixture',source_id='original',host='fixture',
                          url='http://unused',token='',expected_sha256='0'*64,commit=True)


@pytest.mark.parametrize('corruption',['bundle','document','identity'])
def test_full_readback_failure_is_not_success(tmp_path,monkeypatch,corruption):
    path=source(tmp_path)
    def call(url,token,route,body=None):
        payload,doc=codec.capture(path,host='fixture',home='/fixture',source_id='original')
        if body is not None:
            return dict(generation_id=payload['generation_id'],committed=True,
                        operational_parity=False,operational_imported_rows=0)
        remote=dict(payload,document=doc)
        remote[corruption]={}
        return remote
    monkeypatch.setattr(operator,'call',call)
    with pytest.raises(RuntimeError,match='complete source readback differs'):
        operator.preserve(path,identity_home='/fixture',source_id='original',host='fixture',
                          url='http://unused',token='',expected_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),commit=True)
