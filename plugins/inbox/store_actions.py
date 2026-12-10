# Inbox actions implementation; loaded by store.py.
# Shares the facade namespace to preserve path-loading and monkeypatch compatibility.

class _Actions:
    def accept(self, session_id: str) -> Optional[dict[str, Any]]:
        """Turn an open message into a normal chat (un-hide → Recents). Returns the item, or None
        when the id is not an open inbox message."""
        with _lock:
            item = self.get(session_id)
            if not item or item["state"] != "open":
                return None
            side = self._side()
            try:
                # Claim the transition in the sidecar first (state='open' guard): another process (the
                # dashboard, the CLI, an agent's accept hook) may be acting on the same card.
                won = side.execute("UPDATE items SET state='accepted' WHERE session_id=? AND state='open'",
                                   (session_id,)).rowcount == 1
                side.commit()
            finally:
                side.close()
            if not won:
                return None
            db = self._sessions()
            try:
                _set_session_hidden(db, session_id, False)
            finally:
                self._close(db)
            item["state"] = "accepted"
            return item

    def archive(self, session_id: str) -> bool:
        with _lock:
            item = self.get(session_id)
            if not item:
                return False
            db = self._sessions()
            side = self._side()
            try:
                _set_session_archived(db, session_id, True)
                # Archive = dismissed with no decision; an already-resolved card keeps its outcome.
                side.execute("UPDATE items SET state=CASE WHEN state IN ('resolved','queuing') THEN state ELSE 'archived' END, "
                             "outcome=COALESCE(outcome, 'archived'), resolved_at=COALESCE(resolved_at, ?) "
                             "WHERE session_id=?", (self.clock(), session_id))
                side.commit()
            finally:
                if side is not None:
                    side.close()
                if db is not None:
                    self._close(db)
            return True

    def act(self, session_id: str, action_id: Optional[str] = None, input: Optional[str] = None
            ) -> Optional[dict[str, Any]]:
        """Run one of the card's actions. ``action_id`` None = its first ``prompt`` action (the old
        Do it). Returns the item plus ``action``/``kind`` and, for prompt actions, the rendered
        ``prompt`` (also in ``accept_prompt``); None when *session_id* is not an open card.
        Raises ValueError for an unknown action or bad input."""
        ct = types_module()
        with _lock:
            item = self.get(session_id)
            if not item:
                return None
            stale_claim = (item["state"] == "queuing"
                           and self.clock() - float(item.get("resolved_at") or 0) > STALE_QUEUING_S)
            if item["state"] != "open" and not stale_claim:
                return None
            claim_from = ("state='queuing' AND resolved_at=?", item.get("resolved_at")) if stale_claim else (
                "state='open'", None)
            if action_id == "archive":
                self.archive(session_id)
                return dict(self.get(session_id) or item, action="archive", kind="archive")
            snap = item_type(item)
            actions = snap["actions"]
            if action_id is None:
                act = next((a for a in actions if a["kind"] == "prompt"), None)
                if not act:
                    raise ValueError(f"card type {snap['name']} has no prompt action to accept")
            else:
                act = next((a for a in actions if a["id"] == action_id), None)
                if not act:
                    raise ValueError(f"card type {snap['name']} has no action {action_id!r} "
                                     f"(actions: {', '.join([a['id'] for a in actions] + ['archive'])})")
            spec = act.get("input")
            value = None if input is None else str(input)
            if spec is None:
                value = None
            else:
                if spec.get("required", True) and not (value or "").strip():
                    raise ValueError(f"action {act['id']} needs an input value")
                mx = spec.get("max") or ct.MAX_FIELD_VALUE
                if value is not None and len(value) > mx:
                    raise ValueError(f"input is {len(value)} chars, over the max of {mx}")
            fields = item_fields(item)
            if spec and spec.get("field") and value is not None:
                fields[spec["field"]] = value
                ct.check_fields(dict(snap, fields=snap.get("fields")), fields)  # re-check max lengths
            now = self.clock()
            prompt = None
            if act["kind"] == "prompt":
                prompt = ct.render(act["prompt"], dict(fields, input=value or "", key=item.get("key") or "",
                                                       title=item.get("title") or "",
                                                       accept_prompt=item.get("accept_prompt") or ""))
                if len(prompt) > ct.MAX_RENDERED:
                    raise ValueError(f"rendered prompt is {len(prompt)} chars, over {ct.MAX_RENDERED}")
                if act.get("keep_in_inbox") is True:
                    if stale_claim:
                        return None
                    last_riff_prompt = value or prompt[:500]
                    fjson = json.dumps(fields)
                    side = self._side()
                    try:
                        won = side.execute(
                            "UPDATE items SET riff_count=COALESCE(riff_count, 0) + 1, "
                            "last_riff_prompt=?, last_riff_at=?, pending_riff=1, updated_at=?, fields_json=? "
                            "WHERE session_id=? AND state='open'",
                            (last_riff_prompt, now, now, fjson, session_id),
                        ).rowcount == 1
                        cnt_row = (
                            side.execute("SELECT riff_count FROM items WHERE session_id=?", (session_id,)).fetchone()
                            if won
                            else None
                        )
                        side.commit()
                    finally:
                        side.close()
                    if not won:
                        return None
                    new_count = int(cnt_row["riff_count"]) if cnt_row else int(item.get("riff_count") or 0) + 1
                    return dict(
                        item,
                        state="open",
                        updated_at=now,
                        fields_json=fjson,
                        action=act["id"],
                        kind="prompt",
                        keep_in_inbox=True,
                        prompt=prompt,
                        accept_prompt=prompt,
                        riff_count=new_count,
                        last_riff_prompt=last_riff_prompt,
                        last_riff_at=now,
                    )
            state = "accepted" if prompt is not None else "resolved"
            task_args = None
            if act["kind"] == "task":
                ctx = dict(fields, input=value or "", key=item.get("key") or "", title=item.get("title") or "",
                           accept_prompt=item.get("accept_prompt") or "")
                body = ct.render(act["prompt"], ctx)
                if len(body) > ct.MAX_RENDERED:
                    raise ValueError(f"rendered task prompt is {len(body)} chars, over {ct.MAX_RENDERED}")
                ttl = " ".join(ct.render(act["title"], ctx).split()) if act.get("title") else (
                    f"{snap.get('label') or snap['name']}: {act['label']} \u2014 {item.get('title') or ''}")
                task_args = dict(title=ttl[:ct.MAX_TITLE].strip() or act["label"], body=body,
                                 assignee=act.get("assignee") or "default", board=act.get("board"),
                                 skills=act.get("skills"), idempotency_key=f"inbox:{session_id}:{act['id']}")
            old_fields = item.get("fields_json")
            # A task action is claimed as 'queuing' (readers still see an open card, no decision) until
            # its Kanban card exists; only then does it become 'resolved'.
            claim_state = "queuing" if task_args is not None else state
            side = self._side()
            try:
                # Claim the transition first (state guard, atomic across processes), then touch the
                # session row only if this caller won.
                won = side.execute("UPDATE items SET state=?, outcome=?, outcome_value=?, fields_json=?, "
                                   f"resolved_at=? WHERE session_id=? AND {claim_from[0]}",
                                   (claim_state, act["id"], value, json.dumps(fields), now, session_id,
                                    *([claim_from[1]] if claim_from[1] is not None else []))).rowcount == 1
                side.commit()
            finally:
                side.close()
            if not won:
                return None
            if task_args is not None:
                # The decision is claimed; queue the work. If that fails, reopen the card so a decision
                # is never recorded for work that was not queued. The idempotency key makes a retry
                # (or a crash between create and record) reuse the card instead of duplicating it.
                try:
                    tid = (self._task_creator or kanban_task_creator)(**task_args)
                    if not tid:
                        raise TaskError("kanban returned no task id")
                except Exception as exc:
                    side = self._side()
                    try:  # only our own claim is reverted (state + stamp), never a later decision
                        side.execute("UPDATE items SET state='open', outcome=NULL, outcome_value=NULL, "
                                     "fields_json=?, resolved_at=NULL, outcome_task=NULL "
                                     "WHERE session_id=? AND state='queuing' AND resolved_at=?",
                                     (old_fields, session_id, now))
                        side.commit()
                    finally:
                        side.close()
                    if type(exc).__name__ == "TaskError":
                        raise
                    raise TaskError(f"could not queue the Kanban task: {type(exc).__name__}: {exc}") from exc
                # The work is queued: the decision stands even if recording the id fails (a stale
                # 'queuing' claim is retried with the same idempotency key and finds this card).
                for attempt in (1, 2):
                    try:
                        side = self._side()
                        try:
                            side.execute("UPDATE items SET state='resolved', outcome_task=? "
                                         "WHERE session_id=? AND state='queuing' AND resolved_at=?",
                                         (str(tid), session_id, now))
                            side.commit()
                        finally:
                            side.close()
                        break
                    except storage.Error:
                        if attempt == 2:
                            import logging
                            logging.getLogger(__name__).warning("inbox: queued %s for %s but could not record it",
                                                                tid, session_id)
                item["outcome_task"] = str(tid)
            db = self._sessions()
            try:
                if prompt is not None:
                    _set_session_hidden(db, session_id, False)
                    item.update(prompt=prompt, accept_prompt=prompt)
                else:
                    _set_session_archived(db, session_id, True)
            finally:
                self._close(db)
            item.update(state=state, resolved_at=now)
            item.update(outcome=act["id"], outcome_value=value, fields_json=json.dumps(fields),
                        action=act["id"], kind=act["kind"])
            return item

    def riff(self, session_id: str, instruction: str) -> Optional[dict[str, Any]]:
        """Revise an open Inbox card in-place without un-hiding or accepting it."""
        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError("riff instruction must be a non-empty string")
        clean = instruction.strip()
        if len(clean) > MAX_PROMPT:
            raise ValueError(f"riff instruction is {len(clean)} chars, over the max of {MAX_PROMPT}")
        with _lock:
            item = self.get(session_id)
            if not item or item.get("state") != "open":
                return None
            db = self._reader()
            try:
                s = db.get_session(session_id)
            finally:
                self._close(db)
            if not s or s.get("archived") or not s.get("hidden"):
                return None
            now = self.clock()
            side = self._side()
            try:
                won = side.execute(
                    "UPDATE items SET riff_count=COALESCE(riff_count, 0) + 1, "
                    "last_riff_prompt=?, last_riff_at=?, pending_riff=1, updated_at=? "
                    "WHERE session_id=? AND state='open'",
                    (clean, now, now, session_id),
                ).rowcount == 1
                cnt_row = (
                    side.execute("SELECT riff_count FROM items WHERE session_id=?", (session_id,)).fetchone()
                    if won
                    else None
                )
                side.commit()
            finally:
                side.close()
            if not won:
                return None
            new_count = int(cnt_row["riff_count"]) if cnt_row else int(item.get("riff_count") or 0) + 1
            item_key = (item.get("key") or "").strip()
            item_type_name = (item.get("type") or "default").strip() or "default"
            item_title = (item.get("title") or "").strip()
            if item_key and item_type_name != "default":
                prompt = (
                    f"Revise Inbox card `{item_key}` (type `{item_type_name}`"
                    + (f", title: {item_title!r}" if item_title else "")
                    + f") in-place per this instruction:\n\n{clean}\n\n"
                    f"Revise the draft options/fields in-place and re-post/refresh the same Inbox key `{item_key}` "
                    f"so the card remains in the Inbox for review. Never publish externally yet."
                )
            else:
                prompt = (
                    f"Revise this proposal/draft in-place per this instruction:\n\n{clean}\n\n"
                    + (f"If tracked by Inbox key `{item_key}`, refresh that same key. " if item_key else "")
                    + "Keep the revised draft in review and never execute irreversible external actions yet."
                )
            return {
                "session_id": session_id,
                "state": "open",
                "kind": "riff",
                "keep_in_inbox": True,
                "prompt": prompt,
                "accept_prompt": prompt,
                "riff_count": new_count,
                "last_riff_prompt": clean,
                "last_riff_at": now,
            }

    def settle(self, session_id: str, *, key: str, poster: str, outcome: str,
               body: str) -> dict[str, Any]:
        """Record a producer result, never a user action or a new decision.

        The Update, lifecycle and attribution commit together using the same attached
        transaction as conditional posting. An interrupted transaction rolls back; a
        retry after commit returns the persisted result without appending again.
        Only failed -> vetoed may correct a previous terminal producer result.
        """
        if not isinstance(key, str) or not key.strip():
            raise SettlementError("invalid_key")
        if not isinstance(poster, str) or not poster.strip():
            raise SettlementError("invalid_poster")
        if outcome not in ("posted", "vetoed", "expired", "failed"):
            raise SettlementError("invalid_outcome")
        if not isinstance(body, str) or not body.strip() or len(body) > MAX_BODY:
            raise SettlementError("invalid_body")
        with self._atomic() as (conn, db):
            row = conn.execute("SELECT * FROM inbox.items WHERE session_id=?", (session_id,)).fetchone()
            if row is None:
                raise SettlementError("not_found")
            item = dict(row)
            if item["key"] != key:
                raise SettlementError("key_mismatch")
            if item["poster"] != poster:
                raise SettlementError("poster_mismatch")
            session = self._session_row(conn, db, session_id)
            if session is None:
                raise SettlementError("session_missing")
            actor = "producer:" + poster

            def result(status, state=None):
                return {"status": status, "session_id": session_id, "key": key,
                        "state": state or item["state"], "outcome": item.get("outcome"),
                        "resolved_by": item.get("resolved_by")}

            if item["state"] == "queuing":
                raise SettlementError("pending_action")
            producer_resolved = item["state"] == "resolved" and item.get("resolved_by") == actor
            if producer_resolved:
                if item["outcome"] == outcome:
                    return result("already-settled")
                if (item["outcome"], outcome) != ("failed", "vetoed"):
                    raise SettlementError("outcome_conflict")
                # A visible conversation archived after settlement is a user
                # disposition, unlike the hidden session retired by settle itself.
                if session["archived"] and not session["hidden"]:
                    return result("skipped")
            elif item["state"] not in ("open", "accepted") or session["archived"]:
                # A hidden typed review may define Archive as veto. Record that the producer
                # honored it separately: never rewrite history, resolve the archived item,
                # append a status message, release its key, or clear an explicit Junk mute.
                if (item["state"] == "archived" and item.get("outcome") == "archived"
                        and session["archived"] and session["hidden"] and outcome == "vetoed"
                        and any(a.get("id") == "veto" and a.get("kind") == "prompt"
                                for a in item_type(item)["actions"])):
                    conn.execute("INSERT OR IGNORE INTO inbox.handled_archives VALUES (?,?,?,?,?)",
                                 (session_id, key, poster, "vetoed", self.clock()))
                    return dict(result("skipped"), handled_archive=True)
                return result("skipped", "archived" if session["archived"] and
                              item["state"] in ("open", "accepted") else None)

            _aurora_refuse_active_turn(db, session_id, session)
            now = self.clock()
            stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
            db.append_message(session_id, "assistant", f"**Update {stamp}**\n\n{body}")
            # Producer corrections preserve existing session visibility.
            if not producer_resolved and item["state"] == "open" and session["hidden"]:
                _set_session_archived(db, session_id, True)
            conn.execute("UPDATE inbox.items SET state='resolved',outcome=?,resolved_by=?,"
                         "resolved_at=?,updated_at=?,outcome_value=NULL,outcome_task=NULL WHERE session_id=?",
                         (outcome, actor, now, now, session_id))
            item.update(state="resolved", outcome=outcome, resolved_by=actor)
            return result("resolved")

    def _consume_pending_riff_turn(self, item: dict[str, Any], user_message: Optional[str] = None) -> bool:
        if not item.get("pending_riff"):
            return False
        sid = item["session_id"]
        riff_at = float(item.get("last_riff_at") or 0)
        last_riff = (item.get("last_riff_prompt") or "").strip()
        matched = False
        if riff_at > 0 and (self.clock() - riff_at) <= 120.0:
            if isinstance(user_message, str) and user_message.strip():
                matched = bool(last_riff and last_riff in user_message)
            else:
                try:
                    db = self._reader()
                    try:
                        msgs = db.get_messages(sid) or []
                    finally:
                        self._close(db)
                    user_msgs = [
                        m for m in msgs
                        if isinstance(m, dict)
                        and m.get("active", 1) not in (0, False)
                        and m.get("role") == "user"
                    ]
                    if user_msgs:
                        latest_user = str(user_msgs[-1].get("content") or "")
                        matched = bool(last_riff and last_riff in latest_user)
                    else:
                        matched = True
                except Exception:
                    matched = True
        side = self._side()
        try:
            side.execute("UPDATE items SET pending_riff=0 WHERE session_id=?", (sid,))
            side.commit()
        finally:
            side.close()
        return matched

    def on_user_turn(self, session_id: str, user_message: Optional[str] = None) -> bool:
        """A user turn started in *session_id*: if it is an open message (and not an in-place riff), accept it."""
        if not session_id or not self.exists():
            return False
        with _lock:
            item = self.get(session_id)
            if not item or item["state"] != "open":
                return False
            if self._consume_pending_riff_turn(item, user_message=user_message):
                return False
            return self.accept(session_id) is not None
