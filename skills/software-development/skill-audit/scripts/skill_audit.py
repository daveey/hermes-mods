#!/usr/bin/env python3
"""Audit Hermes skills: size vs the skill_manage cap, lost (never-retried) skill writes, broken/orphan
references, overlaps, stale skills and weak descriptions.

  skill_audit.py --report [--days 7]   full markdown report (weekly audit job)
  skill_audit.py --signal [--days 7]   stable lines only; empty when nothing needs attention (daily monitor)
  skill_audit.py --outcomes [--days 7] [--cp-url URL]   read-only run/load correlation only

Stdlib only. Reads $HERMES_HOME (default ~/.hermes): skills/, skills/.usage.json, skills/.bundled_manifest,
state.db, and every dir in config.yaml skills.external_dirs. Writes the arguments of each lost write to
$HERMES_HOME/cache/skill-audit/lost-<tool_call_id>.json so an agent can re-apply the note. After handling one
(re-applied, or judged superseded), append "<tool_call_id> <note>" to $HERMES_HOME/cache/skill-audit/acked.txt.
"""
import argparse, glob, json, math, os, re, sqlite3, time
import subprocess
import sys
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlencode, urlsplit



class OutcomesUnavailable(ValueError):
    """No complete, bounded observational sample could be read."""


def _object(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _epoch(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        try:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            number = stamp.replace(tzinfo=stamp.tzinfo or timezone.utc).timestamp()
        except (AttributeError, TypeError, ValueError, OverflowError):
            return None
    if not math.isfinite(number):
        return None
    return number / 1000 if number > 1e12 else number


def _outcome(run):
    # Lifecycle outcomes, not judged correctness. Unknown/released/running are not failures.
    value = run.get("outcome") or run.get("status")
    if value in ("completed", "done", "success", "succeeded", "passed"):
        return "completed"
    if value == "blocked":
        return "blocked"
    if value in ("failed", "failure", "crashed", "timed_out", "spawn_failed", "gave_up"):
        return "failed"
    return None


def _outcomes_env():
    """Read only the active home's CP env file, with process env taking precedence.

    Alias/flag names follow core aurora_env and aurora_kanban. Never load .env,
    mutate os.environ, import bootstrappers, or fall back to another profile.
    """
    env = {}
    path = Path(HOME) / "aurora-cp.env"
    if path.exists():
        with path.open(encoding="utf-8") as stream:
            text = stream.read(65537)
        if len(text) > 65536:
            raise OutcomesUnavailable("CP environment file exceeds safety limit")
        for line in text.splitlines():
            match = re.match(r"^\s*(?:export\s+)?([A-Z_][A-Z_0-9]*)\s*=\s*(.*?)\s*$", line)
            if match:
                key, value = match.groups()
                if value[:1] in ("'", '\"'):
                    end = value.find(value[0], 1)
                    if end < 0:
                        raise OutcomesUnavailable("Malformed CP environment file")
                    value = value[1:end]
                else:
                    value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
                env[key] = value
    env.update(os.environ)
    return env



def _session_provider():
    """Recognize simple persisted provider settings without importing a writable runtime.

    Core persistence_assembly also selects Aurora via persistence.provider. YAML
    indirection/merges are deliberately unavailable, not a SQLite fallback.
    """
    path = Path(HOME) / "config.yaml"
    if not path.exists():
        return "sqlite"
    with path.open(encoding="utf-8") as stream:
        text = stream.read(262145)
    if len(text) > 262144 or re.search(r"(?:^|\s)<<\s*:", text):
        raise OutcomesUnavailable("Persistence config exceeds supported read-only syntax/size")
    sections = list(re.finditer(r"^(?:persistence|'persistence'|\"persistence\")[ \t]*:[ \t]*([^\n]*)\n?", text, re.M))
    if not sections:
        if re.search(r"\bpersistence\b", text):
            raise OutcomesUnavailable("Persistence config requires explicit --cp-url or supported block syntax")
        return "sqlite"
    if len(sections) != 1:
        raise OutcomesUnavailable("Ambiguous persistence config")
    section = sections[0]
    inline = section[1].split("#", 1)[0].strip()
    if inline:
        match = re.fullmatch(r"\{\s*['\"]?provider['\"]?\s*:\s*['\"]?(sqlite|aurora)['\"]?\s*\}", inline)
    else:
        block = re.split(r"\n(?=[^\s#])", text[section.end():], maxsplit=1)[0]
        matches = list(re.finditer(r"^[ \t]+['\"]?provider['\"]?[ \t]*:[ \t]*['\"]?(sqlite|aurora)['\"]?[ \t]*(?:#.*)?$", block, re.M))
        match = matches[0] if len(matches) == 1 else None
    if not match:
        raise OutcomesUnavailable("Persistence provider config unavailable; specify --cp-url for Aurora")
    return match[1]


class OutcomeReader:
    """Bounded GET-only CP and mode=ro SQLite readers; no runtime/config writes."""
    def __init__(self, *, cp_url=None, max_rows=10000, max_requests=100, timeout=3):
        self.env = _outcomes_env()
        truthy = {"1", "true", "yes", "on"}
        enabled = lambda key: str(self.env.get(key, "")).strip().lower() in truthy
        token = next((self.env[k] for k in ("HERMES_CP_API_TOKEN", "HERMES_AURORA_CP_TOKEN",
                                          "HERMES_CONTROL_PLANE_TOKEN") if self.env.get(k)), "")
        self.kanban_aurora = bool(cp_url) or enabled("HERMES_AURORA_PRIMARY") or (
            enabled("HERMES_AURORA_KANBAN") if self.env.get("HERMES_AURORA_KANBAN")
            else bool(token))
        self.sessions_aurora = (bool(cp_url) or enabled("HERMES_AURORA_PRIMARY") or
                               enabled("HERMES_AURORA_SESSIONS") or _session_provider() == "aurora")
        self.url = cp_url or self.env.get("HERMES_AURORA_CP_URL") or self.env.get("HERMES_CONTROL_PLANE_URL")
        if (self.kanban_aurora or self.sessions_aurora) and not self.url:
            raise OutcomesUnavailable("Aurora selected but CP URL unavailable; legacy SQLite not used")
        if self.url:
            try:
                parsed = urlsplit(self.url)
            except ValueError:
                raise OutcomesUnavailable("Invalid CP URL") from None
            if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise OutcomesUnavailable("Invalid CP URL")
        self.token, self.max_rows = token, max_rows
        self.rows_remaining = max_rows
        self.remaining, self.timeout = max_requests, timeout
        self.deadline = time.monotonic() + 30


    def get(self, path, **params):
        if not self.url:
            raise OutcomesUnavailable("CP URL unavailable")
        if self.remaining <= 0 or time.monotonic() >= self.deadline:
            raise OutcomesUnavailable("CP request/time safety limit reached; sample incomplete")
        self.remaining -= 1
        url = self.url.rstrip("/") + path + ("?" + urlencode(params) if params else "")
        try:
            # Killable stdlib-only child bounds DNS, headers and slow response
            # streams too. No daemon threads or stuck HTTP readers survive.
            remaining = min(self.timeout, self.deadline - time.monotonic())
            if remaining <= 0:
                raise OutcomesUnavailable("CP request/time safety limit reached; sample incomplete")
            reply = subprocess.run([sys.executable, "-I", "-B", str(Path(__file__).with_name("outcome_http.py"))],
                input=json.dumps(dict(url=url, token=self.token, timeout=remaining)).encode(),
                capture_output=True, timeout=remaining)
            if reply.returncode == 2:
                raise OutcomesUnavailable("CP response exceeds safety limit")
            if reply.returncode:
                raise OutcomesUnavailable("CP read failed; legacy SQLite not used")
            if time.monotonic() >= self.deadline:
                raise OutcomesUnavailable("CP request/time safety limit reached; sample incomplete")
            result = json.loads(reply.stdout)
            if not isinstance(result, dict):
                raise OutcomesUnavailable("Invalid CP response")
            return result
        except OutcomesUnavailable:
            raise
        except subprocess.TimeoutExpired:
            raise OutcomesUnavailable("CP request/time safety limit reached; sample incomplete") from None
        except Exception:
            # Do not expose response bodies, bearer tokens or private URLs in reports.
            raise OutcomesUnavailable("CP read failed; legacy SQLite not used") from None

    def consume(self, count):
        self.rows_remaining -= count
        if self.rows_remaining < 0 or time.monotonic() >= self.deadline:
            raise OutcomesUnavailable("Row/time safety limit reached; sample incomplete")

    def sql(self, path, query, params=()):
        if not Path(path).is_file():
            raise OutcomesUnavailable("SQLite source unavailable")
        until = min(self.deadline, time.monotonic() + self.timeout)
        try:
            with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True,
                                         timeout=self.timeout)) as con:
                con.row_factory = sqlite3.Row
                con.execute("PRAGMA query_only=ON")
                con.set_progress_handler(lambda: int(time.monotonic() >= until), 1000)
                rows = con.execute(query, (*params, self.max_rows + 1)).fetchall()
        except sqlite3.Error:
            raise OutcomesUnavailable("SQLite source unreadable or unsupported schema") from None
        if len(rows) > self.max_rows:
            raise OutcomesUnavailable("SQLite row safety limit reached; sample incomplete")
        self.consume(len(rows))
        return [dict(row) for row in rows]

    def runs(self, since, lane=None):
        if not self.kanban_aurora:
            if lane:
                raise OutcomesUnavailable("Lane filtering requires Aurora")
            path = self.env.get("HERMES_KANBAN_DB") or os.path.join(HOME, "kanban.db")
            return self.sql(path, "SELECT * FROM task_runs WHERE ended_at>=? ORDER BY ended_at,id LIMIT ?", (since,))
        runs, cards, offset = [], set(), 0
        while True:
            params = dict(include_terminal="true", limit=100, offset=offset)
            if lane:
                params["lane"] = lane
            page = self.get("/v1/cards", **params)
            batch = page.get("cards")
            if not isinstance(batch, list) or len(batch) > 100:
                raise OutcomesUnavailable("Invalid CP cards page")
            self.consume(len(batch))
            for card in batch:
                if not isinstance(card, dict) or not isinstance(card.get("id"), str):
                    raise OutcomesUnavailable("Invalid CP card")
                if card["id"] in cards:
                    raise OutcomesUnavailable("Repeated CP card; unstable pagination")
                cards.add(card["id"])
                if len(cards) > self.max_rows:
                    raise OutcomesUnavailable("CP card safety limit reached; sample incomplete")
                detail = self.get("/v1/cards/" + quote(card["id"], safe=""))
                batch_runs = detail.get("runs")
                if not isinstance(batch_runs, list) or detail.get("runs_complete") is False:
                    raise OutcomesUnavailable("Incomplete CP runs")
                self.consume(len(batch_runs))
                for run in batch_runs:
                    if not isinstance(run, dict):
                        raise OutcomesUnavailable("Invalid CP run")
                    ended = _epoch(run.get("ended_at"))
                    # Preserve invalid telemetry for explicit exclusion accounting;
                    # never turn it into an apparently valid empty sample.
                    if ended is None or ended >= since:
                        runs.append({**run, "task_id": card["id"]})
                if len(runs) > self.max_rows:
                    raise OutcomesUnavailable("CP run safety limit reached; sample incomplete")
            offset += len(batch)
            if page.get("has_more") is False or ("has_more" not in page and len(batch) < 100):
                return runs
            if not batch:
                raise OutcomesUnavailable("Incomplete CP card pagination")

    def loads(self, sid):
        if not self.sessions_aurora:
            db = os.path.join(HOME, "state.db")
            if not self.sql(db, "SELECT id FROM sessions WHERE id=? LIMIT ?", (sid,)):
                raise OutcomesUnavailable("Explicit worker session telemetry unavailable")
            return self.sql(db,
                            "SELECT session_id,timestamp,tool_name,role,content FROM messages "
                            "WHERE session_id=? AND tool_name='skill_view' ORDER BY timestamp LIMIT ?", (sid,))
        rows, after = [], 0
        while True:
            page = self.get("/v1/sessions/" + quote(sid, safe="") + "/messages", limit=100,
                            after_id=after, order="oldest", channel="all", include_ancestors="false",
                            include_inactive="false", include_compacted="true")
            batch = page.get("messages")
            if page.get("session_found") is False or not isinstance(batch, list) or len(batch) > 100:
                raise OutcomesUnavailable("Session messages unavailable")
            if any(not isinstance(row, dict) for row in batch):
                raise OutcomesUnavailable("Invalid session messages")
            if page.get("anchor_found") is False or page.get("session_id", sid) != sid:
                raise OutcomesUnavailable("Session identity or cursor mismatch")
            ids = [row.get("id") for row in batch]
            if any(not isinstance(value, int) or isinstance(value, bool) for value in ids) or any(
                    value <= previous for previous, value in zip([after] + ids, ids)):
                raise OutcomesUnavailable("Invalid session message cursor")
            self.consume(len(batch))
            rows.extend(batch)
            if len(rows) > self.max_rows:
                raise OutcomesUnavailable("CP message safety limit reached; sample incomplete")
            if batch:
                after = ids[-1]
            if page.get("has_more") is False or ("has_more" not in page and len(batch) < 100):
                return rows
            if not batch:
                raise OutcomesUnavailable("Incomplete CP message pagination")


def skill_outcomes(days, *, reader=None, lane=None, **options):
    """Correlate successful skill_view results with explicit run sessions/time windows.

    Core .usage.json is aggregate-only. repopt skill-roi uses skills_used metadata,
    not session loads. Neither is substituted here for observed successful loads.
    """
    try:
        reader = reader or OutcomeReader(**options)
        now = time.time()
        runs = reader.runs(now - days * 86400, lane=lane)
        counts, seen, sessions = defaultdict(lambda: dict(completed=0, blocked=0, failed=0)), {}, {}
        omitted = defaultdict(int)
        for run in runs:
            outcome = _outcome(run)
            if outcome is None:
                omitted["unresolved/other outcomes"] += 1
                continue
            start, end = _epoch(run.get("started_at")), _epoch(run.get("ended_at"))
            if start is None or end is None or not (start <= end <= now) or end < now - days * 86400:
                omitted["missing/invalid run time window"] += 1
                continue
            rid = run.get("id")
            meta = _object(run.get("metadata"))
            sid = run.get("session_id") or meta.get("session_id") or meta.get("worker_session_id")
            if not isinstance(sid, str) or not sid or rid is None:
                omitted["missing explicit run/session identity"] += 1
                continue
            identity = str(rid)
            fingerprint = (sid, outcome, start, end)
            if identity in seen:
                if seen[identity] != fingerprint:
                    raise OutcomesUnavailable("Conflicting duplicate run records")
                continue
            seen[identity] = fingerprint
            if sid not in sessions:
                sessions[sid] = reader.loads(sid)
            names = set()
            for row in sessions[sid]:
                stamp = _epoch(row.get("timestamp", row.get("created_at")))
                if row.get("session_id", sid) != sid or row.get("role") != "tool" or row.get("tool_name") != "skill_view":
                    continue
                result = _object(row.get("content"))
                name = result.get("name")
                if stamp is not None and start <= stamp <= end and result.get("success") is True and isinstance(name, str) and name:
                    names.add(name)
            if not names:
                omitted["no observed successful named skill load in run window"] += 1
            for name in names:
                counts[name][outcome] += 1
        return dict(available=True, counts=dict(counts), omitted=dict(omitted),
                    source=("Aurora" if reader.kanban_aurora else "SQLite") + " runs + " +
                    ("Aurora" if reader.sessions_aurora else "SQLite") + " session tool results")
    except (OutcomesUnavailable, OSError, UnicodeError) as exc:
        return dict(available=False, reason=str(exc) if isinstance(exc, OutcomesUnavailable) else "Source unavailable")


def print_skill_outcomes(report, days):
    print(f"\n## Skill outcomes, last {days} days (correlation only)\n")
    print("Observational co-occurrence, not causation or a skill quality score. "
          "Counts are distinct run/skill pairs; multi-skill rows must not be summed as distinct runs.")
    print("Only successful named skill_view tool results inside the explicit worker session and run time window "
          "are observed. Auto/preloaded skills, unpersisted loads and child/ancestor sessions are not inferred. "
          "Failed includes crashed, timed_out, spawn_failed and gave_up; other unresolved outcomes are excluded.")
    if not report["available"]:
        print("\nUnavailable: " + report["reason"])
        return
    print("\nSource: " + report["source"] + "; window uses run end time (UTC).")
    print("\n| skill | completed | blocked | failed |\n|---|---:|---:|---:|")
    for name, row in sorted(report["counts"].items()):
        label = name.replace("\\", "\\\\").replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")
        label = "".join(ch if ch.isprintable() else " " for ch in label)
        print(f"| {label} | {row['completed']} | {row['blocked']} | {row['failed']} |")
    if not report["counts"]:
        print("\nNo correlated loads in the available sample; this is not evidence of no skill use.")
    for reason, count in sorted(report["omitted"].items()):
        print(f"- Excluded: {count} run records: {reason}.")

CAP = 100_000            # tools/skill_manager_tool.py MAX_SKILL_CONTENT_CHARS
WARN, CRIT = 0.70, 0.90
HOME = os.path.expanduser(os.environ.get("HERMES_HOME", "~/.hermes"))
SKILLS = os.path.join(HOME, "skills")
OUT = os.path.join(HOME, "cache", "skill-audit")
STOP = set("use when the a an and or to of for in on with via from by is it this that your user's".split())


def external_dirs():
    try:
        txt = open(os.path.join(HOME, "config.yaml")).read()
    except OSError:
        return []
    m = re.search(r"^\s*external_dirs:\s*\n((?:\s+-\s*.+\n)+)", txt, re.M)
    if not m:
        return []
    return [os.path.expanduser(x.strip().strip("'\"")) for x in re.findall(r"-\s*(.+)", m.group(1))]


def load_skills():
    skills = {}
    for root in [SKILLS] + external_dirs():
        for p in glob.glob(os.path.join(root, "**", "SKILL.md"), recursive=True):
            rel = os.path.relpath(p, root)
            if any(part.startswith(".") for part in rel.split(os.sep)):
                continue
            t = open(p, encoding="utf-8", errors="replace").read()
            mn = re.search(r"^name:\s*(.+)$", t, re.M)
            md = re.search(r"^description:\s*(.+)$", t, re.M)
            name = mn.group(1).strip() if mn else "?"
            desc = md.group(1).strip().strip("\"'") if md else ""
            d = os.path.dirname(p)
            files = [f for f in glob.glob(os.path.join(d, "**", "*"), recursive=True)
                     if os.path.isfile(f) and f != p and "__pycache__" not in f]
            rec = dict(name=name, desc=desc, path=p, dir=d, text=t, size=len(t), files=files,
                       root="external" if root != SKILLS else "local")
            if name in skills:
                rec["shadows"] = skills[name]["path"]
            skills.setdefault(name, rec)
    return skills


def bundled():
    try:
        return {l.split(":")[0] for l in open(os.path.join(SKILLS, ".bundled_manifest")).read().split() if ":" in l}
    except OSError:
        return set()


def usage():
    try:
        return json.load(open(os.path.join(SKILLS, ".usage.json")))
    except (OSError, ValueError):
        return {}


def corpus_text():
    parts = []
    for root in [SKILLS] + external_dirs():
        for f in glob.glob(os.path.join(root, "**", "*.md"), recursive=True):
            if "/." not in f.replace(root, ""):
                try:
                    parts.append(open(f, encoding="utf-8", errors="replace").read())
                except OSError:
                    pass
    return "\n".join(parts)


def landed(args, corpus):
    """True when the new text of every op is already present in some skill file (re-applied later/elsewhere)."""
    try:
        a = json.loads(args)
    except ValueError:
        return False
    chunks = []
    for o in a.get("operations") or [a]:
        new = o.get("new_string") or o.get("content") or o.get("file_content") or ""
        old = o.get("old_string") or ""
        lines = [l.strip() for l in new.splitlines() if l.strip() and l.strip() not in old]
        if lines:
            key = max(lines, key=len)
            chunks.append(re.sub(r"\s+", " ", key)[20:120])
    norm = re.sub(r"\s+", " ", corpus)
    return bool(chunks) and all(c in norm for c in chunks)


def acked():
    try:
        return {l.split()[0] for l in open(os.path.join(OUT, "acked.txt")) if l.strip()}
    except OSError:
        return set()


def _ro_connect(path, timeout=10):
    """Read-only open. mode=ro fails on a WAL db while its -wal/-shm is absent (writers delete them on last close),
    so fall back to mode=rw + query_only, which reads the same data and never writes rows."""
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=timeout)
        c.execute("select 1 from sqlite_master limit 1")
        return c
    except sqlite3.OperationalError:
        c = sqlite3.connect(f"file:{path}?mode=rw", uri=True, timeout=timeout)
        c.execute("PRAGMA query_only=ON")
        return c


def lost_writes(days):
    """Failed skill_manage calls with no later successful write to the same skill in that session."""
    db = os.path.join(HOME, "state.db")
    if not os.path.exists(db):
        return []
    con = _ro_connect(db, timeout=5)
    since = time.time() - days * 86400
    rows = con.execute(
        "select session_id, timestamp, tool_call_id, content from messages "
        "where tool_name='skill_manage' and timestamp>? order by timestamp", (since,)).fetchall()
    calls = {}
    for sid, tc in con.execute(
            "select session_id, tool_calls from messages where timestamp>? and tool_calls like '%skill_manage%'",
            (since - 3600,)):
        try:
            for c in json.loads(tc):
                calls[c.get("id")] = c.get("function", {}).get("arguments", "")
        except (ValueError, TypeError):
            pass
    events = []  # (sid, ts, tcid, ok, skills, error)
    for sid, ts, tcid, content in rows:
        args = calls.get(tcid, "")
        try:
            a = json.loads(args)
            ops = a.get("operations") or [a]
            names = sorted({o.get("name") for o in ops if o.get("name")})
            noop = all(o.get("old_string") is not None and o.get("old_string") == o.get("new_string") for o in ops)
        except (ValueError, AttributeError):
            names, noop = [], False
        ok = '"success": true' in (content or "")
        err = ""
        if not ok:
            m = re.search(r'"error":\s*"(.{0,160})', content or "")
            err = m.group(1) if m else (content or "")[:160]
        if noop:
            continue  # probes like identical old/new strings are not lost notes
        events.append((sid, ts, tcid, ok, names, err, args))
    lost = []
    corpus = corpus_text()
    done = acked()
    for i, (sid, ts, tcid, ok, names, err, args) in enumerate(events):
        if ok or not names:
            continue
        recovered = any(s == sid and t > ts and o and set(names) & set(n) for s, t, _, o, n, _, _ in events[i + 1:])
        if tcid in done:
            continue
        if not recovered and not landed(args, corpus):
            os.makedirs(OUT, exist_ok=True)
            with open(os.path.join(OUT, f"lost-{tcid}.json"), "w") as f:
                json.dump(dict(session=sid, time=ts, skills=names, error=err, arguments=args), f, indent=1)
            lost.append(dict(session=sid, time=ts, tcid=tcid, skills=names, error=err))
    return lost


def ref_issues(skills, custom):
    """references/x.md mentioned but missing (in own dir or the named umbrella dir); files never mentioned."""
    by_dir = defaultdict(str)
    for s in skills.values():
        by_dir[s["dir"]] += s["text"]
    broken, orphans = [], []
    for s in custom.values():
        for ref in sorted(set(re.findall(r"\b(references/[\w./-]+\.\w+)", s["text"]))):
            ref = ref.rstrip(".")
            cands = [os.path.join(s["dir"], ref)] + [os.path.join(o["dir"], ref) for o in skills.values()
                                                      if o["name"] in s["text"] and o is not s]
            if not any(os.path.exists(c) for c in cands):
                broken.append((s["name"], ref))
    corpus = "\n".join(by_dir.values())
    # Reachable = named in a SKILL.md, or in a text file that is itself reachable (a reference may index scripts).
    texts = {f: None for s in skills.values() for f in s["files"] if f.endswith((".md", ".txt"))}
    seen = set()
    while True:
        new = [f for f in texts if f not in seen and os.path.basename(f) in corpus]
        if not new:
            break
        for f in new:
            seen.add(f)
            corpus += "\n" + open(f, encoding="utf-8", errors="replace").read()

    def mentioned(f, d):
        rel = os.path.relpath(f, d)
        parts = rel.split(os.sep)
        if os.path.basename(f) in corpus:
            return True
        if any(p + "/" in corpus for p in parts[1:-1]):  # a mentioned sub-dir covers its files
            return True
        b = os.path.basename(f)  # test_x.py next to a mentioned x.py
        return b.startswith("test_") and b[5:] in corpus and os.path.exists(os.path.join(os.path.dirname(f), b[5:]))

    for s in custom.values():
        for f in s["files"]:
            rel = os.path.relpath(f, s["dir"])
            if rel.split(os.sep)[0] in ("references", "scripts", "templates") and not mentioned(f, s["dir"]):
                orphans.append((s["name"], rel))
    return broken, orphans


def words(s):
    return {w for w in re.findall(r"[a-z0-9]+", (s["name"].replace("-", " ") + " " + s["desc"]).lower())
            if w not in STOP and len(w) > 2}


def overlaps(custom):
    out = []
    items = sorted(custom.values(), key=lambda s: s["name"])
    for i, a in enumerate(items):
        for b in items[i + 1:]:
            wa, wb = words(a), words(b)
            if wa and wb:
                j = len(wa & wb) / len(wa | wb)
                if j >= 0.34:
                    out.append((round(j, 2), a["name"], b["name"]))
    return sorted(out, reverse=True)


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--report", action="store_true")
    g.add_argument("--signal", action="store_true")
    g.add_argument("--outcomes", action="store_true", help="read-only skill/run correlation report only")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--cp-url", help="use Aurora CP for runs and session loads (GET only)")
    ap.add_argument("--outcomes-lane", help="optional Aurora lane scope")
    ap.add_argument("--outcomes-max-rows", type=int, default=10000)
    ap.add_argument("--outcomes-max-requests", type=int, default=100)
    ap.add_argument("--outcomes-timeout", type=float, default=3)
    a = ap.parse_args()
    if not 1 <= a.days <= 3650:
        ap.error("--days must be between 1 and 3650")
    if not 1 <= a.outcomes_max_rows <= 100000 or not 1 <= a.outcomes_max_requests <= 1000:
        ap.error("outcomes row/request limits must be positive and at most 100000/1000")
    if not math.isfinite(a.outcomes_timeout) or not .01 <= a.outcomes_timeout <= 30:
        ap.error("--outcomes-timeout must be between 0.01 and 30 seconds")

    def outcomes_report():
        print_skill_outcomes(skill_outcomes(a.days, cp_url=a.cp_url, lane=a.outcomes_lane,
                             max_rows=a.outcomes_max_rows, max_requests=a.outcomes_max_requests,
                             timeout=a.outcomes_timeout), a.days)

    if a.outcomes:
        outcomes_report()
        return

    skills, man, use = load_skills(), bundled(), usage()
    custom = {n: s for n, s in skills.items() if n not in man}
    lost = lost_writes(a.days)
    oversize = sorted((s["size"] / CAP, n) for n, s in custom.items() if s["size"] >= WARN * CAP)

    if a.signal:
        for frac, n in oversize:
            if frac >= CRIT:
                print(f"oversize {n}")
        for l in lost:
            print(f"lost-write {l['tcid']} {','.join(l['skills'])}")
        return

    broken, orphans = ref_issues(skills, custom)
    now = time.time()

    def age(n):
        t = use.get(n, {}).get("last_used_at")
        if not t:
            return None
        return int((now - time.mktime(time.strptime(t[:19], "%Y-%m-%dT%H:%M:%S"))) / 86400)

    print(f"# Skill audit ({len(skills)} skills: {len(custom)} custom, {len(skills) - len(custom)} bundled; "
          f"cap {CAP:,} chars)\n")
    print("## Near the size cap (SKILL.md)\n")
    for frac, n in reversed(oversize):
        if n in man:
            continue  # bundled: upstream owns it
        s = skills[n]
        print(f"- {n}: {s['size']:,} ({frac:.0%}) {'BUNDLED' if n in man else s['root']} {s['path']}")
    print(f"\n## Lost skill writes, last {a.days} days (failed, never retried in that session)\n")
    for l in lost:
        print(f"- {time.strftime('%m-%d %H:%M', time.localtime(l['time']))} {','.join(l['skills'])} "
              f"session {l['session']}: {l['error'][:120]}  -> {OUT}/lost-{l['tcid']}.json")
    print("\n## Broken reference links\n")
    for n, r in broken:
        print(f"- {n}: {r}")
    print("\n## Unreferenced supporting files\n")
    for n, r in orphans:
        print(f"- {n}: {r}")
    print("\n## Possible overlaps (custom skills, name+description word overlap)\n")
    for j, x, y in overlaps(custom):
        print(f"- {j}: {x} <> {y}")
    print("\n## Custom skills: usage\n")
    print("| skill | size | uses | patches | idle days | where |\n|---|---|---|---|---|---|")
    for n, s in sorted(custom.items()):
        u = use.get(n, {})
        print(f"| {n} | {s['size']:,} | {u.get('use_count', 0)} | {u.get('patch_count', 0)} | "
              f"{age(n) if age(n) is not None else 'never'} | {s['root']} |")
    print("\n## Description problems (custom)\n")
    for n, s in sorted(custom.items()):
        d = s["desc"]
        if not d.lower().startswith("use when") or len(d) > 120:
            print(f"- {n}: {d!r}")
    print("\n## Shadowed names\n")
    for n, s in skills.items():
        if s.get("shadows"):
            print(f"- {n}: {s['path']} shadows {s['shadows']}")
    outcomes_report()


if __name__ == "__main__":
    main()
