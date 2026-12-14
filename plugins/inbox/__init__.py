"""Hermes Inbox: Hermes posts proposals of work as sessions the user reads, runs or archives.

- tools ``inbox_post`` (chats, cron jobs, Kanban workers), ``inbox_outcome`` (read a card's
  decision back by key), ``inbox_types`` (list / show / define card types)
- ``pre_llm_call`` hook: a user turn in an open inbox message accepts it (moves it to Recents)
- CLI ``hermes inbox post|list|archive|act|outcome|types`` for scripts without an agent
- REST under /api/plugins/inbox (dashboard/plugin_api.py) for the Desktop sidebar section
See store.py for the data model.
"""
from __future__ import annotations

import importlib.util
import json
import os
import logging
import sys
from pathlib import Path

log = logging.getLogger(__name__)
_STORE = Path(__file__).resolve().parent / "store.py"


def _load_mtime_module(path: Path, prefix: str):
    key = f"{prefix}_{int(path.stat().st_mtime_ns)}"
    mod = sys.modules.get(key)
    if mod is None or getattr(mod, "_hermes_loading", False):
        import threading as _hermes_threading
        with sys.__dict__.setdefault("_hermes_mods_load_lock", _hermes_threading.RLock()):
            mod = sys.modules.get(key)
            if mod is None or getattr(mod, "_hermes_loading", False):
                spec = importlib.util.spec_from_file_location(key, path)
                mod = importlib.util.module_from_spec(spec)
                mod._hermes_loading = True
                prev = sys.modules.get(spec.name)
                sys.modules[spec.name] = mod
                try:
                    spec.loader.exec_module(mod)
                except BaseException:
                    if prev is None:
                        sys.modules.pop(spec.name, None)
                    else:
                        sys.modules[spec.name] = prev
                    raise
                finally:
                    mod.__dict__.pop("_hermes_loading", None)
    return mod


def store_module():
    return _load_mtime_module(_STORE, "_hermes_inbox_store")


SCHEMA = {
    "name": "inbox_post",
    "description": (
        "Post a message to David's Hermes Inbox (left sidebar of Hermes Desktop): a proposal of work "
        "he can read, run with one click ('Do it'), reply to, or archive. Use it when you noticed "
        "something worth doing that needs his go-ahead and he is not in this conversation (cron jobs, "
        "background workers, audits). The message becomes its own session: `body` is what you found "
        "and why it matters (markdown, concrete facts), `accept_prompt` is the exact instruction that "
        "runs when he presses Do it, written so a fresh agent can execute it with no other context. "
        "Pass a stable `key` for recurring findings (e.g. 'vast-idle:2481930') so a re-post updates "
        "the open message instead of adding a duplicate. Do not post routine status or completed "
        "work; post only actionable proposals. Never post what an agent can do without David: a "
        "failure, red CI or broken job goes to a Kanban card (assignee default), not the Inbox, and "
        "never post an Inbox card next to a Kanban card for the same work. A poster whose last 2 "
        "cards were archived with no action is refused (PosterMuted) until fixed and unmuted; posts "
        "telling an agent to fix/unblock a Kanban card are refused outright (AgentFixablePost).\n"
        "ASK (required unless the type has resolve actions): pass ask={interaction: approval|credential|\n"
        "publish_as_david|physical|preference, why_human: why only David can do this, action: the exact thing he\n"
        "does}. A post without it is refused (ask_missing) and the error repeats this shape: repost with `ask`. A\n"
        "Kanban worker whose card has a human_request gets ask filled from it automatically.\n"
        "CARD TYPES: pass `type` (+ `fields`) to get a decision card with that type's own buttons "
        "instead of Do it. A type is a YAML spec (see inbox_types) declaring `fields` (required / max "
        "length / preview) and `actions`, each of kind `resolve` (records the decision, closes the card, "
        "no agent turn; with `input` the user edits a value first, e.g. Edit tweet text) or `prompt` "
        "(runs a templated instruction like '{{id}}: {{input}}' in the card's chat). Archive is always "
        "there and means 'dismissed, no decision'. Read the decision back later with "
        "inbox_outcome(key) and act on it; never treat an open or archived card as approval. Typed "
        "cards need no accept_prompt unless one of the type's prompt templates uses {{accept_prompt}}. "
        "Example: type='x-post', fields={'id':'Q3','text':'...','slot':'Tue 9am'}, key='x-post:Q3'. "
        "Re-posting the same key refreshes the OPEN card's fields; once David acted on a card with "
        "resolve actions (or archived it), a re-post with that key opens a new card."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Short headline, <= 80 chars, phrased as the proposal."},
            "body": {"type": "string", "description": "Markdown: what you observed, evidence, cost/risk."},
            "accept_prompt": {"type": "string", "description": "Self-contained instruction run on 'Do it'."},
            "key": {"type": "string", "description": "Dedupe key; re-posting with it updates the open message."},
            "poster": {"type": "string", "description": "Registered poster family; defaults to calling session source."},
            "ask": {"type": "object", "description": "Required unless the type has resolve actions. Explain the owner-only decision, not agent work.",
                    "properties": {"interaction": {"type": "string", "enum": ["approval", "credential", "publish_as_david", "physical", "preference"]},
                                   "why_human": {"type": "string"}, "action": {"type": "string"}},
                    "required": ["interaction", "why_human", "action"], "additionalProperties": False},
            "cwd": {"type": "string", "description": "Working directory for the work (defaults to yours)."},
            "prompt_label": {"type": "string", "description": "Optional one-line summary of what Do it will do, "
                             "shown on the card instead of the full accept_prompt (e.g. 'stop the idle Vast box')."},
            "type": {"type": "string", "description": "Card type name (default 'default' = Do it / Archive). "
                     "List available types with inbox_types(action='list')."},
            "fields": {"type": "object", "additionalProperties": {"type": "string"},
                       "description": "Values for the type's declared fields (strings). Required fields must "
                       "be present; values over a field's max are rejected."},
        },
        "required": ["title", "body"],
        "additionalProperties": False,
    },
}


OUTCOME_SCHEMA = {
    "name": "inbox_outcome",
    "description": (
        "Read back what David decided on the newest Inbox card with `key` (the key you passed to "
        "inbox_post). Returns {state, outcome, value, fields, at, session_id, type, task}: state is open "
        "(no decision yet), accepted (he ran a prompt action or replied), resolved (he pressed a "
        "resolve action) or archived (dismissed, no decision); outcome is the action id he pressed "
        "(e.g. approve / edit / skip, 'archived' for Archive); value is the text he typed for an input "
        "action (e.g. the edited tweet), and fields are the card's fields after any edit. Returns "
        "{found: false} when no card ever had the key. Only act on an explicit resolve outcome."
    ),
    "parameters": {"type": "object", "properties": {
        "key": {"type": "string", "description": "The card's dedupe key, e.g. 'x-post:Q3'."}},
        "required": ["key"], "additionalProperties": False},
}

TYPES_SCHEMA = {
    "name": "inbox_types",
    "description": (
        "List, show or define Inbox card types. A type declares a card's fields and its buttons:\n"
        "  name: x-post\n  label: X post\n  fields:\n    id: {required: true}\n"
        "    text: {required: true, preview: true, max: 280}\n  actions:\n"
        "    - {id: approve, label: Approve, icon: check, style: primary, kind: resolve, row: true}\n"
        "    - {id: edit, label: Edit, icon: edit, kind: resolve, input: {field: text, multiline: true}}\n"
        "    - {id: rewrite, label: Rewrite, kind: prompt, input: {placeholder: What to change},\n"
        "       prompt: 'Rewrite draft {{id}}: {{input}}'}\n"
        "Action kinds: resolve (records outcome=<id> and value=<input>, closes the card; input.field also "
        "writes the value into that field), task (resolve + queues a background Kanban card whose body is the "
        "rendered `prompt`; options assignee (default 'default'), board, title template, skills list; the "
        "card id is returned as `task` by inbox_outcome; if queueing fails the card stays open) and prompt (renders the template with {{field}}, {{input}}, "
        "{{key}}, {{title}}, {{accept_prompt}} in one plain substitution pass and runs it in the card's "
        "chat; the template shows as the button's tooltip). Options: input "
        "{field, multiline, max, placeholder, required}, confirm (true or a message), style "
        "(primary/secondary/danger), icon (codicon name), row (resolve actions without input only: also a "
        "sidebar hover button). 'archive' is reserved (always present). YAML is parsed as YAML 1.2 "
        "(only true/false are booleans); anchors/aliases are rejected. Sources, first wins: local types "
        "(<HERMES_HOME>/inbox/types/<name>.yaml), a skill's inbox-types/<name>.yaml, the built-in "
        "'default'. Prefer shipping a type in the owning skill's inbox-types/ dir; use define for ad-hoc "
        "ones (define cannot redefine 'default' or shadow a skill's type). Names match "
        "^[a-z0-9][a-z0-9_-]{0,63}$."
    ),
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["list", "get", "define"]},
        "name": {"type": "string", "description": "Type name (get / define)."},
        "spec": {"anyOf": [{"type": "object"}, {"type": "string"}],
                 "description": "define: the type as an object or YAML/JSON text."}},
        "required": ["action"], "additionalProperties": False},
}


def _poster_for(session_id: str | None) -> tuple[str | None, str | None]:
    """('cron · Vast idle audit', '/cwd') from the posting session's row."""
    if not session_id:
        return None, None
    try:
        db = store_module().Inbox()._reader()
        try:
            row = db.get_session(session_id) or {}
        finally:
            db.close()
    except Exception:
        return None, None
    source = row.get("source") or ""
    title = (row.get("title") or "").strip()
    label = " · ".join(p for p in (source, title) if p) or None
    return label, row.get("cwd")


def handle_post(args: dict, **context) -> str:
    try:
        args = args or {}
        poster, cwd = _poster_for(context.get("session_id"))
        inbox = store_module().Inbox()
        result = inbox.post(
            args.get("title", ""), args.get("body", ""), args.get("accept_prompt", ""),
            key=args.get("key"), poster=args.get("poster") or poster, cwd=args.get("cwd"), inherited_cwd=cwd, prompt_label=args.get("prompt_label"),
            type=args.get("type"), fields=args.get("fields"), ask=args.get("ask"),
            origin_session=context.get("session_id"),
            missing_provenance=not poster and not args.get("poster"),
        )
        result["posted"] = True
        return json.dumps(result)
    except Exception as exc:
        hint = (" The session row is missing or unreadable. Pass a registered poster, or post from "
                "a session that has a row." if getattr(exc, "reason", None) == "poster_unknown" else "")
        return json.dumps({"posted": False, "error": f"{type(exc).__name__}: {exc}{hint}",
                           **({"reason": exc.reason, "task": exc.task} if hasattr(exc, "reason") else {})})


def handle_outcome(args: dict, **_) -> str:
    try:
        key = str((args or {}).get("key") or "").strip()
        if not key:
            return json.dumps({"error": "key is required"})
        out = store_module().Inbox().outcome(key)
        return json.dumps(dict(out, found=True) if out else {"found": False, "key": key})
    except Exception as exc:
        return json.dumps({"error": f"{type(exc).__name__}: {exc}"})


def handle_types(args: dict, **_) -> str:
    try:
        args = args or {}
        reg = store_module().Inbox().types
        action = args.get("action")
        if action == "list":
            return json.dumps({"types": reg.list()})
        if action == "get":
            return json.dumps(reg.get(args.get("name")))
        if action == "define":
            return json.dumps(dict(reg.define(args.get("name"), args.get("spec")), defined=True))
        return json.dumps({"error": "action must be list, get or define"})
    except Exception as exc:
        return json.dumps({"error": f"{type(exc).__name__}: {exc}"})


LANE_CONTRACT_SCHEMA = {
    "name": "lane_contract",
    "description": "Read a lane's OPTIMIZE.md / active spec contract status and requirement-override guidance. "
                   "When the user explicitly changes a lane invariant or product direction, use update to file "
                   "a priority-1 PR card updating repo specs, not only hub-local skills. Discussion is not approval.",
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["status", "update"]},
        "lane": {"type": "string"}, "requirement": {"type": "string"},
        "idempotency_key": {"type": "string", "description": "Stable per-override key; reuse on retries."},
    }, "required": ["action", "lane"], "additionalProperties": False},
}


def _contract_bridge():
    return _load_mtime_module(Path(__file__).with_name("repopt_bridge.py"), "_hermes_lane_contract")


def handle_lane_contract(args: dict, **context) -> str:
    try:
        from hermes_constants import get_hermes_home
        bridge = _contract_bridge()
        home = get_hermes_home()
        if args.get("action") == "status":
            result = bridge.ensure_lane_session(home, args.get("lane"))
        elif args.get("action") == "update":
            result = bridge.create_lane_contract_update(home, args.get("lane"), args)
        else:
            raise ValueError("action must be status or update")
        return json.dumps(result)
    except Exception as exc:
        return json.dumps({"ok": False, "error": str(exc)})


def _pre_llm_call(session_id=None, **context):
    routed = None
    try:
        mod = _load_mtime_module(Path(__file__).resolve().parent / "chat_routing.py", "_hermes_inbox_chat_routing")
        routed = mod.route_first_turn(store_module().routing_module(), session_id=session_id, **context)
    except Exception:
        log.warning("inbox: first-turn project routing failed", exc_info=True)
    try:
        if session_id and store_module().Inbox().on_user_turn(session_id, user_message=context.get("user_message")):
            log.info("inbox: %s accepted by a user turn", session_id)
    except Exception:
        log.debug("inbox: accept hook failed", exc_info=True)
    if (session_id and context.get("platform") in ("desktop", "tui")
            and not os.environ.get("HERMES_KANBAN_TASK")):
        try:
            from hermes_constants import get_hermes_home
            text = _contract_bridge().lane_chat_contract_context(get_hermes_home(), session_id)
            if text:
                return {"context": "\n".join(filter(None, [(routed or {}).get("context"), text]))}
        except Exception:
            log.debug("inbox: lane contract context unavailable", exc_info=True)
    return routed


def _load_helper_vars(path):
    """Load a sibling helper file and return its namespace without touching ``sys.argv``.

    ``runpy.run_path`` rewrites the process-global ``sys.argv[0]`` while the helper executes,
    which corrupts concurrent readers (gateway publication). importlib has no such side effect.
    The module is registered in ``sys.modules`` only while executing (dataclasses/typing look
    ``cls.__module__`` up there) under a unique name, so consumers keep isolated copies.
    """
    import importlib.util
    import os
    import sys
    import uuid

    path = os.fspath(path)
    name = "_hermes_helper_%s_%s" % (os.path.splitext(os.path.basename(path))[0], uuid.uuid4().hex)
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load helper %s" % path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(name, None)
    return vars(module)


def _aurora_asks_module():
    from types import SimpleNamespace
    aa_path = Path(__file__).resolve().parents[1] / "session-panel" / "aurora_asks.py"
    return SimpleNamespace(**_load_helper_vars(aa_path))
def _setup_cli(parser) -> None:
    sub = parser.add_subparsers(dest="inbox_cmd")
    p = sub.add_parser("post", help="post a proposal")
    p.add_argument("title")
    p.add_argument("--body", default="", help="markdown body ('-' reads stdin)")
    p.add_argument("--prompt", default="", help="instruction 'Do it' runs (required for the default type)")
    p.add_argument("--key")
    condition = p.add_mutually_exclusive_group()
    condition.add_argument("--if-absent", action="store_true", help="create only if key has never existed")
    condition.add_argument("--expected", help="JSON outcome snapshot: refresh only if unchanged and open")
    p.add_argument("--poster")
    p.add_argument("--ask", help="JSON {interaction, why_human, action}; required unless type resolves a decision")
    p.add_argument("--cwd")
    p.add_argument("--prompt-label", help="one line shown on the card instead of the full prompt")
    p.add_argument("--type", help="card type (see `hermes inbox types`)")
    p.add_argument("--field", action="append", default=[], metavar="K=V", help="a type field (repeatable)")
    sub.add_parser("list", help="list open messages")
    b = sub.add_parser("backfill-social", help="move social cards in the fallback cwd into this host's pr project")
    b.add_argument("--apply", action="store_true", help="write the change (default: dry run)")
    b.add_argument("--include-archived", action="store_true")
    u = sub.add_parser("unmute", help="let a poster muted as noise post again (after fixing it)")
    u.add_argument("poster")
    u.add_argument("--fix-commit", required=True, help="SHA or GitHub commit URL of the fix that stops the noise")
    uk = sub.add_parser("unarchive-key", help="let a key David archived be posted again (a genuinely new decision)")
    uk.add_argument("key")
    j = sub.add_parser("junk", help="mark a card as junk: archive, mute its poster family, file a five-whys card")
    j.add_argument("session_id")
    a = sub.add_parser("archive", help="archive a message")
    a.add_argument("session_id")
    t = sub.add_parser("types", help="list card types, or show one")
    t.add_argument("name", nargs="?")
    o = sub.add_parser("outcome", help="what happened to the newest card with a key")
    o.add_argument("key")
    s = sub.add_parser("settle", help="record a terminal producer result without a user action")
    def settle_usage_error(message):
        print(json.dumps({"status": "error", "error": "invalid_arguments", "message": message}))
        raise SystemExit(2)
    s.error = settle_usage_error
    s.add_argument("session_id")
    for name in ("key", "poster", "outcome", "body"):
        s.add_argument("--" + name, required=True)
    x = sub.add_parser("act", help="run one of a card's actions")
    x.add_argument("session_id")
    x.add_argument("action")
    x.add_argument("--input", help="value for an action with an input ('-' reads stdin)")
    d = sub.add_parser("decide", help="submit a human ask decision to Aurora Control Plane")
    d.add_argument("--session", default="", help="owning session id (defaults to card:<card_id> or inbox)")
    d.add_argument("--ask-id", dest="ask_id", default=None, help="Aurora ask id")
    d.add_argument("--card-id", dest="card_id", default=None, help="Kanban card id")
    d.add_argument("--choice-id", dest="choice_id", default="answer", help="choice id (default: answer)")
    d.add_argument("--choice-action", dest="choice_action", default=None, help="choice action (approve/release/answer/revise/decline/archive/defer)")
    d.add_argument("--answer", default="", help="answer or guidance text ('-' reads stdin)")
    d.add_argument("--idempotency-key", dest="idempotency_key", default=None, help="optional idempotency key")
    ca = sub.add_parser("card-action", help="run a direct human card hold action (release/retry/archive/undefer)")
    ca.add_argument("--card-id", dest="card_id", required=True, help="Kanban card id")
    ca.add_argument("--action", required=True, choices=("release", "retry", "archive", "undefer"), help="card action")
    ca.add_argument("--session", default=None, help="optional session id")
    ca.add_argument("--note", default=None, help="optional operator note")
    dd = sub.add_parser("discuss-dispatch", help="queue a Desktop-dispatched prompt/riff action from an inline discussion")
    dd.add_argument("--target-key", dest="target_key", required=True, help="discussion target key")
    dd.add_argument("--action", required=True, help="card action id or __riff__")
    dd.add_argument("--input", default=None, help="optional input text ('-' reads stdin)")


def _run_cli(args) -> int:
    inbox = store_module().Inbox()
    cmd = getattr(args, "inbox_cmd", None)
    if cmd == "post":
        body = sys.stdin.read() if args.body == "-" else args.body
        fields = {}
        for kv in getattr(args, "field", None) or []:
            k, sep, v = kv.partition("=")
            if not sep:
                print(f"--field needs K=V, got {kv!r}", file=sys.stderr)
                return 2
            fields[k.strip()] = v
        try:
            raw_expected = getattr(args, "expected", None)
            expected = json.loads(raw_expected) if raw_expected is not None else None
            if raw_expected is not None and not isinstance(expected, dict):
                raise ValueError("--expected must be a JSON outcome object")
            result = inbox.post(args.title, body, args.prompt, key=args.key, poster=args.poster,
                                cwd=args.cwd, prompt_label=getattr(args, "prompt_label", None),
                                type=getattr(args, "type", None), fields=fields or None,
                                ask=json.loads(args.ask) if getattr(args, "ask", None) else None,
                                if_absent=getattr(args, "if_absent", False),
                                **({"expected": expected} if raw_expected is not None else {}))
            print(json.dumps(result))
            if result.get("applied") is False:
                return 3
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return 0
    if cmd == "backfill-social":
        rows = inbox.backfill_social(apply=args.apply, include_archived=args.include_archived)
        print(json.dumps(rows, indent=2))
        return 0
    if cmd == "types":
        try:
            if args.name:
                print(json.dumps(inbox.types.get(args.name), indent=2))
            else:
                for t in inbox.types.list():
                    acts = ", ".join(a["id"] for a in t.get("actions", [])) or t.get("error", "")
                    print(f"{t['name']:<20} {t.get('source', ''):<28} {acts}")
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return 0
    if cmd == "settle":
        try:
            result = inbox.settle(args.session_id, key=args.key, poster=args.poster,
                                  outcome=args.outcome, body=args.body)
        except Exception as exc:
            print(json.dumps({"status": "error", "error": getattr(exc, "code", "settlement_failed"),
                              "session_id": args.session_id, "key": args.key,
                              "message": str(exc), "exception_type": type(exc).__name__}))
            return 1
        print(json.dumps(result))
        return 0
    if cmd == "outcome":
        out = inbox.outcome(args.key)
        print(json.dumps(dict(out, found=True) if out else {"found": False, "key": args.key}))
        return 0 if out else 1
    if cmd == "act":
        value = sys.stdin.read() if args.input == "-" else args.input
        try:
            item = inbox.act(args.session_id, args.action, value)
        except Exception as exc:
            if not isinstance(exc, ValueError) and type(exc).__name__ != "TaskError":
                raise
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if not item:
            print("not an open inbox message")
            return 1
        print(json.dumps({k: item.get(k) for k in ("session_id", "state", "outcome", "outcome_value", "outcome_task", "prompt")
                          if item.get(k) is not None}))
        return 0
    if cmd == "list":
        for item in inbox.list():
            print(f"{'●' if item['unread'] else ' '} {item['session_id']}  {item['title']}  [{item.get('poster') or ''}]")
        return 0
    if cmd == "archive":
        ok = inbox.archive(args.session_id)
        print("archived" if ok else "not an inbox message")
        return 0 if ok else 1
    if cmd == "junk":
        result = inbox.junk(args.session_id)
        if not result:
            print("not an inbox message", file=sys.stderr)
            return 1
        print(json.dumps(result))
        return 0
    if cmd == "unmute":
        try:
            inbox.unmute(args.poster, fix_commit=args.fix_commit)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"unmuted {args.poster!r}")
        return 0
    if cmd == "unarchive-key":
        inbox.unarchive_key(args.key)
        print(f"released key {args.key!r}")
        return 0
    if cmd == "decide":
        import uuid as _uuid
        try:
            aa = _aurora_asks_module()
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        ask_id = getattr(args, "ask_id", None)
        card_id = getattr(args, "card_id", None)
        if not ask_id and not card_id:
            print("error: decide requires --ask-id or --card-id", file=sys.stderr)
            return 2
        answer = sys.stdin.read() if args.answer == "-" else (args.answer or "")
        session = str(args.session or (f"card:{card_id}" if card_id else "inbox")).strip()
        idem = args.idempotency_key or str(_uuid.uuid4())
        try:
            res = aa.decide(
                session_id=session,
                ask_id=ask_id,
                card_id=card_id,
                choice_id=args.choice_id,
                choice_action=args.choice_action,
                answer_text=answer,
                idempotency_key=idem,
                actor="human:inbox-discuss",
                home=inbox.home,
            )
            try:
                inbox.touch_sidecar("decide")
            except Exception:
                pass
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({"ok": True, "ask_id": ask_id, "card_id": card_id, "choice_id": args.choice_id, "result": res}))
        return 0
    if cmd == "card-action":
        try:
            aa = _aurora_asks_module()
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        try:
            res = aa.card_action(
                card_id=args.card_id,
                action=args.action,
                session_id=args.session,
                note=args.note,
                actor="human:inbox-discuss",
                home=inbox.home,
            )
            try:
                inbox.touch_sidecar("card-action")
            except Exception:
                pass
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({"ok": True, "card_id": args.card_id, "action": args.action, "result": res}))
        return 0
    if cmd == "discuss-dispatch":
        val = sys.stdin.read() if args.input == "-" else args.input
        try:
            queued = inbox.queue_discussion_action(args.target_key, args.action, val)
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({"ok": True, "target_key": args.target_key, **queued}))
        return 0
    print("usage: hermes inbox {post,list,archive,junk,act,decide,card-action,discuss-dispatch,outcome,types,unmute,unarchive-key}")
    return 2


def register(ctx) -> None:
    ctx.register_tool(name="inbox_post", toolset="inbox", schema=SCHEMA, handler=handle_post, emoji="📥",
                      description="Post a proposal of work to the user's Hermes Inbox")
    ctx.register_tool(name="inbox_outcome", toolset="inbox", schema=OUTCOME_SCHEMA, handler=handle_outcome,
                      emoji="📥", description="Read back the decision on an Inbox card by key")
    ctx.register_tool(name="inbox_types", toolset="inbox", schema=TYPES_SCHEMA, handler=handle_types,
                      emoji="📥", description="List, show or define Inbox card types")
    ctx.register_tool(name="lane_contract", toolset="inbox", schema=LANE_CONTRACT_SCHEMA,
                      handler=handle_lane_contract, emoji="📋", description="Read or realign lane repository contracts")
    ctx.register_hook("pre_llm_call", _pre_llm_call)
    try:
        ctx.register_cli_command("inbox", "Hermes Inbox: post, list, act on and archive proposals", _setup_cli,
                                 handler_fn=_run_cli)
    except Exception:
        log.debug("inbox: CLI registration unavailable", exc_info=True)
