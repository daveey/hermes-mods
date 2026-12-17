"""Inbox's session API over explicitly selected Aurora repositories."""

from __future__ import annotations


class CPSessions:
    _aurora_primary = True

    def __init__(self, home, url, token, *, read_only, preflight=True):
        from hermes_cli.control_plane import ControlPlaneClient
        from persistence.aurora import AuroraBackend, AuroraTransport
        from persistence_assembly import profile_scope

        scope = profile_scope(home=home)
        client = ControlPlaneClient(url, token=token)
        self._backend = AuroraBackend(read_only=read_only, transport=AuroraTransport(client))
        try:
            self._store = self._backend.open(scope)
            # Display-only callers may skip the preflight (an extra
            # list(limit=0) round trip): their reads validate authority on the
            # actual request. Mutation-adjacent callers keep readiness.
            if preflight:
                self._store.ready()
        except BaseException:
            self.close()
            raise

    def close(self):
        self._backend.close()

    def get_session(self, sid):
        row = self._store.sessions.get(sid)
        return None if row is None else row.as_session_row()

    def create_session(self, sid, source, *, model=None, cwd=None):
        from persistence.conversation.sessions import NewSession

        return self._store.sessions.create(NewSession(session_id=sid, source=source, model=model, cwd=cwd))

    def get_messages(self, sid):
        from persistence.conversation.messages import TranscriptRead, TranscriptView

        request = TranscriptRead(view=TranscriptView.ACTIVE)
        return [row.as_wire_row() for row in self._store.messages.read_transcript(sid, request)]

    def append_message(self, sid, role, content):
        from persistence.conversation.messages import NewMessage

        return self._store.messages.append(sid, NewMessage.from_live({"role": role, "content": content}))

    def list_sessions_rich(self, *, cwd_prefix, limit, order_by_last_active, include_archived,
                           include_hidden, include_pinned, exclude_sources=None,
                           include_children=False, include_subagents=False, compact_rows=False):
        from persistence.conversation.sessions import SessionOrder, SessionQuery, SessionWindow

        query = SessionQuery(
            exclude_sources=tuple(exclude_sources or ()),
            cwd_prefix=cwd_prefix,
            include_children=include_children,
            order=SessionOrder.LAST_ACTIVE if order_by_last_active else SessionOrder.STARTED_AT,
            include_archived=include_archived,
            include_hidden=include_hidden,
            include_pinned=include_pinned,
            include_subagents=include_subagents,
        )
        rows = self._store.sessions.list_sessions(query, SessionWindow(limit=limit), compact_rows=compact_rows)
        return [row.as_list_row() for row in rows]

    def set_session_title(self, sid, title):
        return self._store.sessions.set_title(sid, title)

    def set_session_hidden(self, sid, hidden):
        return self._store.sessions.set_hidden(sid, hidden)

    def set_session_read(self, sid, read=True):
        return self._store.sessions.set_read(sid, read)

    def set_session_archived(self, sid, archived):
        return self._store.sessions.set_archived(sid, archived)

    def update_session_cwd(self, sid, cwd):
        return self._store.sessions.update_cwd(sid, cwd)
