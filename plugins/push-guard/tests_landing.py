"""PR-only policy: exercising reads, refusal and the actual CAS write boundary."""
import copy
import importlib.util
from pathlib import Path

import pytest
from validator_fixtures import safe_validator_home, secure_validator_path


def load(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


land = load('land')
guard = load('guard')
HEAD = 'a' * 40


class GitHub:
    def __init__(self):
        self.pr = {'number': 7, 'state': 'open', 'draft': False, 'merged': False,
                   'head': {'sha': HEAD, 'ref': 'topic'},
                   'base': {'ref': 'main', 'sha': 'b' * 40, 'repo': {'full_name': land.REPO}},
                   'user': {'login': 'author'}}
        self.runs = [{'id': 1, 'name': 'tests', 'head_sha': HEAD, 'app': {'id': 9},
                      'check_suite': {'id': 101}, 'status': 'completed', 'conclusion': 'success'}]
        self.statuses = []
        self.comments = []
        self.reviews = [{'id': 1, 'state': 'APPROVED', 'commit_id': HEAD,
                         'user': {'login': 'reviewer', 'type': 'User'},
                         'submitted_at': '2026-01-01T00:00:00Z'}]
        self.files = [{'filename': 'plugins/push-guard/land.py'}]
        self.required = []
        self.rules = []
        self.writes = []
        self.reads = []
        self.error = ''
        self.move = False

    def __call__(self, *args):
        endpoint = args[1]
        self.reads.append(endpoint)
        if self.error and self.error in endpoint:
            raise land.Refused('unreadable')
        if '--method' in args:
            self.writes.append(args)
            self.pr['merged'] = True
            self.pr['state'] = 'closed'
            return {'merged': True}
        if '/issues/7/comments?' in endpoint:
            return copy.deepcopy(self.comments)
        if '/pulls/7/reviews?' in endpoint:
            return copy.deepcopy(self.reviews)
        if '/pulls/7/files?' in endpoint:
            return copy.deepcopy(self.files)
        if endpoint.endswith('/pulls/7'):
            result = copy.deepcopy(self.pr)
            if self.move and self.reads.count(endpoint) > 1:
                result['head']['sha'] = 'c' * 40
            return result
        if '/rules/branches/' in endpoint:
            return self.rules
        if '/branches/main' in endpoint:
            return {'protection': {'required_status_checks': {'contexts': self.required, 'checks': []}}}
        if '/check-runs?' in endpoint:
            return {'check_runs': copy.deepcopy(self.runs)}
        if '/statuses?' in endpoint:
            return self.statuses
        if endpoint == 'graphql':
            return {'data': {'repository': {'pullRequest': {'reviewThreads': {
                'nodes': [], 'pageInfo': {'hasNextPage': False, 'endCursor': None}}}}}}
        if endpoint == 'user':
            return {'login': 'lander'}
        raise AssertionError(args)


def test_green_independent_exact_head_writes_cas_and_reads_back():
    api = GitHub()
    result = land.land(7, HEAD, read=api)
    assert result['merged'] and result['checks']['mode'] == 'all'
    assert len(api.writes) == 1 and f'sha={HEAD}' in api.writes[0]
    assert api.reads[-1].endswith('/pulls/7')


@pytest.mark.parametrize('state', ['failure', 'cancelled', 'neutral', 'skipped', None])
def test_non_success_held(state):
    api = GitHub()
    api.runs[0]['conclusion'] = state
    with pytest.raises(land.Refused):
        land.land(7, HEAD, read=api)
    assert not api.writes


@pytest.mark.parametrize('case', ['pending', 'empty', 'no-review', 'stale', 'self', 'bot', 'dismissed',
                                  'changes-requested', 'head-move', 'wrong-head', 'red-status'])
def test_other_holds(case):
    api = GitHub()
    if case == 'pending': api.runs[0]['status'] = 'in_progress'
    if case == 'empty': api.runs = []
    if case == 'no-review': api.reviews = []
    if case == 'stale': api.reviews[0]['commit_id'] = 'c' * 40
    if case == 'self': api.reviews[0]['user']['login'] = 'author'
    if case == 'bot': api.reviews[0]['user']['type'] = 'Bot'
    if case == 'dismissed': api.reviews[0]['state'] = 'DISMISSED'
    if case == 'changes-requested': api.reviews[0]['state'] = 'CHANGES_REQUESTED'
    if case == 'head-move': api.move = True
    if case == 'wrong-head': api.runs[0]['head_sha'] = 'c' * 40
    if case == 'red-status': api.statuses = [{'id': 2, 'context': 'external', 'state': 'failure'}]
    with pytest.raises(land.Refused):
        land.land(7, HEAD, read=api)
    assert not api.writes


@pytest.mark.parametrize('endpoint', ['/branches/', '/rules/', '/check-runs', '/statuses', '/reviews', 'user'])
def test_unreadable_is_not_no_requirements(endpoint):
    api = GitHub()
    api.error = endpoint
    with pytest.raises(land.Refused):
        land.land(7, HEAD, read=api)
    assert not api.writes


def test_required_checks_select_and_require_matching_app():
    api = GitHub()
    api.required = ['tests']
    api.statuses = [{'id': 2, 'context': 'optional', 'state': 'failure'}]
    assert land.land(7, HEAD, read=api)['checks']['mode'] == 'required'
    api = GitHub()
    api.rules = [{'type': 'required_status_checks', 'parameters': {
        'required_status_checks': [{'context': 'tests', 'integration_id': 10}]}}]
    with pytest.raises(land.Refused): land.land(7, HEAD, read=api)
    assert not api.writes


def test_same_named_jobs_in_distinct_workflows_do_not_hide_failure():
    api = GitHub()
    api.runs[0]['conclusion'] = 'failure'
    api.runs.append({**api.runs[0], 'id': 2, 'check_suite': {'id': 102}, 'conclusion': 'success'})
    with pytest.raises(land.Refused): land.land(7, HEAD, read=api)
    assert not api.writes


@pytest.mark.parametrize('case', ['failure', 'pending', 'distinct-suite'])
def test_configured_required_non_success_never_writes(case):
    api = GitHub()
    api.required = ['tests']
    if case == 'pending':
        api.runs[0].update(status='in_progress', conclusion=None)
    else:
        api.runs[0]['conclusion'] = 'failure'
    if case == 'distinct-suite':
        api.runs.append({**api.runs[0], 'id': 2, 'check_suite': {'id': 102},
                         'conclusion': 'success'})
    with pytest.raises(land.Refused, match='Required check'):
        land.land(7, HEAD, read=api)
    assert not api.writes


@pytest.mark.parametrize('case', ['valid', 'different-pr', 'outstanding-points'])
def test_kanban_receipt_pr_and_points(monkeypatch, safe_validator_home, case):
    monkeypatch.setattr(land.Path, 'home', lambda: safe_validator_home)
    path = safe_validator_home / '.hermes/lib/core-tools/hermes-core-wt-land'
    path.parent.mkdir(parents=True)
    path.write_text('# fixture validator')
    secure_validator_path(path, safe_validator_home)
    receipt = {'verdict': 'approve', 'reviewed_sha': HEAD,
               'reviewed_pr': f'https://github.com/{land.REPO}/pull/7',
               'completed_at': 1767312000, 'non_blocking': []}
    if case == 'different-pr':
        receipt['reviewed_pr'] = f'https://github.com/{land.REPO}/pull/8'
    if case == 'outstanding-points':
        receipt['non_blocking'] = ['Explain the remaining review point']
    monkeypatch.setattr(land, '_exec_validator', lambda *a, **k: {
        'review_gate': lambda *a, **k: receipt,
        'review_reply_guard': lambda *a, **k: (None, '')})
    api = GitHub()
    api.reviews = []  # Only the Kanban receipt supplies approval.
    if case == 'valid':
        assert land.land(7, HEAD, 'review', 'implementation', read=api)['merged']
        assert len(api.writes) == 1
    else:
        match = 'Invalid review receipt' if case == 'different-pr' else 'Unanswered review points'
        with pytest.raises(land.Refused, match=match):
            land.land(7, HEAD, 'review', 'implementation', read=api)
        assert not api.writes


# The review card completed at 2026-01-02T00:00:00Z (Kanban ended_at, epoch seconds).
DONE = 1767312000
MARKER = '<!-- hermes-review-reply -->'


def reply(created_at, body=MARKER + '\ndeclined: rename the helper is wording only', login='implementer', kind='User'):
    return {'id': 1, 'user': {'login': login, 'type': kind}, 'created_at': created_at, 'body': body}


def points_fixture(monkeypatch, safe_validator_home, comments, completed_at=DONE, extra=None, points=None):
    monkeypatch.setattr(land.Path, 'home', lambda: safe_validator_home)
    path = safe_validator_home / '.hermes/lib/core-tools/hermes-core-wt-land'
    path.parent.mkdir(parents=True)
    path.write_text('# fixture validator')
    secure_validator_path(path, safe_validator_home)
    receipt = {'verdict': 'approve', 'reviewed_sha': HEAD, 'completed_at': completed_at,
               'reviewed_pr': f'https://github.com/{land.REPO}/pull/7',
               'non_blocking': ['Nit (non-blocking): rename the helper'] if points is None else points}
    monkeypatch.setattr(land, '_exec_validator', lambda *a, **k: {
        'review_gate': lambda *a, **k: receipt,
        'review_reply_guard': lambda *a, **k: (None, ''), **(extra or {})})
    api = GitHub()
    api.reviews = []
    api.comments = comments
    return api, api


@pytest.mark.parametrize('points', ['rename helper', {'nit': 'rename helper'}, ('rename helper',), True, 1])
def test_malformed_points_refused_despite_valid_late_reply(monkeypatch, safe_validator_home, points):
    api, read = points_fixture(monkeypatch, safe_validator_home, [reply('2026-01-02T00:00:01Z')], points=points)
    with pytest.raises(land.Refused, match='Malformed review points'):
        land.land(7, HEAD, 'review', 'implementation', read=read)
    assert not api.writes


@pytest.mark.parametrize('login', ['', ' ', '\t\n'])
def test_invalid_reply_identity_refused_despite_marked_late_reply(monkeypatch, safe_validator_home, login):
    # Strings keep the removed identity check from failing incidentally in endswith.
    api, read = points_fixture(monkeypatch, safe_validator_home, [reply('2026-01-02T00:00:01Z', login=login)])
    with pytest.raises(land.Refused, match='Unanswered review points'):
        land.land(7, HEAD, 'review', 'implementation', read=read)
    assert not api.writes


@pytest.mark.parametrize('completed_at', [DONE, DONE * 1000, str(DONE), '2026-01-02T00:00:00Z'])
def test_points_answered_after_review_land(monkeypatch, safe_validator_home, completed_at):
    api, read = points_fixture(monkeypatch, safe_validator_home, [reply('2026-01-02T00:00:01Z')], completed_at)
    assert land.land(7, HEAD, 'review', 'implementation', read=read)['merged']
    assert len(api.writes) == 1 and any('/issues/7/comments?' in r for r in api.reads)


@pytest.mark.parametrize('case', ['before', 'same-second', 'bot-type', 'bot-login', 'unmarked', 'no-comments',
                                  'bad-time', 'no-user', 'organization'])
def test_points_unanswered_refused(monkeypatch, safe_validator_home, case):
    comment = {
        'before': reply('2026-01-01T23:59:59Z'),
        'same-second': reply('2026-01-02T00:00:00Z'),
        'bot-type': reply('2026-01-02T00:00:01Z', kind='Bot'),
        'bot-login': reply('2026-01-02T00:00:01Z', login='ci-review[bot]'),
        'unmarked': reply('2026-01-02T00:00:01Z', body='declined: wording only'),
        'bad-time': reply('2026-01-02 00:00:01'),
        'no-user': {**reply('2026-01-02T00:00:01Z'), 'user': None},
        'organization': reply('2026-01-02T00:00:01Z', kind='Organization'),
    }.get(case)
    api, read = points_fixture(monkeypatch, safe_validator_home, [comment] if comment else [])
    with pytest.raises(land.Refused, match='Unanswered review points'):
        land.land(7, HEAD, 'review', 'implementation', read=read)
    assert not api.writes


@pytest.mark.parametrize('completed_at', [None, '', 'soon', True, 0, '2026-01-02T00:00:00'])
def test_points_with_unreadable_completion_refused(monkeypatch, safe_validator_home, completed_at):
    api, read = points_fixture(monkeypatch, safe_validator_home, [reply('2030-01-01T00:00:00Z')], completed_at)
    with pytest.raises(land.Refused, match='completion time is unreadable'):
        land.land(7, HEAD, 'review', 'implementation', read=read)
    assert not api.writes


def test_points_with_unreadable_comments_refused(monkeypatch, safe_validator_home):
    api, read = points_fixture(monkeypatch, safe_validator_home, [reply('2026-01-02T00:00:01Z')])
    api.error = '/issues/7/comments'
    with pytest.raises(land.Refused, match='unreadable'):
        land.land(7, HEAD, 'review', 'implementation', read=read)
    assert not api.writes


def test_installed_thread_guard_is_honored_and_never_posts(monkeypatch, safe_validator_home, capsys):
    calls = []

    def thread_guard(gh, slug, pr, review, text, record=None):
        calls.append((slug, pr, review['non_blocking'], text))
        assert gh.json('api', 'user') == ({'login': 'lander'}, None)
        print('core-wt land: progress line')
        return (1, 'review 9 @aaaaaaaaaa: "body point"') if len(calls) > 1 else (None, '')

    extra = {'review_reply_guard': thread_guard}
    api, read = points_fixture(monkeypatch, safe_validator_home, [reply('2026-01-02T00:00:01Z')], extra=extra)
    assert land.land(7, HEAD, 'review', 'implementation', read=read)['merged']
    assert calls[0] == (land.REPO, {'number': 7}, ['Nit (non-blocking): rename the helper'], '')
    out = capsys.readouterr()
    assert 'progress line' in out.err and 'progress line' not in out.out
    api, read = points_fixture(monkeypatch, safe_validator_home / 'again', [reply('2026-01-02T00:00:01Z')], extra=extra)
    with pytest.raises(land.Refused, match='body point'):
        land.land(7, HEAD, 'review', 'implementation', read=read)
    assert not api.writes


INSTALLED = Path.home() / '.hermes/lib/core-tools/hermes-core-wt-land'


@pytest.mark.skipif(not INSTALLED.is_file(), reason='installed hermes-core-wt-land validator absent (CI: no core)')
@pytest.mark.parametrize('case', ['after', 'before', 'bot'])
def test_installed_review_reply_guard_parity(monkeypatch, safe_validator_home, case):
    """The real installed review_reply_guard agrees with points_answered on the same thread."""
    real = land.runpy.run_path(str(INSTALLED), run_name='push_guard_review_validator')
    comment = {'after': reply('2026-01-02T00:00:01Z'), 'before': reply('2026-01-01T23:59:59Z'),
               'bot': reply('2026-01-02T00:00:01Z', login='ci-review[bot]', kind='Bot')}[case]
    extra = {'review_reply_guard': real['review_reply_guard']}
    api, read = points_fixture(monkeypatch, safe_validator_home, [comment], extra=extra)

    class Reader:
        def json(self, *args, **kwargs):
            return read(*args), None

    receipt = {'id': 'review', 'completed_at': DONE, 'non_blocking': ['Nit (non-blocking): rename the helper']}
    code, _ = real['review_reply_guard'](Reader(), land.REPO, {'number': 7}, receipt, '')
    assert (code is None) == (case == 'after')
    if case == 'after':
        assert land.land(7, HEAD, 'review', 'implementation', read=read)['merged']
    else:
        with pytest.raises(land.Refused, match='Unanswered review points'):
            land.land(7, HEAD, 'review', 'implementation', read=read)
        assert not api.writes


@pytest.mark.parametrize('case', ['not-merged', 'changed-head'])
def test_successful_put_requires_verified_readback(case):
    api = GitHub()

    def read(*args):
        result = api(*args)
        # Leave both preflight reads and the successful PUT untouched.
        if api.writes and args[1] == f'repos/{land.REPO}/pulls/7':
            if case == 'not-merged':
                result['merged'] = False
            else:
                result['head']['sha'] = 'c' * 40
        return result

    with pytest.raises(land.Refused, match='exact PR readback is unverified; do not retry blindly'):
        land.land(7, HEAD, read=read)
    assert len(api.writes) == 1
    assert f'sha={HEAD}' in api.writes[0]
    assert api.reads[-1] == f'repos/{land.REPO}/pulls/7'


def test_newer_failure_wins_over_old_success():
    api = GitHub()
    api.runs.append({**api.runs[0], 'id': 2, 'conclusion': 'failure'})
    with pytest.raises(land.Refused): land.land(7, HEAD, read=api)
    assert not api.writes


@pytest.mark.parametrize('command', [
    'gh pr merge 7 -R daveey/hermes-mods --rebase',
    'gh pr merge 7 -R daveey/hermes-mods --auto',
    'gh -R daveey/hermes-mods pr merge 7',
    'GH_REPO=daveey/hermes-mods gh pr merge 7',
    'env GH_REPO=daveey/hermes-mods gh pr merge 7',
    'export GH_REPO=daveey/hermes-mods; gh pr merge 7',
    'bash -c "gh pr merge 7 -R daveey/hermes-mods"',
    'gh api -X PUT repos/daveey/hermes-mods/pulls/7/merge',
    'curl -X PUT https://api.github.com/repos/daveey/hermes-mods/pulls/7/merge',
])
def test_raw_merges_held_without_config(command):
    assert 'land.py' in guard.check_shell(command, '/', guards=[])


def test_python_rest_held_without_config():
    assert 'land.py' in guard.check_python(
        'requests.put("https://api.github.com/repos/daveey/hermes-mods/pulls/7/merge")', '/', guards=[])


def test_direct_push_and_other_repo_unaffected():
    assert guard.check_shell('git push origin HEAD:main', '/', guards=[]) is None
    assert guard.check_shell('gh pr merge 7 -R example/other', '/', guards=[]) is None


def test_kanban_adapter_requires_validator_and_exact_receipt(monkeypatch, safe_validator_home):
    monkeypatch.setattr(land.Path, 'home', lambda: safe_validator_home)
    api = GitHub()
    with pytest.raises(land.Refused, match='unavailable'):
        land.land(7, HEAD, 'review', 'implementation', read=api)
    assert not api.writes
    path = safe_validator_home / '.hermes/lib/core-tools/hermes-core-wt-land'
    path.parent.mkdir(parents=True)
    path.write_text('# fixture validator')
    secure_validator_path(path, safe_validator_home)
    calls = []

    def validate(reader, repo, pr, head, branch, base, task, **kwargs):
        calls.append((repo, pr, head, branch, base, task, kwargs))
        assert reader.json('api', 'user') == ({'login': 'lander'}, None)
        return {'verdict': 'approve', 'reviewed_sha': head,
                'reviewed_pr': f'https://github.com/{repo}/pull/7'}

    monkeypatch.setattr(land, '_exec_validator', lambda *a, **k: {
        'review_gate': validate, 'review_reply_guard': lambda *a, **k: (None, '')})
    assert land.land(7, HEAD, 'review', 'implementation', read=api)['merged']
    assert calls[0][-1] == {'impl_task': 'implementation', 'approved_sha': '', 'pr_reuse_s': 0.0}
    api = GitHub()
    monkeypatch.setattr(land, '_exec_validator', lambda *a, **k: {
        'review_gate': lambda *a, **k: {'verdict': 'approve', 'reviewed_sha': 'c' * 40},
        'review_reply_guard': lambda *a, **k: (None, '')})
    with pytest.raises(land.Refused): land.land(7, HEAD, 'review', 'implementation', read=api)
    assert not api.writes


def test_registered_hook_holds_classifier_errors(monkeypatch):
    spec = importlib.util.spec_from_file_location('landing_plugin', Path(__file__).with_name('__init__.py'))
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    monkeypatch.setattr(plugin.guard, '_gql_repo', lambda *_: (_ for _ in ()).throw(ValueError('bad JSON')))
    result = plugin._pre_tool_call('terminal', {'command': 'gh api graphql -f query=mergePullRequest'})
    assert result['action'] == 'block'


def test_lander_cannot_approve_and_later_dismissal_wins():
    api = GitHub()
    api.reviews[0]['user']['login'] = 'lander'
    with pytest.raises(land.Refused): land.land(7, HEAD, read=api)
    api = GitHub()
    api.reviews.append({**api.reviews[0], 'id': 2, 'state': 'DISMISSED'})
    with pytest.raises(land.Refused): land.land(7, HEAD, read=api)
    assert not api.writes


@pytest.mark.parametrize('payload', [{}, {'contexts': [], 'checks': {}},
    {'contexts': [], 'checks': [None]}, {'contexts': [], 'checks': [{'context': 'tests', 'app_id': '9'}]}])
def test_malformed_classic_inventory_never_writes(payload):
    api = GitHub()
    def read(*args):
        if '/branches/main' in args[1]:
            return {'protection': {'required_status_checks': payload}}
        return api(*args)
    with pytest.raises(land.Refused): land.land(7, HEAD, read=read)
    assert not api.writes


@pytest.mark.parametrize('rule', [{}, {'type': 'required_status_checks', 'parameters': {'required_status_checks': {}}}])
def test_malformed_rules_never_write(rule):
    api = GitHub()
    api.rules = [rule]
    with pytest.raises(land.Refused): land.land(7, HEAD, read=api)
    assert not api.writes


@pytest.mark.parametrize('app', [None, {}, {'id': None}, {'id': True}, {'id': '9'}])
def test_malformed_check_app_never_writes(app):
    api = GitHub()
    api.runs[0]['app'] = app
    with pytest.raises(land.Refused): land.land(7, HEAD, read=api)
    assert not api.writes


@pytest.mark.parametrize('stamp', [None, '', 'zzzz', '2026-01-01', '2026-01-01T00:00:00'])
def test_invalid_review_time_cannot_mask_dismissal(stamp):
    api = GitHub()
    api.reviews[0]['submitted_at'] = stamp
    api.reviews.append({**api.reviews[0], 'id': 2, 'state': 'DISMISSED',
                        'submitted_at': '2026-01-02T00:00:00Z'})
    with pytest.raises(land.Refused): land.land(7, HEAD, read=api)
    assert not api.writes


@pytest.mark.parametrize('exe', ['gh', '/usr/bin/gh'])
@pytest.mark.parametrize('call', ['subprocess.run({argv})', 'subprocess.Popen({argv})',
                                  'asyncio.create_subprocess_exec(*{argv})'])
def test_python_literal_argv_raw_merge_held(exe, call):
    argv = repr([exe, 'pr', 'merge', '7', '-R', land.REPO])
    code = call.format(argv=argv)
    assert 'land.py' in guard.check_python(code, '/', guards=[])
    spec = importlib.util.spec_from_file_location('argv_plugin', Path(__file__).with_name('__init__.py'))
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    assert plugin._pre_tool_call('execute_code', {'code': code})['action'] == 'block'


@pytest.mark.parametrize('value', [True, False, -1, 0, '1', None, 1.5])
@pytest.mark.parametrize('field', ['run', 'suite', 'status', 'review'])
def test_malformed_evidence_ids_never_write(field, value):
    api = GitHub()
    if field == 'run': api.runs[0]['id'] = value
    if field == 'suite': api.runs[0]['check_suite']['id'] = value
    if field == 'status': api.statuses = [{'id': value, 'context': 'external', 'state': 'success'}]
    if field == 'review': api.reviews[0]['id'] = value
    with pytest.raises(land.Refused): land.land(7, HEAD, read=api)
    assert not api.writes


@pytest.mark.parametrize('value', [True, 123, None, '', '  ', [], {}])
@pytest.mark.parametrize('field', ['run', 'status', 'review'])
def test_malformed_evidence_names_never_write(field, value):
    api = GitHub()
    if field == 'run': api.runs[0]['name'] = value
    if field == 'status': api.statuses = [{'id': 2, 'context': value, 'state': 'success'}]
    if field == 'review': api.reviews[0]['user']['login'] = value
    with pytest.raises(land.Refused): land.land(7, HEAD, read=api)
    assert not api.writes


@pytest.mark.parametrize('repo', [land.REPO, None])
def test_graphql_held_without_config(monkeypatch, repo):
    monkeypatch.setattr(guard, '_gql_repo', lambda *_: repo)
    assert guard.check_shell("gh api graphql -f 'query=mutation{mergePullRequest(input:{pullRequestId: \"PR_test123\"}){clientMutationId}}'", '/', guards=[])
