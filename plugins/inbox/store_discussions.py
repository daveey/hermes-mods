# Inbox discussions implementation; loaded by store.py.
# Shares the facade namespace to preserve path-loading and monkeypatch compatibility.

class _Discussions:
    def touch_sidecar(self, note: str = "cli") -> None:
        """Advance inbox.db mtime so the dashboard _Watch pushes plugin.inbox.changed across Desktops."""
        now = self.clock()
        with _lock:
            side = self._side()
            try:
                side.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES ('last_cli_action_at', ?)",
                    (f"{note}:{now:.6f}",),
                )
                side.commit()
            finally:
                side.close()

    def list_discussions(self, limit: int = 200) -> dict[str, str]:
        """Read-only map {target_key: session_id} for recently active per-card discussion threads."""
        if not self.exists():
            return {}
        con = None
        try:
            con = self._pg_bridge().read_connection(self.home, timeout=2)
            rows = con.execute(
                "SELECT target_key, session_id FROM discussions ORDER BY updated_at DESC LIMIT ?",
                (max(1, min(int(limit or 200), 500)),),
            ).fetchall()
            return {
                str(r[0]): str(r[1])
                for r in rows
                if r and r[0] and r[1]
            }
        except storage.OperationalError:
            return {}
        except Exception:
            return {}
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass

    def _can_read_sessions(self) -> bool:
        if self._read_factory is not None or self._db_factory is not None:
            return True
        try:
            self._pg_bridge().config(self.home)
        except storage.OperationalError:
            return False
        return True

    def _format_discussion_messages_with_stats(
        self, raw_msgs: Any, limit: int = 40
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        if not isinstance(raw_msgs, list):
            return [], {"total_messages": 0, "assistant_count": 0, "last_assistant_id": None}
        all_out: list[dict[str, Any]] = []
        asst_count = 0
        last_asst_id: Any = None
        for idx, m in enumerate(raw_msgs):
            if not isinstance(m, dict):
                continue
            if m.get("active", 1) in (0, False):
                continue
            role = str(m.get("role") or "").strip().lower()
            if role not in ("user", "assistant"):
                continue
            raw_content = m.get("content") if m.get("content") is not None else m.get("text")
            clean = plain_message_text(str(raw_content or ""))
            if is_discuss_seed_message(clean):
                continue
            if not clean.strip():
                continue
            mid = m.get("id") if m.get("id") is not None else m.get("message_uid")
            stable_id = str(mid) if mid is not None else f"idx:{idx}"
            if role == "assistant":
                asst_count += 1
                last_asst_id = stable_id
            all_out.append({
                "id": stable_id,
                "role": role,
                "content": clean[:12_000],
                "created_at": m.get("created_at") if m.get("created_at") is not None else m.get("timestamp"),
            })
        stats = {
            "total_messages": len(all_out),
            "assistant_count": asst_count,
            "last_assistant_id": last_asst_id,
        }
        return all_out[-max(1, int(limit or 40)):], stats

    def _format_discussion_messages(self, raw_msgs: Any, limit: int = 40) -> list[dict[str, Any]]:
        msgs, _ = self._format_discussion_messages_with_stats(raw_msgs, limit=limit)
        return msgs

    @staticmethod
    def _parse_pending_action(raw_json: Any) -> Optional[dict[str, Any]]:
        if not isinstance(raw_json, str) or not raw_json.strip():
            return None
        try:
            obj = json.loads(raw_json)
            if isinstance(obj, dict) and obj.get("nonce") and obj.get("action"):
                return obj
        except ValueError:
            pass
        return None

    def queue_discussion_action(
        self, target_key: str, action: str, input_value: Optional[str] = None
    ) -> dict[str, Any]:
        """Queue a client-dispatched action (e.g. prompt action or in-place riff) on a discussion row."""
        import uuid as _uuid

        key = str(target_key or "").strip()
        act = str(action or "").strip()
        if not key or not act:
            raise ValueError("target_key and action are required")
        payload = {
            "nonce": str(_uuid.uuid4()),
            "action": act,
            "input": None if input_value is None else str(input_value),
            "queued_at": self.clock(),
        }
        now = self.clock()
        with _lock:
            side = self._side()
            try:
                updated = side.execute(
                    "UPDATE discussions SET pending_action_json = ?, updated_at = ? WHERE target_key = ?",
                    (json.dumps(payload), now, key),
                ).rowcount
                if not updated:
                    raise ValueError(f"no open discussion found for target_key {key!r}")
                side.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES ('last_cli_action_at', ?)",
                    (f"discuss-dispatch:{now:.6f}",),
                )
                side.commit()
            finally:
                side.close()
        return payload

    def ack_discussion_action(self, target_key: str, nonce: str) -> bool:
        """Clear pending_action_json once Desktop has claimed and dispatched it."""
        key = str(target_key or "").strip()
        n = str(nonce or "").strip()
        if not key or not n or not self.exists():
            return False
        with _lock:
            side = self._side()
            try:
                row = side.execute(
                    "SELECT pending_action_json FROM discussions WHERE target_key = ?",
                    (key,),
                ).fetchone()
                cur = self._parse_pending_action(row["pending_action_json"] if row else None)
                if not cur or str(cur.get("nonce")) != n:
                    return False
                side.execute(
                    "UPDATE discussions SET pending_action_json = NULL WHERE target_key = ?",
                    (key,),
                )
                side.commit()
                return True
            finally:
                side.close()

    def get_discussion(
        self,
        target_key: str,
        *,
        limit: int = 40,
        fallback_reader: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
    ) -> Optional[dict[str, Any]]:
        """Return existing per-card discussion thread metadata + messages, or None if not started."""
        key = str(target_key or "").strip()
        if not key or len(key) > MAX_DISCUSS_KEY or not self.exists():
            return None
        con = None
        row = None
        pending_raw = None
        try:
            con = self._pg_bridge().read_connection(self.home, timeout=2)
            con.row_factory = storage.Row
            cols = {r[1] for r in con.execute("PRAGMA table_info(discussions)")}
            sel_pending = ", pending_action_json" if "pending_action_json" in cols else ""
            row = con.execute(
                f"SELECT target_key, session_id, title, created_at, updated_at{sel_pending} FROM discussions WHERE target_key = ?",
                (key,),
            ).fetchone()
            if row and "pending_action_json" in row.keys():
                pending_raw = row["pending_action_json"]
        except storage.OperationalError:
            return None
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
        if not row:
            return None
        sid = str(row["session_id"] or "").strip()
        if not sid:
            return None

        found_sess = False
        archived = False
        running = False
        messages: list[dict[str, Any]] = []
        stats: dict[str, Any] = {"total_messages": 0, "assistant_count": 0, "last_assistant_id": None}
        if self._can_read_sessions():
            db = None
            try:
                db = self._reader()
                sess = db.get_session(sid)
                if sess is not None:
                    found_sess = True
                    archived = bool(sess.get("archived"))
                    state_str = str(sess.get("active_turn_state") or "idle").strip().lower()
                    running = state_str not in ("", "idle")
                    if not archived:
                        messages, stats = self._format_discussion_messages_with_stats(db.get_messages(sid) or [], limit=limit)
            except Exception:
                pass
            finally:
                if db is not None:
                    self._close(db)

        if not found_sess and callable(fallback_reader):
            try:
                remote = fallback_reader(sid)
                if isinstance(remote, dict) and remote.get("exists") is not False:
                    found_sess = True
                    archived = bool(remote.get("archived"))
                    running = bool(remote.get("running"))
                    if not archived:
                        messages, stats = self._format_discussion_messages_with_stats(remote.get("messages") or [], limit=limit)
            except Exception:
                pass

        if archived:
            return None
        return {
            "target_key": key,
            "session_id": sid,
            "title": row["title"] or "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "running": running,
            "messages": messages,
            "total_messages": stats["total_messages"],
            "assistant_count": stats["assistant_count"],
            "last_assistant_id": stats["last_assistant_id"],
            "pending_action": self._parse_pending_action(pending_raw),
        }

    def ensure_discussion(
        self,
        target_key: str,
        *,
        title: str = "",
        cwd: Optional[str] = None,
        model: Optional[str] = None,
        context: Optional[dict[str, Any]] = None,
        extra_peek_messages: Optional[list[dict[str, Any]]] = None,
        fallback_cwd_fn: Optional[Callable[[str], Optional[str]]] = None,
        limit: int = 40,
    ) -> dict[str, Any]:
        """Return or lazily create a hidden per-card discussion session seeded with the item's context."""
        key = str(target_key or "").strip()
        if not key:
            raise ValueError("target_key is required")
        if len(key) > MAX_DISCUSS_KEY:
            raise ValueError(f"target_key is {len(key)} chars, over max {MAX_DISCUSS_KEY}")
        ctx = context if isinstance(context, dict) else {}
        clean_title = " ".join(str(title or ctx.get("title") or key).split())[:MAX_TITLE] or key
        now = self.clock()

        with _lock:
            side = None
            db = None
            try:
                side = self._side()
                db = self._sessions()
                row = side.execute(
                    "SELECT session_id, title, created_at, updated_at, pending_action_json FROM discussions WHERE target_key = ?",
                    (key,),
                ).fetchone()
                if row and row["session_id"]:
                    existing_sid = str(row["session_id"]).strip()
                    existing_sess = db.get_session(existing_sid)
                    if existing_sess is not None and not existing_sess.get("archived"):
                        side.execute("UPDATE discussions SET updated_at = ? WHERE target_key = ?", (now, key))
                        side.commit()
                        state_str = str(existing_sess.get("active_turn_state") or "idle").strip().lower()
                        running = state_str not in ("", "idle")
                        messages, stats = self._format_discussion_messages_with_stats(db.get_messages(existing_sid) or [], limit=limit)
                        return {
                            "ok": True,
                            "target_key": key,
                            "session_id": existing_sid,
                            "title": row["title"] or f"Discuss · {clean_title}"[:MAX_TITLE],
                            "cwd": existing_sess.get("cwd") or "",
                            "created": False,
                            "running": running,
                            "messages": messages,
                            "total_messages": stats["total_messages"],
                            "assistant_count": stats["assistant_count"],
                            "last_assistant_id": stats["last_assistant_id"],
                            "pending_action": self._parse_pending_action(row["pending_action_json"]),
                        }

                # Resolve working directory from explicit cwd, card/worker session cwd, or home.
                resolved_cwd = ""
                for candidate_cwd in (cwd, ctx.get("cwd"), ctx.get("session_cwd")):
                    c_str = str(candidate_cwd or "").strip()
                    if c_str and (self._db_factory is not None or Path(c_str).is_dir()):
                        resolved_cwd = c_str
                        break
                if not resolved_cwd:
                    for ref_key in ("worker_session_id", "peek_session_id", "inbox_session_id", "session_id"):
                        ref_sid = str(ctx.get(ref_key) or "").strip()
                        if not ref_sid:
                            continue
                        ref_sess = db.get_session(ref_sid)
                        ref_cwd = str((ref_sess or {}).get("cwd") or "").strip()
                        if not ref_cwd and callable(fallback_cwd_fn):
                            try:
                                ref_cwd = str(fallback_cwd_fn(ref_sid) or "").strip()
                            except Exception:
                                ref_cwd = ""
                        if ref_cwd and (self._db_factory is not None or Path(ref_cwd).is_dir()):
                            resolved_cwd = ref_cwd
                            break
                if not resolved_cwd:
                    resolved_cwd = str(Path.home())

                # Pull recent worker/peek messages if not supplied by caller.
                seed_peek = list(extra_peek_messages) if isinstance(extra_peek_messages, list) else []
                if not seed_peek and isinstance(ctx.get("peek_messages"), list):
                    seed_peek = list(ctx["peek_messages"])
                if not seed_peek:
                    for ref_key in ("peek_session_id", "worker_session_id", "inbox_session_id", "session_id"):
                        ref_sid = str(ctx.get(ref_key) or "").strip()
                        if not ref_sid:
                            continue
                        try:
                            raw_ref_msgs = db.get_messages(ref_sid) or []
                            seed_peek = self._format_discussion_messages(raw_ref_msgs, limit=6)
                            if seed_peek:
                                break
                        except Exception:
                            continue

                sid = _new_session_id()
                session_title = f"Discuss · {clean_title}"[:MAX_TITLE]
                db.create_session(sid, "desktop", model=model, cwd=resolved_cwd)
                _set_session_hidden(db, sid, True)
                seed_text = build_discussion_seed(
                    clean_title,
                    target_key=key,
                    context=ctx,
                    extra_peek_messages=seed_peek,
                )
                db.append_message(sid, "assistant", seed_text)
                _set_title(db, sid, session_title)
                _set_session_read(db, sid, True)
                side.execute(
                    "INSERT OR REPLACE INTO discussions(target_key, session_id, title, created_at, updated_at, pending_action_json) "
                    "VALUES (?, ?, ?, ?, ?, NULL)",
                    (key, sid, session_title, now, now),
                )
                side.commit()
                return {
                    "ok": True,
                    "target_key": key,
                    "session_id": sid,
                    "title": session_title,
                    "cwd": resolved_cwd,
                    "created": True,
                    "running": False,
                    "messages": [],
                    "total_messages": 0,
                    "assistant_count": 0,
                    "last_assistant_id": None,
                    "pending_action": None,
                }
            finally:
                if side is not None:
                    side.close()
                if db is not None:
                    self._close(db)


def is_discuss_seed_message(content: Optional[str]) -> bool:
    return str(content or "").lstrip().startswith(DISCUSS_SEED_PREFIX)


def build_discussion_seed(
    title: str,
    *,
    target_key: str = "",
    context: Optional[dict[str, Any]] = None,
    extra_peek_messages: Optional[list[dict[str, Any]]] = None,
) -> str:
    """Build the hidden seed brief giving the inline discussion agent full item context & exact CLI resolution commands."""
    import shlex

    ctx = context if isinstance(context, dict) else {}
    kind = str(ctx.get("kind") or "").strip() or "ask"
    category = str(ctx.get("category") or "").strip()
    archetype = str(ctx.get("archetype") or ctx.get("archetype_label") or "").strip()
    origin = str(ctx.get("origin") or "").strip()
    impact = str(ctx.get("impact") or "").strip()
    ask_id = str(ctx.get("ask_id") or "").strip()
    card_id = str(ctx.get("card_id") or "").strip()
    inbox_sid = str(ctx.get("inbox_session_id") or (ctx.get("session_id") if kind == "inbox" else "") or "").strip()
    session_id = str(ctx.get("session_id") or "").strip()
    worker_sid = str(ctx.get("worker_session_id") or "").strip()
    peek_sid = str(ctx.get("peek_session_id") or "").strip()

    lines: list[str] = [
        DISCUSS_SEED_PREFIX,
        f"# Attention Inbox Discussion · {title}",
        "",
        "You are embedded inline inside David's Attention Inbox to help him think through this item and, when he tells you what he decided, execute the resolution for him.",
        "",
        "## Operating Rules",
        "1. **Sounding board first**: Keep replies concise and direct. Inspect referenced PRs, commits, files, Kanban cards, or worker logs when helpful to answer David's questions or verify claims.",
        "2. **Never auto-resolve unprompted**: While David is asking questions, weighing trade-offs, or exploring alternatives, do **not** run any resolution command (`hermes inbox decide`, `hermes inbox card-action`, `hermes inbox act`, `hermes inbox archive`, `hermes inbox junk`).",
        "3. **Act when instructed**: When David explicitly tells you to execute a choice, approve/park/archive, unblock with nuance, or revise a draft, run the matching `hermes inbox ...` command below via your shell tool and briefly confirm what ran.",
        "",
        "## Item Summary",
        f"- **Title**: {title}",
    ]
    meta_bits = [b for b in (archetype, category, origin, impact) if b]
    if meta_bits:
        lines.append(f"- **Meta**: {' · '.join(meta_bits)}")
    if card_id:
        lines.append(f"- **Kanban Card ID**: `{card_id}`")
    if ask_id:
        lines.append(f"- **Aurora Ask ID**: `{ask_id}`")
    if inbox_sid:
        lines.append(f"- **Inbox Session ID**: `{inbox_sid}`")
    if worker_sid:
        lines.append(f"- **Worker Session ID**: `{worker_sid}`")
    elif session_id and session_id != inbox_sid:
        lines.append(f"- **Owning Session ID**: `{session_id}`")
    if peek_sid and peek_sid not in (worker_sid, session_id, inbox_sid):
        lines.append(f"- **Peek Session ID**: `{peek_sid}`")

    rec = ctx.get("recommended") if isinstance(ctx.get("recommended"), dict) else {}
    if rec.get("label"):
        lines.append(f"- **★ Recommended**: {rec['label']}")
        if rec.get("why"):
            lines.append(f"  - Why: {rec['why']}")

    steps = str(ctx.get("step_instructions") or ctx.get("action_question") or "").strip()
    if not steps and isinstance(ctx.get("step_list"), list) and ctx["step_list"]:
        steps = "\n".join(f"{i + 1}. {s}" for i, s in enumerate(ctx["step_list"]) if str(s).strip())
    if steps:
        lines.extend(["", "## What's Needed", steps[:3000]])

    if ctx.get("command"):
        lines.extend(["", "## Command", f"```sh\n{str(ctx['command']).strip()}\n```"])

    for heading, field_name in (
        ("Situation", "situation"),
        ("What Hermes Already Tried", "tried"),
        ("If Skipped", "if_skipped"),
    ):
        val = str(ctx.get(field_name) or "").strip()
        if val:
            lines.extend(["", f"## {heading}", val[:4000]])

    vetter = ctx.get("vetter") if isinstance(ctx.get("vetter"), dict) else {}
    if vetter:
        vet_parts = []
        if vetter.get("passes"):
            vet_parts.append(f"passes={vetter['passes']}")
        if vetter.get("escalationCategory"):
            vet_parts.append(f"category={vetter['escalationCategory']}")
        if vetter.get("vettedBy"):
            vet_parts.append(f"by={vetter['vettedBy']}")
        lines.extend(["", f"## Auto-Vetter ({', '.join(vet_parts) or 'escalated'})"])
        if vetter.get("whyNotDecided"):
            lines.append(str(vetter["whyNotDecided"]).strip()[:3000])

    choices = ctx.get("choices") if isinstance(ctx.get("choices"), list) else []
    if choices:
        lines.extend(["", "## Available Choices"])
        for c in choices:
            if not isinstance(c, dict):
                continue
            cid = str(c.get("choice_id") or c.get("id") or "").strip()
            clabel = str(c.get("label") or cid).strip()
            cact = str(c.get("action") or "").strip()
            cons = str(c.get("consequence") or "").strip()
            rec_tag = " *(Recommended)*" if c.get("recommended") else ""
            act_tag = f" [action={cact}]" if cact else ""
            lines.append(f"- `{cid}`: **{clabel}**{rec_tag}{act_tag}" + (f" — {cons}" if cons else ""))

    actions = ctx.get("actions") if isinstance(ctx.get("actions"), list) else []
    if actions:
        lines.extend(["", "## Card Actions"])
        for a in actions:
            if not isinstance(a, dict) or not a.get("id"):
                continue
            aid = str(a.get("id")).strip()
            alabel = str(a.get("label") or aid).strip()
            akind = str(a.get("kind") or "").strip()
            lines.append(f"- `{aid}` ({akind}): **{alabel}**")

    peek_msgs = extra_peek_messages if isinstance(extra_peek_messages, list) else []
    if peek_msgs:
        lines.extend(["", "## Recent Worker / Session Messages"])
        for m in peek_msgs[-6:]:
            if not isinstance(m, dict):
                continue
            mrole = str(m.get("role") or "assistant").upper()
            mcontent = str(m.get("content") or m.get("text") or "").strip()
            if mcontent:
                lines.append(f"**{mrole}**: {mcontent[:1200]}")

    # Build exact shell-safe resolution commands
    cmd_lines: list[str] = []
    if kind == "ask" and (ask_id or card_id):
        target_sess = session_id or (f"card:{card_id}" if card_id else "inbox")
        id_flags = []
        if ask_id:
            id_flags.append(f"--ask-id {shlex.quote(ask_id)}")
        if card_id:
            id_flags.append(f"--card-id {shlex.quote(card_id)}")
        base_decide = f"hermes inbox decide --session {shlex.quote(target_sess)} {' '.join(id_flags)}".strip()
        for c in choices:
            if not isinstance(c, dict):
                continue
            cid = str(c.get("choice_id") or c.get("id") or "").strip()
            clabel = str(c.get("label") or cid).strip()
            cact = str(c.get("action") or "").strip()
            if not cid:
                continue
            act_flag = f" --choice-action {shlex.quote(cact)}" if cact else ""
            cmd_lines.append(
                f"# Choice '{clabel}':\n"
                f"{base_decide} --choice-id {shlex.quote(cid)}{act_flag} --answer {shlex.quote(clabel)}"
            )
        if not choices and rec.get("id") and rec.get("id") != "open_nuance":
            rcid = str(rec.get("choice_id") or rec.get("id")).strip()
            ract = str(rec.get("action") or "").strip()
            rlabel = str(rec.get("label") or rcid).strip()
            act_flag = f" --choice-action {shlex.quote(ract)}" if ract else ""
            cmd_lines.append(
                f"# Recommended '{rlabel}':\n"
                f"{base_decide} --choice-id {shlex.quote(rcid)}{act_flag} --answer {shlex.quote(rlabel)}"
            )
        cmd_lines.append(
            f"# Custom nuance / guidance answer:\n"
            f"{base_decide} --choice-id answer --choice-action answer --answer \"<David's exact instruction>\""
        )
        if card_id:
            cmd_lines.append(
                f"# Direct card hold action (release | retry | archive | undefer):\n"
                f"hermes inbox card-action --card-id {shlex.quote(card_id)} --action release --note \"<optional note>\""
            )
    elif kind == "inbox" and inbox_sid:
        q_sid = shlex.quote(inbox_sid)
        q_tkey = shlex.quote(target_key or f"inbox:{inbox_sid}")
        for a in actions:
            if not isinstance(a, dict) or not a.get("id") or a.get("id") == "archive":
                continue
            aid = str(a["id"]).strip()
            alabel = str(a.get("label") or aid).strip()
            akind = str(a.get("kind") or "").strip()
            needs_in = bool(a.get("input"))
            in_flag = " --input \"<value>\"" if needs_in else ""
            if akind == "prompt":
                cmd_lines.append(
                    f"# Action '{alabel}' (submits prompt in card session via Desktop):\n"
                    f"hermes inbox discuss-dispatch --target-key {q_tkey} --action {shlex.quote(aid)}{in_flag}"
                )
            else:
                cmd_lines.append(f"# Action '{alabel}':\nhermes inbox act {q_sid} {shlex.quote(aid)}{in_flag}")
        cmd_lines.append(
            f"# Revise / steer card options in-place (keeps card open in Inbox):\n"
            f"hermes inbox discuss-dispatch --target-key {q_tkey} --action __riff__ --input \"<instruction>\""
        )
        cmd_lines.append(f"# Archive / dismiss item:\nhermes inbox archive {q_sid}")
    elif kind == "social_session" and session_id:
        q_tkey = shlex.quote(target_key or f"social:{session_id}")
        cmd_lines.append(
            f"# Steer social draft in-place:\n"
            f"hermes inbox discuss-dispatch --target-key {q_tkey} --action __riff__ --input \"<instruction>\""
        )

    if cmd_lines:
        lines.extend([
            "",
            "## Resolution CLI Commands (ONLY run when David explicitly asks you to resolve/act)",
            "```sh",
            "\n\n".join(cmd_lines),
            "```",
        ])

    return "\n".join(lines)

