# Inbox policy implementation; loaded by store.py.
# Shares the facade namespace to preserve path-loading and monkeypatch compatibility.

class _Noise:
    def _refuse(self, reason, title, body, prompt, poster, key, error_class=AgentOwnedPost, type_name=None):
        pol = policy_module()
        family = pol.family(poster)
        event = {"at": self.clock(), "family": family, "poster": poster, "key": key,
                 "title": title, "body": body, "accept_prompt": prompt, "reason": reason}
        if reason in ("ask_missing", "ask_invalid"):
            reason = f"{reason}: {pol.RETRY_SHAPE}"
        elif reason == "ask_self_attested":
            reason = f"{reason}: {pol.SELF_ATTESTED_MSG}"
        elif reason == "poster_missing_keyed":
            reason = f"{reason}: {pol.missing_poster_hint(self.home, type_name)}"
        declared = pol.declared_label(poster)
        if declared:
            reason += (f"\n\nThe poster declared itself `{declared}` but this post came from a {family} run, so the "
                       f"`{family}` rules applied (effective poster `{poster}`).")
        task = None
        try:
            task = (self._task_creator or kanban_task_creator)(
                title=f"Inbox refused: {title}"[:120],
                body=f"Reason: {reason}\n\n{title}\n\n{body}\n\nRequested instruction: {prompt}",
                assignee="default", idempotency_key=f"inbox-refused:{family}:{key or title}")
            event["task"] = task
        except Exception as exc:
            event["routing_error"] = f"{type(exc).__name__}: {exc}"
        path = self.home / "inbox" / "refusals.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = (json.dumps(event, ensure_ascii=True) + "\n").encode()
        with refusal_log_lock(path):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                pending = memoryview(data)
                while pending:
                    written = os.write(fd, pending)
                    if written <= 0:
                        raise OSError("refusal append made no progress")
                    pending = pending[written:]
                os.fsync(fd)
            finally:
                os.close(fd)
        if "routing_error" in event:
            reason += f"; kanban routing failed: {event['routing_error']} (saved to {path})"
        raise error_class(reason, task)

    def _ignored_streak(self, side, db, poster: Optional[str], now: float) -> int:
        """Count archived-untouched by stable family, including unlabelled legacy rows.

        A generic 'Do it' on a repair is not a human decision. A resolved decision, or an
        accepted type-specific action (e.g. `post` on a draft), is one and resets the streak.
        So is a 'Do it' on an agent-owned family's (kanban/cron) card that carries an ask:
        admission only lets those families carry an ask derived from their card's human_request
        (never self-attested), so accepting it is David answering an owner decision, not a repair.
        An unmute has an explicit fix receipt.
        """
        policy = policy_module()
        family = policy.family(poster)
        reg = policy.registry(self.home).get(family) or {}
        owner_asks = reg.get("owner") in policy.AGENT_OWNERS
        row = side.execute("SELECT unmuted_at FROM unmutes WHERE poster=? AND fix_commit IS NOT NULL", (family,)).fetchone()
        since = max(now - MUTE_WINDOW_S, float(row["unmuted_at"]) if row else 0.0)
        streak = 0
        for r in side.execute("SELECT session_id, key, state, poster, outcome, ask_json FROM items WHERE created_at>=? "
                              "ORDER BY created_at DESC, rowid DESC", (since,)):
            if policy.family(r["poster"]) != family:
                continue
            if r["state"] == "archived" and side.execute(
                "SELECT 1 FROM handled_archives WHERE session_id=? AND key=? AND poster=? AND outcome='vetoed'",
                (r["session_id"], r["key"], r["poster"]),
            ).fetchone():
                break  # Producer honored this typed veto; the immutable archive still belongs in strict audits.
            if r["state"] == "resolved":
                break
            if r["state"] == "accepted" and (r["outcome"] or "") not in GENERIC_ACCEPTS:
                break  # David picked a type-specific action (post, draft, send_1): a real decision
            if r["state"] == "accepted" and owner_asks and r["ask_json"]:
                break  # David accepted an agent-owned family's human_request-derived ask: a real decision
            if r["state"] in ("accepted", "queuing"):
                continue
            s = db.get_session(r["session_id"])
            if s and not s.get("archived") and not s.get("hidden"):
                continue
            if r["state"] == "archived" or not s or s.get("archived"):
                streak += 1
                if streak >= MUTE_AFTER:
                    break
        return streak

    def _archived_key(self, side, db, key: str, now: float) -> Optional[float]:
        """When the newest card with *key* was archived with no action inside ARCHIVE_STICK_S (and the key was
        not released with unarchive-key since), the time it was archived; else None."""
        row = side.execute("SELECT session_id, state, resolved_at, updated_at FROM items WHERE key=? "
                           "ORDER BY created_at DESC, rowid DESC LIMIT 1", (key,)).fetchone()
        if row is None or row["state"] not in ("open", "archived"):
            return None  # accepted / resolved / queuing: David acted on it
        s = db.get_session(row["session_id"])
        if s and not s.get("hidden"):
            return None  # un-hidden = accepted (Do it / a reply) before any archive: David engaged
        if row["state"] == "open" and s and not s.get("archived"):
            return None  # still open
        at = float(row["resolved_at"] or row["updated_at"] or 0)
        rel = side.execute("SELECT released_at FROM key_releases WHERE key=?", (key,)).fetchone()
        if now - at > ARCHIVE_STICK_S or (rel and float(rel["released_at"]) >= at):
            return None
        return at

    def unarchive_key(self, key: str) -> None:
        """Let *key* be posted again before ARCHIVE_STICK_S runs out (a genuinely new decision)."""
        with _lock:
            side = self._side()
            try:
                side.execute("INSERT INTO key_releases(key, released_at) VALUES (?, ?) ON CONFLICT(key) "
                             "DO UPDATE SET released_at=excluded.released_at", (key, self.clock()))
                side.commit()
            finally:
                side.close()

    def _test_env_reason(self) -> Optional[str]:
        """Under pytest (or HERMES_INBOX_TEST) a real Hermes home (~/.hermes, ~/.bb-hermes or one of their
        profiles) is refused; tests post to a temp HERMES_HOME."""
        if not (os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("HERMES_INBOX_TEST")):
            return None
        home = Path(self.home).expanduser().resolve()
        for root in (Path.home() / ".hermes", Path.home() / ".bb-hermes"):
            root = root.resolve()
            if home == root or home.parent == root / "profiles":
                return f"a test run (pytest / HERMES_INBOX_TEST) is posting to the real Inbox at {self.home}"
        return None

    def _file_mute_card(self, poster: Optional[str], title: str, body: str) -> None:
        """One Kanban card per muted poster (idempotent): an agent fixes the poster's signal."""
        self._file_card(
            f"Inbox poster muted as noise: {poster}",
            (f"David archived the last {MUTE_AFTER} Hermes Inbox cards from `{poster}` with no "
             f"action, so the inbox now refuses its posts. Find the code that posts as this poster "
             f"and change it: problems an agent can fix go to a Kanban card (assignee default), "
             f"routine status goes nowhere, and only a decision David alone can make goes to the "
             f"Inbox. Then run `hermes inbox unmute '{poster}' --fix-commit <sha>` on the gateway that refused it.\n\n"
             f"Refused post:\n\n**{title}**\n\n{body[:3000]}"),
            f"inbox-muted:{poster}")

    def _file_card(self, title: str, body: str, idem: str) -> None:
        """One Kanban card per refusal reason (idempotent). Best-effort, never silent."""
        try:
            (self._task_creator or kanban_task_creator)(
                title=title[:120], body=body, assignee="default", idempotency_key=idem)
        except Exception as exc:
            # The refusal itself is the guard; the card is best-effort but never silent: a Kanban worker's
            # terminal is fenced from board writes (HERMES_DELEGATED_CHILD_CONTEXT) and used to hide that here.
            msg = (f"inbox: refused a post but the Kanban fix card ({idem}) could "
                   f"NOT be filed: {type(exc).__name__}: {str(exc)[:200]}. File it from outside a worker "
                   f"fence (hub cron / kanban_create).")
            try:
                import logging
                logging.getLogger(__name__).warning(msg)
            except Exception:
                pass
            try:
                print(msg, file=sys.stderr)
            except Exception:
                pass

    def unmute(self, poster: str, *, fix_commit: Optional[str] = None) -> None:
        if not isinstance(fix_commit, str) or not re.fullmatch(
                r"(?:[a-fA-F0-9]{7,40}|https://github\.com/[^/]+/[^/]+/commit/[a-fA-F0-9]{7,40})", fix_commit):
            raise ValueError("unmute requires a linked fix commit (SHA or GitHub commit URL)")
        family = policy_module().family(poster)
        with _lock:
            side = self._side()
            try:
                side.execute("INSERT INTO unmutes(poster, unmuted_at, fix_commit) VALUES (?, ?, ?) ON CONFLICT(poster) "
                             "DO UPDATE SET unmuted_at=excluded.unmuted_at,fix_commit=excluded.fix_commit",
                             (family, self.clock(), fix_commit))
                side.execute("DELETE FROM junk_mutes WHERE family=?", (family,))
                side.commit()
            finally:
                side.close()

    def junk(self, session_id: str) -> Optional[dict]:
        item = self.get(session_id)
        if not item:
            return None
        family = policy_module().family(item.get("poster"))
        prefix = (item.get("key") or "").split(":", 1)[0]
        with _lock:
            side = self._side()
            try:
                side.execute("INSERT OR REPLACE INTO junk_mutes VALUES (?,?,?,?)",
                             (family, prefix, self.clock(), session_id))
                side.commit()
            finally:
                side.close()
        self.archive(session_id)
        task = (self._task_creator or kanban_task_creator)(
            title=f"Inbox Junk: fix poster family {family}"[:120],
            body=(f"Load five-whys and trace producer → post contract → user-visible card. "
                  f"The owner marked this card as Junk; family {family!r}, key prefix {prefix!r} is muted. "
                  f"Fix the producer and add a failing regression before changing code; unmute only with the fix commit.\n\n"
                  f"Original card attachment (metadata/action snapshot):\n{json.dumps(item, default=str)}"),
            assignee="default", idempotency_key=f"inbox-junk:{family}:{prefix}")
        return {"ok": True, "task": task, "family": family, "key_prefix": prefix}

    def _junk_muted(self, side, poster, key):
        family = policy_module().family(poster)
        prefix = (key or "").split(":", 1)[0]
        return side.execute("SELECT 1 FROM junk_mutes WHERE family=? AND key_prefix=?", (family, prefix)).fetchone() is not None
