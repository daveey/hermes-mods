# Inbox posting implementation; loaded by store.py.
# Shares the facade namespace to preserve path-loading and monkeypatch compatibility.

class _Posting:
    def post(self, title: str, body: str, accept_prompt: str = "", *, key: Optional[str] = None,
             poster: Optional[str] = None, cwd: Optional[str] = None,
             model: Optional[str] = None, prompt_label: Optional[str] = None,
             type: Optional[str] = None, fields: Optional[dict] = None,
             inherited_cwd: Optional[str] = None, if_absent: bool = False,
             expected: Any = _UNSET, ask: Optional[dict] = None,
             origin_session: Optional[str] = None, missing_provenance: bool = False) -> dict[str, Any]:
        """``origin_session`` is the posting chat (default: the per-command ``HERMES_SESSION_ID`` a terminal
        command inherits); a refresh keeps the first one.
        ``cwd`` is an explicit caller choice and always wins; ``inherited_cwd`` is the posting
        session's own cwd, which social cards replace with this host's `pr` project folder.
        New cards persist cwd_explicit (including explicit home); reposts retain original provenance."""
        policy = policy_module()
        if policy.test_isolation(self.home):
            raise AgentOwnedPost("test_isolation")
        ct = types_module()
        title = " ".join(str(title or "").split())[:MAX_TITLE]
        prompt_label = " ".join(str(prompt_label or "").split())[:200] or None
        body = str(body or "").strip()[:MAX_BODY]
        accept_prompt = str(accept_prompt or "").strip()[:MAX_PROMPT]
        key = (str(key).strip() or None) if key else None
        poster = (" ".join(str(poster).split())[:80] or None) if poster else None
        if not title:
            raise ValueError("title is required")
        junk = junk_reason(title, key) or self._test_env_reason()
        if junk:
            raise JunkPost(f"refused: {junk}. Tests and probes never post to the real Inbox: use a temp "
                           f"HERMES_HOME (or check the card with the module's tests).")
        # Entry-point provenance must not bypass test/junk guards or normalization.
        if missing_provenance:
            self._refuse("poster_unknown", title, body, accept_prompt, poster, key)
        named = poster  # what the caller called itself: project routing keys on this, never a derived name
        poster = policy.effective_poster(self.home, poster or key_poster(key))
        why = agent_fixable_reason(poster, accept_prompt)
        if why:
            self._refuse(why, title, body, accept_prompt, poster, key, AgentFixablePost)
        tdef = self.types.get(type or "default")
        fvals = ct.check_fields(tdef, fields)
        if not accept_prompt and ct.needs_accept_prompt(tdef):
            raise ValueError("accept_prompt is required (the instruction 'Do it' sends)")
        snap = ct.snapshot(tdef)
        from_hr = False
        task_id = os.environ.get("HERMES_KANBAN_TASK") or os.environ.get("HERMES_KANBAN_WORKER_TASK")
        if policy.family(poster) == "kanban" and task_id:
            # A blocked card's human_request IS the owner ask: no second hand-written copy to forget.
            hr_ask = policy.ask_from_human_request(_aurora_card_human_request(task_id))
            if hr_ask and (not ask or ask == hr_ask):
                ask, from_hr = hr_ask, True
        refusal = policy.reason(home=self.home, poster=poster, ask=ask, actions=snap["actions"],
                                type_name=snap["name"], title=title, body=body, key=key, from_human_request=from_hr)
        if refusal:
            self._refuse(refusal, title, body, accept_prompt, poster, key, type_name=snap["name"])
        tname, fjson, ajson = snap["name"], json.dumps(fvals), json.dumps(snap)
        legacy = ct.is_builtin_default(snap)  # by content: a look-alike type can't borrow the legacy text
        # A type with resolve actions is a decision card: after the user acted on it, a re-post is a
        # new card with buttons, never a follow-up note in the old chat.
        decision = any(x["kind"] in ("resolve", "task") for x in snap["actions"])
        now = self.clock()
        origin = str(origin_session or os.environ.get("HERMES_SESSION_ID") or "").strip()[:200] or None
        if if_absent or expected is not _UNSET:
            if not key or (if_absent and expected is not _UNSET):
                raise ValueError("conditional post needs a key and exactly one condition")
            if expected is not _UNSET and (not isinstance(expected, dict) or
                    expected.get("key") != key or not expected.get("revision") or
                    not expected.get("session_id")):
                raise ValueError("expected must be an outcome snapshot with key, session_id and revision")
            return self._conditional_post(
                title=title, body=body, accept_prompt=accept_prompt, key=key, poster=poster, named=named,
                cwd=cwd, inherited_cwd=inherited_cwd, model=model, prompt_label=prompt_label,
                snap=snap, fvals=fvals, legacy=legacy, now=now,
                if_absent=if_absent, expected=expected, ask=ask, origin=origin)
        with _lock:
            side = None
            db = None
            try:
                side = self._side()
                db = self._sessions()
                self._check_junk_mute(side, poster, key, title, body)
                existing = self._open_by_key(side, db, key) if key else None
                if existing:
                    sid = existing
                    text = (_update_text(body, accept_prompt, now, prompt_label) if legacy
                            else _typed_update_text(body, snap, fvals, now, sid))
                    db.append_message(sid, "assistant", text)
                    side.execute("UPDATE items SET title=?, poster=COALESCE(?, poster), accept_prompt=?, "
                                 "updated_at=?, type=?, fields_json=?, actions_json=?, ask_json=?, "
                                 "origin_session=COALESCE(origin_session, ?) WHERE session_id=?",
                                 (title, poster, accept_prompt, now, tname, fjson, ajson,
                                  json.dumps(ask) if ask else None, origin, sid))
                    side.commit()
                    _set_title(db, sid, title)
                    _set_session_read(db, sid, False)
                    return {"session_id": sid, "updated": True}
                talking = self._accepted_by_key(side, db, key) if key and not decision else None
                if talking:  # the user replied to this card: the follow-up joins that conversation
                    db.append_message(talking, "assistant", _update_text(body, accept_prompt, now, prompt_label)
                                      if legacy else _typed_update_text(body, snap, fvals, now, talking))
                    side.execute("UPDATE items SET updated_at=? WHERE session_id=?", (now, talking))
                    side.commit()
                    _set_session_read(db, talking, False)
                    return {"session_id": talking, "updated": True, "conversation": True}
                archived_at = self._archived_key(side, db, key, now) if key else None
                if archived_at is not None:
                    self._file_card(
                        f"Inbox refused a re-post of an archived card: {key}",
                        (f"David archived the Hermes Inbox card with key `{key}` (poster `{poster}`) "
                         f"{(now - archived_at) / 3600:.0f} h ago with no action, and it was posted again. The "
                         f"inbox now refuses that key for {ARCHIVE_STICK_S // 86400} days. Find the poster and "
                         f"change it: what an agent can fix goes to a Kanban card, routine status goes nowhere, "
                         f"only a decision David alone can make goes to the Inbox, once. If this really is a new "
                         f"decision, run `hermes inbox unarchive-key '{key}'` on this gateway and re-post.\n\n"
                         f"Refused post:\n\n**{title}**\n\n{body[:3000]}"),
                        f"inbox-archived-key:{key}")
                    raise ArchivedKey(
                        f"refused: David archived the card with key {key!r} without acting on it; it stays "
                        f"archived for {ARCHIVE_STICK_S // 86400} days. Route this to Kanban (a card was filed: "
                        f"inbox-archived-key:{key}); if it is truly a new decision, `hermes inbox unarchive-key "
                        f"{key!r}` first.")
                self._check_mute(side, db, poster, named, title, body, now)
                sid = _new_session_id()
                rt = routing_module()
                cwd_explicit = int(cwd is not None)
                cwd = rt.route_cwd(self.home, explicit=cwd, inherited=inherited_cwd, social=rt.is_social(
                    key=key, type=type, title=title, body=body, poster=named), poster=named)
                db.create_session(sid, "desktop", model=model, cwd=cwd or str(Path.home()))
                _set_session_hidden(db, sid, True)
                text = (_post_text(title, body, accept_prompt, poster, prompt_label) if legacy
                        else _typed_post_text(title, body, poster, snap, fvals, sid))
                db.append_message(sid, "assistant", text)
                _set_title(db, sid, title)
                _set_session_read(db, sid, False)
                side.execute("INSERT INTO items(session_id,key,title,poster,accept_prompt,created_at,updated_at,state,"
                             "type,fields_json,actions_json,cwd_explicit,ask_json,origin_session) "
                             "VALUES (?,?,?,?,?,?,?, 'open',?,?,?,?,?,?)",
                             (sid, key, title, poster, accept_prompt, now, now, tname, fjson, ajson, cwd_explicit,
                              json.dumps(ask) if ask else None, origin))
                side.commit()
                self._enforce_cap(side, db)
                return {"session_id": sid, "updated": False}
            finally:
                if side is not None:
                    side.close()
                if db is not None:
                    self._close(db)

    def _conditional_post(self, *, title, body, accept_prompt, key, poster, cwd, named=None,
                          inherited_cwd, model, prompt_label, snap, fvals, legacy, now,
                          if_absent, expected, ask, origin=None):
        with self._atomic() as (conn, db):
            self._check_junk_mute(conn, poster, key, title, body)
            current = self._snapshot(conn, key, db)
            conflict = (current is not None) if if_absent else (
                current is None or current["state"] != "open" or current["item_state"] != "open" or
                any(current[k] != expected[k] for k in ("key", "session_id", "revision")))
            if conflict:
                return {"applied": False, "reason": "exists" if if_absent else "changed",
                        "snapshot": current}
            return self._conditional_apply_aurora(
                conn, db, current, title=title, body=body, accept_prompt=accept_prompt, key=key,
                poster=poster, named=named, cwd=cwd, inherited_cwd=inherited_cwd, model=model,
                prompt_label=prompt_label, snap=snap, fvals=fvals, legacy=legacy, now=now, ask=ask,
                origin=origin)

    def _conditional_apply_aurora(self, conn, db, current, *, title, body, accept_prompt, key, poster,
                                  named, cwd, inherited_cwd, model, prompt_label, snap, fvals, legacy,
                                  now, ask, origin):
        """The write half of a conditional post on an Aurora-primary home (see ``_atomic``):
        session/message writes through the SessionDB API, the sidecar row in ``conn`` (committed last)."""
        if current is None:
            self._check_mute(conn, db, poster, named, title, body, now)
            sid = _new_session_id()
            rt = routing_module()
            routed = rt.route_cwd(self.home, explicit=cwd, inherited=inherited_cwd,
                                  social=rt.is_social(key=key, type=snap["name"], title=title,
                                                      body=body, poster=named),
                                  poster=named)
            db.create_session(sid, "desktop", model=model, cwd=routed or str(Path.home()))
            _set_session_hidden(db, sid, True)
            # The CP holds no transaction between requests, so the check-then-write is one
            # guarded statement: a concurrent winner makes this insert a no-op.
            won = conn.execute("INSERT INTO inbox.items(session_id,key,title,poster,accept_prompt,"
                               "created_at,updated_at,state,type,fields_json,actions_json,cwd_explicit,ask_json,"
                               "origin_session) SELECT ?,?,?,?,?,?,?,'open',?,?,?,?,?,? "
                               "WHERE NOT EXISTS (SELECT 1 FROM inbox.items WHERE key IS ?)",
                               (sid, key, title, poster, accept_prompt, now, now, snap["name"],
                                json.dumps(fvals), json.dumps(snap), int(cwd is not None),
                                json.dumps(ask) if ask else None, origin, key)).rowcount == 1
            if not won:
                _set_session_archived(db, sid, True)  # hidden orphan from the lost race
                return {"applied": False, "reason": "exists", "snapshot": self._snapshot(conn, key, db)}
            text = (_post_text(title, body, accept_prompt, poster, prompt_label) if legacy else
                    _typed_post_text(title, body, poster, snap, fvals, sid))
        else:
            sid = current["session_id"]
            _aurora_refuse_active_turn(db, sid)
            if conn.execute("UPDATE inbox.items SET title=?,poster=COALESCE(?,poster),accept_prompt=?,"
                            "updated_at=?,type=?,fields_json=?,actions_json=?,ask_json=?,"
                            "origin_session=COALESCE(origin_session,?) WHERE session_id=? AND state='open'",
                            (title, poster, accept_prompt, now, snap["name"], json.dumps(fvals),
                             json.dumps(snap), json.dumps(ask) if ask else None, origin, sid)).rowcount != 1:
                return {"applied": False, "reason": "changed", "snapshot": self._snapshot(conn, key, db)}
            text = (_update_text(body, accept_prompt, now, prompt_label) if legacy else
                    _typed_update_text(body, snap, fvals, now, sid))
        db.append_message(sid, "assistant", text)
        _set_title(db, sid, title)
        _set_session_read(db, sid, False)
        if current is None:
            items = self._open_items(conn, db)
            extra = max(0, len(items) - MAX_OPEN)
            read = sorted((i for i in items if not i["unread"]), key=lambda i: i["updated_at"])
            for item in read[:extra]:
                _set_session_archived(db, item["session_id"], True)
                conn.execute("UPDATE inbox.items SET state='archived',outcome=COALESCE(outcome,'archived') "
                             "WHERE session_id=?", (item["session_id"],))
        return {"applied": True, "session_id": sid, "updated": current is not None,
                "snapshot": self._snapshot(conn, key, db)}
