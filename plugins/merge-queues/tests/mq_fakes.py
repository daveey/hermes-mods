"""Shared fakes: a scripted GitHub transport and GraphQL/REST payload builders (synthetic owners and repos only)."""
import json

NOW = 1_800_000_000.0


def iso(ts):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def check_run(name, status='COMPLETED', conclusion='SUCCESS', started=None, completed=None, run_id=11, job_id=101,
              workflow='CI'):
    return {'__typename': 'CheckRun', 'name': name, 'status': status, 'conclusion': conclusion,
            'startedAt': iso(started) if started else None, 'completedAt': iso(completed) if completed else None,
            'detailsUrl': f'https://github.com/acme/widgets/actions/runs/{run_id}/job/{job_id}',
            'checkSuite': {'workflowRun': {'databaseId': run_id, 'workflow': {'name': workflow}}}}


def rollup(state, *contexts):
    return {'state': state, 'contexts': {'nodes': list(contexts)}}


def mq_entry(pos, number, state, enqueued, roll=None, oid=None):
    return {'position': pos, 'state': state, 'enqueuedAt': iso(enqueued),
            'headCommit': {'oid': oid or f'sha{number}', 'statusCheckRollup': roll},
            'pullRequest': {'number': number, 'title': f'PR {number}', 'url': f'https://github.com/acme/widgets/pull/{number}',
                            'headRefName': f'feature-{number}'}}


def pr(number, created, head=None, draft=False, auto=None, roll=None, body=''):
    return {'number': number, 'title': f'PR {number}', 'url': f'https://github.com/acme/widgets/pull/{number}',
            'isDraft': draft, 'headRefName': head or f'feature-{number}', 'createdAt': iso(created), 'body': body,
            'autoMergeRequest': {'enabledAt': iso(auto)} if auto else None,
            'commits': {'nodes': [{'commit': {'oid': f'sha{number}', 'statusCheckRollup': roll}}]}}


def repo_node(entries=None, open_prs=None, mq=True, strategy='HEADGREEN'):
    node = {'nameWithOwner': 'acme/widgets', 'url': 'https://github.com/acme/widgets',
            'open': {'totalCount': len(open_prs or []), 'nodes': open_prs or []}}
    node['mergeQueue'] = ({'url': 'https://github.com/acme/widgets/queue/main',
                           'configuration': {'mergingStrategy': strategy, 'mergeMethod': 'SQUASH', 'maximumEntriesToMerge': 5},
                           'entries': {'totalCount': len(entries or []), 'nodes': entries or []}} if mq else None)
    return node


def merged_search(*items):
    return {'issueCount': len(items), 'nodes': [
        {'number': n, 'title': f'PR {n}', 'createdAt': iso(c), 'mergedAt': iso(m), 'headRefName': head}
        for n, c, m, head in items]}


class FakeTransport:
    """Answers GraphQL with ``self.graphql`` and REST GETs from ``self.rest`` (path-prefix -> body), with ETags."""

    def __init__(self, graphql=None, rest=None, remaining=4000):
        self.graphql = graphql or {}
        self.rest = rest or {}
        self.remaining = remaining
        self.requests = []
        self.errors = []

    def __call__(self, method, url, headers, body):
        self.requests.append((method, url, dict(headers)))
        rl = {'x-ratelimit-remaining': str(self.remaining), 'x-ratelimit-reset': str(int(NOW) + 3600),
              'x-ratelimit-limit': '5000'}
        if method == 'POST':
            data = dict(self.graphql)
            data.setdefault('rateLimit', {'remaining': self.remaining, 'resetAt': iso(NOW + 3600), 'cost': 3})
            return 200, rl, json.dumps({'data': data, 'errors': self.errors}).encode()
        path = url.split('api.github.com', 1)[1].split('?', 1)[0]
        for prefix in sorted(self.rest, key=len, reverse=True):
            if path == prefix:
                payload = json.dumps(self.rest[prefix]).encode()
                etag = '"%x"' % (hash(payload) & 0xffffffff)
                if headers.get('If-None-Match') == etag:
                    return 304, dict(rl, etag=etag), b''
                return 200, dict(rl, etag=etag), payload
        return 404, rl, b'{}'

    def rest_paths(self):
        return [u.split('api.github.com', 1)[1] for m, u, _ in self.requests if m == 'GET']
