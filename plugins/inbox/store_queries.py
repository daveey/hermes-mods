# Inbox queries implementation; loaded by store.py.
# Shares the facade namespace to preserve path-loading and monkeypatch compatibility.

class _Queries:
    def backfill_social(self, *, apply: bool = False, include_archived: bool = False) -> list[dict[str, Any]]:
        """Move clearly-social cards sitting in the generic fallback cwd (the home dir, or none) into
        this host's `pr` project folder, only with recorded non-explicit cwd provenance and an
        authoritative session ``ended_at``. Legacy unknown provenance and unended/missing sessions
        fail closed regardless of age or message count. Explicit home is a choice too. Other
        directories and archived cards (unless asked) stay put. Dry run unless ``apply``."""
        rt = routing_module()
        target = rt.project_path(self.home)
        out: list[dict[str, Any]] = []
        if not target or not self.exists():
            return out
        side, db = self._side(), self._sessions()
        try:
            rows = side.execute("SELECT session_id, key, title, poster, type, cwd_explicit FROM items").fetchall()
            for r in rows:
                if not rt.is_social(key=r["key"], type=r["type"], title=r["title"] or "", poster=r["poster"]):
                    continue
                s = db.get_session(r["session_id"]) or {}
                cwd = s.get("cwd") or ""
                rec = {"session_id": r["session_id"], "key": r["key"], "from": cwd, "to": target}
                if rt.within(cwd, target):
                    rec["action"] = "already"
                elif s.get("archived") and not include_archived:
                    rec["action"] = "skip:archived"
                elif r["cwd_explicit"] is None:
                    rec["action"] = "skip:unknown-cwd-provenance"
                elif r["cwd_explicit"] != 0:
                    rec["action"] = "skip:explicit-cwd"
                elif cwd and os.path.normpath(cwd) != os.path.normpath(str(Path.home())):
                    rec["action"] = "skip:explicit-cwd"
                elif s.get("ended_at") is None:
                    rec["action"] = "skip:active"
                else:
                    rec["action"] = "moved" if apply else "would-move"
                    if apply:
                        changed = _aurora_move_cwd(db, r["session_id"], s, target, include_archived)
                        if not changed:
                            rec["action"] = "skip:changed"
                out.append(rec)
            return out
        finally:
            side.close()
            self._close(db)

    @staticmethod
    def _session_row(conn, db, sid) -> Optional[dict[str, Any]]:
        return db.get_session(sid)

    @classmethod
    def _snapshot(cls, conn, key, db=None, *, outcome_read=False):
        """Full CAS snapshot by default; only outcome reads may omit refused session enrichment.

        The Inbox query stays outside the exception boundary: an Inbox-store failure is never
        absence or a session-enrichment failure. Degraded reads have no usable CAS revision.
        """
        row = conn.execute("SELECT * FROM inbox.items WHERE key=? ORDER BY updated_at DESC, "
                           "created_at DESC, rowid DESC LIMIT 1", (key,)).fetchone()
        if row is None:
            return None
        item = dict(row)
        session_refused = False
        try:
            raw = db.get_session(item["session_id"])
            # Hash only stored fields: API rows also carry derived, clock-dependent ones (is_active).
            session = {k: raw.get(k) for k in _AURORA_SESSION_KEYS} if raw else None
            messages = [{k: m.get(k) for k in _AURORA_MESSAGE_KEYS}
                        for m in (db.get_messages(item["session_id"]) if raw else [])]
        except Exception as exc:
            if not outcome_read:
                raise
            # Import lazily: public/core-free installs need no persistence package on success.
            try:
                from persistence.core.errors import AuthorityRefusal
            except ImportError:
                raise exc
            if not isinstance(exc, AuthorityRefusal):
                raise
            # Inbox owns its decisions. Do not retry with another owner or inspect projections.
            session_refused = True
            session, messages = None, []
        # Full content, not merely a count/timestamp: edits and deletes also invalidate the token.
        revision = hashlib.sha256(json.dumps([item, session, messages], sort_keys=True,
                                             default=repr).encode()).hexdigest()
        state, outcome = item["state"], item.get("outcome")
        if state == "queuing":
            state, outcome = "open", None
        elif state in ("open", "accepted") and not session_refused:
            if not session or session.get("archived"):
                state, outcome = "archived", outcome or "archived"
            elif state == "open" and not session.get("hidden"):
                state = "accepted"
        elif state == "archived":
            outcome = outcome or "archived"
        result = {"key": item["key"], "session_id": item["session_id"], "state": state,
                "outcome": outcome, "value": None if item["state"] == "queuing" else item.get("outcome_value"),
                "fields": item_fields(item), "at": (item["updated_at"] if item["state"] == "queuing" else
                                                     item.get("resolved_at") or item["updated_at"]),
                "type": item.get("type") or "default", "title": item["title"],
                "task": None if item["state"] == "queuing" else item.get("outcome_task"), "revision": revision,
            "ask": item.get("ask_json"),
                "item_state": item["state"], "updated_at": item["updated_at"],
                "resolved_by": item.get("resolved_by"), "resolved_at": item.get("resolved_at"),
                "message_count": len(messages),
                "last_message_id": messages[-1]["id"] if messages else None}
        if session_refused:
            result.update(session_snapshot={"status": "unavailable", "reason": "authority_refusal"},
                          revision=None, message_count=None, last_message_id=None)
        return result

    def _open_by_key(self, side, db, key) -> Optional[str]:
        for row in side.execute("SELECT session_id FROM items WHERE key=? AND state='open' "
                                "ORDER BY updated_at DESC", (key,)):
            s = db.get_session(row["session_id"])
            if s and not s.get("archived") and s.get("hidden"):
                return row["session_id"]
        return None

    def _accepted_by_key(self, side, db, key) -> Optional[str]:
        for row in side.execute("SELECT session_id FROM items WHERE key=? AND state='accepted' "
                                "ORDER BY updated_at DESC", (key,)):
            s = db.get_session(row["session_id"])
            if s and not s.get("archived"):
                return row["session_id"]
        return None

    def _enforce_cap(self, side, db) -> None:
        items = self._open_items(side, db)
        extra = len(items) - MAX_OPEN
        if extra <= 0:
            return
        read = sorted((i for i in items if not i["unread"]), key=lambda i: i["updated_at"])
        for item in read[:extra]:
            _set_session_archived(db, item["session_id"], True)
            side.execute("UPDATE items SET state='archived', outcome=COALESCE(outcome, 'archived') "
                         "WHERE session_id=?", (item["session_id"],))
        side.commit()

    def _open_items(self, side, db, rows=None) -> list[dict[str, Any]]:
        out = []
        if rows is None:
            rows = side.execute("SELECT * FROM items WHERE state='open' ORDER BY updated_at DESC").fetchall()
        if not rows:
            return out
        for row in rows:
            sid = row["session_id"]
            s = db.get_session(sid)
            if not s:
                continue
            if s.get("archived") or not s.get("hidden"):
                # Archived / un-hidden through another door: the inbox follows the session.
                continue
            last_read = s.get("last_read_at")
            item = dict(row)
            item["unread"] = float(last_read or 0) < float(row["updated_at"])
            item["session_title"] = s.get("title") or row["title"]
            ats = s.get("active_turn_state")
            item["drafting"] = bool(ats is not None and str(ats).strip() not in ("", "idle"))
            # Transcript content can be loaded on demand via GET /peek.
            item["peek_messages"] = []
            item["latest_assistant_text"] = None
            out.append(item)
        return out

    def social_sessions(self, *, _tracked_ids=None, _db=None, _pr_dir=None) -> list[dict[str, Any]]:
        """Discover active non-inbox social drafting sessions inside this home's ``pr`` workspace."""
        rt = routing_module()
        pr_dir = _pr_dir if _pr_dir is not None else rt.project_path(self.home, "pr")
        if not pr_dir:
            return []
        if not self._can_read_sessions():
            return []
        tracked_ids: set[str] = set()
        if _tracked_ids is not None:
            tracked_ids = _tracked_ids
        elif self.exists():
            con = None
            try:
                con = self._pg_bridge().read_connection(self.home, timeout=2)
                tracked_ids = {str(r[0]) for r in con.execute("SELECT session_id FROM items") if r and r[0]}
                try:
                    tracked_ids |= {str(r[0]) for r in con.execute("SELECT session_id FROM discussions") if r and r[0]}
                except storage.OperationalError:
                    pass
            except Exception:
                tracked_ids = set()
            finally:
                if con is not None:
                    try:
                        con.close()
                    except Exception:
                        pass
        try:
            db = _db if _db is not None else self._reader()
        except Exception:
            return []
        try:
            if callable(getattr(db, "list_sessions_rich", None)):
                cand = db.list_sessions_rich(
                    cwd_prefix=pr_dir,
                    limit=80,
                    order_by_last_active=True,
                    include_archived=False,
                    include_hidden=False,
                    include_pinned=True,
                    exclude_sources=sorted(_NON_INTERACTIVE_SOCIAL_SOURCES),
                    include_children=False,
                    include_subagents=False,
                    compact_rows=True,
                )
            elif callable(getattr(db, "list_sessions", None)):
                cand = db.list_sessions(limit=80)
            elif isinstance(getattr(db, "sessions", None), dict):
                cand = list(db.sessions.values())
            else:
                return []

            matched: list[tuple[float, dict[str, Any]]] = []
            now_ts = time.time()
            for s in cand or []:
                if not isinstance(s, dict):
                    continue
                sid = str(s.get("id") or s.get("session_id") or "").strip()
                if not sid or sid in tracked_ids:
                    continue
                if s.get("archived") or s.get("hidden"):
                    continue
                source_kind = str(s.get("source") or "").strip().lower()
                if source_kind in _NON_INTERACTIVE_SOCIAL_SOURCES:
                    continue
                if s.get("cron_job_id") or s.get("parent_session_id"):
                    continue
                s_cwd = str(s.get("cwd") or "")
                if not rt.within(s_cwd, pr_dir):
                    continue
                title = str(s.get("title") or "").strip()
                if _SOCIAL_AUTOMATION_TITLE_RE.search(title):
                    continue
                if not rt.is_social(title=title):
                    continue
                updated_at = float(
                    s.get("updated_at")
                    or s.get("last_active")
                    or s.get("last_activity_at")
                    or s.get("started_at")
                    or 0.0
                )
                ats = s.get("active_turn_state")
                is_drafting = bool(ats is not None and str(ats).strip() not in ("", "idle"))
                if isinstance(s.get("unread"), bool):
                    is_unread = s["unread"]
                elif s.get("last_read_at") is not None:
                    is_unread = float(s.get("last_read_at") or 0.0) < updated_at
                else:
                    is_unread = False
                msg_count = s.get("message_count")
                if msg_count is not None and int(msg_count or 0) == 0 and not is_unread and not is_drafting:
                    continue
                if (
                    updated_at > 1_000_000_000
                    and (now_ts - updated_at) > _SOCIAL_MAX_IDLE_SECONDS
                    and not is_unread
                    and not is_drafting
                ):
                    continue
                matched.append((updated_at, s))

            if not matched:
                return []
            matched.sort(key=lambda pair: pair[0], reverse=True)
            top = matched[:15]
            out: list[dict[str, Any]] = []
            for updated_at, s in top:
                sid = str(s.get("id") or s.get("session_id") or "").strip()
                title = str(s.get("title") or "").strip()
                ats = s.get("active_turn_state")
                drafting = bool(ats is not None and str(ats).strip() not in ("", "idle"))
                if isinstance(s.get("unread"), bool):
                    unread = s["unread"]
                elif s.get("last_read_at") is not None:
                    unread = float(s.get("last_read_at") or 0.0) < updated_at
                else:
                    unread = False
                out.append({
                    "session_id": sid,
                    "source": "social_session",
                    "title": title,
                    "updated_at": updated_at,
                    "unread": bool(unread),
                    "drafting": drafting,
                    "latest_assistant_text": None,
                    "peek_messages": [],
                    "recommended": {
                        "id": "open_or_riff",
                        "label": "Review latest draft in session",
                        "why": "Active social drafting session in your pr workspace.",
                    },
                })
            return out
        except Exception:
            return []
        finally:
            if _db is None:
                self._close(db)

    def display_snapshot(self) -> dict[str, Any]:
        """One request-local display read per profile, never a mutation snapshot.

        Share metadata and a lazy read-only session handle across items/social;
        empty Inbox profiles need no session handle unless a pr project exists.
        Failures stay component-local so discussions survive session outages.
        """
        result = {"items": [], "social_sessions": [], "discussions": {}}
        side = db = None
        # Project routing is independent of Inbox metadata. Overlap its remote
        # read instead of adding its network latency to every profile snapshot.
        import contextvars
        pool = _load_mtime_module(Path(__file__).with_name('dashboard') / 'pools.py',
                                  '_inbox_display_pools').get('inbox-projects', 6)
        project = pool.submit(contextvars.copy_context().run, routing_module().project_path, self.home, 'pr')
        try:
            side = self._pg_bridge().read_connection(self.home, timeout=2) if self.exists() else None
            batch = None
            try:
                if side is not None and callable(getattr(side, "display_metadata", None)):
                    batch = side.display_metadata()
            except Exception:
                batch = None  # fall back to the independent reads below
            try:
                rows = batch[0] if batch is not None else ([] if side is None else
                        (side.list_items() if callable(getattr(side, "list_items", None)) else
                         side.execute("SELECT * FROM items WHERE state='open' ORDER BY updated_at DESC").fetchall()))
            except Exception:
                rows = []
            try:
                metadata = batch[1] if batch is not None else side.execute(
                    "SELECT target_key, session_id, updated_at FROM discussions "
                    "UNION ALL SELECT NULL AS target_key, session_id, updated_at FROM items "
                    "ORDER BY updated_at DESC").fetchall() if side is not None else []
                discussion_rows = [r for r in metadata if r[0]]
                result["discussions"] = {str(r[0]): str(r[1]) for r in discussion_rows[:200] if r[1]}
                tracked = {str(r[1]) for r in metadata if r[1]}
            except Exception:
                # Do not present tracked sessions as social when metadata is unavailable.
                tracked = set() if side is None else None
            try:
                # Join even when metadata failed: never abandon submitted work
                # and let failed requests occupy the shared project pool.
                project_path = project.result()
                pr_dir = project_path if tracked is not None else None
            except Exception:
                pr_dir = None
            has_social = bool(pr_dir)
            if rows or has_social:
                try:
                    db = self._reader(preflight=False)
                except Exception:
                    return result
            social = None
            if rows and has_social:
                # Independent display components must not serialize CP latency.
                # Give the worker its own read-only handle: repository handles
                # and their request-local caches are not shared across threads.
                def read_social():
                    reader = None
                    try:
                        reader = self._reader(preflight=False)
                        return self.social_sessions(_tracked_ids=tracked, _db=reader, _pr_dir=pr_dir)
                    except Exception:
                        return []
                    finally:
                        if reader is not None:
                            self._close(reader)
                social_pool = _load_mtime_module(Path(__file__).with_name('dashboard') / 'pools.py',
                                                '_inbox_display_pools').get('inbox-social', 6)
                social = social_pool.submit(contextvars.copy_context().run, read_social)
            try:
                if rows:
                    try:
                        result["items"] = self._open_items(side, db, rows)
                    except Exception:
                        pass
            finally:
                # Join before closing handles or returning, including failures.
                if social is not None:
                    result["social_sessions"] = social.result()
            if has_social and social is None:
                result["social_sessions"] = self.social_sessions(_tracked_ids=tracked, _db=db, _pr_dir=pr_dir)
            return result
        finally:
            # Connection acquisition can also fail before the normal join.
            try:
                project.result()
            except Exception:
                pass
            if side is not None:
                side.close()
            if db is not None:
                self._close(db)

    def list(self) -> list[dict[str, Any]]:
        if not self.exists():
            return []
        side = self._side()
        db = None
        try:
            # Only the standalone display path uses typed reads. Conditional
            # mutation paths retain their transaction-bound snapshot.
            rows = side.list_items() if callable(getattr(side, 'list_items', None)) else None
            if rows == [] or (rows is None and side.execute(
                    "SELECT 1 FROM items WHERE state='open' LIMIT 1").fetchone() is None):
                return []
            db = self._reader()
            return self._open_items(side, db, rows)
        finally:
            if side is not None:
                side.close()
            if db is not None:
                self._close(db)

    def get(self, session_id: str) -> Optional[dict[str, Any]]:
        if not self.exists():
            return None
        side = self._side()
        try:
            row = (side.get_item(session_id) if callable(getattr(side, 'get_item', None)) else
                   side.execute("SELECT * FROM items WHERE session_id=?", (session_id,)).fetchone())
            return dict(row) if row else None
        finally:
            side.close()

    def outcome(self, key: str) -> Optional[dict[str, Any]]:
        """What happened to the newest card with *key*: {key, state, outcome, value, fields, at,
        session_id, type}. Session enrichment normally reflects sidebar archive/unhide too.
        An authority-refused session leaves the Inbox decision/lifecycle authoritative and adds
        session_snapshot={status: unavailable, reason: authority_refusal}; revision and message
        metadata are then unknown (None), never a mutation token. Inbox-store errors still raise.
        None when no card ever had that key."""
        if not key or not self.exists():
            return None
        with self._atomic() as (conn, db):
            return self._snapshot(conn, str(key), db, outcome_read=True)
