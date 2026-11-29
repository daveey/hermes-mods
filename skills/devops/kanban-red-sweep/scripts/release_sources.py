#!/usr/bin/env python3
"""Read protocol v1 for release_supervisor. Native adapter only invokes supported reads.

Run under the installed Hermes interpreter at the canonical HOME/profile. Remote
transports must already be authorized and preserve this reader's JSON stdin/stdout.
No grant, release, session resume, comment or Board mutation route is implemented.
"""
import argparse
import json
import sys
from urllib.parse import quote

from release_supervisor import VERSION, require, text


class NativeReader:
    def __init__(self, home, profile, hub, board_names, sessions):
        self.home, self.profile, self.hub = home, profile, hub
        self.boards = sorted(set(board_names))
        self.sessions = sessions
        require(hub.ident.gateway == home, 'reader is not canonical home')

    def _reply(self, **fields):
        return dict(version=VERSION, home=self.home, profile=self.profile, **fields)

    def _summary(self, row, revision=None):
        require(isinstance(row, dict) and text(row.get('id')))
        if row.get('created_on') != self.home or row.get('deleted_at') is not None:
            return None
        if row.get('status') in ('done', 'archived'):
            return None
        # Event/row version invalidation is advisory, never native release authority.
        rev = str(revision if revision is not None else row.get('version', ''))
        require(text(rev), 'task version missing')
        return dict(task=row['id'], episode=row.get('containment_episode') or 'unresolved', revision=rev)

    def __call__(self, request):
        require(request.get('version') == VERSION)
        op = request.get('op')
        n = request.get('limit', 100)
        require(type(n) is int and 1 <= n <= 200)
        if op == 'catalog':
            cursor = request.get('cursor') or 0
            require(type(cursor) is int and cursor >= 0)
            rows = [dict(board=b, kind='tasks') for b in self.boards]
            rows.append(dict(board='@sessions', kind='sessions'))
            nxt = min(cursor+n, len(rows))
            return self._reply(streams=rows[cursor:nxt], next=nxt, more=nxt < len(rows),
                gaps=['native_catalog_selected_boards_only; unsynced boards require an enrolled reader'])
        if op == 'receipt':
            # There is intentionally no guessed native receipt route or blind write retry.
            return self._reply(operation_id=request['operation_id'], outcome='unknown')
        board = request.get('board')
        if op == 'detail':
            require(board in self.boards and text(request.get('task')))
            task_id = request['task']
            data = self.hub._call('GET', '/v2/boards/' + quote(board, safe='') + '/tasks/' +
                                  quote(task_id, safe='') + '/execution-evidence', max_response_bytes=1048576)
            require(data.get('version') == 1 and data.get('board') == board and data.get('task_id') == task_id)
            require(data.get('events_complete') is True and data.get('runs_complete') is True)
            task = data['task']
            require(task.get('id') == task_id and task.get('created_on') == self.home)
            summary = self._summary(task) or dict(task=task_id, episode=task.get('containment_episode') or 'unresolved', revision=str(task['version']))
            # execution-evidence does NOT certify current complete owner comments, private safety,
            # dependency snapshot or standing dollar reservation. Never infer their absence.
            facts = dict(status=task['status'], holds=[], complete=False,
                         missing=['owner_decisions', 'private_holds', 'dependencies', 'standing_authority'])
            if task.get('containment_episode'):
                facts['holds'].append('containment')
            return self._reply(board=board, **summary, facts=facts)
        require(op == 'page')
        kind, cursor = request.get('kind'), request.get('cursor')
        if kind == 'sessions':
            require(board == '@sessions')
            # The installed CLI GatewayConnection still routes to the TUI contract, which
            # has no paged session.list. Use the supported read-only SessionDB interface;
            # never invent wire fields or resume a session to enumerate it.
            offset = cursor or 0
            require(type(offset) is int and offset >= 0)
            page = self.sessions(dict(limit=n+1, offset=offset, include_hidden=True,
                include_children=True, include_subagents=True, project_compression_tips=False,
                include_archived=False, order_by_last_active=False, compact_rows=True))
            require(isinstance(page, list) and len(page) <= n+1)
            rows = [dict(id=row['id']) for row in page[:n]]
            return self._reply(board=board, kind=kind, rows=rows, next=offset+len(rows), more=len(page)>n)
        require(kind == 'tasks' and board in self.boards)
        if cursor is None or cursor.get('mode') == 'snapshot':
            cursor = cursor or dict(mode='snapshot', after='', head=None)
            page = self.hub.snapshot_page(board, 'tasks', after=cursor['after'], limit=n)
            require(page.get('table') == 'tasks' and type(page.get('head')) is int and type(page.get('more')) is bool)
            require(isinstance(page.get('rows'), list))
            # Pin the first head, then replay the change feed from there to repair any snapshot races.
            head = page['head'] if cursor['head'] is None else cursor['head']
            rows = [v for v in (self._summary(r) for r in page['rows']) if v is not None]
            require(not page['more'] or text(page.get('next')) and page['next'] != cursor['after'])
            nxt = dict(mode='snapshot', after=page['next'], head=head) if page['more'] else dict(mode='changes', since=head)
            return self._reply(board=board, kind=kind, rows=rows, next=nxt, more=True)
        require(cursor.get('mode') == 'changes' and type(cursor.get('since')) is int)
        page = self.hub.changes(board, cursor['since'], limit=n)
        require(isinstance(page.get('changes'), list) and type(page.get('more')) is bool)
        require(type(page.get('next')) is int and page['next'] >= cursor['since'])
        rows = []
        for change in page['changes']:
            require(isinstance(change, dict))
            # Native feed contract is fields, not a snapshot's row envelope.
            fields = change.get('fields') or {}
            require(isinstance(fields, dict))
            if change.get('table') == 'tasks':
                if change.get('op') == 'delete' or fields.get('status') in ('done', 'archived') or fields.get('deleted_at') is not None:
                    rows.append(dict(task=change['uid'], terminal=True))
                else:
                    summary = self._summary(dict(fields, id=change['uid']))
                    if summary is not None:
                        rows.append(summary)
            elif change.get('table') in ('task_events', 'task_comments', 'task_links'):
                # Invalidation is not a claimed stop episode; detail resolves the exact identity.
                task = fields.get('task_id') or fields.get('child_id')
                if text(task):
                    rows.append(dict(task=task, episode='unresolved', revision='event:'+str(change['seq']), invalidation=True))
        return self._reply(board=board, kind=kind, rows=rows,
                           next=dict(mode='changes', since=page['next']), more=page['more'])


def installed(home, profile):
    import hermes_bootstrap  # noqa: F401 -- installed dependency environment
    from hermes_cli.kanban_sync_client import Hub, load_identity, board_paths
    from hermes_constants import get_hermes_home
    from hermes_state import SessionDB
    import os
    # A profile argument cannot impersonate another runtime's canonical identity.
    require((os.environ.get('HERMES_PROFILE') or 'default') == profile, 'profile mismatch')
    require(get_hermes_home().is_dir())
    hub = Hub(load_identity(), timeout=4)
    path = get_hermes_home() / 'state.db'
    require(path.is_file(), 'session store unavailable')
    db = SessionDB(db_path=path, read_only=True)
    return NativeReader(home, profile, hub, [b for b, _ in board_paths()],
                        lambda params: db.list_sessions_rich(**params))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', required=True)
    parser.add_argument('--profile', required=True)
    args = parser.parse_args(argv)
    reader = None
    try:
        request = json.loads(sys.stdin.buffer.read(65537))
        reader = installed(args.home, args.profile)
        print(json.dumps(reader(request), sort_keys=True))
        return 0
    except (OSError, ValueError, KeyError, TypeError, ImportError):
        print(json.dumps(dict(version=VERSION, home=args.home, profile=args.profile, error='source_unavailable')))
        return 2
    finally:
        if reader is not None:
            reader.hub.close()


if __name__ == '__main__':
    raise SystemExit(main())
