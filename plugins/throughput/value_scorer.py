"""Async Value Throughput scorer and deterministic penalty extractor.

Scores Kanban cards (from ``kanban/sync-shadow/*.db``) and interactive sessions (from ``state.db`` +
``profiles/*/state.db``) on an anchored ``0..10`` scale, records deterministic failure/rework
penalties and regression clawbacks into ``value_store.ValueStore``, and runs in its own file-locked
daemon thread so LLM scoring calls never stall the 1-minute token/throttle sampler.

Accounting rules:
* **0..10 anchored rubric**: ``0`` is explicitly reserved for pure overhead/meta work (exact-head
  reviews, sync/stash recovery, provisional skill reconciles, pure delegation chats).
* **No double-counting**: interactive sessions that created Kanban cards (``task_chat_links`` with
  ``kind='created'``) are marked ``delegated`` (``0`` direct credit); their cards carry the value.
  Subtasks (``task_links.parent_id``) pass their parent's score into the judge prompt.
* **Two-stage scoring**: open items get an asynchronous initial ``est_value``; completed items get
  a ``settled_value * delivery_factor`` settlement at ``completed_at``.
* **Negative value**:
  - Deterministic card hard failures (``gave_up``, ``crashed``, ``timed_out``, ``oom_killed``,
    ``safety_refused``), review rejections (``review_requested``), abandoned failed cards, and
    session rewinds (``rewind_count``) book negative events immediately (no LLM cost). Infra-only
    events (``rate_limited``, ``host_reboot``, ``reclaimed``) are not penalized as quality loss.
  - Self-inflicted regressions (detected on settlement) book a ``regression_clawback`` negative
    event at ``created_at`` (bug discovery time) so introducing + fixing one's own bug dips red
    on discovery and nets ~0 rather than +2x.
"""
from __future__ import annotations

import fcntl
import importlib.util
import json
import logging
import os
import re
import sqlite3
import sys
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from . import cards as cards_mod
from .sampler import hermes_root, ro_connect, state_dbs
from .store import batch_rows
from .value_store import (
    MAX_CALIBRATION_PROMPT,
    ValueStore,
    clamp_delivery,
    clamp_score,
    make_item_id,
    value_path,
)

log = logging.getLogger("hermes.plugins.throughput.value")

INTERVAL_S = 60
THREAD_NAME = "throughput-value-scorer"
DEFAULT_LOOKBACK_S = 48 * 3600
MAX_LLM_PER_PASS = 8
MAX_ESTIMATES_PER_PASS = 4
LLM_MAX_TOKENS = 260
LLM_TIER = "fast"
OFF_ENV = "HERMES_VALUE_SCORER_OFF"

INTERACTIVE_SOURCES = frozenset({"desktop", "local", "tui", "cli", "gui", "acp"})
RUNTIME_DISPLAY_KINDS = frozenset({
    "kanban_notice",
    "internal_notification",
    "process_complete",
    "async_delegation_complete",
    "loop_tick",
    "auto_continue",
})
HARD_FAILURE_RUN_STATUSES = frozenset({
    "gave_up",
    "crashed",
    "timed_out",
    "oom_killed",
    "safety_refused",
    "failed",
})
REWORK_RUN_STATUSES = frozenset({"review_requested"})
_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})


def _read_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k:
            out[k] = v
    return out


def aurora_config(root: Optional[Path]) -> Optional[tuple[str, str]]:
    """Return ``(cp_url, token)`` when Aurora Control Plane is enabled for this Hermes root."""
    if os.environ.get("HERMES_AURORA_VALUE", "").strip().lower() in _FALSY:
        return None
    env_file = _read_env_file(Path(root) / "aurora-cp.env") if root else {}

    def _get(key: str) -> str:
        return (os.environ.get(key) or env_file.get(key) or "").strip()

    if _get("HERMES_AURORA_KANBAN").lower() not in _TRUTHY and _get("HERMES_AURORA_THROUGHPUT").lower() not in _TRUTHY:
        return None
    token = _get("HERMES_AURORA_CP_TOKEN") or _get("HERMES_CP_API_TOKEN") or _get("HERMES_CONTROL_PLANE_TOKEN")
    if not token:
        return None
    cp_url = (_get("HERMES_AURORA_CP_URL") or "http://127.0.0.1:8780").rstrip("/")
    return cp_url, token


def aurora_get(
    base_url: str,
    token: str,
    path: str,
    params: Optional[dict[str, Any]] = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    url = base_url.rstrip("/") + path
    if params:
        qs = urlencode({k: v for k, v in params.items() if v is not None})
        if qs:
            url = f"{url}?{qs}"
    req = Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    with urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return data if isinstance(data, dict) else {}


def parse_ts(value: Any) -> Optional[float]:
    """Parse epoch seconds or an ISO-8601 timestamp string into float UTC epoch seconds."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        pass
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _classify_aurora_gw(name: Optional[str], known: Optional[set[str]] = None) -> str:
    if not name:
        return "hub"
    s = str(name).strip()
    if s.startswith("hermes-"):
        s = s[len("hermes-"):]
    return cards_mod.classify(s, known)

# Pure overhead / housekeeping patterns that always settle at 0 without spending an LLM call.
_OVERHEAD_TITLE_PATTERNS = (
    re.compile(r"\bindependent\s+exact-head\s+review\b", re.I),
    re.compile(r"\bexact-head\s+review\b", re.I),
    re.compile(r"\bdelta\s+re-?review\b", re.I),
    re.compile(r"\breconcile\s+retained\b", re.I),
    re.compile(r"\breconcile\s+.*\bskill\b", re.I),
    re.compile(r"\buncommitted\s+hermes-mods\s+edits\b", re.I),
    re.compile(r"\bskills\s+sync\s+needs\s+attention\b", re.I),
    re.compile(r"\bselfheal-probe\b", re.I),
    re.compile(r"\breplan\s+nonconverging\s+card\b", re.I),
    re.compile(r"\bheartbeat\s+check\b", re.I),
)
_NONCONVERGING_RE = re.compile(r"replan\s+nonconverging\s+card\s+(t_[0-9a-f]+)", re.I)
_OOB_STEER_RE = re.compile(r"^\[(?:OOB\s+steer|User\s+steer|Steer)[^\]]*\]\s*", re.I)

ESTIMATE_SYSTEM_PROMPT = """You score engineering/assistant work requests on an anchored 0-10 useful-value scale.
Return ONLY a single JSON object: {"score": <number 0..10>, "rationale": "<short 1-sentence reason>"}.

Anchored rubric:
- 0: Pure overhead, housekeeping, automated review-only check, sync/stash recovery, empty wake, or duplicate.
- 1-2: Trivial/mechanical (typo, tiny config tweak, quick factual lookup or one-liner).
- 3-5: Standard scoped engineering (focused bug fix, small feature, targeted test/PR, solid analysis).
- 6-8: Hard/high-leverage engineering (multi-component feature, deep root-cause debug, tricky concurrency/architecture fix).
- 9-10: Major end-to-end subsystem ship or transformative high-impact milestone.

Judge the expected useful outcome and genuine difficulty, NOT verbosity."""

SETTLE_SYSTEM_PROMPT = """You audit completed engineering/assistant work on an anchored 0-10 useful-value scale.
Return ONLY a single JSON object:
{
  "score": <number 0..10>,
  "delivery_factor": <number 0.0..1.0>,
  "is_self_regression": <boolean>,
  "caused_by": <string task/PR id or null>,
  "rationale": "<short 1-sentence reason>"
}

Anchored rubric for `score` (intrinsic useful value + genuine difficulty if delivered):
- 0: Pure overhead, review-only check, sync/stash recovery, duplicate, no-op, or pure delegation.
- 1-2: Trivial/mechanical (typo, tiny tweak, quick lookup).
- 3-5: Standard scoped engineering (focused bug fix, small feature, targeted PR/tests).
- 6-8: Hard/high-leverage (multi-component feature, deep root-cause debug, tricky architecture/race fix).
- 9-10: Major end-to-end subsystem ship or transformative milestone.

Rules:
- `delivery_factor`: 1.0 = fully delivered/verified, 0.5 = partial/incomplete, 0.0 = no-op, already-done duplicate, wontfix, or failed/abandoned.
- `is_self_regression`: true ONLY if this task is fixing a bug, regression, breakage, or revert introduced by a recent automated/agent change or recent PR (NOT a pre-existing external bug).
- Never mistake token churn or retries for high value. If a parent card's score is provided, score only this child's incremental value so parent+children don't double-count."""


def is_human_message(content: Optional[str], display_kind: Optional[str] = None) -> tuple[bool, str]:
    """Return ``(is_human, cleaned_text)`` dropping Hermes runtime notices by display_kind and prefix."""
    text = (content or "").strip()
    if not text:
        return False, ""
    kind = (display_kind or "").strip()
    if kind in RUNTIME_DISPLAY_KINDS:
        if kind == "internal_notification" and text.startswith("Canonical user decision."):
            return True, text
        return False, ""
    if kind == "steer":
        return True, _OOB_STEER_RE.sub("", text).strip() or text

    # Strip an OOB steer wrapper first (it opens with '[' too, and the text inside is typed).
    m = _OOB_STEER_RE.match(text)
    if m:
        inner = text[m.end():].strip()
        return (bool(inner), inner)

    first = text[0]
    if first in ("[", "<"):
        return False, ""
    # Any pictograph (Unicode category So) or 'ℹ' (U+2139), optional U+FE0F, followed by '[' is a runtime notice.
    if unicodedata.category(first) == "So" or first == "\u2139":
        rest = text[1:]
        if rest.startswith("\ufe0f"):
            rest = rest[1:]
        rest = rest.lstrip()
        if rest.startswith("["):
            return False, ""
    return True, text


def classify_overhead_card(title: str, body: str = "") -> tuple[bool, str]:
    """Fast-path 0-value classifier for pure meta/housekeeping cards (saves LLM calls)."""
    t = (title or "").strip()
    for pat in _OVERHEAD_TITLE_PATTERNS:
        if pat.search(t):
            return True, f"Overhead/housekeeping card ({pat.pattern.replace(chr(92) + 'b', '').replace(chr(92) + 's+', ' ')})"
    return False, ""


def _load_pool_llm():
    """Load sibling ``plugins/pool-llm/pool_llm.py`` safely (registering in sys.modules after exec_module)."""
    key = "throughput_value_pool_llm"
    plugins_dir = Path(__file__).resolve().parents[1]
    path = (plugins_dir / "pool-llm" / "pool_llm.py").resolve()
    existing = sys.modules.get(key)
    if existing is not None and Path(getattr(existing, "__file__", "")).resolve() == path:
        return existing
    if not path.is_file():
        raise ImportError(f"pool-llm not found at {path}")
    spec = importlib.util.spec_from_file_location(key, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return sys.modules.setdefault(key, mod)


LLM_THINKING = {"type": "disabled"}


def default_llm(system: str, user: str) -> tuple[str, str]:
    """Call subscription pool-llm fast tier with thinking disabled; returns ``(text, model_name)``."""
    pool = _load_pool_llm()
    res = pool.complete(
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        provider="anthropic",
        tier=LLM_TIER,
        max_tokens=LLM_MAX_TOKENS,
        thinking=LLM_THINKING,
    )
    text = str((res or {}).get("text") or "")
    model = str((res or {}).get("model") or f"pool:{LLM_TIER}")
    return text, model


def parse_json_object(raw: str) -> Optional[dict[str, Any]]:
    """Extract the first valid JSON object from an LLM response (tolerates markdown fences/prose)."""
    if not raw:
        return None
    s = raw.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s).strip()
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except ValueError:
        pass
    # Scan for a balanced {...} object
    start = s.find("{")
    while start != -1:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(s)):
            ch = s[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            obj = json.loads(s[start:i + 1])
                            if isinstance(obj, dict):
                                return obj
                        except ValueError:
                            break
        start = s.find("{", start + 1)
    return None


def _calibration_block(examples: list[dict[str, Any]]) -> str:
    if not examples:
        return ""
    lines = ["Human calibration anchors (match the user's taste shown here):"]
    for ex in examples[:MAX_CALIBRATION_PROMPT]:
        reason = f" — {ex['reason']}" if ex.get("reason") else ""
        lines.append(f"- [{ex['kind']}] {ex['title'][:120]} => score {ex['new_score']}/10{reason}")
    return "\n".join(lines) + "\n\n"


def _extract_completion_summary(conn: sqlite3.Connection, task_id: str, result_col: Optional[str]) -> str:
    parts: list[str] = []
    if result_col and str(result_col).strip():
        parts.append(str(result_col).strip()[:500])
    try:
        ev = conn.execute(
            "SELECT kind, payload FROM task_events WHERE task_id=? AND kind IN ('completed', 'worker_result') "
            "ORDER BY id DESC LIMIT 3",
            (task_id,),
        ).fetchall()
        for kind, payload in ev:
            if not payload:
                continue
            try:
                j = json.loads(payload)
            except (TypeError, ValueError):
                continue
            if isinstance(j, dict):
                txt = j.get("summary") or j.get("last_output") or ""
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip()[:500])
                    break
    except sqlite3.Error:
        pass
    if not parts:
        try:
            row = conn.execute(
                "SELECT body FROM task_comments WHERE task_id=? ORDER BY id DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            if row and row[0]:
                parts.append(str(row[0]).strip()[:500])
        except sqlite3.Error:
            pass
    return "\n".join(parts)[:800]


def _extract_session_context(conn: sqlite3.Connection, session_id: str) -> tuple[str, str, int]:
    """Return ``(first_human_request, last_assistant_reply, human_turn_count)`` for a session."""
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)")}
    except sqlite3.Error:
        return "", "", 0
    has_dk = "display_kind" in cols
    sql = (
        f"SELECT role, content, {'display_kind' if has_dk else 'NULL'} "
        "FROM messages WHERE session_id=? AND role IN ('user', 'assistant') ORDER BY id ASC LIMIT 80"
    )
    try:
        rows = conn.execute(sql, (session_id,)).fetchall()
    except sqlite3.Error:
        return "", "", 0
    human_msgs: list[str] = []
    last_assistant = ""
    for role, content, dk in rows:
        if role == "user":
            ok, cleaned = is_human_message(content, dk)
            if ok and cleaned:
                human_msgs.append(cleaned)
        elif role == "assistant" and content and str(content).strip():
            last_assistant = str(content).strip()
    if not human_msgs:
        return "", last_assistant[:500], 0
    # First request + latest human follow-up if multi-turn
    req = human_msgs[0][:600]
    if len(human_msgs) > 1:
        req = f"{req}\n[Latest user follow-up]: {human_msgs[-1][:300]}"
    return req, last_assistant[:600], len(human_msgs)


def _parse_outcome(outcome_json: Optional[str]) -> tuple[Optional[str], str, Optional[float]]:
    if not outcome_json:
        return None, "", None
    try:
        j = json.loads(outcome_json)
    except (TypeError, ValueError):
        return None, "", None
    if not isinstance(j, dict):
        return None, "", None
    kind = j.get("kind")
    summary = str(j.get("summary") or "")
    at = j.get("at")
    at_f = float(at) if isinstance(at, (int, float)) else None
    return (str(kind) if kind else None), summary, at_f


class ValueScorer:
    """Scans Kanban replicas & local session DBs, records deterministic penalties, and runs bounded LLM scoring."""

    def __init__(
        self,
        root: Path,
        store: Optional[ValueStore] = None,
        *,
        llm: Optional[Callable[[str, str], tuple[str, str]]] = None,
        replica_dir: Optional[Path] = None,
        known_machines: Optional[Callable[[], Optional[set[str]]]] = None,
        local_gateway: Optional[Callable[[], str]] = None,
        clock: Callable[[], float] = time.time,
        max_llm_per_pass: int = MAX_LLM_PER_PASS,
        aurora_fetcher: Optional[Callable[[str, Optional[dict[str, Any]]], dict[str, Any]]] = None,
    ):
        self.root = Path(root)
        self.store = store or ValueStore(value_path(self.root))
        self.llm = llm or default_llm
        self.replica_dir = Path(replica_dir) if replica_dir else None
        self.known_machines = known_machines or (lambda: None)
        self.local_gateway = local_gateway or (lambda: "local")
        self.clock = clock
        self.max_llm_per_pass = max_llm_per_pass
        self.aurora_fetcher = aurora_fetcher
        self._last_prune = 0.0

    def _aurora_get(self, path: str, params: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
        if self.aurora_fetcher is not None:
            return self.aurora_fetcher(path, params)
        if self.replica_dir is not None:
            return None
        cfg = aurora_config(self.root)
        if cfg is None:
            return None
        return aurora_get(cfg[0], cfg[1], path, params=params, timeout=5.0)

    def _aurora_enabled(self) -> bool:
        if self.aurora_fetcher is not None:
            return True
        if self.replica_dir is not None:
            return False
        return aurora_config(self.root) is not None

    def _read_cards_aurora(self, since: float, now: float) -> tuple[list[dict[str, Any]], set[str], int]:
        """Read cards, links, and deterministic run penalties from Aurora Control Plane."""
        known = self.known_machines()
        raw_by_id: dict[str, dict[str, Any]] = {}
        for params in (
            {"status": "done", "limit": 500},
            {"status": "archived", "limit": 500},
            {"include_terminal": "false", "limit": 500},
        ):
            try:
                resp = self._aurora_get("/v1/cards", params)
            except Exception as exc:
                log.debug("value_scorer: aurora /v1/cards failed: %s", exc)
                continue
            for card in (resp or {}).get("cards") or []:
                if isinstance(card, dict) and card.get("id"):
                    raw_by_id[str(card["id"])] = card

        delegated_sessions: set[str] = set()
        cards_out: list[dict[str, Any]] = []
        penalties_recorded = 0
        existing_items = self.store.get_items(make_item_id("card", tid) for tid in raw_by_id)
        detail_fetches = 0

        for tid, card in raw_by_id.items():
            owner_sid = card.get("owning_session_id")
            if owner_sid:
                delegated_sessions.add(str(owner_sid))
            created_at = parse_ts(card.get("created_at")) or now
            completed_at = parse_ts(card.get("completed_at"))
            updated_at = parse_ts(card.get("updated_at")) or created_at
            if max(created_at, completed_at or 0.0, updated_at) < since:
                continue

            status = str(card.get("status") or "")
            title = str(card.get("title") or "")
            body = str(card.get("body") or "")[:800]
            result_txt = str(card.get("result") or "").strip()
            cons_fail = int(card.get("consecutive_failures") or 0)
            meta = card.get("metadata") if isinstance(card.get("metadata"), dict) else {}
            gw_raw = card.get("lease_owner") or meta.get("worker_id") or meta.get("created_on")
            item_id = make_item_id("card", tid)
            ex = existing_items.get(item_id)

            # Lazily inspect card detail when we need run worker/summary or failure run records (bounded).
            need_detail = (
                detail_fetches < 30
                and (
                    cons_fail > 0
                    or (completed_at is not None and status in ("done", "archived") and (not result_txt or not gw_raw)
                        and (not ex or ex["status"] not in ("settled", "skipped")))
                )
            )
            runs: list[dict[str, Any]] = []
            comments: list[dict[str, Any]] = []
            if need_detail:
                detail_fetches += 1
                try:
                    det = self._aurora_get(f"/v1/cards/{tid}") or {}
                    runs = det.get("runs") or []
                    comments = det.get("comments") or []
                except Exception:
                    runs, comments = [], []

            if not gw_raw and runs:
                gw_raw = runs[0].get("worker_id")
            gw = _classify_aurora_gw(gw_raw, known)

            summary = result_txt[:800]
            if not summary and runs:
                summary = str(runs[0].get("summary") or runs[0].get("error") or "").strip()[:800]
            if not summary and comments:
                summary = str(comments[-1].get("body") or "").strip()[:800]

            parent_raw = meta.get("parent_id")
            cards_out.append({
                "item_id": item_id,
                "raw_id": tid,
                "kind": "card",
                "title": title,
                "body": body,
                "status": status,
                "created_at": created_at,
                "completed_at": completed_at if status in ("done", "archived") else None,
                "gateway": gw,
                "parent_id": make_item_id("card", str(parent_raw)) if parent_raw else None,
                "summary": summary,
                "consecutive_failures": cons_fail,
            })

            # Non-converging replan card -> rework penalty on referenced card.
            m_nc = _NONCONVERGING_RE.search(title)
            if m_nc:
                ref_tid = m_nc.group(1)
                if self.store.record_event(
                    f"rework:card:{ref_tid}:nonconverging:{tid}",
                    item_id=make_item_id("card", ref_tid),
                    item_kind="card",
                    event_kind="rework",
                    delta=-1.5,
                    raw_score=1.5,
                    gateway=gw,
                    title=title,
                    rationale=f"Non-converging card triggered replan ({tid})",
                    created_at=created_at,
                ):
                    penalties_recorded += 1

            # Abandoned failed card.
            if status == "archived" and cons_fail >= 2 and completed_at is not None:
                is_ov, _ = classify_overhead_card(title, body)
                if not is_ov:
                    base = float(ex["est_value"]) if (ex and ex.get("est_value") is not None) else 3.0
                    pen = -min(5.0, max(1.5, round(0.6 * base, 1)))
                    if self.store.record_event(
                        f"failure:card:{tid}:abandoned",
                        item_id=item_id,
                        item_kind="card",
                        event_kind="failure",
                        delta=pen,
                        raw_score=abs(pen),
                        gateway=gw,
                        title=title,
                        rationale=f"Archived after {cons_fail} consecutive failures",
                        created_at=completed_at,
                    ):
                        penalties_recorded += 1

            # Run-level failure/rework penalties from card detail runs.
            if runs:
                is_ov, _ = classify_overhead_card(title, body)
                if not is_ov:
                    for run in runs:
                        rid = str(run.get("id") or "")
                        rstat = str(run.get("status") or "").lower()
                        rout = str(run.get("outcome") or "").lower()
                        rts = parse_ts(run.get("ended_at")) or parse_ts(run.get("started_at")) or updated_at
                        if not rid or rts < since:
                            continue
                        rgw = _classify_aurora_gw(run.get("worker_id") or gw_raw, known)
                        if rstat in HARD_FAILURE_RUN_STATUSES or rout in HARD_FAILURE_RUN_STATUSES:
                            base = float(ex["est_value"]) if (ex and ex.get("est_value") is not None) else 3.0
                            pen = -min(4.0, max(1.0, round(0.5 * base, 1)))
                            if self.store.record_event(
                                f"failure:card:{tid}:run:{rid}",
                                item_id=item_id,
                                item_kind="card",
                                event_kind="failure",
                                delta=pen,
                                raw_score=abs(pen),
                                gateway=rgw,
                                title=title,
                                rationale=f"Card run failed ({rout or rstat})",
                                created_at=rts,
                            ):
                                penalties_recorded += 1
                        elif rstat in REWORK_RUN_STATUSES or rout in REWORK_RUN_STATUSES:
                            if self.store.record_event(
                                f"rework:card:{tid}:run:{rid}",
                                item_id=item_id,
                                item_kind="card",
                                event_kind="rework",
                                delta=-1.5,
                                raw_score=1.5,
                                gateway=rgw,
                                title=title,
                                rationale="Review requested rework on card",
                                created_at=rts,
                            ):
                                penalties_recorded += 1

        return cards_out, delegated_sessions, penalties_recorded

    def _aurora_session_messages(self, session_id: str, preview: str = "") -> tuple[str, str, int]:
        try:
            resp = self._aurora_get(f"/v1/sessions/{session_id}/messages", {"limit": 40}) or {}
        except Exception:
            resp = {}
        msgs = resp.get("messages") or []
        human_msgs: list[str] = []
        last_assistant = ""
        for m in msgs:
            role = str(m.get("role") or "")
            content = m.get("content")
            dk = m.get("display_kind") or (m.get("metadata") or {}).get("display_kind")
            if role == "user":
                ok, cleaned = is_human_message(content, dk)
                if ok and cleaned:
                    human_msgs.append(cleaned)
            elif role == "assistant" and content and str(content).strip():
                last_assistant = str(content).strip()
        if not human_msgs and preview:
            ok, cleaned = is_human_message(preview, None)
            if ok and cleaned:
                human_msgs.append(cleaned)
        if not human_msgs:
            return "", last_assistant[:500], 0
        req = human_msgs[0][:600]
        if len(human_msgs) > 1:
            req = f"{req}\n[Latest user follow-up]: {human_msgs[-1][:300]}"
        return req, last_assistant[:600], len(human_msgs)

    def _read_sessions_aurora(self, since: float, now: float, delegated: set[str]) -> tuple[list[dict[str, Any]], int]:
        """Read interactive sessions from Aurora Control Plane (ordered by last_activity)."""
        gw = self.local_gateway()
        sessions_out: list[dict[str, Any]] = []
        penalties_recorded = 0
        try:
            resp = self._aurora_get(
                "/v1/sessions",
                {
                    "sources": ",".join(sorted(INTERACTIVE_SOURCES)),
                    "order": "last_activity",
                    "limit": 80,
                },
            )
        except Exception as exc:
            log.debug("value_scorer: aurora /v1/sessions failed: %s", exc)
            return sessions_out, 0

        rows = (resp or {}).get("sessions") or []
        existing_items = self.store.get_items(make_item_id("session", str(r.get("id") or "")) for r in rows if r.get("id"))

        for s in rows:
            sid_str = str(s.get("id") or "")
            if not sid_str or sid_str.startswith("kanban_owner_"):
                continue
            source = str(s.get("source") or "")
            if source not in INTERACTIVE_SOURCES:
                continue
            started_at = parse_ts(s.get("started_at")) or now
            ended_at = parse_ts(s.get("ended_at"))
            last_act = parse_ts(s.get("last_activity_at")) or ended_at or started_at
            if max(started_at, ended_at or 0.0, last_act) < since:
                continue

            title = str(s.get("title") or "")
            meta = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
            outcome = s.get("outcome") if isinstance(s.get("outcome"), dict) else (meta.get("outcome") if isinstance(meta.get("outcome"), dict) else {})
            out_kind = str(outcome.get("kind") or "") if outcome else ""
            out_summary = str(outcome.get("summary") or "") if outcome else ""
            out_at = parse_ts(outcome.get("at")) if outcome else None

            completed_at: Optional[float] = None
            if out_kind == "done":
                completed_at = out_at or ended_at or last_act
            elif ended_at is not None:
                completed_at = ended_at

            item_id = make_item_id("session", sid_str)

            # Rewind rework penalties if recorded in metadata.
            rw = min(3, int(meta.get("rewind_count") or s.get("rewind_count") or 0))
            if rw > 0:
                rw_ts = float(completed_at or last_act or now)
                for idx in range(1, rw + 1):
                    if self.store.record_event(
                        f"rework:session:{sid_str}:rewind:{idx}",
                        item_id=item_id,
                        item_kind="session",
                        event_kind="rework",
                        delta=-1.0,
                        raw_score=1.0,
                        gateway=gw,
                        title=title or sid_str,
                        rationale=f"Session rewound by user (#{idx})",
                        created_at=rw_ts,
                    ):
                        penalties_recorded += 1

            if sid_str in delegated:
                ex = existing_items.get(item_id)
                if not ex or ex["status"] != "delegated":
                    self.store.upsert_item(
                        item_id,
                        kind="session",
                        title=title or sid_str,
                        gateway=gw,
                        created_at=started_at,
                        completed_at=completed_at,
                        est_value=0.0,
                        settled_value=0.0,
                        delivery_factor=1.0,
                        rationale="Delegated to Kanban cards (value captured by spawned cards)",
                        status="delegated",
                        scorer_model="deterministic",
                        now=now,
                    )
                continue

            ex = existing_items.get(item_id)
            if ex and ex["status"] in ("settled", "skipped", "delegated"):
                continue

            sessions_out.append({
                "item_id": item_id,
                "raw_id": sid_str,
                "kind": "session",
                "title": title or sid_str,
                "body": str(meta.get("preview") or "")[:600],
                "status": "done" if completed_at is not None else "open",
                "created_at": started_at,
                "completed_at": completed_at,
                "gateway": gw,
                "parent_id": None,
                "summary": out_summary,
                "_aurora_session": True,
                "_preview": str(meta.get("preview") or ""),
            })

        return sessions_out, penalties_recorded

    def _hydrate_aurora_session(self, item: dict[str, Any], now: float) -> bool:
        """Lazily load human messages for an Aurora session right before LLM scoring. False = skip (notice-only)."""
        if not item.get("_aurora_session"):
            return True
        req, reply, human_count = self._aurora_session_messages(item["raw_id"], item.get("_preview", ""))
        if human_count == 0:
            if item.get("completed_at") is not None:
                self.store.upsert_item(
                    item["item_id"],
                    kind="session",
                    title=item["title"],
                    gateway=item["gateway"],
                    created_at=item["created_at"],
                    completed_at=item.get("completed_at"),
                    est_value=0.0,
                    settled_value=0.0,
                    delivery_factor=0.0,
                    rationale="No human-typed request (automated/notice-only session)",
                    status="skipped",
                    scorer_model="deterministic",
                    now=now,
                )
            return False
        item["body"] = req
        if not item.get("summary"):
            item["summary"] = reply
        if not item.get("title") or item["title"] == item["raw_id"]:
            item["title"] = req[:80]
        return True

    def score_session_now(self, session_id: str) -> bool:
        """On-demand score for one focused session (called asynchronously when an unscored session is opened)."""
        now = self.clock()
        sid_str = str(session_id or "").strip()
        if sid_str.startswith("session:"):
            sid_str = sid_str[len("session:"):]
        if not sid_str or sid_str.startswith("kanban_owner_"):
            return False
        item_id = make_item_id("session", sid_str)
        ex = self.store.get_item(item_id)
        if ex and ex["status"] in ("settled", "skipped", "delegated", "estimated"):
            return False

        # Check Aurora first if enabled.
        gw = self.local_gateway()
        item: Optional[dict[str, Any]] = None
        if self._aurora_enabled():
            try:
                cards_resp = self._aurora_get("/v1/cards", {"owning_session_id": sid_str, "include_terminal": "true", "limit": 5}) or {}
                if cards_resp.get("cards"):
                    self.store.upsert_item(
                        item_id, kind="session", title=sid_str, gateway=gw,
                        created_at=now, est_value=0.0, settled_value=0.0, delivery_factor=1.0,
                        rationale="Delegated to Kanban cards (value captured by spawned cards)",
                        status="delegated", scorer_model="deterministic", now=now,
                    )
                    return True
                s_resp = self._aurora_get(f"/v1/sessions/{sid_str}") or {}
                s = s_resp.get("session") if isinstance(s_resp.get("session"), dict) else None
                if s and str(s.get("source") or "") in INTERACTIVE_SOURCES:
                    meta = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
                    outcome = s.get("outcome") if isinstance(s.get("outcome"), dict) else (meta.get("outcome") if isinstance(meta.get("outcome"), dict) else {})
                    out_kind = str(outcome.get("kind") or "") if outcome else ""
                    out_summary = str(outcome.get("summary") or "") if outcome else ""
                    out_at = parse_ts(outcome.get("at")) if outcome else None
                    started_at = parse_ts(s.get("started_at")) or now
                    ended_at = parse_ts(s.get("ended_at"))
                    last_act = parse_ts(s.get("last_activity_at")) or ended_at or started_at
                    completed_at = (out_at or ended_at or last_act) if out_kind == "done" else ended_at
                    item = {
                        "item_id": item_id,
                        "raw_id": sid_str,
                        "kind": "session",
                        "title": str(s.get("title") or sid_str),
                        "body": str(meta.get("preview") or "")[:600],
                        "status": "done" if completed_at is not None else "open",
                        "created_at": started_at,
                        "completed_at": completed_at,
                        "gateway": gw,
                        "parent_id": None,
                        "summary": out_summary,
                        "_aurora_session": True,
                        "_preview": str(meta.get("preview") or ""),
                    }
            except Exception as exc:
                log.debug("value_scorer: on-demand aurora lookup failed for %s: %s", sid_str, exc)

        # Fallback: look up in local SQLite state.db files.
        if item is None:
            for db in state_dbs(self.root):
                try:
                    c = ro_connect(db)
                except sqlite3.Error:
                    continue
                try:
                    scols = {r[1] for r in c.execute("PRAGMA table_info(sessions)")}
                    if "id" not in scols:
                        continue
                    has_out = "outcome_json" in scols and "outcome_at" in scols
                    src_expr = "source" if "source" in scols else "'desktop'"
                    title_expr = "title" if "title" in scols else "''"
                    out_expr = "outcome_json" if has_out else "NULL"
                    out_at_expr = "outcome_at" if has_out else "NULL"
                    row = c.execute(
                        f"SELECT id, {src_expr}, {title_expr}, started_at, ended_at, {out_expr}, {out_at_expr} "
                        "FROM sessions WHERE id=?",
                        (sid_str,),
                    ).fetchone()
                    if not row or str(row[1] or "") not in INTERACTIVE_SOURCES:
                        continue
                    req, reply, human_count = _extract_session_context(c, sid_str)
                    if human_count == 0:
                        continue
                    out_kind, out_summary, out_at = _parse_outcome(row[5])
                    completed_at = float(out_at or row[6] or row[4] or now) if out_kind == "done" else (None if row[4] is None else float(row[4]))
                    item = {
                        "item_id": item_id,
                        "raw_id": sid_str,
                        "kind": "session",
                        "title": str(row[2] or req[:80]),
                        "body": req,
                        "status": "done" if completed_at is not None else "open",
                        "created_at": float(row[3] or now),
                        "completed_at": completed_at,
                        "gateway": gw,
                        "parent_id": None,
                        "summary": out_summary or reply,
                    }
                    break
                except sqlite3.Error:
                    continue
                finally:
                    c.close()

        if item is None:
            return False
        if not self._hydrate_aurora_session(item, now):
            return False
        calibrations = self.store.calibration_examples()
        if item.get("completed_at") is not None:
            return self._score_settle(item, calibrations, now)
        return self._score_estimate(item, calibrations, now)

    def _replica_dbs(self) -> list[Path]:
        if self.replica_dir is not None:
            return sorted(self.replica_dir.glob("*.db"))
        return cards_mod.replica_paths(self.root)

    def _read_cards_and_penalties(self, since: float, now: float) -> tuple[list[dict[str, Any]], set[str], int]:
        """Read cards, links, and deterministic card failure/rework penalties from Kanban replicas."""
        known = self.known_machines()
        dbs = self._replica_dbs()
        cards_out: list[dict[str, Any]] = []
        delegated_sessions: set[str] = set()
        penalties_recorded = 0

        for db in dbs:
            try:
                c = ro_connect(db)
            except sqlite3.Error:
                continue
            try:
                tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "tasks" not in tables:
                    continue
                tcols = {r[1] for r in c.execute("PRAGMA table_info(tasks)")}
                # Delegated chat sessions (any session that created a card).
                if "task_chat_links" in tables:
                    for (sid,) in c.execute("SELECT DISTINCT chat_session FROM task_chat_links WHERE kind='created'"):
                        if sid:
                            delegated_sessions.add(str(sid))

                # Parent map for subtasks.
                parent_map: dict[str, str] = {}
                if "task_links" in tables:
                    for pid, cid in c.execute("SELECT parent_id, child_id FROM task_links"):
                        if pid and cid:
                            parent_map[str(cid)] = str(pid)

                # Learn boot_map for macOS claims.
                rows = c.execute(
                    "SELECT id, title, COALESCE(body, ''), status, created_at, completed_at, "
                    f"{'created_on' if 'created_on' in tcols else 'NULL'}, "
                    f"{'result' if 'result' in tcols else 'NULL'}, "
                    f"{'consecutive_failures' if 'consecutive_failures' in tcols else '0'} "
                    "FROM tasks WHERE created_at >= ? OR (completed_at IS NOT NULL AND completed_at >= ?)",
                    (since, since),
                ).fetchall()
                if not rows:
                    continue

                done_ids = [r[0] for r in rows if r[5] is not None and r[3] in ("done", "archived")]
                claims_raw = cards_mod._last_claims(c, done_ids) if (done_ids and "task_events" in tables) else {}
                parsed_claims = {tid: cards_mod.parse_claim(p) for tid, p in claims_raw.items()}
                votes = []
                by_id = {r[0]: r for r in rows}
                for tid, (h, lk) in parsed_claims.items():
                    uid = cards_mod.boot_uuid(lk)
                    if uid and not h:
                        votes.append((uid, by_id[tid][6]))
                bmap = cards_mod.learn_boot_map(votes, known)

                existing_items = self.store.get_items(make_item_id("card", r[0]) for r in rows)

                for tid, title, body, status, created_at, completed_at, created_on, result_col, cons_fail in rows:
                    item_id = make_item_id("card", tid)
                    if tid in parsed_claims:
                        h, lk = parsed_claims[tid]
                        gw = cards_mod.attribute(h, lk, bmap, known)
                    else:
                        gw = cards_mod.classify(created_on, known)
                    summary = ""
                    if completed_at is not None and status in ("done", "archived"):
                        ex = existing_items.get(item_id)
                        if not ex or ex["status"] not in ("settled", "skipped"):
                            summary = _extract_completion_summary(c, tid, result_col)

                    cards_out.append({
                        "item_id": item_id,
                        "raw_id": str(tid),
                        "kind": "card",
                        "title": str(title or ""),
                        "body": str(body or "")[:800],
                        "status": str(status or ""),
                        "created_at": float(created_at or now),
                        "completed_at": None if completed_at is None else float(completed_at),
                        "gateway": gw,
                        "parent_id": make_item_id("card", parent_map[str(tid)]) if str(tid) in parent_map else None,
                        "summary": summary,
                        "consecutive_failures": int(cons_fail or 0),
                    })

                    # Non-converging replan card signals rework on the referenced task.
                    m_nc = _NONCONVERGING_RE.search(str(title or ""))
                    if m_nc:
                        ref_tid = m_nc.group(1)
                        ev_id = f"rework:card:{ref_tid}:nonconverging:{tid}"
                        if self.store.record_event(
                            ev_id,
                            item_id=make_item_id("card", ref_tid),
                            item_kind="card",
                            event_kind="rework",
                            delta=-1.5,
                            raw_score=1.5,
                            gateway=gw,
                            title=str(title or ""),
                            rationale=f"Non-converging card triggered replan ({tid})",
                            created_at=float(created_at or now),
                        ):
                            penalties_recorded += 1

                    # Abandoned card after repeated failures.
                    if status == "archived" and int(cons_fail or 0) >= 2 and completed_at is not None:
                        is_ov, _ = classify_overhead_card(str(title or ""), str(body or ""))
                        if not is_ov:
                            ex = existing_items.get(item_id)
                            base = float(ex["est_value"]) if (ex and ex.get("est_value") is not None) else 3.0
                            pen = -min(5.0, max(1.5, round(0.6 * base, 1)))
                            if self.store.record_event(
                                f"failure:card:{tid}:abandoned",
                                item_id=item_id,
                                item_kind="card",
                                event_kind="failure",
                                delta=pen,
                                raw_score=abs(pen),
                                gateway=gw,
                                title=str(title or ""),
                                rationale=f"Archived after {int(cons_fail)} consecutive failures",
                                created_at=float(completed_at),
                            ):
                                penalties_recorded += 1

                # Deterministic run-level failures and review rejections.
                if "task_runs" in tables:
                    rcols = {r[1] for r in c.execute("PRAGMA table_info(task_runs)")}
                    ts_col = "ended_at" if "ended_at" in rcols else ("finished_at" if "finished_at" in rcols else "started_at")
                    if ts_col in rcols:
                        all_statuses = tuple(sorted(HARD_FAILURE_RUN_STATUSES | REWORK_RUN_STATUSES))
                        marks = ",".join("?" * len(all_statuses))
                        run_rows = c.execute(
                            f"SELECT r.id, r.task_id, r.status, COALESCE(r.{ts_col}, t.created_at), "
                            f"t.title, {'t.created_on' if 'created_on' in tcols else 'NULL'}, r.claim_lock "
                            f"FROM task_runs r JOIN tasks t ON t.id = r.task_id "
                            f"WHERE r.status IN ({marks}) AND COALESCE(r.{ts_col}, t.created_at) >= ?",
                            (*all_statuses, since),
                        ).fetchall()
                        if run_rows:
                            run_ev_ids = []
                            for rid, tid, rstat, rts, title, created_on, lock in run_rows:
                                ev_kind = "failure" if rstat in HARD_FAILURE_RUN_STATUSES else "rework"
                                run_ev_ids.append(f"{ev_kind}:card:{tid}:run:{rid}")
                            already = self.store.existing_event_ids(run_ev_ids)
                            for (rid, tid, rstat, rts, title, created_on, lock), ev_id in zip(run_rows, run_ev_ids):
                                if ev_id in already:
                                    continue
                                is_ov, _ = classify_overhead_card(str(title or ""))
                                if is_ov:
                                    continue
                                item_id = make_item_id("card", tid)
                                ex = existing_items.get(item_id) or self.store.get_item(item_id)
                                gw = cards_mod.attribute(None, lock, bmap, known) if lock else cards_mod.classify(created_on, known)
                                if rstat in HARD_FAILURE_RUN_STATUSES:
                                    base = float(ex["est_value"]) if (ex and ex.get("est_value") is not None) else 3.0
                                    pen = -min(4.0, max(1.0, round(0.5 * base, 1)))
                                    ev_kind = "failure"
                                    why = f"Card run failed ({rstat})"
                                else:
                                    pen = -1.5
                                    ev_kind = "rework"
                                    why = "Review requested rework on card"
                                if self.store.record_event(
                                    ev_id,
                                    item_id=item_id,
                                    item_kind="card",
                                    event_kind=ev_kind,
                                    delta=pen,
                                    raw_score=abs(pen),
                                    gateway=gw,
                                    title=str(title or ""),
                                    rationale=why,
                                    created_at=float(rts or now),
                                ):
                                    penalties_recorded += 1
            except sqlite3.Error as exc:
                log.debug("value_scorer: replica %s unreadable: %s", db, exc)
            finally:
                c.close()

        return cards_out, delegated_sessions, penalties_recorded

    def _read_sessions_and_penalties(self, since: float, now: float, delegated: set[str]) -> tuple[list[dict[str, Any]], int]:
        """Read interactive sessions and rewind rework penalties from local ``state.db`` files."""
        gw = self.local_gateway()
        sessions_out: list[dict[str, Any]] = []
        penalties_recorded = 0

        for db in state_dbs(self.root):
            try:
                c = ro_connect(db)
            except sqlite3.Error:
                continue
            try:
                scols = {r[1] for r in c.execute("PRAGMA table_info(sessions)")}
                if "id" not in scols or "started_at" not in scols:
                    continue
                has_outcome = "outcome_json" in scols and "outcome_at" in scols
                has_rewind = "rewind_count" in scols
                has_title = "title" in scols
                has_source = "source" in scols
                src_expr = "source" if has_source else "'desktop'"
                title_expr = "title" if has_title else "''"
                out_expr = "outcome_json" if has_outcome else "NULL"
                out_at_expr = "outcome_at" if has_outcome else "NULL"
                rw_expr = "rewind_count" if has_rewind else "0"
                rows = c.execute(
                    f"SELECT id, {src_expr}, {title_expr}, started_at, ended_at, {out_expr}, {out_at_expr}, {rw_expr} "
                    "FROM sessions WHERE started_at >= ? OR (ended_at IS NOT NULL AND ended_at >= ?) "
                    + ("OR (outcome_at IS NOT NULL AND outcome_at >= ?)" if has_outcome else ""),
                    (since, since, since) if has_outcome else (since, since),
                ).fetchall()
                existing_items = self.store.get_items(make_item_id("session", r[0]) for r in rows)
                for sid, source, title, started_at, ended_at, outcome_json, outcome_at, rewind_count in rows:
                    if str(source or "") not in INTERACTIVE_SOURCES:
                        continue
                    sid_str = str(sid)
                    if sid_str.startswith("kanban_owner_"):
                        continue
                    item_id = make_item_id("session", sid_str)
                    ts_start = float(started_at or now)
                    out_kind, out_summary, out_at = _parse_outcome(outcome_json)
                    completed_at: Optional[float] = None
                    if out_kind == "done":
                        completed_at = float(out_at or outcome_at or ended_at or now)
                    elif ended_at is not None:
                        completed_at = float(ended_at)

                    # Rewind rework penalties (capped at 3 per session).
                    rw = min(3, int(rewind_count or 0))
                    if rw > 0:
                        rw_ts = float(completed_at or outcome_at or now)
                        for idx in range(1, rw + 1):
                            if self.store.record_event(
                                f"rework:session:{sid_str}:rewind:{idx}",
                                item_id=item_id,
                                item_kind="session",
                                event_kind="rework",
                                delta=-1.0,
                                raw_score=1.0,
                                gateway=gw,
                                title=str(title or sid_str),
                                rationale=f"Session rewound by user (#{idx})",
                                created_at=rw_ts,
                            ):
                                penalties_recorded += 1

                    # Sessions that created Kanban cards delegate their value to those cards.
                    if sid_str in delegated:
                        ex = existing_items.get(item_id)
                        if not ex or ex["status"] != "delegated":
                            self.store.upsert_item(
                                item_id,
                                kind="session",
                                title=str(title or sid_str),
                                gateway=gw,
                                created_at=ts_start,
                                completed_at=completed_at,
                                est_value=0.0,
                                settled_value=0.0,
                                delivery_factor=1.0,
                                rationale="Delegated to Kanban cards (value captured by spawned cards)",
                                status="delegated",
                                scorer_model="deterministic",
                                now=now,
                            )
                        continue

                    ex = existing_items.get(item_id)
                    if ex and ex["status"] in ("settled", "skipped", "delegated"):
                        continue
                    req, reply, human_count = _extract_session_context(c, sid_str)
                    if human_count == 0:
                        if completed_at is not None:
                            self.store.upsert_item(
                                item_id,
                                kind="session",
                                title=str(title or sid_str),
                                gateway=gw,
                                created_at=ts_start,
                                completed_at=completed_at,
                                est_value=0.0,
                                settled_value=0.0,
                                delivery_factor=0.0,
                                rationale="No human-typed request (automated/notice-only session)",
                                status="skipped",
                                scorer_model="deterministic",
                                now=now,
                            )
                        continue

                    sessions_out.append({
                        "item_id": item_id,
                        "raw_id": sid_str,
                        "kind": "session",
                        "title": str(title or req[:80]),
                        "body": req,
                        "status": "done" if completed_at is not None else "open",
                        "created_at": ts_start,
                        "completed_at": completed_at,
                        "gateway": gw,
                        "parent_id": None,
                        "summary": out_summary or reply,
                    })
            except sqlite3.Error as exc:
                log.debug("value_scorer: state db %s unreadable: %s", db, exc)
            finally:
                c.close()

        return sessions_out, penalties_recorded

    def _score_estimate(self, item: dict[str, Any], calibrations: list[dict[str, Any]], now: float) -> bool:
        parent_line = ""
        if item.get("parent_id"):
            parent = self.store.get_item(item["parent_id"])
            if parent and (parent.get("settled_value") is not None or parent.get("est_value") is not None):
                ps = parent.get("settled_value") if parent.get("settled_value") is not None else parent.get("est_value")
                parent_line = f"Parent item ({parent['title'][:100]}) score: {ps}/10\n"
        user_prompt = (
            _calibration_block(calibrations)
            + f"Item kind: {item['kind']}\n"
            + f"Title: {item['title'][:200]}\n"
            + parent_line
            + f"Request / Description:\n{item.get('body', '')[:700]}\n"
        )
        try:
            raw, model = self.llm(ESTIMATE_SYSTEM_PROMPT, user_prompt)
            parsed = parse_json_object(raw)
            if not parsed or "score" not in parsed:
                raise ValueError(f"unparseable estimate JSON: {raw[:120]!r}")
            score = clamp_score(parsed["score"])
            rationale = str(parsed.get("rationale") or "").strip()[:400]
        except Exception as exc:
            log.debug("value_scorer: estimate failed for %s: %s", item["item_id"], exc)
            self.store.mark_retry(
                item["item_id"],
                kind=item["kind"],
                title=item["title"],
                gateway=item["gateway"],
                created_at=item["created_at"],
                completed_at=item.get("completed_at"),
                now=now,
            )
            return False

        self.store.upsert_item(
            item["item_id"],
            kind=item["kind"],
            title=item["title"],
            gateway=item["gateway"],
            parent_id=item.get("parent_id"),
            created_at=item["created_at"],
            est_value=score,
            rationale=rationale,
            status="estimated",
            scorer_model=model,
            retry_after=0.0,
            attempts=0,
            now=now,
        )
        return True

    def _score_settle(self, item: dict[str, Any], calibrations: list[dict[str, Any]], now: float) -> bool:
        ex = self.store.get_item(item["item_id"])
        est_line = f"Initial estimate at start: {ex['est_value']}/10\n" if (ex and ex.get("est_value") is not None) else ""
        parent_line = ""
        if item.get("parent_id"):
            parent = self.store.get_item(item["parent_id"])
            if parent and (parent.get("settled_value") is not None or parent.get("est_value") is not None):
                ps = parent.get("settled_value") if parent.get("settled_value") is not None else parent.get("est_value")
                parent_line = f"Parent item ({parent['title'][:100]}) score: {ps}/10\n"

        user_prompt = (
            _calibration_block(calibrations)
            + f"Item kind: {item['kind']} (terminal status: {item.get('status', 'done')})\n"
            + f"Title: {item['title'][:200]}\n"
            + est_line
            + parent_line
            + f"Request / Description:\n{item.get('body', '')[:700]}\n\n"
            + f"Completion Summary / Evidence:\n{item.get('summary', '')[:700] or '(no summary text)'}\n"
        )
        try:
            raw, model = self.llm(SETTLE_SYSTEM_PROMPT, user_prompt)
            parsed = parse_json_object(raw)
            if not parsed or "score" not in parsed:
                raise ValueError(f"unparseable settlement JSON: {raw[:120]!r}")
            score = clamp_score(parsed["score"])
            delivery = clamp_delivery(parsed.get("delivery_factor", 1.0))
            is_reg = bool(parsed.get("is_self_regression", False))
            caused_by = parsed.get("caused_by")
            caused_by = str(caused_by).strip()[:120] if caused_by else None
            rationale = str(parsed.get("rationale") or "").strip()[:400]
        except Exception as exc:
            log.debug("value_scorer: settle failed for %s: %s", item["item_id"], exc)
            self.store.mark_retry(
                item["item_id"],
                kind=item["kind"],
                title=item["title"],
                gateway=item["gateway"],
                created_at=item["created_at"],
                completed_at=item.get("completed_at"),
                now=now,
            )
            return False

        completed_at = float(item.get("completed_at") or now)
        self.store.upsert_item(
            item["item_id"],
            kind=item["kind"],
            title=item["title"],
            gateway=item["gateway"],
            parent_id=item.get("parent_id"),
            created_at=item["created_at"],
            completed_at=completed_at,
            est_value=ex["est_value"] if (ex and ex.get("est_value") is not None) else score,
            settled_value=score,
            delivery_factor=delivery,
            is_self_regression=is_reg,
            caused_by=caused_by,
            rationale=rationale,
            status="settled",
            scorer_model=model,
            retry_after=0.0,
            attempts=0,
            now=now,
        )

        # Self-inflicted regression: book a negative clawback at discovery time (created_at),
        # so introducing + fixing one's own bug dips red on discovery and nets ~0 overall.
        if is_reg and score > 0:
            clawback = -max(2.0, round(score, 1))
            why_reg = f"Self-regression discovered{f' (from {caused_by})' if caused_by else ''}: {rationale}"
            self.store.record_event(
                f"clawback:{item['item_id']}",
                item_id=item["item_id"],
                item_kind=item["kind"],
                event_kind="regression_clawback",
                delta=clawback,
                raw_score=abs(clawback),
                gateway=item["gateway"],
                title=item["title"],
                rationale=why_reg[:400],
                created_at=float(item["created_at"]),
            )

        credit = round(score * delivery, 2)
        if credit > 0:
            self.store.record_event(
                f"settled:{item['item_id']}",
                item_id=item["item_id"],
                item_kind=item["kind"],
                event_kind="settled",
                delta=credit,
                raw_score=score,
                gateway=item["gateway"],
                title=item["title"],
                rationale=rationale or f"Settled {score}/10 (x{delivery})",
                created_at=completed_at,
            )
        return True

    def tick(self, *, lookback_s: float = DEFAULT_LOOKBACK_S, max_llm: Optional[int] = None) -> dict[str, int]:
        """Run one bounded scan + penalty extraction + LLM scoring pass."""
        now = self.clock()
        since = now - lookback_s
        budget = self.max_llm_per_pass if max_llm is None else max(0, int(max_llm))

        cards_list, delegated, card_penalties = self._read_cards_and_penalties(since, now)
        if self._aurora_enabled():
            a_cards, a_deleg, a_cpen = self._read_cards_aurora(since, now)
            delegated |= a_deleg
            card_penalties += a_cpen
            # Aurora wins on duplicate item_id so post-cutover status/timestamps are authoritative.
            merged_cards = {c["item_id"]: c for c in cards_list}
            for c in a_cards:
                merged_cards[c["item_id"]] = c
            cards_list = list(merged_cards.values())

        sessions_list, sess_penalties = self._read_sessions_and_penalties(since, now, delegated)
        if self._aurora_enabled():
            a_sess, a_spen = self._read_sessions_aurora(since, now, delegated)
            sess_penalties += a_spen
            merged_sess = {s["item_id"]: s for s in sessions_list}
            for s in a_sess:
                merged_sess[s["item_id"]] = s
            sessions_list = list(merged_sess.values())

        all_items = cards_list + sessions_list
        existing = self.store.get_items(it["item_id"] for it in all_items)

        to_settle: list[dict[str, Any]] = []
        to_estimate: list[dict[str, Any]] = []
        overhead_skipped = 0

        for it in all_items:
            ex = existing.get(it["item_id"])
            if ex and ex["status"] in ("settled", "skipped", "delegated"):
                continue
            if ex and float(ex.get("retry_after") or 0.0) > now:
                continue

            # Deterministic 0-value overhead fast-path for cards.
            if it["kind"] == "card":
                is_ov, ov_reason = classify_overhead_card(it["title"], it.get("body", ""))
                if is_ov:
                    self.store.upsert_item(
                        it["item_id"],
                        kind="card",
                        title=it["title"],
                        gateway=it["gateway"],
                        parent_id=it.get("parent_id"),
                        created_at=it["created_at"],
                        completed_at=it.get("completed_at"),
                        est_value=0.0,
                        settled_value=0.0,
                        delivery_factor=1.0,
                        rationale=ov_reason,
                        status="settled" if it.get("completed_at") is not None else "skipped",
                        scorer_model="deterministic",
                        now=now,
                    )
                    overhead_skipped += 1
                    continue

            if it.get("completed_at") is not None:
                to_settle.append(it)
            elif not ex or ex["status"] == "pending":
                to_estimate.append(it)

        # Prioritize newest completions first so the live chart stays immediately fresh.
        to_settle.sort(key=lambda x: float(x.get("completed_at") or 0.0), reverse=True)
        to_estimate.sort(key=lambda x: float(x.get("created_at") or 0.0), reverse=True)

        calibrations = self.store.calibration_examples()
        settled_ok = 0
        estimated_ok = 0
        calls_used = 0

        for it in to_settle:
            if calls_used >= budget:
                break
            if not self._hydrate_aurora_session(it, now):
                continue
            calls_used += 1
            if self._score_settle(it, calibrations, now):
                settled_ok += 1

        est_cap = min(MAX_ESTIMATES_PER_PASS, max(0, budget - calls_used))
        for it in to_estimate:
            if estimated_ok >= est_cap:
                break
            if not self._hydrate_aurora_session(it, now):
                continue
            calls_used += 1
            if self._score_estimate(it, calibrations, now):
                estimated_ok += 1

        # Record still-pending completed items so stats() reflects backlog accurately.
        for it in to_settle[settled_ok:]:
            if it["item_id"] not in existing:
                self.store.upsert_item(
                    it["item_id"],
                    kind=it["kind"],
                    title=it["title"],
                    gateway=it["gateway"],
                    parent_id=it.get("parent_id"),
                    created_at=it["created_at"],
                    completed_at=it.get("completed_at"),
                    status="pending",
                    now=now,
                )

        if now - self._last_prune > 3600:
            self.store.prune(now)
            self._last_prune = now

        self.store.set_meta("last_scan_at", str(round(now, 3)))
        return {
            "settled": settled_ok,
            "estimated": estimated_ok,
            "overhead": overhead_skipped,
            "penalties": card_penalties + sess_penalties,
            "pending_settle": max(0, len(to_settle) - settled_ok),
        }


# --- process lifecycle (own daemon thread + flock, independent of token sampler) --------------------

_start_lock = threading.Lock()
_state: dict[str, Any] = {}


def _stop_stale_threads() -> None:
    for t in threading.enumerate():
        if t.name == THREAD_NAME and t is not _state.get("thread") and t.is_alive():
            ev = (getattr(t, "_args", None) or (None,))[0]
            if isinstance(ev, threading.Event):
                ev.set()


def _loop(stop: threading.Event, root: Path) -> None:
    lock_path = value_path(root).parent / "value-scorer.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        while not stop.is_set():
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if stop.wait(30):
                    return

        def _local_gw() -> str:
            try:
                from hermes_cli import kanban_worker_node
                reg = kanban_worker_node.registry()
                me = (reg or {}).get("me")
                if me:
                    return str(me)
            except Exception:
                pass
            return "local"

        def _known() -> Optional[set[str]]:
            try:
                from hermes_cli import kanban_worker_node
                reg = kanban_worker_node.registry()
                names = set(((reg or {}).get("machines") or {}).keys())
                return names or None
            except Exception:
                return None

        scorer = ValueScorer(root, known_machines=_known, local_gateway=_local_gw)
        log.info("throughput: value scorer running on %s every %ss (pid %s)", value_path(root), INTERVAL_S, os.getpid())
        while not stop.is_set():
            if not os.environ.get(OFF_ENV):
                try:
                    scorer.tick()
                except Exception:
                    log.exception("throughput: value scorer tick failed")
            if stop.wait(INTERVAL_S):
                return
    finally:
        os.close(fd)


def start(root: Optional[Path] = None, *, replace_stale: bool = True) -> bool:
    """Start the background value scorer thread once per process (no-op if disabled or already running)."""
    if os.environ.get(OFF_ENV):
        return False
    with _start_lock:
        t = _state.get("thread")
        if t is not None and t.is_alive():
            return False
        if replace_stale:
            _stop_stale_threads()
        elif any(x.name == THREAD_NAME and x.is_alive() for x in threading.enumerate()):
            return False
        stop_ev = threading.Event()
        t = threading.Thread(
            target=_loop,
            args=(stop_ev, Path(root) if root else hermes_root()),
            name=THREAD_NAME,
            daemon=True,
        )
        _state.update(thread=t, stop=stop_ev)
        t.start()
        return True


def stop() -> None:
    ev = _state.get("stop")
    if ev is not None:
        ev.set()


# --- deduped on-demand scoring when the user opens an unscored session in Desktop -------------------

_ondemand_lock = threading.Lock()
_ondemand_seen: dict[str, float] = {}
_ONDEMAND_COOLDOWN_S = 120.0


def request_score_session(root: Path, session_id: str, local_gw: str = "local") -> bool:
    """Kick off a non-blocking 1-item score for ``session_id`` (deduped per session for 120 s)."""
    if os.environ.get(OFF_ENV):
        return False
    sid = str(session_id or "").strip()
    if sid.startswith("session:"):
        sid = sid[len("session:"):]
    if not sid or sid.startswith("kanban_owner_"):
        return False
    now = time.monotonic()
    with _ondemand_lock:
        last = _ondemand_seen.get(sid)
        if last is not None and now - last < _ONDEMAND_COOLDOWN_S:
            return False
        # Bound map size
        if len(_ondemand_seen) > 256:
            cutoff = now - _ONDEMAND_COOLDOWN_S
            for k in [k for k, t in _ondemand_seen.items() if t < cutoff]:
                _ondemand_seen.pop(k, None)
        _ondemand_seen[sid] = now

    def _run():
        try:
            scorer = ValueScorer(Path(root), local_gateway=lambda: local_gw)
            scorer.score_session_now(sid)
        except Exception:
            log.debug("value_scorer: on-demand session score failed for %s", sid, exc_info=True)

    threading.Thread(target=_run, name=f"throughput-value-focus-{sid[:12]}", daemon=True).start()
    return True
