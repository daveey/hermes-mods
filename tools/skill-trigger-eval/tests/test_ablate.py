import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ablate
import trigger_eval


@pytest.fixture
def setup(tmp_path):
    home = tmp_path / 'source'
    (home / 'skills').mkdir(parents=True)
    skill = tmp_path / 'five-whys' / 'SKILL.md'
    skill.parent.mkdir()
    skill.write_text('---\nname: five-whys\ndescription: Ask why.\n---\nTrace causes.\n')
    (skill.parent / 'references').mkdir()
    (skill.parent / 'references' / 'detail.md').write_text('Evidence matters.')
    (home / 'skills/.usage.json').write_text(json.dumps({'five-whys': {'use_count': 20}}))
    asks = tmp_path / 'mined.json'
    asks.write_text(json.dumps({'five-whys': ['Why does the example keep failing?']}))
    return home, skill, asks


def fake_call(url, body, **kw):
    if len(body['messages']) == 1:
        return {'content': [{'type': 'tool_use', 'id': 't1', 'name': 'skill_view',
                             'input': {'name': 'five-whys'}}], 'usage': {'input_tokens': 10, 'output_tokens': 3}}, 'subscription'
    return {'content': [{'type': 'text', 'text': 'Check the causal evidence before inferring a root cause.'}],
            'stop_reason': 'end_turn', 'usage': {'input_tokens': 12, 'output_tokens': 9}}, 'subscription'


def test_argparse_three_arms_and_version_replay(setup, tmp_path):
    home, skill, asks = setup
    for mode in ('ablate', 'versions'):
        out = tmp_path / (mode + '.json')
        extra = [] if mode == 'ablate' else ['--before', str(skill.parent), '--after', str(skill.parent)]
        with patch.object(ablate.render_index, 'skill_paths', return_value={'five-whys': skill}), \
             patch.object(ablate.render_index, 'render_live', return_value='skill index'), \
             patch.object(ablate.router, 'call', side_effect=fake_call), \
             patch.object(ablate, 'judge', return_value={'winner': 'tie', 'reason': 'Equal'}) as judge:
            assert trigger_eval.main(['--home', str(home), 'ablate', '--skill', 'five-whys', '--n', '1',
                                      '--mine-db', str(asks), '--out', str(out), *extra]) == 0
        data = json.loads(out.read_text())
        assert data['status'] == 'complete'
        row = data['rows'][0]
        assert set(row['arms']) == ({'normal', 'disabled', 'normal_repeat'} if mode == 'ablate'
                                   else {'before', 'after', 'before_repeat'})
        for name, arm in row['arms'].items():
            assert arm['turns'] == 2 and arm['tool_calls'] == 1
            assert arm['tool_errors'] == (1 if name == 'disabled' else 0)
            assert arm['input_tokens'] == 22 and arm['output_tokens'] == 12
            assert arm['loaded'] == ([] if name == 'disabled' else ['five-whys'])
        assert len({arm['home'] for arm in row['arms'].values()}) == 3
        assert judge.call_count == 2
        assert data['document_budget'] == 3
        for arm in row['arms'].values():
            assert arm['documents_read'] <= 3
            assert arm['snapshot_sha256'] in data['document_manifests']
            assert 'references/detail.md' in arm['skill_documents']['files']
        assert out.stat().st_mode & 0o077 == 0
        assert not (tmp_path / (out.stem + '-homes')).exists()


def test_insufficient_real_asks_no_padding(setup, tmp_path):
    home, skill, asks = setup
    with patch.object(ablate.render_index, 'skill_paths', return_value={'five-whys': skill}), \
         pytest.raises(ValueError, match='need 10 distinct mined asks'):
        trigger_eval.main(['--home', str(home), 'ablate', '--skill', 'five-whys', '--n', '10',
                          '--mine-db', str(asks), '--out', str(tmp_path/'r.json')])


def test_duplicate_source_asks_not_repeated(setup):
    _, _, asks = setup
    asks.write_text(json.dumps({'five-whys': ['Why does it fail?'] * 10}))
    assert ablate.asks_from_sources([str(asks), str(asks)], 10) == {'five-whys': ['Why does it fail?']}


def test_disabled_and_traversal(setup, tmp_path):
    _, skill, _ = setup
    home = tmp_path/'trial'
    ablate.snapshot({'five-whys': skill}, home, 'five-whys', disabled=True)
    assert 'five-whys' in (home/'config.yaml').read_text()
    with pytest.raises(ValueError, match='invalid skill name'):
        ablate.view(home, {'name': '', 'file_path': 'five-whys/SKILL.md'})
    with pytest.raises(ValueError, match='disabled'):
        ablate.view(home, {'name': 'five-whys'})
    (home/'config.yaml').write_text('skills:\n  disabled: []\n')
    assert ablate.view(home, {'name': 'five-whys', 'file_path': 'references/detail.md'}) == 'Evidence matters.'
    for path in ('../../../config.yaml', '/etc/passwd', '../other/SKILL.md'):
        with pytest.raises(ValueError):
            ablate.view(home, {'name': 'five-whys', 'file_path': path})


def test_top_ten_and_paired_versions(setup):
    home, _, _ = setup
    assert ablate.top_skills(home) == ['five-whys']
    with pytest.raises(ValueError, match='together'):
        trigger_eval.main(['ablate', '--before', 'before.md'])


def test_failed_result_and_turn_limit(setup, tmp_path):
    home, skill, asks = setup
    out = tmp_path/'failed.json'
    with patch.object(ablate.render_index, 'skill_paths', return_value={'five-whys': skill}), \
         patch.object(ablate.render_index, 'render_live', return_value='index'), \
         patch.object(ablate.router, 'call', side_effect=fake_call), \
         patch.object(ablate, 'judge') as judge, pytest.raises(RuntimeError, match='incomplete'):
        trigger_eval.main(['--home', str(home), 'ablate', '--n', '1', '--max-turns', '1',
                          '--mine-db', str(asks), '--out', str(out)])
    assert json.loads(out.read_text())['status'] == 'failed'
    judge.assert_not_called()


def test_judge_blind_and_mapped():
    import subprocess
    captured = {}
    def run(argv, **kw):
        captured.update(argv=argv, **kw)
        return subprocess.CompletedProcess(argv, 0, '{"winner":"A","reason":"Better grounded"}', '')
    with patch.object(ablate.subprocess, 'run', side_effect=run):
        data = ablate.judge('ask', {'answer': 'answer one'}, {'answer': 'answer two'}, 'pool', 'model', 7)
    prompt = json.loads(captured['input'])
    assert set(prompt) == {'ask','A','B'}
    assert data['winner'] == data['presentation'][0]
    assert '--provider' in captured['argv'] and 'openai' in captured['argv']


@pytest.mark.parametrize('batch_size', [1, 5])
def test_document_budget_enforced_across_turns_and_parallel_calls(setup, tmp_path, batch_size):
    _, skill, _ = setup
    home = tmp_path / 'trial'
    ablate.snapshot({'five-whys': skill}, home, 'five-whys')
    returned = []
    calls_sent = 0
    def call(url, body, **kw):
        nonlocal calls_sent
        if len(body['messages']) > 1:
            returned.extend(body['messages'][-1]['content'])
        if calls_sent >= 5:
            return {'content': [{'type': 'text', 'text': 'Answer'}], 'stop_reason': 'end_turn'}, 'pool'
        size = min(batch_size, 5 - calls_sent)
        blocks = [{'type': 'tool_use', 'id': str(calls_sent + i), 'name': 'skill_view',
                   'input': {'name': 'five-whys'}} for i in range(size)]
        calls_sent += size
        return {'content': blocks}, 'pool'
    with patch.object(ablate.router, 'call', side_effect=call), \
         patch.object(ablate, 'view', wraps=ablate.view) as view:
        result = ablate.replay(home, '', 'ask', 'model', 'url', 8, 100)
    assert result['status'] == 'complete'
    assert view.call_count == 3
    assert result['documents_read'] == 3
    assert result['tool_calls'] == 5 and result['tool_errors'] == 2
    assert [r['is_error'] for r in returned] == [False, False, False, True, True]
    assert all('budget exhausted' in r['content'] for r in returned if r['is_error'])


def test_version_reference_only_change_has_distinct_manifest(setup, tmp_path):
    _, skill, _ = setup
    import shutil
    other = tmp_path / 'after'
    shutil.copytree(skill.parent, other)
    (other / 'references/detail.md').write_text('Different guidance.')
    before_home, after_home = tmp_path / 'before-home', tmp_path / 'after-home'
    for home, version in [(before_home, skill.parent), (after_home, other)]:
        ablate.snapshot({'five-whys': skill}, home, 'five-whys', version=version)
    before = ablate.document_manifest(before_home / 'skills/five-whys')
    after = ablate.document_manifest(after_home / 'skills/five-whys')
    assert before['files']['SKILL.md'] == after['files']['SKILL.md']
    assert before['files']['references/detail.md'] != after['files']['references/detail.md']
    assert before['sha256'] != after['sha256']
    assert before == ablate.document_manifest(before_home / 'skills/five-whys')


@pytest.mark.parametrize('sub', ['references', 'templates', 'assets'])
@pytest.mark.parametrize('versioned', [False, True])
def test_snapshot_rejects_symlinked_support_directory(setup, tmp_path, sub, versioned):
    _, skill, _ = setup
    import shutil
    external = tmp_path / 'external'
    external.mkdir()
    (external / 'private.md').write_text('Must never be copied or sent to inference.')
    directory = skill.parent / sub
    if directory.exists():
        shutil.rmtree(directory)
    directory.symlink_to(external, target_is_directory=True)
    home = tmp_path / 'snapshot'
    ablate.snapshot({'five-whys': skill}, home, 'five-whys',
                    version=skill.parent if versioned else None)
    assert (home / 'skills/five-whys/SKILL.md').is_file()
    assert not (home / 'skills/five-whys' / sub).exists()
    assert not any(p.name == 'private.md' for p in home.rglob('*.md'))
