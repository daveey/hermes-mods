"""Served admissions retire; unserved ones keep their first-unserved age (B3b, UNACTIVATED).

DESIGN/VALIDATION define the episode as admission -> first successful matching
publication, and BOARD_SNAPSHOT says to acknowledge after an exact-vector
publication. Without acknowledgement a chat keeps ONE admission (same id and
first clock) for the life of the process, so every later change inherits the
cold-start age and receipt ids accumulate toward the custody capacity.
"""
import json
import time

from test_partial_projection import setup, capture, project
from test_source_receipts import receipts, identity


def pending(store, chat):
    """The chat's UNSERVED admission, or None once its exact vector was served."""
    admission = store._admissions.get(chat)
    if admission is not None and getattr(store, '_served', {}).get(chat) == admission.id:
        return None
    return admission


def test_successful_emit_retires_exact_complete_vector_and_next_change_starts_fresh():
    m, store, local, _, (chat,), f = setup(external=False)
    capture(m, store, local, {'S1': 'ready'})
    first = project(f, store, chat)
    result = f.publish_projections(store, {'S1': first})['S1']
    assert result.disposition == 'stored' and result.emit_succeeded
    assert pending(store, chat) is None, 'served exact vector must be acknowledged'
    time.sleep(0.002)
    capture(m, store, local, {'S1': 'running'})
    second = pending(store, chat)
    assert second is not None and second.id != first.admission.id
    assert second.first_admitted_mono_ns > first.admission.first_admitted_mono_ns, \
        'a new change must not inherit the served episode age'
    assert first.admission.receipt_ids[0] not in second.receipt_ids


def test_failed_emit_keeps_original_admission_age():
    m, store, local, _, (chat,), f = setup(external=False)
    capture(m, store, local, {'S1': 'ready'})
    def down(_):
        raise RuntimeError('fixture transport unavailable')
    f.emit = down
    p = project(f, store, chat)
    assert not f.publish_projections(store, {'S1': p})['S1'].emit_succeeded
    held = pending(store, chat)
    assert held is not None and held.id == p.admission.id
    capture(m, store, local, {'S1': 'running'})
    later = pending(store, chat)
    assert later.id == p.admission.id
    assert later.first_admitted_mono_ns == p.admission.first_admitted_mono_ns, 'censored original age retained'


def test_missing_scope_vector_is_never_acknowledged():
    m, store, local, remote, (chat,), f = setup(external=True)
    capture(m, store, local, {'S1': 'ready'})
    p = project(f, store, chat)
    assert p.admission.missing_scopes
    result = f.publish_projections(store, {'S1': p})['S1']
    assert result.emit_succeeded
    held = pending(store, chat)
    assert held is not None and held.id == p.admission.id, 'unknown source keeps the episode open'
    capture(m, store, remote, {'S1': 'ready'})
    complete = project(f, store, chat)
    assert complete.admission.id == p.admission.id and not complete.admission.missing_scopes
    assert f.publish_projections(store, {'S1': complete})['S1'].emit_succeeded
    assert pending(store, chat) is None


def test_newer_receipt_after_publication_is_not_retired_by_older_delivery():
    m, store, local, _, (chat,), f = setup(external=False)
    capture(m, store, local, {'S1': 'ready'})
    p = project(f, store, chat)
    newer = []
    def emit(_):
        # A newer capture lands between storage and transport completion.
        newer.append(capture(m, store, local, {'S1': 'running'}))
    f.emit = emit
    assert f.publish_projections(store, {'S1': p})['S1'].emit_succeeded
    held = pending(store, chat)
    assert held is not None and held.id == p.admission.id
    assert newer[0].receipt.coverage.capture_id in held.receipt_ids


def _receipt_feed(tmp_path, f, *, transformed=None):
    r = receipts()
    log = r.ReceiptLog(tmp_path / 'ack.jsonl', identity=identity())
    def emit(payload):
        raise AssertionError('receipt path must use the exact adapter')
    def with_receipt(payload):
        body = payload if transformed is None else transformed(payload)
        started = time.monotonic_ns()
        return json.dumps(body, separators=(',', ':')).encode(), started, time.monotonic_ns()
    emit.with_receipt = with_receipt
    f.emit = emit
    f.install_receipts(log)
    return log


def test_receipt_path_acknowledges_only_exact_inclusion(tmp_path):
    m, store, local, _, (chat,), f = setup(external=False)
    log = _receipt_feed(tmp_path, f, transformed=lambda payload: {**payload, 'bundles': {}})
    try:
        capture(m, store, local, {'S1': 'ready'})
        p = project(f, store, chat)
        assert f.publish_projections(store, {'S1': p})['S1'].disposition == 'stored'
        assert pending(store, chat) is not None, 'a transform that dropped the model is not inclusion'
        # Exact authenticated catch-up of the same stored publication serves it.
        wire, custody = f.changes_packet(['S1'], since=0, epoch=f.epoch)
        assert custody
        f._receipt_delivered(tuple((v.publication, v.bundle, f._watch_tokens.get('S1')) for v in custody),
                             time.monotonic_ns())
        assert pending(store, chat) is None
    finally:
        assert log.close()


def test_receipt_path_exact_emission_acknowledges(tmp_path):
    m, store, local, _, (chat,), f = setup(external=False)
    log = _receipt_feed(tmp_path, f)
    try:
        capture(m, store, local, {'S1': 'ready'})
        p = project(f, store, chat)
        assert f.publish_projections(store, {'S1': p})['S1'].disposition == 'stored'
        assert pending(store, chat) is None
    finally:
        assert log.close()
