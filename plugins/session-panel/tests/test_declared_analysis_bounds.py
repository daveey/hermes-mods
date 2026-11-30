"""Caller-declared analysis bounds (SOURCE_RECEIPTS.md "Declared analysis bounds").

A full-population receipt window at 78 chats exceeds the fixed node/byte
bounds. The caller may declare larger bounds up to a fixed ceiling; defaults
stay unchanged, input above a declared bound is still refused and the report
records every bound applied. Synthetic fixtures only: no measurement claim.
"""
import json

import pytest

from test_source_analysis import A, R, SEC, served
from contention_snapshot import analysis_bounds

E = A.load_sibling('source_evidence.py')


def padded(log, nodes):
    """Append one screened-out record carrying ``nodes`` extra JSON nodes."""
    width = A.MAX_RECORDS  # largest collection the content bound accepts
    pad = [list(range(width)) for _ in range(nodes // width + 1)]
    return log.rows + [{'schema': 'pad', 'pad': pad}]


def test_defaults_are_unchanged():
    assert (A.MAX_NODES, A.MAX_INPUT_BYTES, A.MAX_LINE_BYTES, A.MAX_LIST) == (
        2_000_000, 256 * 1024 * 1024, 12 * 1024 * 1024, 4096)
    assert E.MAX_NODES == 5_000_000
    assert A.declared_bounds() == dict(max_nodes=A.MAX_NODES, max_input_bytes=A.MAX_INPUT_BYTES,
                                       max_line_bytes=A.MAX_LINE_BYTES, evidence_max_nodes=E.MAX_NODES)


def test_population_refused_by_default_accepted_when_declared_refused_above():
    log, *_ = served()
    log.close(10 * SEC)
    rows = padded(log, A.MAX_NODES)  # more nodes than the default bound
    with pytest.raises(A.AnalysisBounds, match='structural'):
        A.analyze_records(rows, receipts=R, strict_evidence=False)
    report = A.analyze_records(rows, receipts=R, strict_evidence=False, max_nodes=3 * A.MAX_NODES)
    assert report['bounds']['max_nodes'] == 3 * A.MAX_NODES
    assert report['records']['rejected'] == 1  # the pad record is screened, never pooled
    assert not report['inputs_valid']
    with pytest.raises(A.AnalysisBounds, match='structural'):
        A.analyze_records(rows, receipts=R, strict_evidence=False, max_nodes=A.MAX_NODES + 1)


def test_declared_byte_bound_is_applied():
    log, *_ = served()
    log.close(10 * SEC)
    rows = log.rows + [{'schema': 'pad', 'text': 'x' * 4096}]
    with pytest.raises(A.AnalysisBounds, match='byte'):
        A.analyze_records(rows, receipts=R, strict_evidence=False, max_input_bytes=1024)
    report = A.analyze_records(rows, receipts=R, strict_evidence=False, max_input_bytes=64 * 1024 * 1024)
    assert report['bounds']['max_input_bytes'] == 64 * 1024 * 1024


@pytest.mark.parametrize('name,value', [
    ('max_nodes', 0), ('max_nodes', -1), ('max_nodes', True), ('max_nodes', 2.0e6),
    ('max_nodes', A.MAX_DECLARED_NODES + 1), ('max_input_bytes', A.MAX_DECLARED_INPUT_BYTES + 1),
    ('evidence_max_nodes', A.MAX_DECLARED_NODES + 1), ('evidence_max_nodes', '5000000')])
def test_declared_bound_outside_ceiling_fails_closed(name, value):
    log, *_ = served()
    with pytest.raises(A.AnalysisBounds, match='declared'):
        A.analyze_records(log.rows, receipts=R, strict_evidence=False, **{name: value})


def test_report_records_default_bounds():
    log, *_ = served()
    log.close(10 * SEC)
    report = A.analyze_records(log.rows, receipts=R, strict_evidence=False)
    assert report['bounds'] == dict(max_records=A.MAX_RECORDS, max_inclusion_checks=A.MAX_INCLUSION_CHECKS,
                                    max_nodes=A.MAX_NODES, max_input_bytes=A.MAX_INPUT_BYTES,
                                    evidence_max_nodes=E.MAX_NODES, max_list=A.MAX_LIST, max_depth=A.MAX_DEPTH)


def test_strict_audit_receives_declared_evidence_bound():
    log, *_ = served()
    log.close(10 * SEC)
    tight = A.analyze_records(log.rows, receipts=R, evidence_max_nodes=1)
    assert not tight['evidence_valid']
    assert all(a['counts']['max_nodes'] == 1 for a in tight['evidence_audits'].values())
    assert any('record_not_canonical_json' in a['counts']['error_codes'] for a in tight['evidence_audits'].values())
    default = A.analyze_records(log.rows, receipts=R)
    assert all(a['counts']['max_nodes'] == E.MAX_NODES for a in default['evidence_audits'].values())
    assert not any('record_not_canonical_json' in a['counts']['error_codes']
                   for a in default['evidence_audits'].values())


def test_evidence_audit_declared_nodes():
    record = {'x': list(range(100))}
    assert 'record_not_canonical_json' in E.audit([record], max_nodes=50)['counts']['error_codes']
    assert 'record_not_canonical_json' not in E.audit([record], max_nodes=500)['counts']['error_codes']
    assert E.audit([record])['counts']['max_nodes'] == E.MAX_NODES
    for bad in (0, -5, True, 1.5):
        result = E.audit([record], max_nodes=bad)
        assert not result['valid'] and 'invalid_declared_bound' in result['counts']['error_codes']


def test_cli_declared_line_bound(tmp_path, capsys):
    log, *_ = served()
    log.close(10 * SEC)
    p = tmp_path / 'segment.jsonl'
    p.write_text('\n'.join(json.dumps(r) for r in log.rows))
    longest = max(len(json.dumps(r)) for r in log.rows) + 1
    assert A.main([str(p), '--timing-only', '--max-line-bytes', str(longest - 10)]) == 1
    assert json.loads(capsys.readouterr().out)['error'] == 'AnalysisBounds'
    assert A.main([str(p), '--timing-only', '--max-line-bytes', str(longest),
                   '--max-nodes', str(3 * A.MAX_NODES)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['bounds']['max_line_bytes'] == longest and out['bounds']['max_nodes'] == 3 * A.MAX_NODES
    assert A.main([str(p), '--timing-only', '--max-line-bytes', str(A.MAX_DECLARED_LINE_BYTES + 1)]) == 1
    assert json.loads(capsys.readouterr().out)['error'] == 'AnalysisBounds'


def test_harness_bounds_scale_with_population_and_never_shrink_defaults():
    small = analysis_bounds(4)
    assert small == dict(max_nodes=A.MAX_NODES, max_input_bytes=A.MAX_INPUT_BYTES, evidence_max_nodes=E.MAX_NODES)
    big = analysis_bounds(78)
    assert big['max_nodes'] > 19_300_000 and big['evidence_max_nodes'] > 10_200_000
    assert big['max_input_bytes'] > 489 * 1000 * 1000
    A.declared_bounds(**big)  # inside the fixed ceilings
