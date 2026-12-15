"""Configured train status comments, read in bounded GraphQL batches (no per-PR REST).

Read repository connections rather than search: GitHub's commenter search can omit
open PRs whose app comments are edited in place. Never silently publish a truncated queue.
"""
from __future__ import annotations

import json
import re
import time

try:
    from .github import GitHubError
except ImportError:  # pragma: no cover
    from github import GitHubError

MAX_QUERIES = 12
COMMENTS = 'comments(first: 100%s) { pageInfo { hasNextPage endCursor } nodes { id author { login } createdAt updatedAt body } }'
PR_FIELDS = 'number title url headRefName createdAt body'


def read_prs(gh, r):
    """Complete open-PR/comment inventory or an explicit error; all I/O is budgeted."""
    calls = 0

    def query(q):
        nonlocal calls
        if calls >= MAX_QUERIES:
            raise GitHubError('train backlog pagination budget exceeded')
        rate = gh.rate_for(r.owner) if hasattr(gh, 'rate_for') else gh.rate
        if (rate.graphql_remaining is not None and rate.graphql_remaining < 300
                and (rate.graphql_reset_at is None or time.time() <= rate.graphql_reset_at)):
            raise GitHubError('train backlog deferred: low API budget')
        calls += 1
        data, errors = gh.graphql('query TrainBacklog { ' + q + ' }', owner=r.owner)
        if errors:
            raise GitHubError('train backlog query incomplete')
        return data

    def repository(fields):
        return f'repository(owner: {json.dumps(r.owner)}, name: {json.dumps(r.name)}) {{ {fields} }}'

    prs, cursor = {}, None
    while True:
        after = ', after: ' + json.dumps(cursor) if cursor else ''
        fields = (f'pullRequests(states: OPEN, baseRefName: {json.dumps(r.branch)}, first: 100{after}) '
                  '{ pageInfo { hasNextPage endCursor } nodes { ' + PR_FIELDS + ' ' + COMMENTS % '' + ' } }')
        doc = query(repository(fields))
        conn = (doc.get('repository') or {}).get('pullRequests')
        if not isinstance(conn, dict):
            raise GitHubError('train backlog repository unavailable')
        for p in conn.get('nodes') or []:
            if isinstance(p, dict):
                prs[p['number']] = p
        page = conn.get('pageInfo') or {}
        if not page.get('hasNextPage'):
            break
        if not page.get('endCursor') or page['endCursor'] == cursor:
            raise GitHubError('train backlog invalid PR cursor')
        cursor = page['endCursor']

    # Rare long discussions: paginate all pending comment connections together.
    while True:
        pending = [p for p in prs.values() if (p.get('comments', {}).get('pageInfo') or {}).get('hasNextPage')]
        if not pending:
            return list(prs.values())
        fields = []
        for p in pending:
            cursor = p['comments']['pageInfo'].get('endCursor')
            if not cursor:
                raise GitHubError('train backlog invalid comment cursor')
            fields.append(f'p{p["number"]}: pullRequest(number: {p["number"]}) {{ ' +
                          COMMENTS % (', after: ' + json.dumps(cursor)) + ' }')
        doc = query(repository(' '.join(fields))).get('repository') or {}
        for p in pending:
            conn = (doc.get(f'p{p["number"]}') or {}).get('comments')
            if not isinstance(conn, dict):
                raise GitHubError('train backlog comments unavailable')
            old = p['comments']
            if conn.get('pageInfo', {}).get('hasNextPage') and conn['pageInfo'].get('endCursor') == old['pageInfo'].get('endCursor'):
                raise GitHubError('train backlog repeated comment cursor')
            old['nodes'].extend(conn.get('nodes') or [])
            old['pageInfo'] = conn.get('pageInfo') or {}


def statuses(r, prs):
    """Yield (PR, latest payload, first status creation time); trust only the configured bot."""
    pattern = re.compile(r'<!--\s*' + re.escape(r.train_comment_marker) + r'\s+(\{.*?\})\s*-->', re.S)
    bot = r.train_bot_login.removesuffix('[bot]').lower()
    for p in prs:
        if (p.get('headRefName') or '').startswith(r.train_branch_prefix):
            continue
        found = []
        for c in (p.get('comments') or {}).get('nodes') or []:
            login = ((c.get('author') or {}).get('login') or '').removesuffix('[bot]').lower()
            if login != bot:
                continue
            m = pattern.search(c.get('body') or '')
            if not m:
                continue
            try:
                payload = json.loads(m.group(1))
            except ValueError:
                raise GitHubError(f'train backlog malformed status on #{p["number"]}') from None
            if not isinstance(payload, dict) or payload.get('pr') != p['number']:
                raise GitHubError(f'train backlog invalid status on #{p["number"]}')
            found.append((c, payload))
        if not found:
            continue
        ordered = sorted(found, key=lambda x: (x[0].get('updatedAt') or x[0].get('createdAt') or '', x[0].get('id') or ''))
        latest, payload = ordered[-1]
        if payload.get('done') is True:
            continue
        state = str(payload.get('state') or '').lower()
        if state != 'queued' and not state.startswith(('held', 'in line candidate')) and not payload.get('hold_kind'):
            continue
        last_done = max((i for i, (_, pl) in enumerate(ordered) if pl.get('done') is True), default=-1)
        cycle = ordered[last_done + 1:]
        first = min((c.get('createdAt') for c, _ in cycle if c.get('createdAt')), default=None)
        yield p, payload, first
