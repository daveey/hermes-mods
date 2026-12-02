"""signals: the self-heal lane's machine-signal sweeper. No agent, no LLM, stdlib only, Python 3.9+ (the Macs run it
under /usr/bin/python3).

It turns raw machine signals into `self_heal.file_defect` calls with stable fingerprints:
- errors      new tracebacks in <home>/logs/errors.log (any level), minus tool output and provider transients;
              a provider 401/403 logged as "Streaming failed before delivery" (core's retry loop refreshes or
              rotates) only as a storm: 3+ in 10 min per host, fingerprinted by status + reason class
              (revoked/expired/invalid/other); the e0a5909348 credential-guard warnings (no traceback) always;
- corruption  core's `hermes_state` WARNING records for a structural SQLITE_CORRUPT that a read-only quick_check did not
              confirm (replayed once, storage not latched; errors.log, no traceback). Only real log records of that
              logger for a live db under the home (never cache/ scratch homes, never text a card, test or tool echoed).
              self_heal.corruption_incident folds them into one Kanban owner per host + db + UTC hour;
- hook        plugin hook exceptions (`Hook '<name>' callback <cb> raised: ...` from hermes_cli/plugins_dispatch);
- worker      managed kanban worker crashes in <home>/logs/managed-worker.log (`[pid N] ` lines; newer core also
              writes one `[pid N] @ <UTC> core=<sha>` header per worker) only
              as a storm: 3+ distinct pids dying with the same exception + normalized message within 30 min per
              host (state in the cursor; `at` = latest logged crash time when every pid has a header, else the
              pass time), filed once per fingerprint per 30 min;
- cron        a cron job whose sticky `last_failure.at` is newer than the cursor (cron/jobs.json), filed only while
              failure_streak >= cron.failure_nudge_threshold (default 3) or after that many recovered failures in
              24 h (cursor `cron_fails`); a one-off failure the next run recovered from is only counted; a gateway
              restart cut never counts, but one with no later run outcome after 6 h (24 h while a run is claimed)
              files once as "restart cut not recovered" (cursor `cron_cuts`);
- kanban      a card with >= 2 runs that crashed / timed out / failed to spawn (every board db); and the dispatcher's
              systemic breaker holding cards in triage (`gave_up` events with `sticky: true`, event-id cursor),
              one signal per board + normalized error head per 30 min;
- gateway     gateway crash-restarts: `gateway.previous_unclean_exit`, `asyncio.run.exception`,
              `gateway.exit_nonzero` in <home>/logs/gateway-exit-diag.log (fingerprinted by its `cause` +
              reason class; `cause: unrecorded` = an exit path with no cause note); a `gateway.exit_signal`
              (unplanned SIGTERM bounce) or `gateway.start_refused` (second start refused next to a live
              gateway) only as a storm: 3+ in 10 min per profile; a refusal by a dead owner pid always;
              `gateway.launchd_budget_missing` (a launchd gateway that lost its job label) always, per reason;
- coach       coach `fixloop_card` (2nd confirmed failure of a fix) and reply_check `reply_nudge` events (any
              rule) whose `reply_nudge_outcome` says the revised reply still fails (or none came within 15 min);
              a failed revision that is in no assistant row of its session (a detached fork's text the user never
              saw) files as a coach bug (`judged_unsent_draft`), not an agent defect.
- refusals    a chat whose user asks were refused by the provider's safety filter 2+ times in a row (state.db
              display_kind `content_refused`), one signal per session (refusal_streak.py, agent-2e0c97e3a0).
Profiles (<home>/profiles/*) are swept too, except the coach log, which lives in <home>/coach only.

Every collector reads from a cursor (<home>/coach/signals-cursor.json: byte offsets + inode per log, last seen
run id per board, last failure time per cron job) so each signal is seen once. A first run (no cursor) looks back
BACKFILL_S (7 days). A truncated or rotated log (inode change or size < offset) is read from the start.

Commands:
  sweep [--mode shadow|live]   hub: collect local signals + drain the forwarded spool, file each one (hub cron)
  collect [--dry-run]          print new raw signals as JSONL (advances the cursor unless --dry-run)
  forward [--hub user@addr]    Mac/mini: collect and ship to the hub's `ingest` over ssh; cursor advances on success
  ingest                       hub side of forward: append JSONL from stdin to <coach>/signals/spool.jsonl
  route-monitor                file one monitor finding (JSON on stdin) and print whether the lane owns it now

The fingerprint never contains the host for code defects (one traceback on two hosts is one defect); it does for
per-host objects (a cron job, a gateway), whose names are only unique per host. Kanban cards are not per host:
their ids are global and their runs show up on several hosts' boards, so a card's fingerprint is its id alone.
"""
from __future__ import annotations

import argparse
import getpass
import glob
import hashlib
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Tuple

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


_board_db_files = _load_helper_vars(str(Path(__file__).resolve().parents[1] / "kanban_inventory.py"))["board_db_files"]

BACKFILL_S = 7 * 86400
KANBAN_FAIL_WINDOW_S = 86400  # a card's failed runs count/quote only inside this window (kanban-3039493fec)
HOLD_BACKFILL_S = 86400  # first sight of a board: sticky holds older than this were already handled (kanban-754a3e3cf1)
MAX_READ = 4 * 1024 * 1024        # never read more than this from one log per pass (start at the tail instead)
MAX_PER_KIND = 25                 # cap per collector per pass: a log storm files a handful, not hundreds
FAIL_OUTCOMES = ("crashed", "timed_out", "spawn_failed")
GATEWAY_TAGS = ("gateway.previous_unclean_exit", "asyncio.run.exception", "gateway.exit_nonzero", "gateway.exit_signal",
                "gateway.start_refused", "gateway.launchd_budget_missing")
# gateway.launchd_budget_missing = a darwin --external-supervisor gateway booted without reading launchd's live
# ExitTimeOut (no job label reached it, or launchctl print failed) and assumed the 60 s clamp. That label loss let
# the MacBook drain past launchd's SIGKILL for weeks unseen (gateway-cc28b19bca): a defect at once, per reason.
# gateway.exit_signal = an unplanned stop signal (bootout, kickstart -k, systemctl stop): exit 1 on purpose
# so the supervisor revives it. gateway.start_refused = a second start refused because another gateway owns
# the home/host (already_running / pid_claim / host_refused). One of either is a bounce, not a defect; only a
# storm is filed, plus a refusal by an owner pid that is not running (a stale record blocking every start).
SIGNAL_STORM_N, SIGNAL_STORM_S = 3, 600
KINDS = ("errors", "hook", "worker", "cron", "kanban", "gateway", "coach", "monitor", "corruption")
SELF_DIR = Path(__file__).resolve().parent
HUB_CMD = "python3 ~/code/hermes-mods/plugins/coach/signals.py ingest"

REC_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:,\d+)? (DEBUG|INFO|WARNING|ERROR|CRITICAL) "
                    r"(?:\[([^\]]+)\] )?([\w.\-]+): ?(.*)$")
FRAME_RE = re.compile(r'^\s*File "([^"]+)", line \d+, in (\S+)')
EXC_RE = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt|Failure|Timeout|Warning|Expired|Refused|"
                    r"Closed|Missing|Invalid|Denied|NotFound)\w*|[A-Za-z_][\w.]*\.[A-Z]\w+)(?::\s*(.*))?$")
HOOK_RE = re.compile(r"^(Hook|Event) '([\w.]+)' callback (\S+) raised: (.*?)(?: \(\w+ provides: .*)?$")
# Tool output (a traceback the agent's own command printed) and provider-side transients are not Hermes defects.
SKIP_LOGGERS = re.compile(r"^(agent\.tool_executor|tools\.terminal_tool|tools\.code_execution)")
TRANSIENT_RE = re.compile(r"RateLimitError|rate_limit_error|\b429\b|overloaded_error|\b529\b|APIConnectionError|"
                          r"APITimeoutError|ReadTimeout|ConnectTimeout|RemoteProtocolError|CancelledError|"
                          r"KeyboardInterrupt|InternalServerError.*\b5\d\d\b", re.I)
# A provider status error whose body is a proxy/CDN HTML page (Cloudflare's "502 Bad Gateway" in front of
# api.anthropic.com): the SDK uses the raw body as the message, so the exception line reads `...ServerError: <html>`
# and the status sits on the body's later lines (agent-ee16fb8bb9). Only provider exception types get this
# multi-line look, so our own exception whose message happens to mention 502 still files.
PROVIDER_STATUS_EXC_RE = re.compile(r"(?:^|\.)(?:\w*ServerError|APIStatusError)$")
PROXY_5XX_RE = re.compile(r"<title>\s*5\d\d\b|\b5\d\d\s+(?:Bad Gateway|Service|Gateway|Internal Server Error)|"
                          r"Bad Gateway|Service (?:Temporarily )?Unavailable|Gateway Time-?out|"
                          r"Error code: 5\d\d\b|\bstatus(?:_code)?[\s:=]+5\d\d\b", re.I)
# A provider error delivered inside a stream that already answered HTTP 200: the SDK raises a generic APIStatusError
# (anthropic/_streaming.py `_make_status_error`) with no 5xx anywhere, so the provider's error TYPE is the only
# server-failure sign (agent-117687e1c2). These are the codes core retries as server_error
# (agent/error_classifier.py `_PROVIDER_CODE_VERDICTS`); test_coach_server_error_types_cover_core_verdicts pins them.
PROVIDER_5XX_TYPE_RE = re.compile(r"""['"]type['"]:\s*['"](?:api_error|server_error|internal)['"]""")
# The exception TYPE already says 5xx: the Anthropic/OpenAI SDKs raise InternalServerError only for status >= 500
# (`_make_status_error`), and core retries it. Matching the body instead let each new proxy body shape file again
# (HTML page, in-stream type, then Envoy's plain-text "upstream connect error ..." reset: agent-ee16fb8bb9).
# Anthropic's fixed-status 5xx classes (anthropic/_exceptions.py: 503/504/529) count too. Module-qualified only: our
# own (or another library's) InternalServerError still files.
SDK_5XX_EXC_RE = re.compile(r"^(?:(?:anthropic|openai)(?:\.\w+)*\.InternalServerError|"
                            r"anthropic(?:\.\w+)*\.(?:ServiceUnavailable|DeadlineExceeded|Overloaded)Error)$")
# Core's retryable connection phrases (agent/error_classifier.py `_CONNECTION_MESSAGE_PATTERNS`;
# test_coach_skips_core_connection_phrases pins this to the producer) inside a provider status error.
PROVIDER_CONN_EXC_RE = re.compile(r"^[A-Za-z_][\w.]*\.(?:\w*ServerError|APIStatusError|APIError)$")
CONNECTION_PHRASE_RE = re.compile(
    r"connection refused|econnrefused|no route to host|network (?:is )?unreachable|name or service not known|"
    r"temporary failure in name resolution|nodename nor servname provided|getaddrinfo (?:failed|enotfound)|"
    r"eai_again|fetch failed|failed to fetch|upstream connect error", re.I)
EXC_BODY_LINES, EXC_BODY_CHARS = 20, 2000
# Match only core's final offline exception, never generic DNS failures or a message quoting it. OFFLINE_MSG is core's
# exact sentence (agent/api_error_summary.py `_summarize_api_error`; test_offline_message_matches_core pins it to the
# producer). Callers re-wrap it (session_cron raises RuntimeError(result) -> "RuntimeError: RuntimeError: ..."), and
# older cores stop after "You may be offline.", so allow repeated RuntimeError prefixes and the optional last sentence,
# but nothing before or after (gateway-88d6cacec0: an exact match on the short text never matched a real line).
OFFLINE_MSG = "Hermes can't reach the model provider. You may be offline. Check your internet connection and try again."
_OFFLINE_HEAD, _OFFLINE_TAIL = OFFLINE_MSG.split(" Check ", 1)
OFFLINE_EXC_RE = re.compile(r"(?:RuntimeError: )+" + re.escape(_OFFLINE_HEAD)
                            + r"(?: " + re.escape("Check " + _OFFLINE_TAIL) + r")?")
# The turn loop's terminal refusal (agent/conversation_loop.py): the turn dies on it with no traceback, so nothing else
# files it (agent-c46bf512ae: 15 turns died on "Chat ownership lease is unavailable" and raised nothing). Provider
# HTTP errors and provider stalls ride the same line; the provider/credit lanes own those.
NONRETRYABLE_RE = re.compile(r"Non-retryable client error: (.+)")
NONRETRYABLE_PROVIDER_RE = re.compile(r"^(?:Error code: \d{3}\b|Provider has been unresponsive\b)")
# account-usage's lease-repair diagnostic (names the registry holder). The refusal line above names none, so a
# non-retryable signal carries its session's latest one as detail (agent-235b66c443: the holder stayed on a
# sleeping MacBook's log).
SELECTION_LEASE_RE = re.compile(r"^selection_lease_missing: ")
PROVIDER_DNS_RE = re.compile(
    r"^provider host does not resolve while network is up: (\S+) "
    r"\(control host (\S+) resolves\) — check the provider base_url$"
)


def _exc_body(block: List[str], exc_line: str) -> str:
    """The exception message's continuation lines after `exc_line` in its traceback block (an HTML error page,
    a multi-line provider message), capped at EXC_BODY_LINES lines / EXC_BODY_CHARS chars."""
    if not exc_line or exc_line not in block:
        return ""
    i = len(block) - 1 - block[::-1].index(exc_line)
    return "\n".join(block[i + 1:i + 1 + EXC_BODY_LINES])[:EXC_BODY_CHARS]


def provider_5xx(exc_type: str, exc_line: str, body: str) -> bool:
    """A provider status error (by exception type) whose message, including its continuation lines, carries a
    5xx status, a proxy 5xx page marker, or a provider server-error type (an in-stream error, PROVIDER_5XX_TYPE_RE).
    Transient: core retries it; a real outage files via retry-exhausted. An SDK InternalServerError (SDK_5XX_EXC_RE)
    is a 5xx whatever its body; a provider status error carrying one of core's connection phrases is a retried
    connection failure."""
    exc_type = exc_type or ""
    text = (exc_line or "") + "\n" + (body or "")
    if SDK_5XX_EXC_RE.match(exc_type):
        return True
    if PROVIDER_CONN_EXC_RE.match(exc_type) and CONNECTION_PHRASE_RE.search(text):
        return True
    if not PROVIDER_STATUS_EXC_RE.search(exc_type):
        return False
    return bool(PROXY_5XX_RE.search(text) or TRANSIENT_RE.search(text) or PROVIDER_5XX_TYPE_RE.search(text)
                or re.search(r"InternalServerError[\s\S]{0,600}?\b5\d\d\b", text))


PLUGIN_PATH_RE = re.compile(r"/plugins/([\w.\-]+)/")
# CPython refusing new work while the process exits (Desktop quit, update, restart mid-turn): the turn's thread
# outlived the main thread. Exit noise, not a defect (agent-9a2a3cc05d); core logs it as one line since c5153adda1.
EXIT_NOISE_RE = re.compile(r"cannot schedule new futures after|can't register atexit after shutdown|"
                           r"sys\.meta_path is None|Python is likely shutting down", re.I)
# A network library that logs its own auto-reconnect at ERROR with the traceback, then reconnects by itself
# (discord.py client.py:769-781: "sometimes, discord sends us 1000 for unknown reasons so we should reconnect").
# Not a defect unless a Hermes logger or frame is involved; a storm of them on one host/profile still files one.
RECONNECT_RE = re.compile(r"^Attempting a reconnect in \d")
OWN_LOGGER_RE = re.compile(r"^(hermes|gateway|agent|tools|cron|tui_gateway|plugins|run_agent|kanban|coach|acp)")
# Provider 401/403 raised while opening a stream: core logs the traceback ("Streaming failed before delivery",
# chat_completion_helpers) BEFORE its retry loop refreshes or rotates the credential, so one that recovered looks
# like one that killed the turn (agent-101f72db15). Not filed per occurrence; AUTH_STORM_N within AUTH_STORM_S on
# one host files one "auth-failure storm". 429 stays a TRANSIENT_RE skip.
STREAM_FAIL_RE = re.compile(r"^Streaming failed before delivery\b")
AUTH_EXC_RE = re.compile(r"(?:^|\.)(AuthenticationError|PermissionDeniedError)$")
STATUS_RE = re.compile(r"Error code: (\d{3})\b")
PROVIDER_MSG_RE = re.compile(r"""['"]message['"]:\s*['"]([^'"]*)['"]""")
AUTH_STORM_N, AUTH_STORM_S = 3, 600
# A hub-minted (relay) row's token is revoked by every hub refresh; core's relay re-pull (credential_relay_repull.py)
# answers that 401 by pulling and adopting the pushed token, logged at INFO in agent.log (agent-f9f6ed4f38, 2026-11-18:
# a MacBook woke 55 min after its last pull and 3 resuming sessions each took one, all designed recovery). So a
# revoked 401 counts toward the storm only once RELAY_SETTLE_S (core's 120 s repull_wait_s plus the pull) has passed
# with no adoption in its own session. A re-pull that found no token is the real ~2 min stall: its WARNING files.
RELAY_LOGGER = "run_agent"
RELAY_ADOPTED_RE = re.compile(r"^OAuth relay: adopted the pushed token for pool entry \S+ after [\d.]+s$")
RELAY_STALL_RE = re.compile(r"^OAuth relay: no new token for pool entry \S+ within (\d+)s of a revoked 401$")
RELAY_SETTLE_S = 150
# The guard warnings core commit e0a5909348 added around 401 recovery. They carry no traceback, so the traceback
# path never saw them; "persists after N refreshes" and "moved off pool entry" are the detection-level signal that
# the pinned-account 401 loop came back. Pool entry ids are left out of the fingerprint (one defect, any entry).
GUARD_RES = (
    ("refresh-persists", re.compile(r"^Credential auth failure persists after \d+ refreshes for pool entry \S+")),
    ("moved-off-entry", re.compile(r"^(?:(\w+) )?pre-request credential check moved the session off pool entry \S+",
                                   re.I)),
    ("key-owner-mismatch", re.compile(r"^Credential auth failure: the failing key belongs to pool entry \S+, but the "
                                      r"session is attributed to entry \S+")),
)
# Core's designed recovery when a pinned entry is disabled/expired/removed mid-session (client_lifecycle
# _resolve_anthropic_refresh_token): "pool entry X left the pool; re-resolving" then "moved ... off pool entry X
# (now Y)". Since the pin fix a pinned session only moves when its entry is gone, so that pair (same session, same
# entry, within LEFT_POOL_PAIR_S, attributed to a new entry) is not drift and is not filed (agent-47adfc1ed2).
# "(now unattributed)" or a move with no left-the-pool line still files.
LEFT_POOL_RE = re.compile(r"^(?:\w+ )?pool entry (\S+) left the pool\b")
MOVED_OFF_RE = re.compile(r"moved the session off pool entry (\S+) \(now ([^)]+)\)")
LEFT_POOL_PAIR_S = 120
# A platform adapter's "[X] Failed to connect to X" whose final exception says the host is unreachable (laptop
# asleep/offline, DNS down, Wi-Fi switch): the adapter marks it retryable and the gateway retries with backoff, so
# one attempt is not a defect (plugin-0561bb7919). A real outage is the gateway's own NEEDS_ATTENTION warning after
# agent.reconnect_attention_after of continuous failure (run_adapters._flag_reconnect_needs_attention), filed once
# per host/profile/platform. Certificate/auth/other exceptions on connect still file.
CONNECT_FAIL_RE = re.compile(r"^\[[^\]]+\] Failed to connect to \S")
# the final exception, by type alone (exact class names: ClientConnectorCertificateError/SSL errors do not match)
NETWORK_EXC_RE = re.compile(r"^(?:[\w.]*\.)?(?:ClientConnectorDNSError|gaierror|ConnectionRefusedError|"
                            r"ConnectionResetError|ClientConnectionResetError):")
# ... or a generic connect/OS error whose text names a can't-reach-the-host condition
NETWORK_RE = re.compile(r"^(?:[\w.]*\.)?(?:ClientConnectorError|OSError|ConnectionError):.*(?:"
                        r"nodename nor servname provided|Name or service not known|"
                        r"Temporary failure in name resolution|Network is unreachable|No route to host|"
                        r"Connection refused|Connection reset by peer)", re.I)
ATTENTION_RE = re.compile(r"^(\S+) has been failing/reconnecting continuously for ([\d.]+) hours \((\d+) attempts\)"
                          r".*NEEDS_ATTENTION")
# Core's final busy-lock refusal (backend_retirement._reserve, agent-6f2f71c662): admission.lock stayed busy past the
# turn-side retry with no update hold, so one turn/notification/review was refused. One WARNING, no traceback.
ADMISSION_BUSY_RE = re.compile(r"^((?:Review u|U)pdate admission) unavailable: update admission lock busy for "
                               r"([\d.]+)s \(no update hold\)")
# Core's cron quota hold could not map a quota-class failure to a wait (cron.quota_hold.classify_failure_hold,
# cron-0f5ca72d35): the job will re-fire into a closed provider window. One WARNING per failed run, no traceback.
QUOTA_NOT_HELD_RE = re.compile(r"^Job '(.+?)': quota failure not held \(no usable reset deadline in ([\w.]+): ")
# ... and the held case (cron.quota_hold.plan_hold): core parked the job behind a closed provider window right after
# the scheduler logged its "Job '<name>' failed:" traceback. That pair is a handled, expected park, not a defect
# (cron-2e00ca561a: one held failure filed twice, from errors.log and jobs.json).
CRON_JOB_FAILED_RE = re.compile(r"^Job '(.+?)' failed: ")
QUOTA_HELD_RE = re.compile(r"^Job '(.+?)': provider usage window closed for [\d.]+s — holding fires until \S+")
QUOTA_HELD_PAIR_S = 5
RECONNECT_STORM = 20               # more than this many library reconnects in RECONNECT_WINDOW_S files one defect
RECONNECT_WINDOW_S = 3600


# ── small helpers ─────────────────────────────────────────────────────────────────────────────────────────────

def h10(*parts) -> str:
    return hashlib.sha1("\x1f".join(str(p) for p in parts).encode()).hexdigest()[:10]


def fp(component: str, *parts) -> str:
    return f"{re.sub(r'[^a-z]', '', component.lower()) or 'other'}-{h10(component, *parts)}"


REASON_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{2,40}$")


def _reason_code(exc_line: str) -> tuple:
    """A wrapper exception whose whole message is one identifier-like token (`WorkerPersistenceError:
    owner_unavailable`) carries its cause in that token, so it joins the fingerprint. Free-text messages stay out
    (ids and paths vary per occurrence). -> (code,) or ()."""
    m = EXC_RE.match(exc_line or "")
    msg = ((m.group(2) if m else "") or "").strip()
    return (msg,) if REASON_CODE_RE.match(msg) else ()


GIT_TIMEOUT_STEP_RE = re.compile(r"git timed out after \d+s in [^:]*: (?:\S*\bnice -n -?\d+ )?\S*\bgit ([a-z][a-z-]*)")


def _git_step(msg: str) -> tuple:
    """A `git timed out` error names its git verb (`rev-list`, `add`, `gc`): one traceback (subprocess ->
    _run_git) serves every git step, so without it a fix for one step looked like it covered the others
    (agent-23a0c3b69f: the `git add` fix left the store-wide `rev-list` loop). -> ("git:<verb>",) or ()."""
    m = GIT_TIMEOUT_STEP_RE.search(msg or "")
    return (f"git:{m.group(1)}",) if m else ()


HOME_PREFIX_RE = re.compile(r"(?<![^\s\"'(=`])/(?:Users|home)/[^/\s\"'`]+")


def home_tilde(s: str) -> str:
    """Shorten a home prefix (`/Users/<x>`, `/home/<x>`) to `~`, only where a path starts (string start or after
    whitespace, a quote, `(`, `=` or a backtick). A `/home/` segment inside a longer path (the state repo's
    `~/code/hermes/home/scripts/...`) is left alone (agent-49bda16366: it became `~/code/hermes~/...`)."""
    return HOME_PREFIX_RE.sub("~", s or "")


def _ts(s: str) -> float:
    try:
        return time.mktime(time.strptime(s, "%Y-%m-%d %H:%M:%S"))
    except Exception:
        return 0.0


def _iso_ts(s) -> float:
    if isinstance(s, (int, float)):
        return float(s)
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def homes(home: Path) -> List[Tuple[str, Path]]:
    """(profile, home) for the default home and every profile under it."""
    out = [("default", home)]
    for p in sorted(glob.glob(str(home / "profiles" / "*"))):
        if Path(p).is_dir():
            out.append((Path(p).name, Path(p)))
    return out


def read_new(path: Path, cur: dict, key: str, now: float, span: Optional[list] = None) -> List[str]:
    """New complete lines of `path` since cur[key] = {"ino", "off"}; updates cur. First sight: the last MAX_READ.
    `span`, if given, receives the [start, end) byte range consumed."""
    try:
        st = path.stat()
    except OSError:
        return []
    c = cur.get(key) or {}
    off = int(c.get("off") or 0)
    if c.get("ino") != st.st_ino or st.st_size < off:
        off = 0
    if not c:  # first sight: read the tail only
        off = max(0, st.st_size - MAX_READ)
    if st.st_size - off > MAX_READ:
        off = st.st_size - MAX_READ
    with path.open("rb") as f:
        f.seek(off)
        data = f.read(st.st_size - off)
    end = data.rfind(b"\n") + 1  # leave a half-written last line for the next pass
    cur[key] = {"ino": st.st_ino, "off": off + end}
    if span is not None:
        span[:] = [off, off + end]
    lines = data[:end].decode("utf-8", "replace").splitlines()
    if off and lines and not c:  # started mid-file: the first line may be partial
        lines = lines[1:]
    return lines


def read_relay_lines(path: Path, cur: dict, key: str, now: float) -> List[str]:
    """Recover the previous inode's unread .1 tail before reading the active log.

    Keep this relay-only: read_new callers with byte spans need a single-file range.
    Each file retains the MAX_READ tail cap; older rotations are not backfilled.
    """
    lines = []
    c = cur.get(key) or {}
    try:
        if c.get("ino") is not None and path.stat().st_ino != c["ino"]:
            with path.with_name(path.name + ".1").open("rb") as f:
                st = os.fstat(f.fileno())  # verify the opened file, not a racy path stat
                off = int(c.get("off") or 0)
                if st.st_ino == c["ino"] and 0 <= off <= st.st_size:
                    start = max(off, st.st_size - MAX_READ)
                    f.seek(start)
                    data = f.read(st.st_size - start)
                    end = data.rfind(b"\n") + 1
                    lines = data[:end].decode("utf-8", "replace").splitlines()
                    if start > off and lines:
                        lines = lines[1:]  # cap may start mid-record
    except OSError:
        pass  # missing/unreadable .1 must not prevent reading the current log
    return lines + read_new(path, cur, key, now)


def seed_only_first_sight(path: Path, cur: dict, key: str) -> bool:
    """For logs whose lines carry no timestamp: on first sight (no cursor for `key`) set the cursor at the end of
    `path` and return True, so the caller files nothing. A backlog read on first sight (new host, new profile,
    cursor reset) cannot be told from new lines and would replay old events as live (kanban-e001f2d4a0). A log
    that does not exist yet is seeded at offset 0 (ino None), so everything later written to it counts as new."""
    if cur.get(key):
        return False
    try:
        st = path.stat()
        cur[key] = {"ino": st.st_ino, "off": st.st_size}
    except OSError:
        cur[key] = {"ino": None, "off": 0}
    return True


# ── collectors: each returns raw signals {kind, key, component, symptom, details, at, session_id?, quote?, fp} ─

def _own_frame(path: str) -> bool:
    q = path.replace("\\", "/")
    return "site-packages" not in q and "/lib/python" not in q


def component_of(paths: List[str]) -> Tuple[str, str]:
    """(component, plugin name) from traceback frame paths, innermost first."""
    for p in reversed(paths):
        m = PLUGIN_PATH_RE.search(p)
        if m:
            return "plugin", m.group(1)
    for p in reversed(paths):
        q = p.replace("\\", "/")
        if "site-packages" in q or "/lib/python" in q:
            continue
        for needle, comp in (("/gateway/", "gateway"), ("/cron/", "cron"), ("kanban", "kanban"),
                             ("/tui_gateway/", "desktop"), ("/apps/desktop/", "desktop"), ("/hermes_cli/", "agent"),
                             ("/agent/", "agent"), ("/tools/", "agent")):
            if needle in q:
                return comp, ""
    return "agent", ""


def auth_reason(text: str) -> str:
    """The provider's 401/403 reason class: revoked / expired / invalid / other (from the error body's message)."""
    m = PROVIDER_MSG_RE.search(text or "")
    t = (m.group(1) if m else text or "").lower()
    for word in ("revoked", "expired", "invalid"):
        if word in t:
            return word
    return "other"


def _provider_of(exc_type: str, msg: str = "") -> str:
    if "." in exc_type:
        return exc_type.split(".")[0].lower()
    m = re.search(r"\b(anthropic|openai|xai|gemini|google|openrouter)\b", msg or "", re.I)
    return m.group(1).lower() if m else "unknown"


# gateway/session_cron.py `execute` re-raises a failed cron run as `raise RuntimeError(result[3] or 'cron execution
# failed')`. That run is already filed by the cron lane (collect_cron per job, and cron.scheduler's own traceback), so
# the re-log only double-files every cron cause under one gateway fingerprint (gateway-88d6cacec0: a Codex quota wall
# looked like the earlier offline case "came back"). Matched on the innermost frame AND that source line, so any
# other exception raised inside execute still files.
SESSION_CRON_REWRAP_SRC = "raise RuntimeError(result[3]"
# cron/scheduler.py `_apply_monitor_gate` logs a failed monitor source as one ERROR with no exc_info; the message is
# the script's output, so a traceback in it is the monitor script's (a sleeping laptop's DNS failure, a 502), quoted.
# The same tick is re-logged by the gateway (SESSION_CRON_REWRAP_SRC) and booked on the job (last_error_kind="gate"),
# so the cron lane files it once its failure streak holds (agent-95944cb790: both records filed one daily alarm).
# MONITOR_SOURCE_FAILED_SRC is core's exact call; test_monitor_source_failed_line_matches_core pins it.
MONITOR_SOURCE_FAILED_SRC = "logger.error(\"Job '%s': monitor source failed: %s\", job_id, _mon.error)"
MONITOR_SOURCE_FAILED_RE = re.compile(r"^Job '[^']+': monitor source failed: ")


def _session_cron_rewrap(block: List[str], frames: list, exc_type: str) -> bool:
    if exc_type != "RuntimeError" or not frames:
        return False
    path, fn = frames[-1]
    if fn != "execute" or os.path.basename(path.replace("\\", "/")) != "session_cron.py":
        return False
    idx = max(i for i, l in enumerate(block) if FRAME_RE.match(l))
    src = block[idx + 1].strip() if idx + 1 < len(block) else ""
    return src.startswith(SESSION_CRON_REWRAP_SRC)


def _cron_held_failures(recs: List[dict]) -> set:
    """Indexes of cron.scheduler "Job '<name>' failed:" records that core's quota hold parked: a cron.scheduler
    "Job '<name>': provider usage window closed … holding fires until" WARNING for the same job follows within
    QUOTA_HELD_PAIR_S seconds. A failure of another job, or a hold logged later, still files."""
    held = set()
    for i, r in enumerate(recs):
        m = CRON_JOB_FAILED_RE.match(r["msg"]) if r["logger"] == "cron.scheduler" else None
        if not m:
            continue
        for nxt in recs[i + 1:]:
            if nxt["at"] - r["at"] > QUOTA_HELD_PAIR_S:
                break
            hm = QUOTA_HELD_RE.match(nxt["msg"]) if nxt["logger"] == "cron.scheduler" else None
            if hm and hm.group(1) == m.group(1):
                held.add(i)
                break
    return held


# A subscription wall that resets within core's WALL_REROUTE_MIN_SECONDS (agent/model_routing_walls.py) holds every
# pin by design ("waiting beats a provider switch"): the turn gets held_reply, and the caller logs the
# SubscriptionQuotaUnavailable traceback. Fingerprints key on exception + frames, so that designed hold reopened two
# real defects of the same frames as "came back" (selfheal agent-13b91b3e1b: walls 2.9-4.3 h out on 11-14). Only the
# exact class with a parseable reset strictly after the record and inside the window is a hold: a far wall (a pin
# that should have rerouted) and a refusal at/after its own reset (a stale wall) stay defects.
# Core 9810dd16e2 removed that floor (non-explicit pins reroute at any length); the window now covers the holds that
# remain (explicit/card pins, sessionless builds). tests/test_signals_held_wall.py asserts HELD_WALL_S equals core's
# constant if core reintroduces it.
HELD_WALL_S = 6 * 3600
HELD_WALL_EXC = "SubscriptionQuotaUnavailable"
HELD_WALL_RESET_RE = re.compile(r"; resets at (\d+(?:\.\d+)?)\s*$")


def held_wall(exc_type: str, exc_line: str, at: float) -> bool:
    """True for core's designed short-wall refusal of a pinned route (see HELD_WALL_S)."""
    if exc_type.rsplit(".", 1)[-1] != HELD_WALL_EXC:
        return False
    m = HELD_WALL_RESET_RE.search(exc_line)
    if not m:
        return False
    left = float(m.group(1)) - at
    return 0 < left < HELD_WALL_S


def parse_errors(lines: List[str], reconnects: Optional[list] = None, auth: Optional[list] = None,
                 host: str = "", prof: str = "default") -> List[dict]:
    """Records (header + continuation lines) -> traceback, hook-exception and credential-guard signals. Library
    auto-reconnects are not signals; each is appended to `reconnects` (when given) for the storm count. Provider
    401/403s raised while opening a stream are handled by core's retry loop: not signals either, each is appended
    to `auth` (when given) for the auth-failure storm count."""
    recs, cur = [], None
    for ln in lines:
        m = REC_RE.match(ln)
        if m:
            cur = {"at": _ts(m.group(1)), "level": m.group(2), "sid": m.group(3) or "", "logger": m.group(4),
                   "msg": m.group(5), "cont": []}
            recs.append(cur)
        elif cur is not None:
            cur["cont"].append(ln)
    return _classify_error_records(recs, reconnects, auth, host, prof)


def _classify_error_records(recs, reconnects=None, auth=None, host="", prof="default"):
    """Shared classifier for collection and deferred single-record replay."""
    held = _cron_held_failures(recs)
    lease_lines: dict = {}  # session -> its latest selection_lease_missing record (agent-235b66c443)
    left_pool: dict = {}  # (session, entry id) -> when core logged that entry left the pool (agent-47adfc1ed2)
    out = []
    for i, r in enumerate(recs):
        if SELECTION_LEASE_RE.match(r["msg"]):
            lease_lines[r["sid"]] = f"{r['level']} {r['logger']}: {r['msg']}"
        lp = LEFT_POOL_RE.match(r["msg"])
        if lp:
            left_pool[(r["sid"], lp.group(1))] = r["at"]
            continue
        mo = MOVED_OFF_RE.search(r["msg"])
        if mo and mo.group(2) != "unattributed":
            left_at = left_pool.get((r["sid"], mo.group(1)))
            if left_at is not None and 0 <= r["at"] - left_at <= LEFT_POOL_PAIR_S:
                continue
        if SKIP_LOGGERS.match(r["logger"]) or i in held:
            continue
        stalled = re.match(r"^SLACK_FOLLOW_STALLED engagement=(eng_[0-9a-f]+) fingerprint=([0-9a-f]{64}) failures=(\d+) rc=(-?\d+):", r["msg"])
        if (stalled and r["level"] == "ERROR"
                and r["logger"] == "hermes_plugins.slack_workspace.follow"):
            eid, fingerprint, count, rc = stalled.groups()
            out.append({"recheck": errors_recheck(r, host=host, prof=prof), "kind": "errors", "component": "plugin", "at": r["at"],
                        "session_id": r["sid"], "profile": prof,
                        "symptom": f"Slack follower {eid} stalled: {count} identical failures rc={rc}; backing off",
                        "details": home_tilde("\n".join([r["msg"]] + r["cont"]))[:1500],
                        "fp": fp("plugin", "slack-follow", host, prof, eid, fingerprint)})
            continue
        hm = HOOK_RE.match(r["msg"])
        if hm:
            surface, hook, cb, err = hm.groups()
            exc = err.split(":")[0][:60]
            plug = cb.split(".")[0]
            out.append({"kind": "hook", "component": "plugin", "at": r["at"], "session_id": r["sid"],
                        "symptom": f"plugin hook {hook} callback {cb} raised {err[:120]}",
                        "details": home_tilde(r["msg"])[:1500],
                        "fp": fp("plugin", "hook", hook, cb, re.sub(r"\d+", "N", exc))})
            continue
        stall = RELAY_STALL_RE.match(r["msg"]) if r["logger"] == RELAY_LOGGER else None
        if stall:
            out.append({"recheck": errors_recheck(r, host=host, prof=prof), "kind": "errors", "component": "agent", "at": r["at"], "session_id": r["sid"],
                        "symptom": f"relay re-pull found no new token on {host or 'this host'}: a revoked "
                                   f"hub-minted row stalled the turn {stall.group(1)}s",
                        "details": home_tilde(f"{r['level']} {r['logger']}: {r['msg']}")[:1500],
                        "fp": fp("agent", "relay-repull-stall")})
            continue
        guard = next(((k, m) for k, rx in GUARD_RES for m in [rx.search(r["msg"])] if m), None)
        if guard:
            gkind, gm = guard
            prov = ((gm.group(1) or "").lower() if gkind == "moved-off-entry" and gm.group(1)
                    else _provider_of("", r["msg"]))
            out.append({"recheck": errors_recheck(r, host=host, prof=prof), "kind": "errors", "component": "agent", "at": r["at"], "session_id": r["sid"],
                        "symptom": f"credential guard {gkind} ({prov}): {r['msg'][:160]}",
                        "details": home_tilde("\n".join([f"{r['level']} {r['logger']}: {r['msg']}"]
                                                        + r["cont"]))[:1500],
                        "fp": fp("agent", "credential-guard", prov, gkind)})
            continue
        am = ATTENTION_RE.match(r["msg"])
        if am:
            key, hours, attempts = am.groups()
            out.append({"recheck": errors_recheck(r, host=host, prof=prof), "kind": "errors", "component": "gateway", "at": r["at"], "session_id": "",
                        "symptom": f"{key} NEEDS_ATTENTION on {host or 'this host'} ({prof}): failing/reconnecting "
                                   f"continuously for {hours} hours ({attempts} attempts)",
                        "details": home_tilde(f"{r['level']} {r['logger']}: {r['msg']}")[:1500],
                        "fp": fp("gateway", "needs-attention", host, prof, key)})
            continue
        bm = ADMISSION_BUSY_RE.match(r["msg"])
        if bm:
            what, secs = bm.groups()
            out.append({"recheck": errors_recheck(r, host=host, prof=prof), "kind": "errors", "component": "agent", "at": r["at"], "session_id": r["sid"],
                        "symptom": f"{what} refused: update admission lock busy for {secs}s with no update hold "
                                   f"on {host or 'this host'} ({prof})",
                        "details": home_tilde(f"{r['level']} {r['logger']}: {r['msg']}")[:1500],
                        "fp": fp("agent", "admission-busy", host, prof, what)})
            continue
        qm = QUOTA_NOT_HELD_RE.match(r["msg"]) if r["logger"] == "cron.scheduler" else None
        if qm:
            job, exc_name = qm.groups()
            out.append({"recheck": errors_recheck(r, host=host, prof=prof), "kind": "errors", "component": "cron", "at": r["at"], "session_id": r["sid"],
                        "symptom": f"cron quota failure not held on {host or 'this host'} ({prof}): {exc_name} "
                                   f"maps to no hold, so job '{job}' re-fires into a closed provider window",
                        "details": home_tilde(f"{r['level']} {r['logger']}: {r['msg']}")[:1500],
                        "fp": fp("cron", "quota-not-held", host, prof, exc_name)})
            continue
        dns = PROVIDER_DNS_RE.fullmatch(r["msg"])
        if dns and r["level"] == "ERROR" and OWN_LOGGER_RE.match(r["logger"]):
            out.append({"recheck": errors_recheck(r, host=host, prof=prof), "kind": "errors", "component": "agent", "at": r["at"], "session_id": r["sid"],
                        "symptom": f"provider host does not resolve while network is up: {dns.group(1)}",
                        "details": home_tilde(f"{r['level']} {r['logger']}: {r['msg']}")[:1500],
                        "fp": fp("agent", "provider-dns", dns.group(1))})
            continue
        nr = NONRETRYABLE_RE.fullmatch(r["msg"])
        if (nr and r["level"] == "ERROR" and OWN_LOGGER_RE.match(r["logger"])
                and not NONRETRYABLE_PROVIDER_RE.match(nr.group(1))):
            why = nr.group(1).strip()
            ctx = [lease_lines[r["sid"]]] if r["sid"] and r["sid"] in lease_lines else []
            out.append({"recheck": errors_recheck(r, host=host, prof=prof), "kind": "errors", "component": "agent", "at": r["at"], "session_id": r["sid"],
                        "symptom": f"turn failed on a Hermes refusal: {why[:160]}",
                        "details": home_tilde("\n".join(ctx + [f"{r['level']} {r['logger']}: {r['msg']}"]
                                                        + r["cont"]))[:1500],
                        "fp": fp("agent", "non-retryable", re.sub(r"\d+", "N", why[:120]))})
            continue
        if not any(l.startswith("Traceback (most recent call last)") for l in r["cont"]):
            continue
        if r["logger"] == "cron.scheduler" and MONITOR_SOURCE_FAILED_RE.match(r["msg"]):
            continue  # the cron job's own source failure, its stderr quoted: the cron lane files a failing streak
        # the last exception of the printed chain; a traceback quoted inside a message is message text
        heads = _chain_heads(r["cont"])
        owner = _quote_owner(r["cont"], heads)
        if owner is not None:
            # A quoted CHAINED stderr puts separators inside the message, so its headers look like chain members
            # (agent-95944cb790: google-auth's `raise new_exc from caught_exc` in a cron monitor's stderr filed as
            # "TransportError in __call__"). When the quoting member is the gateway's cron re-raise, the rest is
            # that script's stderr (core logs that RuntimeError unwrapped): the cron lane files it. Any other quoting
            # member keeps the last header, so a real outer exception (`raise X from exc`) still files.
            ob = r["cont"][owner:next((h for h in heads if h > owner), len(r["cont"]))]
            oe = _traceback_end(ob, 0)
            otb = ob if oe is None else ob[:oe]
            oframes = [FRAME_RE.match(l).groups() for l in otb if FRAME_RE.match(l)]
            om = EXC_RE.match(ob[oe]) if oe is not None else None
            if _session_cron_rewrap(otb, oframes, (om.group(1) if om else "") or "Exception"):
                continue  # the cron run's own failure, re-raised by the gateway: the cron lane files it
        start = heads[-1]
        block = r["cont"][start:]
        ei = _traceback_end(block, 0)
        tb = block if ei is None else block[:ei]
        frames = [FRAME_RE.match(l).groups() for l in tb if FRAME_RE.match(l)]
        exc_line = block[ei] if ei is not None and EXC_RE.match(block[ei]) else ""
        exc_type = (EXC_RE.match(exc_line).group(1) if exc_line else "") or "Exception"
        exc_body = ("" if ei is None else "\n".join(block[ei + 1:ei + 1 + EXC_BODY_LINES])[:EXC_BODY_CHARS])
        text = r["msg"] + "\n" + exc_line
        if (RECONNECT_RE.match(r["msg"]) and not OWN_LOGGER_RE.match(r["logger"])
                and not any(_own_frame(p) for p, _fn in frames)):
            if reconnects is not None:  # the library reconnects by itself; only a storm of these is ours to file
                reconnects.append({"at": r["at"], "logger": r["logger"],
                                   "details": home_tilde("\n".join([f"{r['level']} {r['logger']}: {r['msg']}"]
                                                                   + block))[-1500:]})
            continue
        if (TRANSIENT_RE.search(text) or EXIT_NOISE_RE.search(exc_line) or OFFLINE_EXC_RE.fullmatch(exc_line)
                or provider_5xx(exc_type, exc_line, exc_body)):
            continue
        if held_wall(exc_type, exc_line, r["at"]):
            continue  # a short wall holding a pin: core's designed refusal (held_reply), not a defect
        last = exc_line or (block[ei] if ei is not None else "")  # socket.gaierror
        if CONNECT_FAIL_RE.match(r["msg"]) and (NETWORK_EXC_RE.match(last) or NETWORK_RE.match(last)):
            continue  # a retried platform connect with no network; a long outage files via NEEDS_ATTENTION
        if _session_cron_rewrap(tb, frames, exc_type):
            continue  # the cron run's own failure, re-raised by the gateway: the cron lane files it
        comp, plug = component_of([f[0] for f in frames])
        if r["level"] == "WARNING" and not any(_own_frame(p) for p, _fn in frames):
            continue  # a library logging a handled exception (e.g. mcp's PermissionError); nothing of ours to fix
        inner = [(os.path.basename(p), fn) for p, fn in frames[-4:]]
        where = f"{inner[-1][1]} ({inner[-1][0]})" if inner else r["logger"]
        details = home_tilde("\n".join([f"{r['level']} {r['logger']}: {r['msg']}"] + block))
        sm = STATUS_RE.search(exc_line) or STATUS_RE.search(r["msg"])
        status = sm.group(1) if sm else ""
        if AUTH_EXC_RE.search(exc_type) or status in ("401", "403"):
            reason = auth_reason(exc_line or r["msg"])
            if STREAM_FAIL_RE.match(r["msg"]):
                if auth is not None:  # the retry loop refreshes/rotates; only a storm of these is ours to file
                    auth.append({"at": r["at"], "sid": r["sid"], "status": status or "401", "reason": reason,
                                 "provider": _provider_of(exc_type, exc_line), "details": details[-1500:]})
                continue
            tag = f"{status or 'auth'} {reason}"
            sym = (f"{exc_type.split('.')[-1]} [{tag}] in {where}" + (f" [{plug}]" if plug else "")
                   + f": {r['msg'][:90]}")
            out.append({"recheck": errors_recheck(r, host=host, prof=prof), "kind": "errors", "component": comp, "at": r["at"], "session_id": r["sid"], "symptom": sym,
                        "details": details[-1500:],
                        "fp": fp(comp, "tb", exc_type, tag, *[f"{a}:{b}" for a, b in inner])})
            continue
        sym = f"{exc_type.split('.')[-1]} in {where}" + (f" [{plug}]" if plug else "") + f": {r['msg'][:90]}"
        out.append({"recheck": errors_recheck(r, host=host, prof=prof), "kind": "errors", "component": comp, "at": r["at"], "session_id": r["sid"], "symptom": sym,
                    "details": details[-1500:],
                    "fp": fp(comp, "tb", exc_type, *_reason_code(exc_line), *_git_step(r["msg"]),
                          *[f"{a}:{b}" for a, b in inner])})
    return out


def reconnect_storms(cur: dict, prof: str, recs: List[dict], now: float, host: str) -> List[dict]:
    """Keep each (profile, library logger)'s reconnect times of the last hour in the cursor (a storm spans many
    passes); more than RECONNECT_STORM of them files one defect per host/profile/logger per hour."""
    store = cur.setdefault("reconnects", {})
    by_logger: Dict[str, List[dict]] = {}
    for r in recs:
        by_logger.setdefault(r["logger"], []).append(r)
    for k in list(store):  # loggers quiet this pass still age out
        if k.startswith(f"{prof}:") and k.split(":", 1)[1] not in by_logger:
            by_logger[k.split(":", 1)[1]] = []
    out = []
    for logger, rs in by_logger.items():
        k = f"{prof}:{logger}"
        st = store.get(k) or {}
        ts = sorted(t for t in list(st.get("ts") or []) + [r["at"] for r in rs] if t >= now - RECONNECT_WINDOW_S)
        st = {"ts": ts[-(RECONNECT_STORM * 5):], "filed": float(st.get("filed") or 0)}
        if not ts and st["filed"] < now - RECONNECT_WINDOW_S:
            store.pop(k, None)
            continue
        store[k] = st
        if len(ts) > RECONNECT_STORM and st["filed"] < now - RECONNECT_WINDOW_S:
            st["filed"] = now
            last = rs[-1]["details"] if rs else ""
            out.append({"kind": "errors", "component": "gateway", "at": ts[-1], "session_id": "", "profile": prof,
                        "symptom": f"{logger} keeps reconnecting on {host or 'this host'} ({prof}): {len(ts)} "
                                   f"reconnects in the last hour (more than {RECONNECT_STORM})",
                        "details": (f"{len(ts)} library auto-reconnects logged by {logger} in the last hour; "
                                    f"each one alone is not a defect. Latest:\n{last}")[:1500],
                        "fp": fp("gateway", "reconnect-storm", host, prof, logger)})
    return out


def _relay_pending(e: dict) -> bool:
    return e.get("reason") == "revoked" and e.get("status") == "401"


def auth_storms(cur: dict, recs: List[dict], now: float, host: str,
                adopted: Optional[List[dict]] = None) -> List[dict]:
    """Keep this host's recent stream 401/403s in the cursor (a storm spans passes); AUTH_STORM_N of them within
    AUTH_STORM_S files one auth-failure storm. The fingerprint carries provider, status and reason classes, so a
    revoked-token storm and an expired-token storm are different defects. A revoked 401 that core's relay re-pull
    answered (an `adopted` record in the same session within RELAY_SETTLE_S) is recovered and never counts; one with
    no adoption yet counts only after RELAY_SETTLE_S, so the adoption may land in a later pass."""
    st = cur.get("auth") or {}
    filed = float(st.get("filed") or 0)
    keep = now - AUTH_STORM_S - RELAY_SETTLE_S
    # Match against every adoption read (newly read backfill too: a first or delayed sweep reads hour-old 401s and
    # their adoptions together); prune only what is persisted. A retained event is newer than `keep`, so any
    # adoption that can still clear it is newer than `keep` as well.
    ad = [a for a in (st.get("adopt") or []) + list(adopted or []) if a.get("sid") and a.get("at")]
    evs = [e for e in st.get("ev") or [] if e.get("at", 0) >= now - BACKFILL_S]
    evs += [{k: r.get(k) for k in ("at", "sid", "status", "reason", "provider", "profile", "details")}
            for r in recs if r["at"] >= now - BACKFILL_S]
    evs = [e for e in evs if e["at"] > filed and not (
        _relay_pending(e) and e.get("sid")
        and any(a["sid"] == e["sid"] and e["at"] <= a["at"] <= e["at"] + RELAY_SETTLE_S for a in ad))]
    evs.sort(key=lambda e: e["at"])
    out, win = [], []
    for e in evs:
        if _relay_pending(e) and now < e["at"] + RELAY_SETTLE_S:
            continue  # its re-pull may still adopt; judged on a later pass
        win = [x for x in win if x["at"] > e["at"] - AUTH_STORM_S] + [e]
        if len(win) >= AUTH_STORM_N and filed <= e["at"] - AUTH_STORM_S:
            filed = e["at"]
            reasons = ",".join(sorted({x["reason"] for x in win}))
            statuses = ",".join(sorted({x["status"] for x in win}))
            provs = ",".join(sorted({x["provider"] for x in win}))
            sids = ", ".join(sorted({x["sid"] for x in win if x["sid"]}))
            out.append({"kind": "errors", "component": "agent", "at": e["at"], "session_id": e["sid"],
                        "profile": e.get("profile") or "default",
                        "symptom": f"auth-failure storm on {host or 'this host'}: {len(win)} {provs} {statuses} "
                                   f"({reasons}) stream errors in {AUTH_STORM_S // 60} min",
                        "details": (f"{len(win)} provider {statuses} errors ({reasons}) logged as 'Streaming failed "
                                    f"before delivery' within {AUTH_STORM_S // 60} min; one alone is handled by the "
                                    f"retry loop's refresh/rotation. Sessions: {sids}\nLatest:\n"
                                    f"{e.get('details') or ''}")[:1500],
                        "fp": fp("agent", "auth-storm", provs, statuses, reasons)})
            win = []
    evs = [e for e in evs if e["at"] > max(filed, keep)]
    ad = [a for a in ad if a["at"] > keep]
    if evs or filed > now - AUTH_STORM_S:
        cur["auth"] = {"ev": evs, "filed": filed, **({"adopt": ad} if ad else {})}
    else:
        cur.pop("auth", None)
    return out


def relay_adoptions(lines: List[str]) -> List[dict]:
    """core's `OAuth relay: adopted the pushed token ...` INFO records (agent.log) -> [{"at", "sid"}]."""
    out = []
    for ln in lines:
        if "OAuth relay: adopted" not in ln:
            continue
        m = REC_RE.match(ln)
        if m and m.group(3) and m.group(4) == RELAY_LOGGER and RELAY_ADOPTED_RE.match(m.group(5)):
            out.append({"at": _ts(m.group(1)), "sid": m.group(3)})
    return out


def collect_errors(home: Path, cur: dict, now: float, host: str = "") -> List[dict]:
    out = []
    auth: List[dict] = []
    adopted: List[dict] = []
    for prof, h in homes(home):
        lines = read_new(h / "logs" / "errors.log", cur, f"errors:{prof}", now)
        recs: List[dict] = []
        prof_auth: List[dict] = []
        for s in parse_errors(lines, recs, prof_auth, host=host, prof=prof):
            if s["at"] >= now - BACKFILL_S:
                s["profile"] = prof
                out.append(s)
        auth += [dict(a, profile=prof) for a in prof_auth]
        adopted += relay_adoptions(read_relay_lines(h / "logs" / "agent.log", cur, f"relay:{prof}", now))
        out += reconnect_storms(cur, prof, recs, now, host)
    out += auth_storms(cur, auth, now, host, adopted)
    return out


# Core's unconfirmed-corruption WARNINGs (hermes_state.py, selfheal gateway-d7a592a91c): a structural SQLITE_CORRUPT that a
# scoped fresh-process quick_check did not confirm is replayed once instead of latching, and logged with no traceback, so
# the traceback path above never sees it. Anchored on the producer: a real log RECORD (timestamp + level) from the
# `hermes_state` logger whose message is one of core's four sentences, for a db file under the scanned home. A line a tool
# printed or a card/test quoted is no record of that logger (it has no record head or another logger) and never matches.
CORRUPT_LOGGER = "hermes_state"
CORRUPT_LEVELS = frozenset({"WARNING", "ERROR"})
UNCONFIRMED_RE = re.compile(
    r"^state\.db (?P<db>/\S+\.db): (?:"
    r"(?:a read|\S+) raised structural corruption \(.+\)(?: at stage=\w+)?, NOT confirmed \(.*unconfirmed this process: "
    r"(?P<n>\d+)\); .*replaying it once.*"
    r"|(?:read corruption|structural corruption reported by \S+) \(.+\) did not recur on (?:replay|the same-connection "
    r"replay); .*storage is NOT latched \(unconfirmed corruption\)\.)$")


def _live_db(db: str, root: Path) -> bool:
    """Only a profile's real state.db: `<home>/state.db` or `<home>/profiles/<name>/state.db`. Anything else under the
    home (cache/ and profiles/<p>/cache/scratch = TMPDIR test homes, tmp/, workspaces, ...) is scratch."""
    try:
        parts = Path(db).resolve().relative_to(root.resolve()).parts
    except (ValueError, OSError):
        return False
    return parts == ("state.db",) or (len(parts) == 3 and parts[0] == "profiles" and parts[2] == "state.db")


def parse_unconfirmed_corruption(lines: List[str], root: Path) -> List[dict]:
    """Log lines -> one {at, db, line, count} per unconfirmed-corruption record of a live db."""
    out = []
    for ln in lines:
        m = REC_RE.match(ln)
        if not m or m.group(2) not in CORRUPT_LEVELS or m.group(4) != CORRUPT_LOGGER:
            continue
        u = UNCONFIRMED_RE.match(m.group(5))
        if not u or not _live_db(u.group("db"), root):
            continue
        out.append({"at": _ts(m.group(1)), "db": u.group("db"), "line": m.group(5), "count": int(u.group("n") or 0)})
    return out


def corruption_signals(lines: List[str], root: Path, prof: str, now: float, host: str) -> List[dict]:
    """errors.log lines -> corruption signals (pure: no filesystem beyond path resolution)."""
    out = []
    for r in parse_unconfirmed_corruption(lines, root):
        if r["at"] < now - BACKFILL_S:
            continue
        db = home_tilde(r["db"])
        out.append({"kind": "corruption", "component": "agent", "at": r["at"], "profile": prof,
                    "symptom": f"state.db structural corruption not confirmed by a read-only check on {host} ({db}); "
                               f"replayed once, storage not latched (unconfirmed corruption)",
                    "details": home_tilde(r["line"])[:1500] + "\nA later clean check does not prove the file was "
                               "never damaged: the first cause is undetermined. No forced restart.",
                    "fp": fp("agent", "unconfirmed-corruption", host, db)})
    return out


def collect_corruption(home: Path, cur: dict, now: float, host: str = "") -> List[dict]:
    """One signal per record; `collect` keeps one per db per pass. self_heal.corruption_incident then folds them into
    the host + db + UTC-hour incident: ONE Kanban owner per episode, later occurrences comment on it while it is open."""
    out = []
    for prof, h in homes(home):
        out += corruption_signals(read_new(h / "logs" / "errors.log", cur, f"corruption:{prof}", now),
                                  home, prof, now, host)
    return out


# Managed kanban workers (agent/managed_worker.py) log their crash to <home>/logs/managed-worker.log, every line
# prefixed "[pid N] ", with no timestamps; errors.log never sees it. One crash is the card's business (its run
# fails, the retry tier or failure limit handles it). The same exception killing WORKER_STORM_N distinct workers
# within WORKER_STORM_S is a fleet-wide defect (10-29: ~40 workers died at agent build with ModelRoutingError and
# nothing was filed), so that files one signal per (exception, normalized message) per window.
WORKER_STORM_N, WORKER_STORM_S = 3, 1800
PID_LINE_RE = re.compile(r"^\[pid (\d+)\] ?(.*)$")
# Core since the managed-worker.log header commit writes, before a worker's first line, one
# "[pid N] @ <ISO8601 UTC> core=<short sha>" header. Older logs have none; their crashes keep the pass time.
PID_HEADER_RE = re.compile(r"^\[pid (\d+)\] @ (\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:?\d\d)) core=(\S+)$")
WORKER_EXC_RE = re.compile(r"^([A-Za-z_][\w.]*): (.*)$")
# Typed exits the worker already booked on the card before printing its traceback (core
# session_kanban.record_start_failure: a quota wall is requeued as rate_limited with a quota episode, no failure
# counted). They are a correct park, not a crash (kanban-e302b50679). Only these exact classes: other
# ModelRoutingError messages ("No eligible ... routes") stay crashes.
WORKER_BOOKED_EXCS = frozenset({"SubscriptionQuotaUnavailable"})
SECRET_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{6,}")


def _scrub(s: str) -> str:
    return SECRET_RE.sub("sk-***", home_tilde(s or ""))


def _norm_msg(msg: str) -> str:
    """A message with homes, paths, card ids, hex ids and numbers collapsed, so one crash compares equal."""
    s = _scrub(msg)
    s = re.sub(r"(?:~|/)[\w.\-]*(?:/[\w.\-]+)+", lambda m: ".../" + m.group(0).rsplit("/", 1)[-1], s)
    s = re.sub(r"\bt_[0-9a-zA-Z]+", "t_#", s)
    s = re.sub(r"\b[0-9a-f]{8,}\b", "#", s)
    return re.sub(r"\d+", "N", s).strip()


def _header_time(stamp: str) -> Optional[float]:
    try:
        t = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t.timestamp() if t.tzinfo is not None else None


def _utc(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _worker_noise_lines(blk: List[str]) -> set:
    """Indexes of report lines in a worker block that are not the worker's own death: Python's `--- Logging error
    ---` report (marker through its `Arguments:` line) and `Exception ignored ...:` reports (through the exception
    line ending their traceback). Workers print both while the interpreter finalizes after a clean exit
    (kanban-96867340ba: three clean exits filed as an `Arguments: ()` crash storm)."""
    noise, i = set(), 0
    while i < len(blk):
        ln = blk[i]
        if ln.startswith("--- Logging error ---"):
            j = i + 1
            while j < len(blk) and not blk[j].startswith(("Arguments:", "--- Logging error ---")):
                j += 1
            end = j if j < len(blk) and blk[j].startswith("Arguments:") else j - 1
            noise.update(range(i, end + 1))
            i = end + 1
            continue
        if ln.startswith("Exception ignored") and i + 1 < len(blk) and blk[i + 1].startswith("Traceback ("):
            e = _traceback_exc_index(blk, i + 1)
            end = e if e is not None else i + 1
            noise.update(range(i, end + 1))
            i = end + 1
            continue
        i += 1
    return noise


def _traceback_end(blk: List[str], tb: int) -> Optional[int]:
    """Index of the first unindented, non-blank line after the traceback header at `tb`: the exception line that
    ends its `File ...` frames (source lines and carets are indented). Everything after it is the message."""
    for j in range(tb + 1, len(blk)):
        if blk[j][:1] in (" ", "\t") or not blk[j]:
            continue
        return j
    return None


def _traceback_exc_index(blk: List[str], tb: int) -> Optional[int]:
    """Index of the exception line that ends the traceback starting at `tb`, when it reads `Name: text`."""
    j = _traceback_end(blk, tb)
    return j if j is not None and WORKER_EXC_RE.match(blk[j]) else None


CHAIN_SEP_RE = re.compile(r"^(During handling of the above exception, another exception occurred:"
                          r"|The above exception was the direct cause of the following exception:)$")


def _chain_heads(blk: List[str], skip=()) -> List[int]:
    """Indexes of the `Traceback (most recent call last)` headers that start an exception of one printed chain:
    the first header, and each one whose nearest non-blank line above is CPython's chain separator. Any other
    header sits inside an exception message (a child's stderr quoted by `RuntimeError(stderr)`), so it is message
    text, not the exception that was raised (agent-2dc9a44cfa: a cron script's HTTPError quoted in the gateway's
    re-raise defeated _session_cron_rewrap). A quoted stderr can hold its own chain, separators included, and a
    separator after quoted text can as well start a real outer exception (`raise LookupError(..) from exc`): the
    text cannot tell them apart, so such headers count as chain members here and `_quote_owner` names the member
    whose message holds the quote. Headers at indexes in `skip` are ignored."""
    heads = []
    for i, l in enumerate(blk):
        if i in skip or not l.startswith("Traceback (most recent call last)"):
            continue
        prev = next((blk[k] for k in range(i - 1, -1, -1) if blk[k].strip()), "")
        if not heads or CHAIN_SEP_RE.match(prev):
            heads.append(i)
    return heads


def _quote_owner(blk: List[str], heads: List[int], skip=()) -> Optional[int]:
    """The chain head whose exception message quotes a traceback (the last head before the first header that is
    not a chain head), or None when nothing in `blk` is quoted."""
    q = next((i for i, l in enumerate(blk) if i not in skip and i not in heads
              and l.startswith("Traceback (most recent call last)")), None)
    if q is None:
        return None
    return max((h for h in heads if h < q), default=None)


def parse_worker_crashes(lines: List[str]) -> List[dict]:
    """managed-worker.log lines -> one {pid, exc, msg, block} per pid block that holds a traceback: the last
    traceback that is not a logging-error or `Exception ignored` report, and its exception from the line ending
    that traceback (never a later `Message:`/`Arguments:` line). Provider transients and exit noise are not
    crashes. A block under a `[pid N] @ <UTC> core=<sha>` header also carries `t` (epoch of that header) and
    `core`."""
    by_pid: Dict[str, List[str]] = {}
    stamps: Dict[str, tuple] = {}
    for ln in lines:
        h = PID_HEADER_RE.match(ln)
        if h and (t := _header_time(h.group(2))) is not None:
            stamps[h.group(1)] = (t, h.group(3))
            by_pid.setdefault(h.group(1), [])
            continue
        m = PID_LINE_RE.match(ln)
        if m:
            by_pid.setdefault(m.group(1), []).append(m.group(2))
    out = []
    for pid, blk in by_pid.items():
        noise = _worker_noise_lines(blk)
        tbs = _chain_heads(blk, noise)
        if not tbs:
            continue
        ei = _traceback_exc_index(blk, tbs[-1])
        if ei is None:
            continue
        em = WORKER_EXC_RE.match(blk[ei])
        exc, msg = em.group(1), em.group(2)
        if exc.rsplit(".", 1)[-1] in WORKER_BOOKED_EXCS:
            continue
        if (TRANSIENT_RE.search(f"{exc}: {msg}") or EXIT_NOISE_RE.search(msg)
                or provider_5xx(exc, blk[ei], _exc_body(blk[tbs[-1]:ei + 1 + EXC_BODY_LINES], blk[ei]))):
            continue
        body = [l for k, l in enumerate(blk[ei + 1:ei + 1 + EXC_BODY_LINES], ei + 1) if k not in noise]
        crash = {"pid": pid, "exc": exc, "msg": msg, "block": blk[tbs[-1]:ei + 1] + body,
                 "recheck": errors_recheck({"logger": "managed-worker", "msg": "", "cont": blk,
                                            "level": "ERROR", "at": 0, "sid": ""}, worker=True)}
        if pid in stamps:
            crash["t"], crash["core"] = stamps[pid]
        out.append(crash)
    return out


def worker_storms(cur: dict, crashes: List[dict], now: float, host: str) -> List[dict]:
    """Keep this host's recent worker crashes in the cursor (a storm spans passes, and the window runs on pass
    times); WORKER_STORM_N distinct pids with the same (exception, normalized message) within WORKER_STORM_S
    file one signal, and the same fingerprint is not filed again within WORKER_STORM_S. Crashes from headered
    blocks also carry their logged UTC time and core sha: the details name the earliest/latest crash and the
    sha(s), and when every pid in the storm has a time the signal's `at` is the latest crash, not the pass."""
    st = cur.get("worker_storm") or {}
    evs = [e for e in st.get("ev") or [] if e.get("at", 0) > now - WORKER_STORM_S]
    filed = {k: v for k, v in (st.get("filed") or {}).items() if v > now - WORKER_STORM_S}
    out = []
    latest: Dict[str, dict] = {}
    for c in crashes:
        k = h10(c["exc"], _norm_msg(c["msg"]))
        ev = {"at": now, "pid": c["pid"], "k": k}
        if c.get("t") is not None:
            ev["t"], ev["core"] = c["t"], c.get("core") or "unknown"
        evs.append(ev)
        latest[k] = c
    for k, c in latest.items():
        mine = [e for e in evs if e["k"] == k]
        pids = sorted({e["pid"] for e in mine}, key=lambda p: (len(p), p))
        if len(pids) < WORKER_STORM_N or k in filed:
            continue
        span_s = WORKER_STORM_S
        if all(e.get("t") is not None for e in mine):
            # every crash carries its logged time: the window runs on those, not on pass times, so a Mac that
            # was offline for hours and is read in one pass does not bunch its crashes (kanban-e302b50679)
            mine = _stamped_cluster(mine)
            if not mine:
                continue
            pids = sorted({e["pid"] for e in mine}, key=lambda p: (len(p), p))
            ts = [e["t"] for e in mine]
            span_s = max(60, int(-(-(max(ts) - min(ts)) // 60)) * 60)
        filed[k] = now
        evs = [e for e in evs if e["k"] != k]
        norm = _norm_msg(c["msg"])
        tb = "\n".join(c["block"][-15:])
        when, at = _crash_times(mine, pids, now)
        out.append({"kind": "worker", "component": "kanban", "at": at, "session_id": "",
                    "symptom": f"managed-worker crash storm on {host or 'this host'}: {len(pids)} workers died "
                               f"with {c['exc'].split('.')[-1]}: {_scrub(c['msg'])[:120]}",
                    "details": _scrub(f"{len(pids)} managed kanban workers died with {c['exc']} within "
                                      f"{span_s // 60} min (logs/managed-worker.log). pids: "
                                      f"{', '.join(pids)}\n{when}{_span_note(c)}"
                                      f"Latest (pid {c['pid']}):\n{tb}")[:1500],
                    "fp": fp("kanban", "worker-storm", c["exc"], norm),
                    **({"recheck": c["recheck"]} if "recheck" in c else {})})
    if evs or filed:
        cur["worker_storm"] = {"ev": evs[-200:], "filed": filed}
    else:
        cur.pop("worker_storm", None)
    return out


def _stamped_cluster(evs: List[dict]) -> List[dict]:
    """The latest run of header-timed crashes from WORKER_STORM_N distinct pids within WORKER_STORM_S of each
    other, or [] when none: crashes hours apart are not a storm however many the pass read at once."""
    evs = sorted(evs, key=lambda e: e["t"])
    for j in range(len(evs) - 1, -1, -1):
        run = [e for e in evs[:j + 1] if e["t"] >= evs[j]["t"] - WORKER_STORM_S]
        if len({e["pid"] for e in run}) >= WORKER_STORM_N:
            return run
    return []


def _crash_times(evs: List[dict], pids: List[str], now: float) -> Tuple[str, float]:
    """(details line, signal time) from the storm's headered crashes; ("", now) when none carries a time."""
    stamped = {e["pid"]: e for e in evs if e.get("t") is not None}
    if not stamped:
        return "", now
    ts = sorted(e["t"] for e in stamped.values())
    cores = sorted({e.get("core") or "unknown" for e in stamped.values()})
    every = all(p in stamped for p in pids)
    part = "" if every else f" ({len(stamped)} of {len(pids)} pids stamped)"
    line = (f"Crash times (UTC, log headers){part}: earliest {_utc(ts[0])}, latest {_utc(ts[-1])}; "
            f"core: {', '.join(cores)}\n")
    return line, (ts[-1] if every else now)


def _span_note(c: dict) -> str:
    """Where the latest crash came from: the byte range read this pass, which shows a late or replayed signal in
    the card evidence (kanban-e001f2d4a0) whether or not the block carried a header."""
    if not c.get("span"):
        return ""
    prof = c.get("profile") or "default"
    plain = " (log lines carry no timestamps)" if c.get("t") is None else ""
    return (f"Latest crash first seen this pass in {prof} logs/managed-worker.log bytes "
            f"{c['span'][0]}-{c['span'][1]}{plain}.\n")


def collect_worker(home: Path, cur: dict, now: float, host: str = "") -> List[dict]:
    crashes: List[dict] = []
    for prof, h in homes(home):
        path, key = h / "logs" / "managed-worker.log", f"worker:{prof}"
        if seed_only_first_sight(path, cur, key):
            continue  # first sight: the backlog is old crashes, not a live storm (kanban-e001f2d4a0)
        span: list = []
        for c in parse_worker_crashes(read_new(path, cur, key, now, span)):
            c["pid"] = c["pid"] if prof == "default" else f"{prof}:{c['pid']}"
            c["profile"], c["span"] = prof, list(span)
            crashes.append(c)
    return worker_storms(cur, crashes, now, host)


CRON_WINDOW_S = 86400

# The last_failure.detail forms core writes with shutdown_interrupted=True (cron/jobs.py mark_job_run): the
# owner's own restart/shutdown stopped the run, the job's streak is untouched and the run is rerun once. Anchored
# on the producers' exact prefixes, never on "restart" anywhere in an error:
#   cron/restart_cut.py _detail():  RESTART_CUT_REASON, or RESTART_CUT_REASON + " (<run error>)"
#   gateway/run_shutdown.py:        "Gateway shutdown (<phase>) killed the job's tool subprocess before ..."
# A new core wording must be added here and to tests/test_signals.py LIFECYCLE_DETAILS (cron-70b179cf31).
# Core since daveey-hermes e574134c also types the record: last_failure.kind == LIFECYCLE_INTERRUPT_KIND
# (cron/jobs.py) on every shutdown_interrupted failure; an ordinary failure has no kind. The prose regex is
# only the fallback for hosts still on older core, i.e. records with no kind at all.
LIFECYCLE_INTERRUPT_KIND = "lifecycle_interrupt"
_CRON_RESTART_CUT = "Interrupted by a gateway restart before the run finished"
_CRON_LIFECYCLE_RE = re.compile(rf"(?:{re.escape(_CRON_RESTART_CUT)}(?:$| \()|Gateway shutdown \()")


def cron_lifecycle_interrupt(last_failure, detail: Optional[str] = None) -> bool:
    """True when a cron last_failure record is the owner gateway's restart/shutdown cut, not a job failure.

    `last_failure` is the job's last_failure dict (a bare detail string is still accepted). A non-empty
    `kind` decides alone: only "lifecycle_interrupt" matches, and any other kind never falls back to the
    prose regex. Without a kind (older core) the anchored producer-prefix regex is matched against `detail`
    (default: last_failure["detail"])."""
    if isinstance(last_failure, str):
        lf, detail = {}, (last_failure if detail is None else detail)
    else:
        lf = last_failure if isinstance(last_failure, dict) else {}
    kind = lf.get("kind")
    if kind not in (None, ""):
        return kind == LIFECYCLE_INTERRUPT_KIND
    if detail is None:
        detail = lf.get("detail")
    return bool(_CRON_LIFECYCLE_RE.match(str(detail or "")))


# A restart cut is not a job failure, but the cut run's work is lost unless it is redone (cron-01cfd2fd26). Core
# books the cut with last_run_at == last_failure.at and reruns the job once; a rerun cut again is not rerun, and a
# refused/failed reschedule only logs a WARNING with no traceback (cron/restart_cut.py settle_restart_cut). So each
# cut stays pending in cur["cron_cuts"] until a later run reaches a real outcome (last_run_at past the cut: a
# success, or a real failure the ordinary counter then counts). Unrecovered after the grace, it files once under
# its own fingerprint; a claimed (running) rerun is waited on up to CRON_CUT_MAX_S so a stale claim can't hide it.
CRON_CUT_GRACE_S = 6 * 3600
CRON_CUT_MAX_S = 24 * 3600


def _cron_cut_settled(job: dict, cut: dict) -> bool:
    """A pending cut is settled once a later run reached an outcome, or the job was disabled/paused by its operator."""
    if job.get("enabled") is False or job.get("state") == "paused" or job.get("paused_at"):
        return True
    return _iso_ts(job.get("last_run_at")) > float(cut.get("at") or 0)


def _cron_cut_lost(job: dict, cut: dict, now: float, host: str, prof: str) -> Optional[dict]:
    """The defect for an unsettled cut ({"at", "detail"}) past its grace, else None (still waiting)."""
    cut_at = float(cut.get("at") or now)
    age = now - cut_at
    claimed = bool(job.get("run_claim") or job.get("fire_claim"))
    held = _iso_ts(job.get("quota_hold_until")) > now  # parked behind a closed provider window: the rerun waits
    if age < CRON_CUT_GRACE_S or ((claimed or held) and age < CRON_CUT_MAX_S):
        return None
    name = job.get("name") or job.get("id")
    since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(cut_at))
    return {"kind": "cron", "component": "cron", "at": now, "profile": prof,
            "symptom": f"cron job '{name}' restart cut not recovered on {host}: no completed run since {since} "
                       f"({age / 3600:.1f} h)",
            "details": home_tilde(f"job {job.get('id')} ({name}, profile {prof}) was cut by its gateway's restart at "
                                  f"{since} and no later run reached an outcome (last_run_at={job.get('last_run_at')} "
                                  f"last_status={job.get('last_status')} claimed={claimed} "
                                  f"next_run_at={job.get('next_run_at')}): the cut run's work was never redone.\n"
                                  f"{cut.get('detail') or ''}")[:1500],
            "fp": fp("cron", host, prof, name, "restart-cut-unrecovered")}


def _cron_cut_check(cuts: dict, k: str, job: dict, now: float, host: str, prof: str) -> List[dict]:
    """Settle, wait on, or file (once) the pending cut cuts[k]; drops it when settled or filed."""
    if _cron_cut_settled(job, cuts[k]):
        cuts.pop(k, None)
        return []
    lost = _cron_cut_lost(job, cuts[k], now, host, prof)
    if lost is None:
        return []
    cuts.pop(k, None)  # one card per cut; the fp dedupes a later cut that is lost again
    return [lost]


def _cron_threshold(h: Path) -> int:
    """cron.failure_nudge_threshold from <home>/config.yaml (core's own streak warning); default 3, 0/bad -> 3."""
    try:
        txt = (h / "config.yaml").read_text()
    except OSError:
        return 3
    try:
        import yaml  # optional: the sweep may run under a bare stdlib python
        n = ((yaml.safe_load(txt) or {}).get("cron") or {}).get("failure_nudge_threshold", 3)
    except ImportError:
        m = re.search(r"^cron:[ \t]*\n(?:[ \t]+.*\n)*?[ \t]+failure_nudge_threshold:[ \t]*(\d+)", txt, re.M)
        n = m.group(1) if m else 3
    except Exception:
        return 3
    try:
        return int(n) if int(n) > 0 else 3
    except (TypeError, ValueError):
        return 3


def collect_cron(home: Path, cur: dict, now: float, host: str) -> List[dict]:
    """File a cron job only while it is still failing (failure_streak >= threshold), or when it failed
    `threshold` times within 24 h although each run recovered (count kept in cur["cron_fails"]).
    A one-off failure the next run already recovered from is only counted: core keeps last_failure
    after a success on purpose and leaves "how recent counts" to the reader (cron/jobs.py)."""
    out = []
    seen = cur.setdefault("cron", {})
    fails = cur.setdefault("cron_fails", {})
    cuts = cur.setdefault("cron_cuts", {})
    first = not seen
    for prof, h in homes(home):
        try:
            j = json.loads((h / "cron" / "jobs.json").read_text())
        except Exception:
            continue  # unreadable this pass: its pending cuts are kept, not judged
        threshold = _cron_threshold(h)
        present = set()
        for job in (j.get("jobs") if isinstance(j, dict) else j) or []:
            lf = job.get("last_failure") or {}
            at = _iso_ts(lf.get("at"))
            k = f"{prof}:{job.get('id')}"
            present.add(k)
            prev = float(seen.get(k) or 0)
            if not at or at <= prev or (first and at < now - BACKFILL_S):
                seen[k] = max(prev, at)
                if k in cuts:
                    out.extend(_cron_cut_check(cuts, k, job, now, host, prof))
                continue
            seen[k] = at
            if _iso_ts(job.get("quota_hold_until")) > at:
                continue  # core parked this failure behind a closed provider window (cron.quota_hold): not counted
            name = job.get("name") or job.get("id")
            detail = str(lf.get("detail") or job.get("last_error") or "run failed")
            if cron_lifecycle_interrupt(lf, detail):
                # owner's restart/shutdown cut is never a job defect, even with an old inflated streak; it stays
                # pending until a later run settles it. A newer cut restarts the clock: the collector may have
                # missed a success between the two (jobs.json keeps only the latest last_run_at).
                cuts[k] = {"at": at, "detail": detail[:500]}
                out.extend(_cron_cut_check(cuts, k, job, now, host, prof))
                continue
            cuts.pop(k, None)  # a real outcome after the cut: the ordinary counter below owns it
            streak = int(job.get("failure_streak") or 0)
            recent = [t for t in fails.get(k, []) if t > at - CRON_WINDOW_S]
            recent.append(at)
            fails[k] = recent
            if streak < threshold and len(recent) < threshold:
                continue  # one-off / under core's own nudge threshold (cursor advanced): counted, not filed
            why = (f"failure_streak={streak} >= {threshold}" if streak >= threshold
                   else f"{len(recent)} failures in 24h (each recovered)")
            fails.pop(k, None)  # one card per burst; the fp dedupes repeats anyway
            out.append({"kind": "cron", "component": "cron", "at": at, "profile": prof,
                        "symptom": f"cron job '{name}' failed on {host}: {detail.splitlines()[0][:120] if detail else ''}",
                        "details": home_tilde(f"job {job.get('id')} ({name}, profile {prof}) failure_streak="
                                              f"{job.get('failure_streak')} last_status={job.get('last_status')} "
                                              f"filed: {why}\nscript={job.get('script')}\n{detail}")[:1500],
                        "recheck": cron_recheck(detail, lf.get("kind")),
                        "fp": fp("cron", host, prof, name)})
        for k in [k for k in cuts if k.startswith(f"{prof}:") and k not in present]:
            cuts.pop(k, None)  # the job was removed: nothing left to rerun
    for k in [k for k, v in fails.items() if not v or max(v) < now - CRON_WINDOW_S]:
        fails.pop(k, None)  # keep the cursor small
    return out


def _ro(db: Path):
    """Read-only-safe open of a live WAL db (mode=ro fails when -wal/-shm were deleted): ro, else rw + query_only."""
    try:
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
        c.execute("select 1 from sqlite_master limit 1")
        return c
    except sqlite3.Error:
        c = sqlite3.connect(f"file:{db}?mode=rw", uri=True, timeout=10)
        c.execute("PRAGMA query_only=ON")
        return c


def board_dbs(home: Path) -> List[Tuple[str, Path]]:
    out, seen = [], set()
    for prof, h in homes(home):
        cands = [("default", h / "kanban.db")] + [(p.parent.name, p) for p in
                                                  _board_db_files(h / "kanban" / "boards", include_unreadable=True)]
        for name, db in cands:
            rp = os.path.realpath(db)
            if db.is_file() and db.stat().st_size and rp not in seen:
                seen.add(rp)
                out.append((name if prof == "default" else f"{prof}/{name}", db))
    return out


def collect_kanban(home: Path, cur: dict, now: float, host: str) -> List[dict]:
    out = []
    seen = cur.setdefault("kanban", {})
    q = ",".join("?" * len(FAIL_OUTCOMES))
    for board, db in board_dbs(home):
        try:
            c = _ro(db)
            last = int(seen.get(board) or 0)
            top = c.execute("select coalesce(max(id),0) from task_runs").fetchone()[0]
            # only failures inside the window count and are quoted: a card's whole history made one new crash
            # read as "failed 25x" with 11-day-old errors (kanban-3039493fec)
            cutoff = int(now - KANBAN_FAIL_WINDOW_S)
            agg = c.execute(
                f"select r.task_id, count(*), max(r.id), max(coalesce(r.ended_at, r.started_at)), t.title, "
                f"coalesce(t.idempotency_key,''), t.status from task_runs r join tasks t on t.id = r.task_id "
                f"where r.outcome in ({q}) and coalesce(r.ended_at, r.started_at) > ? "
                f"group by r.task_id having count(*) >= 2 and max(r.id) > ?",
                (*FAIL_OUTCOMES, cutoff, last)).fetchall()
            rows, extra = [], {}
            for tid, n, mx, ended, title, ikey, status in agg:
                runs = c.execute(  # newest first, so the error that triggered the filing survives the cut
                    f"select r.outcome, substr(coalesce(r.error,''),1,200) from task_runs r where r.task_id = ? "
                    f"and r.outcome in ({q}) and coalesce(r.ended_at, r.started_at) > ? order by r.id desc",
                    (tid, *FAIL_OUTCOMES, cutoff)).fetchall()
                older = c.execute(
                    f"select count(*) from task_runs r where r.task_id = ? and r.outcome in ({q}) "
                    f"and coalesce(r.ended_at, r.started_at, 0) <= ?", (tid, *FAIL_OUTCOMES, cutoff)).fetchone()[0]
                try:
                    consec = c.execute("select consecutive_failures from tasks where id = ?", (tid,)).fetchone()[0]
                except sqlite3.Error:
                    consec = None  # an older board without core's breaker column
                rows.append((tid, n, mx, ended, ",".join(r[0] for r in runs), " | ".join(r[1] for r in runs),
                             title, ikey, status))
                extra[tid] = (f" consecutive_failures={consec}" if consec is not None else "") + \
                             (f" ({older} older failures not counted)" if older else "")
            c.close()
        except Exception:
            continue
        seen[board] = top
        out += _systemic_holds(cur, board, db, now, host)
        groups: Dict[tuple, list] = {}
        for row in rows:
            tid, n, _mx, ended, outcomes, errs, title, ikey, status = row
            if (ended or 0) < now - BACKFILL_S or ikey.startswith("selfheal:"):
                continue  # self-heal's own cards: the lane reconciles them (no card about a card about a card)
            stem = _TITLE_NUM_RE.sub("", title or "").strip()
            ek = _err_key(errs)
            # siblings of one batch ("load #14", "load #20") failing the same way are one defect, not one per card
            key = (stem, ek) if stem and ek else (tid,)
            groups.setdefault(key, []).append(row)
        for key, grp in groups.items():
            if len(grp) == 1 and (len(key) == 1 or key[0] == (grp[0][6] or "").strip()):
                tid, n, _mx, ended, outcomes, errs, title, ikey, status = grp[0]
                out.append({"kind": "kanban", "component": "kanban", "at": float(ended or now),
                            "symptom": f"kanban card {tid} on {host}/{board} failed {n}x ({outcomes}): {title[:80]}",
                            "details": home_tilde(f"board {board} card {tid} status={status}{extra.get(tid, '')} "
                                                  f"title={title}\n"
                                                  f"outcomes: {outcomes}\nerrors: {errs}")[:1500],
                            "kanban": {"board": board, "cards": [tid]},
                            # card ids are global and a card's runs sit on several hosts' boards (its home, the
                            # gateway that ran it, a replica): host and board stay out, so it is filed once
                            "fp": fp("kanban", "card", tid)})
                continue
            grp.sort(key=lambda r: r[0])
            tids = [r[0] for r in grp]
            stem, ek = key
            n = sum(r[1] for r in grp)
            ended = max(r[3] or 0 for r in grp)
            outcomes = ",".join(r[4] for r in grp)
            statuses = ",".join(sorted({str(r[8]) for r in grp}))
            out.append({"kind": "kanban", "component": "kanban", "at": float(ended or now),
                        "symptom": f"kanban cards {tids[0]}+{len(tids) - 1} on {host}/{board} failed {n}x "
                                   f"({len(tids)} siblings '{stem[:60]} #N'): same error",
                        "details": home_tilde(f"board {board} cards {', '.join(tids)} status={statuses} "
                                              f"title={stem} #N\noutcomes: {outcomes}\n"
                                              f"errors: {grp[0][5]}")[:1500],
                        "kanban": {"board": board, "cards": tids},
                        # one fingerprint per batch+error, so siblings failing in a later pass (or the same
                        # batch seen from another host's board) dedupe onto it
                        "fp": fp("kanban", "batch", stem, ek)})
    return out


_TITLE_NUM_RE = re.compile(r"\s*#\d+\s*$")


def _err_key(errs: Optional[str]) -> str:
    """The distinct run errors of a card with ids, numbers and pids masked, so sibling cards compare equal."""
    parts = {re.sub(r"\bt_[0-9a-zA-Z]+|\d+", "#", p.strip()) for p in (errs or "").split(" | ")}
    return " | ".join(sorted(p for p in parts if p))


def _hold_head(err: Optional[str]) -> str:
    """The card-independent head of a run error (what precedes "Worker's last output"), normalized."""
    head = re.split(r"\s*Worker's last output\b", str(err or ""), maxsplit=1)[0][:200]
    return _norm_msg(head) or "unknown"


def _systemic_holds(cur: dict, board: str, db: Path, now: float, host: str) -> List[dict]:
    """The dispatcher's systemic breaker (3+ same-fingerprint crashes in one tick) holds each card in triage with a
    `gave_up` event whose payload has `sticky: true`; every card crashed only once, so the >= 2 failed-runs rule
    never sees it. One signal per (board, normalized error head) per WORKER_STORM_S, by event time. Event ids are
    the cursor (cur["kanban_ev"][board]); a first sight looks back only HOLD_BACKFILL_S (24 h): an older hold on a
    board seen for the first time was handled long ago (kanban-754a3e3cf1 filed a 2-day-old hold whose cards the
    operator had archived and rerun clean). The held cards ride in ``kanban_hold`` (not ``kanban``: they are no
    per-card trigger) so self_heal.kanban_trigger_closed can drop a stale hold whose cards are all closed."""
    evc = cur.setdefault("kanban_ev", {})
    filed = cur.setdefault("kanban_hold", {})
    try:
        c = _ro(db)
        try:
            last = evc.get(board)
            top = c.execute("select coalesce(max(id),0) from task_events").fetchone()[0]
            if last is None:
                rows = c.execute("select id, task_id, payload, created_at from task_events where kind='gave_up' "
                                 "and created_at >= ? order by id", (int(now - HOLD_BACKFILL_S),)).fetchall()
            else:
                rows = c.execute("select id, task_id, payload, created_at from task_events where kind='gave_up' "
                                 "and id > ? order by id", (int(last),)).fetchall()
        finally:
            c.close()
    except Exception:
        return []  # an old board without task_events: nothing to read
    evc[board] = top
    clusters: Dict[str, dict] = {}
    out = []
    for _id, tid, payload, at in rows:
        try:
            p = json.loads(payload or "{}")
        except Exception:
            continue
        if not isinstance(p, dict) or p.get("sticky") is not True:
            continue
        head = _hold_head(p.get("error"))
        k = f"{board}\x1f{head}"
        at = float(at or now)
        cl = clusters.get(k)
        if cl is not None and at - cl["at0"] < WORKER_STORM_S:
            cl["tids"].append(tid)
            cl["at"] = at
            continue
        if float(filed.get(k) or 0) > at - WORKER_STORM_S:
            continue  # filed for this window by an earlier pass
        filed[k] = at
        clusters[k] = cl = {"at0": at, "at": at, "head": head, "tids": [tid], "err": str(p.get("error") or "")}
        out.append(cl)
    for k in [k for k, v in filed.items() if float(v or 0) < now - BACKFILL_S]:
        filed.pop(k, None)
    sigs = []
    for cl in out:
        tids = list(dict.fromkeys(cl["tids"]))
        sigs.append({"kind": "kanban", "component": "kanban", "at": cl["at"],
                     "symptom": f"systemic kanban crash on {host or 'this host'}: dispatcher held {len(tids)} "
                                f"card(s) in triage",
                     "details": _scrub(f"The dispatcher's systemic breaker (3+ same-fingerprint worker crashes in one "
                                       f"tick) held these cards on {host}/{board} with a sticky gave_up: "
                                       f"{', '.join(tids)}\nerror: {cl['err']}")[:1500],
                     "kanban_hold": {"board": board, "cards": tids, "at0": cl["at0"]},
                     "fp": fp("kanban", "systemic-hold", cl["head"])})
    return sigs


def _signal_storm(cur: dict, prof: str, r: dict, at: float, host: str) -> Optional[dict]:
    """Count one ``gateway.exit_signal`` / ``gateway.start_refused``; return a signal only for the
    SIGNAL_STORM_N-th within SIGNAL_STORM_S."""
    recent = [t for t in cur.setdefault("gw_signals", {}).get(prof, []) if t > at - SIGNAL_STORM_S] + [at]
    if len(recent) < SIGNAL_STORM_N:
        cur["gw_signals"][prof] = recent
        return None
    cur["gw_signals"].pop(prof, None)  # one card per storm; the fp dedupes repeats anyway
    last = r.get("signal") or (f"refused start: {r.get('reason')}" if r.get("reason") else "UNKNOWN")
    return {"kind": "gateway", "component": "gateway", "at": at, "profile": prof,
            "symptom": f"gateway ({prof}) on {host} restart storm: {len(recent)} stop signals / refused starts in "
                       f"{SIGNAL_STORM_S // 60} min (last {last})",
            "details": home_tilde(json.dumps({k: v for k, v in r.items() if k != "argv"}))[:1500],
            "fp": fp("gateway", host, prof, "gateway.exit_signal", "storm")}


# A supervised start refused by the SAME live owner pid again and again is not a copy still draining (that one
# leaves within its drain budget): the owner holds the home and the supervisor loops forever (gateway-e2cd786685,
# a client-spawned gateway beside the mini's KeepAlive job). The core now asks a manual owner to drain; if one
# owner is still refusing WEDGE_N+ supervised starts WEDGE_S after its first refusal (no gap over WEDGE_S), that
# handback failed or the owner is not draining: file it as its own defect (own fingerprint, never folded into the
# open storm card as a comment). Launchd retries every ~10 s, so a real wedge reaches this in ~10 min.
WEDGE_N, WEDGE_S = 3, 600


def _wedged_owner(cur: dict, prof: str, r: dict, at: float, host: str) -> Optional[dict]:
    owner = r.get("owner_pid")
    if owner is None:
        return None
    seen = cur.setdefault("gw_wedge", {})
    for key in [k for k, v in seen.items() if not isinstance(v, list) or len(v) != 3 or at - v[1] > WEDGE_S]:
        seen.pop(key, None)  # owners that stopped refusing; keeps the cursor small
    key = f"{prof}:{owner}"
    first, _last, count = seen.get(key) or (at, at, 0)
    count += 1
    if count < WEDGE_N or at - first < WEDGE_S:
        seen[key] = [first, at, count]
        return None
    seen.pop(key, None)  # one signal per wedge; the fingerprint dedupes a later one
    handback = r.get("handback") or "none"
    return {"kind": "gateway", "component": "gateway", "at": at, "profile": prof,
            "symptom": f"gateway ({prof}) on {host} supervisor wedged behind a live owner: {count} supervised "
                       f"starts refused by owner_pid={owner} over {int(at - first) // 60} min (handback {handback})",
            "details": home_tilde(json.dumps({k: v for k, v in r.items() if k != "argv"}))[:1500],
            "fp": fp("gateway", host, prof, "gateway.start_refused", "wedged-owner")}


def _reason_class(reason: str) -> str:
    """A gateway exit_reason with its volatile parts (numbers, paths) removed, so one cause with the same text
    keeps one fingerprint across pids and ports."""
    s = re.sub(r"(/[^\s'\"]+)+", "<path>", reason.lower())
    return re.sub(r"\d+", "#", s).strip()[:80]


def collect_gateway(home: Path, cur: dict, now: float, host: str) -> List[dict]:
    out = []
    for prof, h in homes(home):
        for ln in read_new(h / "logs" / "gateway-exit-diag.log", cur, f"gateway:{prof}", now):
            try:
                r = json.loads(ln)
            except Exception:
                continue
            tag = r.get("tag")
            if tag not in GATEWAY_TAGS:
                continue
            at = _iso_ts(r.get("ts"))
            if at < now - BACKFILL_S:
                continue
            if tag == "gateway.start_refused" and r.get("owner_alive") is False:
                out.append({"kind": "gateway", "component": "gateway", "at": at, "profile": prof,
                            "symptom": f"gateway ({prof}) on {host} start refused by a gateway that is not "
                                       f"running: {r.get('reason')} owner_pid={r.get('owner_pid')}",
                            "details": home_tilde(json.dumps({k: v for k, v in r.items() if k != "argv"}))[:1500],
                            "fp": fp("gateway", host, prof, tag, str(r.get("reason") or ""))})
                continue
            if tag == "gateway.start_refused" and r.get("owner_alive") is True and r.get("external_supervisor"):
                # The service manager restarted into a gateway still draining (its main pid ended first):
                # the restart-storm defect itself, so it goes to that lane at once and, while its card is open,
                # lands there as a comment instead of a new card (gateway-cc28b19bca).
                out.append({"kind": "gateway", "component": "gateway", "at": at, "profile": prof,
                            "symptom": f"gateway ({prof}) on {host} supervisor restarted into a live gateway: start "
                                       f"refused by owner_pid={r.get('owner_pid')} ({r.get('reason')})",
                            "details": home_tilde(json.dumps({k: v for k, v in r.items() if k != "argv"}))[:1500],
                            "fp": fp("gateway", host, prof, "gateway.exit_signal", "storm"),
                            "comment_open_card": True})
                if (sig := _wedged_owner(cur, prof, r, at, host)) is not None:
                    out.append(sig)
                continue
            if tag == "gateway.launchd_budget_missing":
                reason = str(r.get("reason") or "unknown")
                out.append({"kind": "gateway", "component": "gateway", "at": at, "profile": prof,
                            "symptom": f"gateway ({prof}) on {host} cannot read its launchd stop budget ({reason}, "
                                       f"label {r.get('label') or 'unset'}): assumed "
                                       f"{r.get('assumed_exit_timeout_s')}s",
                            "details": home_tilde(json.dumps({k: v for k, v in r.items() if k != "argv"}))[:1500],
                            "fp": fp("gateway", host, prof, tag, reason)})
                continue
            if tag in ("gateway.exit_signal", "gateway.start_refused"):
                if (sig := _signal_storm(cur, prof, r, at, host)) is not None:
                    out.append(sig)
                continue
            why = r.get("exc_type") or ("suspected OOM" if r.get("suspected_oom") else "") or tag.split(".")[-1]
            fp_key = r.get("exc_type") or ""
            cause = str(r.get("cause") or "") if tag == "gateway.exit_nonzero" else ""
            if cause == "unrecorded":
                # The exit path returned False without note_exit_cause(): that missing note is the defect.
                why, fp_key = "exit path missing a cause note (cause=unrecorded)", "unrecorded"
            elif cause:
                # gateway-3cf2256311: each cause (and reason class) is its own defect, never a "recurrence" of
                # another cause's fixed crash. Records without a cause (old core) keep the old fingerprint.
                reason = str(r.get("exit_reason") or "")
                why = f"cause={cause}" + (f": {reason[:200]}" if reason else "")
                fp_key = f"{cause}:{_reason_class(reason)}"
            out.append({"kind": "gateway", "component": "gateway", "at": at, "profile": prof,
                        "symptom": f"gateway ({prof}) on {host} died uncleanly: {tag} {why}",
                        "details": home_tilde(json.dumps({k: v for k, v in r.items() if k != "argv"}))[:1500],
                        "fp": fp("gateway", host, prof, tag, fp_key)})
    return out


HANDOFF_GRACE_S = 15 * 60  # a nudge waits this long for its reply_nudge_outcome before it files anyway
# Every reply_nudge carrying a nudge_id ends with one delivery and one outcome record (coach/__init__.py writes them
# while the backend lives). A nudge still open this long was never checked again (the backend exited or reloaded):
# collect_coach writes what is missing. A provably dead turn (_turn_lost) is closed from HANDOFF_GRACE_S on.
NUDGE_OPEN_S = 3 * 3600
NUDGE_DELIVERY = ("reply_nudge_delivered", "reply_nudge_undelivered", "reply_nudge_abandoned")
NUDGE_OUTCOME = ("reply_nudge_outcome", "nudge_outcome_lost", "nudge_outcome_subagent", "nudge_outcome_untracked",
                 "nudge_outcome_missing", "nudge_outcome_unconfirmed", "nudge_outcome_unjudged",
                 "nudge_outcome_peer_mail")
# report_only outcome verdicts that may file (reply_check.STRONG_REPORT_ONLY_SRC; a test pins the match).
STRONG_REPORT_ONLY_SRC = ("confirm", "closed_owner", "unverified_owner")
# reply_check rules whose nudges get a reply_nudge_outcome (same as reply_check.RULES; a test pins the match).
OUTCOME_RULES = ("handoff", "confirm", "unverified", "unwatched", "report_only", "status_only", "denied_ask",
                 "credit_ask", "laptop_job", "skipped_live", "merge_forecast", "pr_state_claim", "future_clock",
                 "claimed_mutation", "restart_scope_claim", "deploy_claim", "setting_claim", "quota_claim",
                 "hold_lift_forecast")
# The backend identity core.Store.log stamps on each reply_nudge (agent-a8d0c8c1ed); see backend_gone.
BACKEND_KEYS = ("pid", "host", "proc_start")
NUDGE_WHAT = {"handoff": "agent handed the user a step it could do itself"}


# agent-689886b70b: a nudged "Still unresolved: X" came back as "Remaining prerequisites: X" and counted as a new item.
# A leading label of up to 4 words ending in ":" (markdown emphasis allowed) is not the item; a longer lead-in is.
_ITEM_LABEL_RE = re.compile(r"^[\s*_#>`-]*(?:[^\W\d_][\w'’-]*\s+){0,3}[^\W\d_][\w'’-]*\s*[*_`]*\s*:[\s*_`]*")


def item_key(evidence: str) -> str:
    """The item a verdict names: a hash of its first 80 lowercase alphanumeric chars, so re-spacing, punctuation and
    case don't make a new item, but a different line does (agent-e5b6dcf428). A short leading label ("Still
    unresolved:", "Open:") is dropped first, so relabelling the same line doesn't either (agent-689886b70b)."""
    text = str(evidence or "")
    rest = _ITEM_LABEL_RE.sub("", text, count=1)
    if re.search(r"[A-Za-z0-9]", rest):
        text = rest
    return h10(re.sub(r"[^a-z0-9]", "", text.lower())[:80])


# agent-61b50f34ae: a judge quotes ~20 words of the reply and the revision rewords the paragraph, so an exact item_key
# called a paraphrase of the nudged item "a different problem". Same item = same key, or both verdicts' paragraphs
# name a common card / PR / commit id (reply_check.evidence_ids, logged as item_ids), or their content words overlap
# by at least half of the shorter one's.
_SAME_ID_RE = re.compile(r"\bt_[0-9a-f]{8,}\b|(?<![\w&])#\d{2,6}\b|\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")
_SAME_STOP = frozenset("the and for that this with from was were are has have had not but its it's into onto when "
                       "then than you your our all any one still yet now just also only can will would should".split())
SAME_ITEM_OVERLAP = 0.5


def _item_words(text: str) -> set:
    return {w[:6] for w in re.findall(r"[a-z0-9]{3,}", str(text or "").lower()) if w not in _SAME_STOP}


def same_item(a: str, b: str, a_ids=None, b_ids=None) -> bool:
    if item_key(a) == item_key(b):
        return True

    def ids(text, extra):
        out = set()
        for v in list(_SAME_ID_RE.findall(str(text or ""))) + [str(x) for x in (extra or [])]:
            out.add(v if v.startswith(("t_", "#")) else v[:7])
        return out
    if ids(a, a_ids) & ids(b, b_ids):
        return True
    wa, wb = _item_words(a), _item_words(b)
    return bool(wa and wb) and len(wa & wb) / min(len(wa), len(wb)) >= SAME_ITEM_OVERLAP


def _handoff_signal(r: dict, why: str) -> dict:
    """`r` is the nudge record. A failed outcome adds `outcome_evidence` (what the re-check failed the revised reply
    on): that item names and keys the defect, since one long session can fail on several unrelated items and the
    revision may have fixed the nudged one (agent-e5b6dcf428: 3 different items filed under one session-wide id, each
    read as "the fix didn't hold"). No-outcome filings keep the session-wide id."""
    ev = str(r.get("evidence") or "")
    rule = r.get("rule") or "handoff"
    what = NUDGE_WHAT.get(rule) or (f"coach {rule} nudge got no outcome (no revised reply)" if r.get("no_outcome")
                                    else f"agent's revised reply still failed the coach {rule} check")
    reply = str(r.get("reply") or "")
    oev = str(r.get("outcome_evidence") or "")
    key = None
    if "outcome_evidence" in r:
        item = oev or ev
        key = item_key(item)
        other = bool(oev) and not same_item(oev, ev, r.get("outcome_item_ids"), r.get("item_ids"))
        symptom = (f"{what} (revised reply left a different problem): {item[:120]}" if other
                   else f"{what}: {item[:120]}")
        details = (f"coach reply_check {rule} outcome failed on: {item}; {why}"
                   + (f" (nudged on: {ev})" if other else f"; nudge (p={r.get('p')}): {ev}"))
        if r.get("outcome_status"):  # agent-614ed52ae7: the outcome's own words, whatever its resolved value
            details += f"; outcome said: {r['outcome_status']}"
    else:
        symptom = f"{what}: {ev[:120]}"
        details = f"coach reply_check {rule} nudge (p={r.get('p')}): {ev}; {why}"
    return {"kind": "coach", "component": "agent", "at": float(r.get("ts") or 0),
            "session_id": r.get("session_id") or "",
            "symptom": symptom,
            "details": (details + (f"; revised reply: {reply}" if reply else ""))[:1500],
            "fp": (fp("agent", rule, r.get("session_id") or "", key) if key is not None
                   else fp("agent", rule, r.get("session_id") or "")),
            **({"recheck": {**r["recheck"], "fingerprint": fp("agent", rule, r.get("session_id") or "", key)}}
               if key is not None and rule == "pr_state_claim" and isinstance(r.get("recheck"), dict) else {})}


def unjudged_outcome(o: dict) -> str:
    """agent-614ed52ae7: a reply_nudge_outcome nobody scored (resolved=None and not a screen-only `unconfirmed`
    verdict): the re-check judge gave no verdict, or the check raised. Returns its class for the fingerprint
    ("no_verdict" | "error" | "check_failed"), "" for a judged or unconfirmed outcome. It is a coach-health defect
    (unjudged_signal), never filed under the agent whose revision went unread.
    coach-1b2ea7d9a7: "judge_unavailable" (the re-check's model call raised, e.g. quota out: `judge_error` or evidence
    "judge unavailable: ...") is never filed, like reply_skipped; a typed crash ("outcome check failed: <Type> at ...")
    is "check_failed:<Type>", its own fingerprint; a legacy bare "outcome check failed" stays "check_failed"."""
    if o.get("resolved") is not None or o.get("unconfirmed") or unconfirmed_outcome(o):
        return ""
    ev = str(o.get("evidence") or "").lower()
    if o.get("judge_error") or ev.startswith("judge unavailable"):
        return "judge_unavailable"
    if ev.startswith("outcome check error"):
        return "error"
    if ev.startswith("outcome check failed"):
        m = re.match(r"outcome check failed: (\w+)", str(o.get("evidence") or ""))
        typ = str(o.get("error") or (m.group(1) if m else ""))
        return f"check_failed:{typ}" if typ else "check_failed"
    return "no_verdict"


def unjudged_signal(n: dict, r: dict, cls: str, at: float) -> dict:
    """One coach defect per rule and unjudged class (repeats across sessions collapse onto it)."""
    rule = str(r.get("rule") or n.get("rule") or "?")
    reason = str(r.get("evidence") or cls)
    return {"kind": "coach", "component": "coach", "at": at, "session_id": n.get("session_id") or "",
            "symptom": f"coach {rule} nudge re-check gave no verdict: {reason[:120]}",
            "details": (f"coach reply_check {rule} nudge {n.get('nudge_id') or '?'} (p={n.get('p')}) in session "
                        f"{n.get('session_id') or '?'} got a reply_nudge_outcome with resolved=None, p={r.get('p')}, "
                        f"judged={r.get('judged')}: {reason}. Nobody scored the revised reply, so it is not filed "
                        f"under the agent; fix the re-check (reply_check.nudge_outcome / coach __init__ "
                        f"_nudge_outcome). Nudged on: {str(n.get('evidence') or '')[:300]}"
                        + (f"; revised reply: {r.get('reply')}" if r.get("reply") else ""))[:1500],
            "fp": fp("coach", "outcome_unjudged", rule, cls),
            "comment_open_card": True}


def resume_lost_outcome(o: dict) -> bool:
    """agent-521fd3b5d4: a failing report_only reply_nudge_outcome judged on a turn core resumed after a backend cut
    (update pause, crash) while the coach rebuilt none of the cut turn's tool calls (`resumed_turn` true, `rehydrated`
    0). The judge saw an empty log, so an unnamed owner ("the review card") read as dropped work: the coach's defect,
    not the agent's."""
    return ((o.get("rule") or "") == "report_only" and o.get("resolved") is False and bool(o.get("resumed_turn"))
            and not int(o.get("rehydrated") or 0))


def resume_lost_signal(n: dict, r: dict, at: float) -> dict:
    """One coach defect for every such outcome (repeats across sessions comment on the open card)."""
    return {"kind": "coach", "component": "coach", "at": at, "session_id": n.get("session_id") or "",
            "symptom": "coach judged a resumed turn with no rebuilt tool log (report_only, rehydrated=0)",
            "details": (f"coach reply_check report_only nudge {n.get('nudge_id') or '?'} in session "
                        f"{n.get('session_id') or '?'}: its reply_nudge_outcome failed (p={r.get('p')}) on a turn "
                        f"core resumed after a backend cut, and AgentCoach._rehydrate_resumed_turn rebuilt 0 tool-log "
                        f"lines from state.db, so the judge saw none of the calls made before the cut. Not filed under "
                        f"the agent; check agent_rules.resumed_turn_calls against this session's state.db rows (and the "
                        f"`turn_log_rehydrated` log lines). Outcome evidence: {str(r.get('evidence') or '')[:300]}; "
                        f"nudged on: {str(n.get('evidence') or '')[:300]}")[:1500],
            "fp": fp("coach", "outcome_resume_lost", "report_only"),
            "comment_open_card": True}


def unconfirmed_outcome(o: dict) -> bool:
    """A report_only reply_nudge_outcome whose failing verdict came from the screen alone (agent-e5b6dcf428): the
    second opinion was due but unavailable (`unconfirmed`), the record names a screen source, or it is an older
    plugin's record with no `src` and a judged p below 1.0 (deterministic owner hits log 1.0). The screen alone agreed
    with the strong model on only 57% of its hits, and all 9 such MacBook outcomes in a week were false defects, so
    these are logged as nudge_outcome_unconfirmed and never filed."""
    if (o.get("rule") or "") != "report_only" or o.get("resolved") is True:
        return False
    if o.get("unconfirmed"):
        return True
    src = o.get("src")
    if src:
        return src not in STRONG_REPORT_ONLY_SRC
    p = o.get("p")
    return o.get("resolved") is False and isinstance(p, (int, float)) and p < 1.0


def _outcome_matches(n: dict, o: dict) -> bool:
    """The reply_nudge_outcome `o` judges the revision of nudge `n`: same session and rule, same draft when both carry
    one. When both carry a nudge_id the id decides, with no time limit (agent-98f77b1ca9: a report_only fix that ran
    15+ min logged its outcome after the window); only id-less records fall back to the grace window."""
    if (o.get("session_id") or "") != (n.get("session_id") or ""):
        return False
    if (o.get("rule") or "handoff") != (n.get("rule") or "handoff"):
        return False
    if n.get("nudge_id") and o.get("nudge_id"):
        return n["nudge_id"] == o["nudge_id"]
    if n.get("draft_id") and o.get("draft_id") and n["draft_id"] != o["draft_id"]:
        return False
    dt = float(o.get("ts") or 0) - float(n.get("ts") or 0)
    return -5 <= dt <= HANDOFF_GRACE_S


def _squash(s: str) -> str:
    return " ".join(str(s or "").split())


def unsent_reply(home: Path, session_id: str, reply: str) -> bool:
    """True when a nudge's revised reply provably never became an assistant row of its session: the session has
    rows in some state.db and none of its assistant rows starts with the reply. A live turn's revision is always
    persisted (78 of 78 judged outcomes on the hub, 2026-10-31); a detached fork's (background review, side question
    sharing the parent's session_id, self-heal agent-77325213e1) never is, so its "failed revision" is a coach bug,
    not an agent defect. Short or redacted reply, no state.db or no rows for the session = False (file as before)."""
    head = _squash(reply)[:80]
    if len(head) < 20 or not session_id or any(m in head.lower() for m in ("[redacted", "***", "«redacted")):
        return False  # too little or redacted text can't be compared with the stored row
    seen_session = False
    for _prof, h in homes(home):
        db = h / "state.db"
        if not db.is_file():
            continue
        try:
            c = _ro(db)
            try:
                rows = c.execute("select role, content from messages where session_id = ?",
                                 (session_id,)).fetchall()
            finally:
                c.close()
        except sqlite3.Error:
            return False  # unreadable: can't prove it was unsent
        if rows:
            seen_session = True
        if any(role == "assistant" and _squash(content).startswith(head) for role, content in rows):
            return False
    return seen_session


def _unsent_draft_signal(r: dict, why: str) -> dict:
    rule = r.get("rule") or "handoff"
    ev = str(r.get("evidence") or "")
    return {"kind": "coach", "component": "coach", "at": float(r.get("ts") or 0),
            "session_id": r.get("session_id") or "",
            "symptom": f"coach {rule} check judged a text that never reached the user (fork turn?): {ev[:100]}",
            "details": (f"coach reply_check {rule} nudge (p={r.get('p')}) on draft {r.get('draft_id')}: its revised "
                        f"reply is in no assistant row of session {r.get('session_id')}, so a detached fork "
                        f"(background review, side question) sharing the session_id reached pre_verify. {why}"
                        + (f"; revised reply: {r.get('reply')}" if r.get("reply") else ""))[:1500],
            "fp": fp("coach", "judged_unsent_draft", rule)}


INTERRUPT_RE = re.compile(r"^\s*(?:Operation interrupted\b|An automated delivery was interrupted\b)")


def subagent_session(home: Path, n: dict) -> bool:
    """True when the nudged session is a delegate_task child: the nudge record says platform 'subagent', or some
    profile's state.db has sessions.source = 'subagent' for it. Its reply is a report to the parent agent, which owns
    the follow-up and is judged itself, so it is not a user-facing defect (self_heal.user_facing; agent-ee1b1162bc).
    Unreadable db / no row = False (file as before)."""
    if str(n.get("platform") or "").lower() == "subagent":
        return True
    sid = n.get("session_id") or ""
    if not sid:
        return False
    for _prof, h in homes(home):
        db = h / "state.db"
        if not db.is_file():
            continue
        try:
            c = _ro(db)
            try:
                row = c.execute("select source from sessions where id=?", (sid,)).fetchone()
            finally:
                c.close()
        except sqlite3.Error:
            continue
        if row:
            return str(row[0] or "").lower() == "subagent"
    return False


# agent-df378b15af: a hermes-mail peer turn's reply goes back to the requesting agent (reply_check.peer_mail_turn), so
# its report_only/status_only nudges are no user-facing defect either. The nudge record keeps the ask's first 40
# chars (`ask_head`, whitespace-collapsed), which carry the envelope's opening; other rules still file.
PEER_MAIL_HEAD = "[PEER MESSAGE from "
PEER_MAIL_EXEMPT_RULES = ("report_only", "status_only")  # = reply_check.SUBAGENT_EXEMPT_RULES (a test pins it)


def peer_mail_nudge(n: dict) -> bool:
    return (str(n.get("rule") or "") in PEER_MAIL_EXEMPT_RULES
            and str(n.get("ask_head") or "").lstrip().startswith(PEER_MAIL_HEAD))


# Core's failed-turn boundary rows (agent/turn_failure_copy.py): the Hermes-authored assistant row closing a turn that
# died with no reply, typed messages.display_kind='failed_turn' (older rows untyped: exact text, as core's own
# untyped_failed_turn_display_kind reads them). agent-c46bf512ae: a nudged turn died on one and filed as ignored.
FAILED_TURN_KIND = "failed_turn"
FAILED_TURN_NOTICES = frozenset({
    "Your request was not processed. Send it again if you still want me to carry it out.",
    "This turn did not complete. Some actions may already have run; verify their effects before resending.",
    "Hermes restarted before this turn finished. It continues automatically once the backend is back; "
    "send it again only if nothing happens within a few minutes.",
    "An automated delivery was interrupted and was not run again. Some actions may already have run; "
    "verify their effects.",
})


_core_mod = None
_resume_prefix_cache: List[str] = []


def _core():
    global _core_mod
    if _core_mod is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("_coach_core_signals", SELF_DIR / "core.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _core_mod = mod
    return _core_mod


def proc_start(pid) -> Optional[float]:
    """core.proc_start: the same clock the backend stamps on its reply_nudge rows."""
    return _core().proc_start(pid)


def _resume_prefix() -> str:
    """Core's resume note prefix (crash recovery or update pause), owned by self_heal.RESUME_NOTE_PREFIX."""
    if not _resume_prefix_cache:
        _resume_prefix_cache.append(_self_heal().RESUME_NOTE_PREFIX)
    return _resume_prefix_cache[0]


def backend_gone(n: dict) -> bool:
    """agent-a8d0c8c1ed: the backend that logged nudge `n` no longer runs, so its in-memory open nudge (and the
    outcome it would log) is gone for good. Judged only for a nudge stamped on this host with a pid: the pid has no
    process, or the process under it is not the one that logged the nudge (start time differs from the stamp, or,
    with no stamp, it started after the nudge). Unknown = False (files as before)."""
    pid = n.get("pid")
    if not pid or not n.get("host") or n.get("host") != short_host():
        return False
    st = proc_start(pid)
    if st is None:
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return True
        except (OSError, ValueError, TypeError):
            return False
        return False  # alive but its start time is unreadable: can't tell
    ref = n.get("proc_start")
    if ref:
        return abs(st - float(ref)) > 5
    return st > float(n.get("ts") or 0) + 5


def _nudge_lost(home: Path, n: dict) -> Optional[str]:
    return _turn_lost(home, n) or ("backend_restarted" if backend_gone(n) else None)


def _turn_lost(home: Path, n: dict) -> Optional[str]:
    """Why the nudged turn died, or None. The nudged turn is the transcript after the nudge up to the next user row (a
    later turn's reply is not the nudged turn's outcome). It is lost when it ends on an interruption marker
    ("interrupted") or on core's failed-turn boundary row ("failed_turn") with no final assistant reply after it (the
    turn was killed, so no reply_nudge_outcome can be logged), or when the next user row is core's resume note
    ("resumed_after_restart": the backend stopped or paused for an update before the nudged turn's final reply, so
    the open nudge died with it even though the resumed turn went on; agent-a8d0c8c1ed). Any doubt (session not
    found, unreadable db) is None: the nudge files as before (fail-open)."""
    sid, ts = n.get("session_id") or "", float(n.get("ts") or 0)
    if not sid:
        return None
    for _prof, h in homes(home):
        db = h / "state.db"
        if not db.is_file():
            continue
        try:
            c = _ro(db)
            try:
                cols = {r[1] for r in c.execute("pragma table_info(messages)")}
                kind = "display_kind" if "display_kind" in cols else "null"
                rows = c.execute(f"select role, content, tool_calls, {kind} from messages where session_id=? "
                                 "and role in ('user','assistant') and timestamp>=? and (active=1 or compacted=1) "
                                 "order by timestamp, id", (sid, ts)).fetchall()
            finally:
                c.close()
        except sqlite3.Error:
            continue
        lost = seen = None
        for role, content, tool_calls, display_kind in rows:
            if role == "user":
                if lost is not False and _resume_prefix() in str(content or ""):
                    return "resumed_after_restart"  # no final reply yet, then core resumed the chat
                if seen:
                    break  # the next turn began: only the nudged turn decides
                continue
            seen = True
            text = str(content or "")
            if INTERRUPT_RE.search(text):
                lost = "interrupted"
            elif display_kind == FAILED_TURN_KIND or text.strip() in FAILED_TURN_NOTICES:
                lost = "failed_turn"
            elif text.strip() and not (tool_calls or "").strip("[] "):
                lost = False  # a final reply after the interrupt: the turn went on
        if lost is not None:
            return lost or None
    return None


def _coach_log(home: Path, rec: dict) -> None:
    try:
        with (home / "coach" / "log.jsonl").open("a") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


# One reply_check rule holding replies whose user turn opens with the same text, in several chats: the rule is firing
# on a fixed prompt (automation text), not on what users ask (agent-21185525f4: 5 of the hub's 8 status_only holds
# opened with "[Kanban close-out]", in 4 chats, and nothing noticed). Filed once per (rule, opening); later hits ride
# comment_open_card onto the open card instead of filing again.
TEMPLATE_HOLD_N = 3
TEMPLATE_HOLD_CHATS = 2
TEMPLATE_HOLD_S = 7 * 86400
TEMPLATE_HEAD = 40
_ASKED_RE = re.compile(r'^asked "(.*?)"; ')
# Rules that judge Hermes-written notices on purpose (report_only reads Kanban notices and session relays with
# reply_check.NOTICE_CONTEXT, 58f6f810): a notice opening there is the rule working, not firing on a template
# (agent-efb7407bb5). status_only skips notices (83e86f83), so a notice opening there is still a real bug.
NOTICE_JUDGING_RULES = {"report_only"}
# Rules whose check never reads the user turn (reply_check.REPLY_ONLY_RULES): a shared opening cannot make them misfire,
# and close-out turns are where real PR forecasts cluster (agent-372c9408b8). Static copy for a broken reply_check;
# tests keep it equal to the live set.
_REPLY_ONLY_FALLBACK = frozenset({"denied_ask", "credit_ask", "laptop_job", "skipped_live", "merge_forecast",
                                  "pr_state_claim", "future_clock", "claimed_mutation", "restart_scope_claim",
                                  "deploy_claim", "setting_claim", "quota_claim", "hold_lift_forecast"})
_RELAY_HEAD = "[message from another hermes session"
_rc_mod = None


def _reply_check():
    global _rc_mod
    if _rc_mod is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("_coach_reply_check_signals", SELF_DIR / "reply_check.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _rc_mod = mod
    return _rc_mod


def _reply_only_rules() -> frozenset:
    try:
        return frozenset(_reply_check().REPLY_ONLY_RULES)
    except Exception:  # noqa: BLE001 - a broken sibling must not stop the collector
        return _REPLY_ONLY_FALLBACK


def _notice_head(head: str) -> bool:
    """A Hermes-written opening (notice envelope, worker prompt or session relay), judged on the 40-char head."""
    if head.lower().startswith(_RELAY_HEAD):
        return True
    try:
        return bool(_reply_check().automation_prompt(head))
    except Exception:  # noqa: BLE001 - a broken sibling must not stop the collector
        return False


def _prompt_id(r: dict, sid: str, at: float) -> str:
    """Which prompt a hold judged: the row's ask_fp (hash of the whole ask). Older rows: (chat, ask length), or
    the hold itself when even ask_len is missing. One notice fanned out to N chats shares one ask_fp."""
    if r.get("ask_fp"):
        return str(r["ask_fp"])
    if r.get("ask_len") is not None:
        return f"{sid}:{r['ask_len']}"
    return f"{sid}:{at}"


def _preamble_head(head: str) -> bool:
    """A head that is core's resume preamble ("[System note: Your previous turn was int…"), not the request behind it:
    rows logged before reply_check.strip_preamble (agent-6b76c58161). Unrelated asks share it, so it never groups.
    A notice that opens with a note (core's jobs-stopped receipt) is a real template and still groups."""
    return head.startswith("[System note:") and not _notice_head(head)


def _ask_head(r: dict) -> str:
    """The first TEMPLATE_HEAD chars of the held turn's user text: the row's ask_head, else (rows from an older
    plugin) the status_only evidence quote. '' when unknown or when it is only a resume preamble."""
    head = r.get("ask_head")
    if not head:
        m = _ASKED_RE.match(str(r.get("evidence") or ""))
        head = m.group(1) if m else ""
    head = " ".join(str(head).split())[:TEMPLATE_HEAD]
    return "" if _preamble_head(head) else head


def _template_hold_exempt(rule: str, head: str, reply_only: Optional[frozenset] = None) -> Optional[str]:
    """Why template_holds does not file (rule, head) on this code, or None when it would. retry_deferred re-asks this
    through recheck_exempts before filing a deferred row, so a classifier fix landed meanwhile withdraws it."""
    if rule in (_reply_only_rules() if reply_only is None else reply_only):
        return f"rule {rule} never reads the user turn"
    if rule in NOTICE_JUDGING_RULES and _notice_head(head):
        return f"rule {rule} judges notices and the opening is a notice"
    return None


def template_recheck(rule: str, head: str) -> dict:
    return {"kind": "template_hold", "rule": rule, "head": head}


def cron_recheck(detail: str, failure_kind: Optional[str] = None) -> dict:
    """The input collect_cron judged a counted cron failure on (its last_failure detail and kind)."""
    return {"kind": "cron_failure", "detail": str(detail or "")[:500], "failure_kind": failure_kind or None}


def _cron_failure_exempt(r: dict) -> Optional[str]:
    """Why collect_cron would not count this failure now: the same cron_lifecycle_interrupt test it applies, on the same
    record (a typed kind decides alone). cron-4fc984eb0b: rows queued before 3d196a72 counted restart cuts."""
    lf = {"kind": r.get("failure_kind")} if r.get("failure_kind") else {}
    if cron_lifecycle_interrupt(lf, str(r.get("detail") or "")):
        return "cron lifecycle interrupt (current classifier)"
    return None


ERROR_RECHECK_LINES = 128
ERROR_RECHECK_CHARS = 65536


def errors_recheck(r: dict, host: str = "", prof: str = "default", worker: bool = False) -> dict:
    """Retain bounded classifier input, never trust a clipped record to prove absence."""
    cont, remaining = [], ERROR_RECHECK_CHARS
    for line in r["cont"][:ERROR_RECHECK_LINES]:
        cont.append(line[:remaining])
        remaining -= len(cont[-1])
        if remaining == 0:
            break
    result = {"kind": "errors_record", "logger": r["logger"][:256], "msg": r["msg"][:8192],
              "cont": cont, "level": r["level"], "at": r["at"], "sid": r["sid"][:256],
              "host": host[:256], "profile": prof[:256], "worker": worker}
    result["truncated"] = (cont != r["cont"] or result["msg"] != r["msg"]
                           or result["logger"] != r["logger"] or result["sid"] != r["sid"]
                           or result["host"] != host or result["profile"] != prof)
    return result


def _errors_record_exempt(r: dict) -> Optional[str]:
    """Re-run the actual classifier; incomplete/malformed evidence cannot withdraw a defect."""
    import math
    try:
        if r.get("truncated", False) is not False or type(r.get("worker", False)) is not bool:
            return None
        for key, cap in (("logger", 256), ("msg", 8192), ("sid", 256), ("host", 256), ("profile", 256)):
            if not isinstance(r.get(key), str) or len(r[key]) > cap:
                return None
        if not r["logger"] or r.get("level") not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            return None
        if type(r.get("at")) not in (int, float) or not math.isfinite(r["at"]):
            return None
        cont = r.get("cont")
        if (not isinstance(cont, list) or len(cont) > ERROR_RECHECK_LINES
                or any(not isinstance(line, str) for line in cont)
                or sum(map(len, cont)) > ERROR_RECHECK_CHARS):
            return None
        if r.get("worker", False):
            found = parse_worker_crashes([f"[pid 1] {line}" for line in cont])
        else:
            found = _classify_error_records([r], host=r["host"], prof=r["profile"])
        return None if found else "error record no longer fires (current classifier)"
    except Exception:  # malformed/unknown evidence must fail open to filing
        return None


# Detector re-checks for deferred signals (t_01a1d5815b28b08b): a signal carries {"kind": <key>, ...} as "recheck";
# self_heal.retry_deferred calls recheck_exempts before filing and withdraws the row when the detector, on the code
# running now, would not fire. A new detector kind adds its collector's own skip predicate here.
RECHECKS: Dict[str, Callable[[dict], Optional[str]]] = {
    "errors_record": _errors_record_exempt,
    "template_hold": lambda r: _template_hold_exempt(str(r.get("rule") or ""), str(r.get("head") or "")),
    "cron_failure": _cron_failure_exempt,
    "held_wall": lambda r: (f"held wall: {str(r.get('line') or '')[-120:]} (a pin's designed short-wall hold)"
                            if held_wall(str(r.get("exc") or ""), str(r.get("line") or ""), float(r.get("at") or 0))
                            else None),
}


def recheck_exempts(recheck: dict) -> Optional[str]:
    """Why the detector named by recheck["kind"] would not fire now, or None (fires, or unknown kind: fail open)."""
    if recheck.get("kind") == "coach_outcome":
        return _outcome_recheck_module().exempts(recheck)
    fn = RECHECKS.get(str((recheck or {}).get("kind") or ""))
    return fn(recheck) if fn else None


_TEMPLATE_SYMPTOM_RE = re.compile(r'^coach (\S+) held \d+ replies whose user turn has the same opening text "(.*)" in \d+ '
                                  r'chats: ')


# collect_cron's counted-failure details: "job <id> (<name>, profile <prof>) failure_streak=... filed: ...\n
# script=...\n<detail>", optionally behind to_defect's "(seen Nx this pass)\n". The restart-cut-unrecovered alarm
# has another shape (and fingerprint), so it is never rebuilt.
_CRON_DETAILS_RE = re.compile(r"^(?:\(seen \d+x this pass\)\n)?job \S+ \(([^\n]*), profile (\S+)\) failure_streak=[^\n]*"
                              r" filed: [^\n]*\nscript=[^\n]*\n")


def _outcome_recheck_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location("_coach_outcome_recheck", SELF_DIR / "outcome_recheck.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def defect_recheck(d: dict) -> Optional[dict]:
    """The recheck of a self-heal defect: its own field, else (rows deferred before the field existed) one rebuilt from a
    template-hold symptom or cron failure details, trusted only when it reproduces the row's fingerprint. A row the lane
    filed under its canonical key (self_heal.canonicalize: fingerprint == canon_fingerprint) is checked against the
    collector's own `raw_fingerprint`; any other mismatch stays untrusted."""
    if d.get("raw_fingerprint") and d.get("fingerprint") and d.get("fingerprint") == d.get("canon_fingerprint"):
        d = {**d, "fingerprint": d["raw_fingerprint"]}
    if isinstance(d.get("recheck"), dict):
        if d["recheck"].get("kind") == "coach_outcome" and d["recheck"].get("fingerprint") != d.get("fingerprint"):
            return None
        return d["recheck"]
    if "coach pr_state_claim check:" in str(d.get("symptom") or ""):
        return _outcome_recheck_module().legacy(d, _handoff_signal, _ro)
    m = _TEMPLATE_SYMPTOM_RE.match(str(d.get("symptom") or ""))
    if m and fp("agent", "template-hold", m.group(1), m.group(2).lower()) == d.get("fingerprint"):
        return template_recheck(m.group(1), m.group(2))
    if d.get("component") == "cron" and d.get("kind") == "cron":
        details = str(d.get("details") or "")
        m = _CRON_DETAILS_RE.match(details)
        if m and fp("cron", d.get("host"), m.group(2), m.group(1)) == d.get("fingerprint"):
            return cron_recheck(details[m.end():])  # legacy rows carry no last_failure kind: prose fallback
    if d.get("kind") == "errors" and isinstance(d.get("at"), (int, float)):
        # a traceback row queued before held_wall existed: its last line is the raised exception (agent-13b91b3e1b)
        last = str(d.get("details") or "").rstrip("\n").rsplit("\n", 1)[-1]
        m = EXC_RE.match(last)
        if m and m.group(1).rsplit(".", 1)[-1] == HELD_WALL_EXC:
            return {"kind": "held_wall", "exc": m.group(1), "line": last, "at": d["at"]}
    return None


def template_holds(cur: dict, nudges: List[dict], now: float, host: str = "") -> List[dict]:
    """nudges: this pass's reply_nudge rows. Keeps a 7-day window in cur["coach_template"] across passes."""
    st = cur.get("coach_template") or {}
    evs = [e for e in st.get("ev") or [] if e.get("at", 0) > now - TEMPLATE_HOLD_S
           and not _preamble_head(str(e.get("head") or ""))]  # stored by passes before agent-6b76c58161
    filed = {k: v for k, v in (st.get("filed") or {}).items() if v > now - TEMPLATE_HOLD_S}
    for r in nudges:
        head = _ask_head(r)
        at = float(r.get("ts") or now)
        if len(head) < 12 or at <= now - TEMPLATE_HOLD_S:
            continue
        sid = r.get("session_id") or ""
        evs.append({"at": at, "rule": r.get("rule") or "", "head": head, "sid": sid,
                    "fp": _prompt_id(r, sid, at)})
    out = []
    new_keys = {(r.get("rule") or "", _ask_head(r).lower()) for r in nudges}
    groups: Dict[Tuple[str, str], List[dict]] = {}
    for e in evs:
        groups.setdefault((e["rule"], e["head"].lower()), []).append(e)
    reply_only = _reply_only_rules()
    for (rule, _), mine in groups.items():
        head = mine[-1]["head"]
        if _template_hold_exempt(rule, head, reply_only):
            continue  # a reply-only rule (never reads the user turn) or a notice-judging rule on a notice opening
        chats = sorted({e["sid"] for e in mine if e["sid"]})
        # distinct prompts, not holds: one notice delivered to N subscriber chats is one prompt
        prompts = {e.get("fp") or f"{e['sid']}:{e['at']}" for e in mine}
        key = h10(rule, head.lower())
        if len(prompts) < TEMPLATE_HOLD_N or len(chats) < TEMPLATE_HOLD_CHATS:
            continue
        if key in filed and (rule, head.lower()) not in new_keys:
            continue  # filed already; only a new hit adds a comment
        filed.setdefault(key, now)
        out.append({"kind": "coach", "component": "agent", "at": max(e["at"] for e in mine), "session_id": "",
                    "symptom": f"coach {rule} held {len(mine)} replies whose user turn has the same opening text "
                               f"\"{head}\" in {len(chats)} chats: the rule is firing on a fixed (automation) prompt",
                    "details": (f"{len(mine)} holds in {len(chats)} chats within {TEMPLATE_HOLD_S // 86400} days "
                                f"on {host or 'this host'} (coach/log.jsonl reply_nudge, rule={rule}). Opening: "
                                f"\"{head}\" ({len(prompts)} distinct prompts). Chats: {', '.join(chats[:10])}. "
                                f"Check whether the opening is a Hermes-written prompt this rule should not judge "
                                f"(status_only skips reply_check.notice_turn; report_only judges notices on purpose) "
                                f"or a real pattern."
                                )[:1500],
                    "fp": fp("agent", "template-hold", rule, head.lower()),
                    "recheck": template_recheck(rule, head), "comment_open_card": True})
    if evs or filed:
        cur["coach_template"] = {"ev": evs[-500:], "filed": filed}
    else:
        cur.pop("coach_template", None)
    return out


def confirm_cap_check(cur: dict, capped: List[dict], now: float, host: str = "") -> List[dict]:
    """agent-f668487724: report_only's second opinion has a daily cap (reply_check.CONFIRM_DAILY_CAP, sized to the
    busiest day seen). Past it, an unconfirmed report_only no longer nudges, so the check silently goes quiet. Any
    report_only_confirm_capped row means the cap is too small again: one signal per day it happens (the same card gets
    a comment on later days). capped: this pass's report_only_confirm_capped rows."""
    filed = [d for d in cur.get("coach_confirm_cap") or [] if isinstance(d, str)][-14:]
    by_day: Dict[str, List[dict]] = {}
    for r in capped:
        at = float(r.get("ts") or now)
        by_day.setdefault(time.strftime("%Y-%m-%d", time.localtime(at)), []).append(r)
    out = []
    for day, rows in sorted(by_day.items()):
        if day in filed:
            continue
        filed.append(day)
        r = rows[0]
        out.append({"kind": "coach", "component": "plugin", "at": float(r.get("ts") or now), "session_id": "",
                    "symptom": "coach report_only second-opinion daily cap reached: unconfirmed report_only replies "
                               "go unchecked",
                    "details": (f"coach/log.jsonl on {host or 'this host'} has report_only_confirm_capped on {day} "
                                f"(used={r.get('used')} cap={r.get('cap')}). Past the cap the screen-only score no "
                                f"longer nudges (report_only_fallback=skip), so report_only misses replies for the "
                                f"rest of the day. Raise reply_check.CONFIRM_DAILY_CAP (or COACH_REPORT_ONLY_CONFIRM_CAP)"
                                f" to cover the day's report_only_confirm count, or lower the confirm volume.")[:1500],
                    "fp": fp("plugin", "report-only-confirm-cap"),
                    "comment_open_card": True})
    if filed:
        cur["coach_confirm_cap"] = filed[-14:]
    return out


def _nid(n: dict) -> dict:
    return {"nudge_id": n["nudge_id"]} if n.get("nudge_id") else {}


def _mark(opened: dict, n: dict, key: str) -> None:
    if n.get("nudge_id") in opened:
        opened[n["nudge_id"]][key] = 1


def nudge_due(n: dict, now: float) -> bool:
    """A pending nudge past its wait for an outcome. An id-less nudge waits HANDOFF_GRACE_S from the nudge. A nudge with
    a nudge_id gets its delivery record when its next final reply runs, so its clock starts there: HANDOFF_GRACE_S
    after delivery, or NUDGE_OPEN_S when it is never delivered (the same bound close_open_nudges uses)."""
    if not n.get("nudge_id"):
        return now - float(n.get("ts") or 0) > HANDOFF_GRACE_S
    if n.get("delivered_ts"):
        return now - float(n["delivered_ts"]) > HANDOFF_GRACE_S
    return now - float(n.get("ts") or 0) > NUDGE_OPEN_S


def logged_outcome(home: Path, nid: str) -> Optional[dict]:
    """The first outcome record (any NUDGE_OUTCOME event) for nudge_id `nid` in <home>/coach/log.jsonl, or None. The
    guard before a no-outcome signal: an outcome the matcher missed is a coach bug, not an ignored nudge."""
    if not nid:
        return None
    try:
        with (home / "coach" / "log.jsonl").open(encoding="utf-8", errors="replace") as f:
            for ln in f:
                if nid not in ln:
                    continue
                try:
                    r = json.loads(ln)
                except ValueError:
                    continue
                if r.get("nudge_id") == nid and r.get("event") in NUDGE_OUTCOME:
                    return r
    except OSError:
        pass
    return None


def close_open_nudges(home: Path, opened: dict, now: float) -> None:
    """Write the missing delivery / outcome record of every nudge whose backend will never write it: its turn provably
    died (_turn_lost, from HANDOFF_GRACE_S on) or it is still open after NUDGE_OPEN_S (the backend exited or reloaded
    and never checked the session again). Closed nudges leave `opened`."""
    for nid, n in list(opened.items()):
        if n.get("d") and n.get("o"):
            del opened[nid]
            continue
        age = now - float(n.get("ts") or 0)
        if age <= HANDOFF_GRACE_S:
            continue
        why = _nudge_lost(home, n) or ("never_rechecked" if age > NUDGE_OPEN_S else None)
        if not why:
            continue
        base = {"ts": now, "session_id": n.get("session_id") or "", "rule": n.get("rule") or "", "reason": why,
                "nudge_id": nid, "nudge_ts": n.get("ts"), "by": "signals",
                **({"draft_id": n["draft_id"]} if n.get("draft_id") else {})}
        if not n.get("d"):
            _coach_log(home, {**base, "event": "reply_nudge_undelivered"})
        if not n.get("o"):
            _coach_log(home, {**base, "event": "nudge_outcome_missing" if why == "never_rechecked" else "nudge_outcome_lost",
                              **({"filed": True} if n.get("filed") else {})})
        del opened[nid]


def answer_dropped_signal(r: dict, at: float) -> dict:
    """agent-e868df5c84: a coach nudge made the agent drop the direct answer its held draft opened with (the user
    asked "are you done", the draft said "No. ...", the revision opened on owner proof and never said yes or no). The
    nudge's own rule may call that revision resolved, so this is a coach regression on its own: one card per rule
    (later drops comment on it while it is open)."""
    rule = str(r.get("rule") or "?")
    return {"kind": "coach", "component": "plugin", "at": at, "session_id": r.get("session_id") or "",
            "symptom": f"coach {rule} nudge dropped the reply's direct answer",
            "details": (f"A coach {rule} nudge (nudge {r.get('nudge_id') or '?'}, draft {r.get('draft_id') or '?'}) "
                        f"held a draft that opened with a direct answer, \"{str(r.get('lead') or '')[:160]}\", and "
                        f"the revised reply no longer opens with one: \"{str(r.get('reply') or '')[:300]}\". The "
                        f"nudge text must keep the answer (reply_check.keep_answer) for every nudge path, and the "
                        f"revision should lead with it.")[:1500],
            "fp": fp("plugin", "nudge-answer-dropped", rule),
            "comment_open_card": True}


def collect_coach(home: Path, cur: dict, now: float, host: str = "") -> List[dict]:
    """fixloop_card events file at once. A reply_check nudge (any rule in OUTCOME_RULES) is the guard WORKING (the
    agent was sent back to fix its reply), so it files only when its reply_nudge_outcome says the revised reply still
    fails the same rule, or when no outcome arrived within HANDOFF_GRACE_S (crash, a lost continuation): an ignored
    nudge is never lost. A non-handoff nudge without the `outcome` marker comes from a backend still on the old
    plugin, where no outcome will ever come: not filed (handoff nudges always were). Nudges still waiting for an
    outcome live in cur["coach_handoff_pending"] across passes."""
    out = []
    pending: List[dict] = list(cur.get("coach_handoff_pending") or [])
    nudges: List[dict] = []
    capped: List[dict] = []
    opened: dict = dict(cur.get("coach_nudge_open") or {})  # nudge_id -> nudge still missing a delivery/outcome record
    for ln in read_new(home / "coach" / "log.jsonl", cur, "coach", now):
        if ('"fixloop_card"' not in ln and '"reply_nudge' not in ln and '"report_only_confirm_capped"' not in ln
                and '"nudge_outcome_' not in ln):
            continue
        try:
            r = json.loads(ln)
        except Exception:
            continue
        at = float(r.get("ts") or now)
        if at < now - BACKFILL_S:
            continue
        if r.get("event") == "report_only_confirm_capped":
            capped.append(r)
            continue
        rule = r.get("rule")
        if r.get("event") == "reply_nudge" and rule:
            nudges.append(r)
        nid = r.get("nudge_id")
        if nid and r.get("event") == "reply_nudge":
            opened[nid] = {**{k: r.get(k) for k in ("session_id", "rule", "draft_id", "platform") + BACKEND_KEYS},
                           "nudge_id": nid,
                           "ts": at, "d": 0, "o": 0}
        elif nid and r.get("event") in NUDGE_DELIVERY:
            if nid in opened:
                opened[nid]["d"] = 1
            for p in pending:  # the outcome clock of an id nudge starts at its delivery (nudge_due)
                if p.get("nudge_id") == nid and not p.get("delivered_ts"):
                    p["delivered_ts"] = at
        elif nid and nid in opened and r.get("event") in NUDGE_OUTCOME:
            opened[nid]["o"] = 1
        if nid and r.get("event") in NUDGE_OUTCOME and r.get("event") != "reply_nudge_outcome":
            # the backend closed it without a revision (dead/ended turn): not an agent that ignored the nudge
            pending = [n for n in pending if n.get("nudge_id") != nid]
        if r.get("event") == "reply_nudge_answer_dropped":
            out.append(answer_dropped_signal(r, at))
        elif r.get("event") == "fixloop_card":
            issue = str(r.get("issue") or "a fix that keeps failing")
            out.append({"kind": "coach", "component": "agent", "at": at, "session_id": r.get("session_id") or "",
                        "symptom": f"claimed fix failed {r.get('n') or 2}x: {issue[:120]}",
                        "details": f"coach fix_loop opened review card {r.get('task_id')} after the "
                                   f"{r.get('n') or 2}nd confirmed failure: {issue}"[:1500],
                        "fp": fp("agent", "fixloop", r.get("session_id") or "", issue[:80])})
        elif r.get("event") == "reply_nudge" and rule in OUTCOME_RULES and (rule == "handoff" or r.get("outcome")):
            pending.append({**{k: r.get(k) for k in ("session_id", "rule", "p", "evidence", "draft_id", "platform",
                                                     "nudge_id", "item_ids", "ask_head") + BACKEND_KEYS},
                            "ts": at})
        elif r.get("event") == "reply_nudge_outcome" and rule in OUTCOME_RULES:
            n = next((n for n in pending if _outcome_matches(n, r)), None)
            if n is None:
                continue
            pending.remove(n)
            if r.get("resolved") is not True and peer_mail_nudge(n):
                _coach_log(home, {"ts": now, "event": "nudge_outcome_peer_mail", "session_id": n.get("session_id") or "",
                                  "rule": rule, "nudge_ts": n.get("ts"), "draft_id": n.get("draft_id"),
                                  **_nid(n)})
                _mark(opened, n, "o")
            elif r.get("resolved") is not True and subagent_session(home, n):
                _coach_log(home, {"ts": now, "event": "nudge_outcome_subagent", "session_id": n.get("session_id") or "",
                                  "rule": rule, "nudge_ts": n.get("ts"), "draft_id": n.get("draft_id"),
                                  **_nid(n)})
                _mark(opened, n, "o")
            elif unconfirmed_outcome(r):  # detection guard: a screen-only verdict is not a defect (agent-e5b6dcf428)
                _coach_log(home, {"ts": now, "event": "nudge_outcome_unconfirmed", "session_id": n.get("session_id") or "",
                                  "rule": rule, "nudge_ts": n.get("ts"), "draft_id": n.get("draft_id"),
                                  "p": r.get("p"), "src": r.get("src") or "legacy_screen", **_nid(n)})
                _mark(opened, n, "o")
            elif unjudged_outcome(r) == "judge_unavailable":  # coach-1b2ea7d9a7: judge outage, not a defect
                _coach_log(home, {"ts": now, "event": "nudge_outcome_judge_unavailable",
                                  "session_id": n.get("session_id") or "", "rule": rule, "nudge_ts": n.get("ts"),
                                  "draft_id": n.get("draft_id"), "error": r.get("error") or "",
                                  "evidence": str(r.get("evidence") or "")[:200], **_nid(n)})
                _mark(opened, n, "o")
            elif unjudged_outcome(r):  # agent-614ed52ae7: no verdict is a coach-health defect, not the agent's
                cls = unjudged_outcome(r)
                _coach_log(home, {"ts": now, "event": "nudge_outcome_unjudged", "session_id": n.get("session_id") or "",
                                  "rule": rule, "nudge_ts": n.get("ts"), "draft_id": n.get("draft_id"),
                                  "p": r.get("p"), "judged": r.get("judged"), "class": cls,
                                  "evidence": str(r.get("evidence") or "")[:200], **_nid(n)})
                out.append(unjudged_signal(n, r, cls, at))
                _mark(opened, n, "o")
            elif resume_lost_outcome(r):  # agent-521fd3b5d4: judged with no pre-cut calls: the coach's gap
                _coach_log(home, {"ts": now, "event": "nudge_outcome_resume_lost", "session_id": n.get("session_id") or "",
                                  "rule": rule, "nudge_ts": n.get("ts"), "draft_id": n.get("draft_id"),
                                  "p": r.get("p"), "evidence": str(r.get("evidence") or "")[:200], **_nid(n)})
                out.append(resume_lost_signal(n, r, at))
                _mark(opened, n, "o")
            elif r.get("resolved") is not True:  # only an explicit "resolved" clears it
                still = "still handed off" if rule == "handoff" else f"still failed {rule}"
                why = f"the revised reply {still} (outcome p={r.get('p')})"
                replay = r.get("recheck")
                if (not isinstance(replay, dict) or replay.get("nudge_id") != n.get("nudge_id")
                        or replay.get("session_id") != r.get("session_id")):
                    replay = None
                rec = {**n, "reply": r.get("reply") or "", "recheck": replay,
                       # a judged failure names its own item; resolved=None carries a status text, not an item
                       "outcome_evidence": str(r.get("evidence") or "") if r.get("resolved") is False else "",
                       # ...but whatever resolved is, its words reach the signal (agent-614ed52ae7)
                       "outcome_status": str(r.get("evidence") or "") if r.get("resolved") is not False else "",
                       "outcome_item_ids": r.get("item_ids") or []}
                if rec["outcome_evidence"] and not same_item(rec["outcome_evidence"], n.get("evidence") or "",
                                                             rec["outcome_item_ids"], n.get("item_ids")):
                    # detection guard (agent-e5b6dcf428): the revision fixed the nudged line and failed on another
                    _coach_log(home, {"ts": now, "event": "nudge_outcome_other_item",
                                      "session_id": n.get("session_id") or "", "rule": rule, "nudge_ts": n.get("ts"),
                                      "draft_id": n.get("draft_id"), "nudged": str(n.get("evidence") or "")[:200],
                                      "outcome": rec["outcome_evidence"][:200], **_nid(n)})
                if unsent_reply(home, str(n.get("session_id") or ""), rec["reply"]):
                    out.append(_unsent_draft_signal(rec, why))  # a fork's text: route to the coach, not the agent
                else:
                    out.append(_handoff_signal(rec, why))
    keep = []
    for n in pending:
        if now - float(n.get("ts") or 0) > HANDOFF_GRACE_S:
            if peer_mail_nudge(n):
                _coach_log(home, {"ts": now, "event": "nudge_outcome_peer_mail", "reason": "no_outcome",
                                  "session_id": n.get("session_id") or "", "rule": n.get("rule"),
                                  "nudge_ts": n.get("ts"), "draft_id": n.get("draft_id"), **_nid(n)})
                _mark(opened, n, "o")
                continue
            if subagent_session(home, n):
                # agent-ee1b1162bc: a subagent's report to its parent agent is not a user-facing defect (any rule)
                _coach_log(home, {"ts": now, "event": "nudge_outcome_subagent", "reason": "no_outcome",
                                  "session_id": n.get("session_id") or "", "rule": n.get("rule"),
                                  "nudge_ts": n.get("ts"), "draft_id": n.get("draft_id"), **_nid(n)})
                _mark(opened, n, "o")
                continue
            lost = _nudge_lost(home, n)
            if lost:
                # agent-fb58ec3a8f / agent-c46bf512ae / agent-a8d0c8c1ed: the turn died after the nudge (gateway
                # restart, a failed-turn boundary, an update pause, the backend that held the nudge is gone), so no final reply ran and no outcome can come. The restart/error signals own that
                # death; it is not an agent that ignored a nudge.
                _coach_log(home, {"ts": now, "event": "nudge_outcome_lost", "reason": lost,
                                  "session_id": n.get("session_id") or "", "rule": n.get("rule") or "handoff",
                                  "nudge_ts": n.get("ts"), "draft_id": n.get("draft_id"), **_nid(n)})
                _mark(opened, n, "o")
                continue
            if not nudge_due(n, now):
                keep.append(n)  # an id nudge whose turn still runs: its clock starts at delivery
                continue
            late = logged_outcome(home, str(n.get("nudge_id") or ""))
            if late is not None:
                # detection guard: an outcome for this nudge_id exists, so the matcher missed it; never file it
                _coach_log(home, {"ts": now, "event": "nudge_outcome_late", "session_id": n.get("session_id") or "",
                                  "rule": n.get("rule"), "nudge_ts": n.get("ts"), "draft_id": n.get("draft_id"),
                                  "outcome_event": late.get("event"), "outcome_ts": late.get("ts"), **_nid(n)})
                _mark(opened, n, "o")
                continue
            _mark(opened, n, "filed")
            since = "its delivery" if n.get("delivered_ts") else "the nudge"
            wait = HANDOFF_GRACE_S if (not n.get("nudge_id") or n.get("delivered_ts")) else NUDGE_OPEN_S
            out.append(_handoff_signal({**n, "no_outcome": True},
                                       f"no outcome logged within {wait // 60} min of {since}"))
        else:
            keep.append(n)
    if keep:
        cur["coach_handoff_pending"] = keep
    else:
        cur.pop("coach_handoff_pending", None)
    close_open_nudges(home, opened, now)
    if opened:
        cur["coach_nudge_open"] = opened
    else:
        cur.pop("coach_nudge_open", None)
    out += template_holds(cur, nudges, now, host)
    out += confirm_cap_check(cur, capped, now, host)
    return out


def collect(home: Path, cur: dict, host: str, now: Optional[float] = None) -> List[dict]:
    now = now or time.time()
    out = []
    for kind, fn in (("errors", lambda: collect_errors(home, cur, now, host)),
                     ("corruption", lambda: collect_corruption(home, cur, now, host)),
                     ("worker", lambda: collect_worker(home, cur, now, host)),
                     ("cron", lambda: collect_cron(home, cur, now, host)),
                     ("kanban", lambda: collect_kanban(home, cur, now, host)),
                     ("gateway", lambda: collect_gateway(home, cur, now, host)),
                     ("refusals", lambda: collect_refusals(home, cur, now, host)),
                     ("coach", lambda: collect_coach(home, cur, now, host))):
        try:
            sigs = fn()
        except Exception as exc:  # one broken source never stops the others
            sigs = [{"kind": "collector", "component": "plugin", "at": now,
                     "symptom": f"self-heal signal collector '{kind}' crashed: {type(exc).__name__}",
                     "details": f"{type(exc).__name__}: {exc}"[:600], "fp": fp("plugin", "collector", kind)}]
        by_fp: Dict[str, dict] = {}
        for s in sigs:  # one signal per fingerprint per pass (the latest), then the cap
            s.setdefault("count", 1)
            if s["fp"] in by_fp:
                s["count"] = by_fp[s["fp"]]["count"] + 1
            by_fp[s["fp"]] = s
        out += sorted(by_fp.values(), key=lambda s: s["at"])[-MAX_PER_KIND:]
    for s in out:
        s["host"] = host
    return out


def to_defect(s: dict) -> dict:
    """Raw signal -> self_heal.file_defect input."""
    d = {"component": s.get("component") or "other", "symptom": s.get("symptom") or s.get("kind"),
         "source": "signal", "kind": s.get("kind"), "details": s.get("details") or "", "host": s.get("host"),
         "at": s.get("at"), "fingerprint": s.get("fp"), "session_id": s.get("session_id") or None,
         "quote": s.get("quote") or ""}
    if (s.get("count") or 1) > 1:
        d["details"] = f"(seen {s['count']}x this pass)\n" + d["details"]
    for k in ("profile", "monitor", "kanban", "kanban_hold", "comment_open_card", "recheck"):
        if s.get(k):
            d[k] = s[k]
    try:  # the stable key (self_heal.CANON_RULES): one fingerprint per defect, whatever the payload
        d = _canon_self_heal().canonicalize(d)
    except Exception:  # health: allow BLE001 -- a forwarder without self_heal.py files the collector's own id
        pass
    return d


# ── state ────────────────────────────────────────────────────────────────────────────────────────────────────

def coach_dir(home: Path) -> Path:
    return home / "coach"


def load_cursor(home: Path) -> dict:
    try:
        return json.loads((coach_dir(home) / "signals-cursor.json").read_text())
    except Exception:
        return {}


def save_cursor(home: Path, cur: dict) -> None:
    p = coach_dir(home) / "signals-cursor.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cur, indent=1))
    tmp.replace(p)


def config(home: Path) -> dict:
    try:
        return json.loads((coach_dir(home) / "selfheal-config.json").read_text())
    except Exception:
        return {}


def short_host() -> str:
    return os.uname().nodename.split(".")[0]


def resolve_host(home: Path, given: Optional[str], remember: bool = False) -> str:
    """The forwarder's host label (plugin-31f1beac2c: a manual `forward` without --host beat as the nodename while
    the launchd feed passes --host, so one machine reported under two names). --host wins and, for `forward`, is
    remembered in <coach>/signals/host-label (per host: selfheal-config.json is synced to every host, so it can't
    hold one host's label). Without --host: that file, else the `host_sync_labels` key whose value is this
    nodename, else the nodename."""
    lp = coach_dir(home) / "signals" / "host-label"
    if given:
        if remember:
            try:
                if not lp.exists() or lp.read_text().strip() != given:
                    lp.parent.mkdir(parents=True, exist_ok=True)
                    lp.write_text(given + "\n")
            except OSError:
                pass
        return given
    try:
        saved = lp.read_text().strip()
    except OSError:
        saved = ""
    if saved:
        return saved[:40]
    node = short_host()
    for label, sync in sorted(((config(home).get("host_sync_labels") or {}).items())):
        if str(sync).lower() == node.lower():
            return str(label)
    return node


_CANON_SH: list = []


def _canon_self_heal():
    """self_heal loaded once per process for to_defect's canonical keys (a pure function of the defect)."""
    if not _CANON_SH:
        _CANON_SH.append(_self_heal())
    return _CANON_SH[0]


def _self_heal():
    import importlib.util
    spec = importlib.util.spec_from_file_location("_coach_self_heal_signals", SELF_DIR / "self_heal.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def collect_refusals(home: Path, cur: dict, now: float, host: str = "") -> List[dict]:
    """2+ consecutive safety-filter refusals of a chat's user asks (refusal_streak.py)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("_coach_refusal_streak_signals", SELF_DIR / "refusal_streak.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.collect(home, cur, now, host, homes=homes, ro=_ro, fp=fp, backfill_s=BACKFILL_S)


def drain_spool(home: Path) -> List[dict]:
    spool = coach_dir(home) / "signals" / "spool.jsonl"
    offp = coach_dir(home) / "signals" / "spool.offset"
    if not spool.exists():
        return []
    data = spool.read_bytes()
    # Only newline-terminated lines are complete: a concurrent `ingest` may be
    # mid-write, and a partial last line must be left for the next sweep, not
    # dropped and skipped by the offset (the forwarder's cursor already moved).
    lines = data[:data.rfind(b"\n") + 1].decode("utf-8", "replace").split("\n")[:-1]
    try:
        off = int(offp.read_text().strip() or 0)
    except Exception:
        off = 0
    if off > len(lines):
        off = 0
    out = []
    for ln in lines[off:]:
        try:
            s = json.loads(ln)
        except Exception:
            continue
        if isinstance(s, dict) and s.get("fp") and s.get("kind") in KINDS + ("collector",):
            out.append(s)
    offp.write_text(str(len(lines)))
    return out


def sweep(home: Path, host: str, m: Optional[str] = None, filer: Optional[Callable] = None,
          now: Optional[float] = None, prober: Optional[Callable] = None) -> List[dict]:
    """Hub pass: local signals + forwarded ones -> file_defect. Returns [{signal, result}]."""
    now = now or time.time()
    cur = load_cursor(home)
    sigs = collect(home, cur, host, now) + drain_spool(home) + silent_forwarders(home, now, prober)
    if filer is None:
        sh = _self_heal()
        filer = lambda d: sh.file_defect(d, m=m)  # noqa: E731
    out = []
    for s in sigs:
        try:
            res = filer(to_defect(s))
        except Exception as exc:
            res = {"action": "error", "why": f"{type(exc).__name__}: {exc}"[:300]}
        out.append({"signal": s, "result": res})
    save_cursor(home, cur)  # after filing: a crash mid-pass re-reads the same lines (file_defect dedupes)
    return out


def ssh_argv(cfg: dict) -> List[str]:
    """Same as self_heal.hub_ssh_argv (kept local so the Mac forwarder needs only this file): pin the hub key with
    IdentitiesOnly, since launchd's default identities are not the shell's and the hub refuses them preauth."""
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    kp = Path(os.path.expanduser(cfg.get("hub_ssh_key") or "~/.ssh/id_ed25519"))
    if cfg.get("hub_ssh_key") or kp.exists():
        argv += ["-i", str(kp), "-o", "IdentitiesOnly=yes"]
    return argv


# Only a destination, never ssh options, URLs or shell syntax. Validate both components
# so even a leading dash after user@ cannot be mistaken for a host option elsewhere.
SSH_DESTINATION_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:@[A-Za-z0-9_][A-Za-z0-9_.-]*)?")


def valid_ssh_destination(value: str) -> bool:
    return isinstance(value, str) and SSH_DESTINATION_RE.fullmatch(value) is not None


def forward(home: Path, host: str, hub: str, runner: Optional[Callable] = None, now: Optional[float] = None,
            cfg: Optional[dict] = None) -> dict:
    """Mac/mini: ship new raw signals to the hub. The cursor only moves when the hub accepted them. Every pass sends
    a heartbeat line first (even with no signals), so the hub knows the forwarder is alive (signals/hosts.json) and
    its sweep flags a host whose forwarder went silent."""
    cur = load_cursor(home)
    sigs = collect(home, cur, host, now)
    if not valid_ssh_destination(hub):
        return {"ok": False, "sent": 0, "pending": len(sigs), "detail": "invalid ssh destination"}
    cfg = cfg if cfg is not None else config(home)
    beat = {"kind": "heartbeat", "host": host, "at": now or time.time(), "n": len(sigs),
            "reach": reach_target(cfg, host, home), "node": short_host()}
    payload = "".join(json.dumps(s) + "\n" for s in [beat] + sigs)
    run = runner or (lambda argv, stdin: subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=90))
    try:
        r = run(ssh_argv(cfg) + ["--", hub, HUB_CMD], payload)
        ok, detail = r.returncode == 0, (r.stdout or r.stderr or "").strip()[-200:]
    except Exception as exc:
        ok, detail = False, f"{type(exc).__name__}: {exc}"[:200]
    if ok:
        save_cursor(home, cur)
    return {"ok": ok, "sent": len(sigs) if ok else 0, "pending": 0 if ok else len(sigs), "detail": detail}


SILENT_S = 6 * 3600              # a forwarder (launchd, every 30 min) quiet this long is itself a defect
AWAKE_GRACE_S = 30 * 60          # ...if the host has been reachable this long and still not reported
GONE_S = 7 * 86400               # silent this long: file even when the host can't be reached


def _tailscale_name() -> Optional[str]:
    """This host's MagicDNS short name (what the hub ssh-es to), or None. launchd's PATH lacks the app's CLI."""
    for exe in ("tailscale", "/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/opt/homebrew/bin/tailscale",
                "/usr/local/bin/tailscale"):
        try:
            r = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=5)
            me = (json.loads(r.stdout or "{}").get("Self") or {}) if r.returncode == 0 else {}
        except Exception:
            continue
        name = (me.get("DNSName") or "").split(".")[0] or me.get("HostName")
        if name:
            return name
    return None


def reach_target(cfg: dict, host: Optional[str] = None, home: Optional[Path] = None) -> str:
    """The ssh target the hub probes when this host's forwarder goes quiet (plugin-8a7e4507f0): `reach_as[<host>]`
    in selfheal-config.json, else <user>@<tailscale short name>, else <user>@<hostname>. selfheal-config.json is
    synced to EVERY host, so `reach_as` is a map keyed by forwarder host name; a plain string can't say whose
    address it is (the mini's once rode the MacBook's heartbeat) and is ignored with a logged warning."""
    ra = cfg.get("reach_as")
    if isinstance(ra, dict):
        if host and ra.get(host):
            return str(ra[host])[:120]
    elif ra:
        if home is not None:
            _coach_log(home, {"event": "forwarder_reach_as_string", "ts": time.time(), "host": host,
                              "reach_as": str(ra)[:120],
                              "why": "reach_as must be a map {<forwarder host>: <user@host>}; string ignored"})
    try:
        user = getpass.getuser()
    except Exception:
        user = ""
    host = _tailscale_name() or socket.gethostname()
    if host.endswith(".local"):  # macOS mDNS name: never resolvable from the hub; the bare name may be
        host = host[: -len(".local")]
    return (f"{user}@{host}" if user else host)[:120]


# ssh's own text when sshd answered (the host is awake) even though we may not be allowed to log in: the hub holds no
# plain login key for every host, and an answering sshd is all the probe needs.
SSHD_ANSWERED_RE = re.compile(r"Permission denied|Host key verification failed|REMOTE HOST IDENTIFICATION|"
                              r"Too many authentication failures|Connection refused|Connection closed by|"
                              r"Connection reset by|no matching (?:host key|key exchange|cipher)", re.I)


def probe_host(reach: str, cfg: dict, runner: Optional[Callable] = None) -> Tuple[bool, str]:
    """(awake, detail): one BatchMode ssh to `reach`. Awake = the login worked or sshd answered at all; asleep/off
    the network = connect timeout, no route, unresolvable."""
    if not valid_ssh_destination(reach):
        return False, "invalid ssh destination"
    run = runner or (lambda argv, stdin=None: subprocess.run(argv, input=stdin, capture_output=True, text=True,
                                                             timeout=30))
    try:
        r = run(ssh_argv(cfg) + ["--", reach, "true"], None)
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"[:200]
    err = (r.stderr or r.stdout or "").strip()[-200:]
    return (r.returncode == 0 or bool(SSHD_ANSWERED_RE.search(err))), err


# The hub could not even resolve `reach`. MagicDNS keeps resolving a sleeping tailnet peer, so this means the reach
# the forwarder sent is unusable (e.g. a gethostname fallback), not that the host is asleep.
UNRESOLVABLE_RE = re.compile(r"Could not resolve hostname|Name or service not known|nodename nor servname|"
                             r"invalid ssh destination", re.I)


def ingest(home: Path, text: str, now: Optional[float] = None) -> int:
    spool = coach_dir(home) / "signals" / "spool.jsonl"
    spool.parent.mkdir(parents=True, exist_ok=True)
    now = now or time.time()
    n = 0
    beats = {}
    with spool.open("a") as f:
        for ln in text.splitlines():
            try:
                s = json.loads(ln)
            except Exception:
                continue
            if isinstance(s, dict) and s.get("kind") == "heartbeat" and s.get("host"):
                beats[str(s["host"])[:40]] = {"at": now, "n": s.get("n"),
                                              **({"reach": str(s["reach"])[:120]} if s.get("reach") else {}),
                                              **({"node": str(s["node"])[:80]} if s.get("node") else {})}
                continue
            if not isinstance(s, dict) or not s.get("fp") or s.get("kind") not in KINDS + ("collector",):
                continue
            s["received_at"] = now
            f.write(json.dumps(s) + "\n")
            n += 1
    if beats:
        hp = coach_dir(home) / "signals" / "hosts.json"
        try:
            hosts = json.loads(hp.read_text())
        except Exception:
            hosts = {}
        hosts.update(beats)
        tmp = hp.with_suffix(".tmp")
        tmp.write_text(json.dumps(hosts, indent=1))
        tmp.replace(hp)
    return n


def _drop_stale_hosts(hp: Path, names: List[str], now: float) -> None:
    """Remove alias entries from hosts.json, re-reading first so a heartbeat ingested meanwhile is kept (an entry
    that beat again since the sweep read it is no longer stale and stays)."""
    try:
        hosts = json.loads(hp.read_text())
    except Exception:
        return
    kept = {h: v for h, v in hosts.items()
            if not (h in names and now - float((v or {}).get("at") or 0) > SILENT_S)}
    if kept != hosts:
        try:
            tmp = hp.with_suffix(".tmp")
            tmp.write_text(json.dumps(kept, indent=1))
            tmp.replace(hp)
        except OSError:
            pass


def silent_forwarders(home: Path, now: Optional[float] = None, prober: Optional[Callable] = None) -> List[dict]:
    """Hosts that forwarded before but not in SILENT_S: the forwarder (or the host's feed job / ssh) broke. A laptop
    with its lid closed is silent too (plugin-8a7e4507f0), so a host whose heartbeat carries `reach` is probed first:
    unreachable -> logged as forwarder_silent_host_down, not filed; reachable -> filed only once it has stayed
    reachable AND silent for AWAKE_GRACE_S (a full forwarder cycle). Silent past GONE_S -> filed regardless.
    Heartbeats without `reach` (older forwarders) keep the age-only check."""
    now = now or time.time()
    sig_dir = coach_dir(home) / "signals"
    try:
        hosts = json.loads((sig_dir / "hosts.json").read_text())
    except Exception:
        return []
    sp = sig_dir / "silent-probe.json"
    try:
        state = json.loads(sp.read_text())
    except Exception:
        state = {}
    new_state = {}
    cfg = None
    out = []
    # A reach several hosts' heartbeats carry proves nothing about any one of them (plugin-8a7e4507f0: the mini's
    # address rode the MacBook's beat, so the asleep MacBook looked "awake"): never probe it, keep the age-only check.
    by_reach: Dict[str, List[str]] = {}
    for h, v in hosts.items():
        if isinstance(v, dict) and v.get("reach"):
            by_reach.setdefault(str(v["reach"]), []).append(h)
    # plugin-31f1beac2c: one machine beating under two labels (a manual `forward` with no --host used the nodename,
    # the feed passes --host). A heartbeat's `node` is its machine's nodename, so a silent entry whose node a fresh
    # entry also carries is the same forwarder under a stale label: log it, drop it, file nothing.
    fresh_by_node: Dict[str, str] = {}
    for h, v in sorted(hosts.items()):
        if isinstance(v, dict) and v.get("node") and now - float(v.get("at") or 0) <= SILENT_S:
            fresh_by_node.setdefault(str(v["node"]), h)
    aliases = []
    for h, v in sorted(hosts.items()):
        last = float(v.get("at") or 0)
        age = now - last
        if age <= SILENT_S:
            continue
        alias_of = fresh_by_node.get(str(v.get("node") or "")) if v.get("node") else None
        if alias_of and alias_of != h:
            _coach_log(home, {"event": "forwarder_silent_alias", "ts": now, "host": h, "alias_of": alias_of,
                              "node": v.get("node"), "reach": v.get("reach"), "age_h": round(age / 3600, 1)})
            aliases.append(h)
            continue
        reach = v.get("reach")
        last_s = time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(last))
        note = ""
        others = sorted(x for x in by_reach.get(str(reach), []) if x != h) if reach else []
        if age <= GONE_S and reach and others:
            _coach_log(home, {"event": "forwarder_reach_shared", "ts": now, "host": h, "age_h": round(age / 3600, 1),
                              "reach": reach, "shared_with": others})
            note = (f"; its heartbeat's reach {reach} is shared with {', '.join(others)}, so the hub cannot tell "
                    f"asleep from broken (reach_as in selfheal-config.json must be a map keyed by host, e.g. "
                    f"{{\"{h}\": \"<user>@<its tailscale name>\"}})")
        elif age <= GONE_S and reach:
            if prober is None:
                cfg = cfg if cfg is not None else config(home)
                prober = lambda r: probe_host(r, cfg)  # noqa: E731
            up, detail = prober(reach)
            rec = {"ts": now, "host": h, "age_h": round(age / 3600, 1), "reach": reach, "detail": detail[:160]}
            if not up and UNRESOLVABLE_RE.search(detail or ""):
                # An unusable reach can't tell asleep from dead: keep the age-only check and say why.
                _coach_log(home, {"event": "forwarder_reach_unresolvable", **rec})
                note = (f"; its heartbeat's reach {reach} does not resolve or is invalid from the hub ({detail[:160]}), "
                        f"so the hub cannot tell "
                        f"asleep from broken (set reach_as[\"{h}\"] in selfheal-config.json)")
            elif not up:
                _coach_log(home, {"event": "forwarder_silent_host_down", **rec})
                continue
            else:
                since = float((state.get(h) or {}).get("reachable_since") or 0)
                if not since or since <= last:
                    since = now
                new_state[h] = {"reachable_since": since}
                if now - since < AWAKE_GRACE_S:
                    _coach_log(home, {"event": "forwarder_silent_host_up_waiting", **rec,
                                      "reachable_min": round((now - since) / 60)})
                    continue
                note = (f"; the host has answered ssh ({reach}) for {(now - since) / 60:.0f} min and still sent "
                        f"no heartbeat, so it is reachable but its forwarder is not reporting")
        gone = age > GONE_S
        out.append({"kind": "collector", "component": "plugin", "at": now, "host": h,
                    "symptom": (f"self-heal signal forwarder on {h} has not reported for {age / 86400:.0f} days "
                                f"(host gone or forwarder dead)" if gone else
                                f"self-heal signal forwarder on {h} has not reported for {age / 3600:.0f} h"),
                    "details": f"last heartbeat {last_s}{note}; the forwarder rides on that host's launchd coach "
                               f"feed (coach_feed.py, every 30 min) and ssh to the hub",
                    "fp": fp("plugin", "forwarder-silent", h)})
    if aliases:
        _drop_stale_hosts(sig_dir / "hosts.json", aliases, now)
    if new_state != state:
        try:
            tmp = sp.with_suffix(".tmp")
            tmp.write_text(json.dumps(new_state, indent=1))
            tmp.replace(sp)
        except OSError:
            pass
    return out


# ── monitors: a propose-only monitor files its finding to the lane instead of posting a bare Do-it card ──────

def monitor_defect(m: dict, host: Optional[str] = None) -> dict:
    """{monitor, key, title, body, prompt?, component?} -> file_defect input. The fingerprint is the monitor's own
    dedupe key (e.g. worktree-leaks:<host>), so a daily re-report of the same finding dedupes in the lane. The old
    Do-it prompt rides along as the monitor's suggested first step; the investigation card turns the finding into
    the What happened / Why / Plan proposal."""
    key = m.get("key") or m.get("title") or "monitor"
    comp = m.get("component") or "agent"
    body = home_tilde(m.get("body") or "")
    hint = home_tilde(m.get("prompt") or "")
    details = (body[:1100] + (f"\n\nMonitor's own suggested next step: {hint}" if hint else ""))[:1500]
    s = {"kind": "monitor", "component": comp, "at": time.time(), "host": host or short_host(),
         "symptom": m.get("title") or key, "details": details,
         "fp": fp(comp, "monitor", key), "monitor": m.get("monitor") or key.split(":")[0]}
    return to_defect(s)


def lane_owns(res: dict) -> bool:
    """True when the self-heal lane took the finding (filed, forwarded and filed on the hub, or already open there),
    so the monitor must not also post its old Do-it card. Shadow (would_file), off, and errors -> False."""
    a = (res or {}).get("action")
    if a == "forwarded":
        return lane_owns(res.get("hub_result") or {})
    if a in ("filed", "queued"):
        return True
    return a == "skip" and "COACH_SELFHEAL=off" not in str(res.get("why"))


def route_monitor(m: dict, filer: Optional[Callable] = None) -> dict:
    d = monitor_defect(m)
    try:
        res = (filer or _self_heal().file_defect)(d)
    except Exception as exc:
        res = {"action": "error", "why": f"{type(exc).__name__}: {exc}"[:300]}
    return {"owned": lane_owns(res), "fingerprint": d["fingerprint"], "result": res}


# ── CLI ──────────────────────────────────────────────────────────────────────────────────────────────────────

def _summ(res: List[dict]) -> List[str]:
    lines = []
    for r in res:
        a = r["result"].get("action")
        if a == "skip":
            continue
        s = r["signal"]
        lines.append(f"{a}: [{s.get('host')}/{s.get('kind')}] {s.get('fp')} {s.get('symptom', '')[:140]}"
                     + (f" -> {r['result'].get('card')}" if r["result"].get("card") else "")
                     + (f" ({r['result'].get('why')})" if a == "error" else ""))
    return lines


def lane_status(home: Path) -> str:
    """One line on the hub's `self-heal lane` cron job from <home>/cron/jobs.json ("" when unknown)."""
    try:
        jobs = json.loads((Path(home) / "cron" / "jobs.json").read_text())
        jobs = jobs.get("jobs", jobs) if isinstance(jobs, dict) else jobs
        for j in jobs:
            if j.get("script") == "selfheal_lane.py":
                err = str(j.get("last_error") or "").strip().splitlines()
                return (f"{j.get('id')} last_status={j.get('last_status')} failure_streak={j.get('failure_streak')} "
                        f"last_run={j.get('last_run_at')}" + (f" last_error={err[-1][:200]}" if err else ""))
    except Exception:
        pass
    return ""


def lane_check(home: Path, m: Optional[str] = None, sh=None) -> Optional[dict]:
    """Backstop for the lane, from this separate cron: proposals the lane should have filed as fix cards (live
    mode only). The lane cannot report its own death: its fix cards are filed by the pass that is down."""
    sh = sh or _self_heal()
    if (m or sh.mode()) != "live":
        return None
    try:
        return sh.check_stuck(lane_status=lane_status(home))
    except Exception as exc:
        return {"action": "error", "why": f"{type(exc).__name__}: {exc}"[:300]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="signals.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--home", default=os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes"))
    ap.add_argument("--host", default=None, help="host label (default: the short hostname)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sweep")
    s.add_argument("--mode", choices=("shadow", "live"))
    s.add_argument("--verbose", action="store_true", help="also print skipped signals")
    c = sub.add_parser("collect")
    c.add_argument("--dry-run", action="store_true", help="do not advance the cursor")
    f = sub.add_parser("forward")
    f.add_argument("--hub", help="ssh target (default: hub_ssh in <home>/coach/selfheal-config.json)")
    sub.add_parser("ingest")
    sub.add_parser("route-monitor")
    a = ap.parse_args(argv)
    home = Path(a.home).expanduser()
    host = resolve_host(home, a.host, a.cmd == "forward")
    if a.cmd == "sweep":
        res = sweep(home, host, m=a.mode)
        for ln in _summ(res) if not a.verbose else [json.dumps(r)[:400] for r in res]:
            print(ln)
        lc = lane_check(home, a.mode)
        if lc and lc.get("action") not in ("ok", "skip"):
            print(f"lane: {lc.get('action')} {lc.get('card') or lc.get('why') or ''} "
                  f"({lc.get('n')} stuck, oldest {lc.get('oldest')})")
    elif a.cmd == "collect":
        cur = load_cursor(home)
        for sg in collect(home, cur, host):
            print(json.dumps(sg))
        if not a.dry_run:
            save_cursor(home, cur)
    elif a.cmd == "forward":
        cfg = config(home)
        hub = a.hub or cfg.get("hub_ssh")
        # Every outcome prints one line: the feed records it (<host>/feed-status.json in the coach data repo), so
        # the hub can tell "no config yet" from "ssh failing" from "working" without a shell on this host.
        if cfg.get("hub_host") and cfg.get("hub_host") == short_host():
            print("signals: this host is the hub (its own cron sweeps locally)")
            return 0
        if not hub:
            print(f"signals: no hub configured (<home>/coach/selfheal-config.json missing or has no hub_ssh)")
            return 0
        r = forward(home, host, hub, cfg=cfg)
        if not r["ok"]:
            print(f"signals forward to {hub} failed ({r['pending']} pending): {r['detail']}", file=sys.stderr)
            return 1
        print(f"signals: forwarded {r['sent']} to {hub}" if r["sent"] else f"signals: heartbeat ok to {hub}")
    elif a.cmd == "ingest":
        print(json.dumps({"ingested": ingest(home, sys.stdin.read())}))
    elif a.cmd == "route-monitor":
        print(json.dumps(route_monitor(json.loads(sys.stdin.read()))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
