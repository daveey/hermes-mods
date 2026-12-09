"""Deterministic classifier separating real product cards from Hermes/meta overhead.

Used consistently across card throughput (``cards.py``), bucketed series (``series.py``),
value scoring (``value_scorer.py``), value series (``value_series.py``), and fleet
concurrency guidance (``concurrency.py``) with zero circular imports.

A card is classified as **Hermes/Meta Overhead** when:
* Its ``lane`` is a Hermes/meta/system lane (e.g. ``hermes``, ``meta``, ``system``,
  ``self-work``, ``housekeeping``, ``triage``, ``alerts``), OR
* Its ``tags`` / ``labels`` contain meta/overhead markers (e.g. ``auto_replan_prerequisite``,
  ``pr-review``, ``exact-head-review``, ``desktop-probe``, ``ship-ceremony``, ``merge-gate``,
  ``worker-scaler:*``, ``meta:*``, ``hermes:*``), OR
* Its ``title`` or ``body`` matches automated meta/ceremony patterns (exact-head review,
  PR review, replan, alarm/alert, probe/desktop-probe, heartbeat, ship-ceremony, merge-gate,
  sync/stash recovery, housekeeping, triage, canary, healthcheck, self-heal, coach, guard).

Real product work (``babybear``, ``coglet``, ``askeve``, ``research``, ``games``, and user
product cards that do not match pure meta ceremony) stays classified as **Product Cards**.
"""
from __future__ import annotations

from functools import lru_cache
import json
import re
from typing import Any, Iterable, Optional

OVERHEAD_LANES = frozenset({
    "hermes",
    "meta",
    "system",
    "ops",
    "infra",
    "maintenance",
    "self-work",
    "self_work",
    "selfheal",
    "self-heal",
    "triage",
    "housekeeping",
    "monitor",
    "monitoring",
    "alerts",
    "alarms",
    "canary",
    "probes",
})

PRODUCT_LANES = frozenset({
    "babybear",
    "coglet",
    "askeve",
    "research",
    "games",
    "product",
})

OVERHEAD_META_ROLES = frozenset({
    "scout",
    "critic",
    "promoter",
    "retro",
    "judge",
    "shepherd",
    "accelerate",
    "vetter",
})

OVERHEAD_TAGS = frozenset({
    "hermes",
    "hermes-meta",
    "meta",
    "overhead",
    "housekeeping",
    "auto_replan_prerequisite",
    "auto-replan-prerequisite",
    "auto-replan",
    "auto_replan",
    "replan",
    "pr-review",
    "exact-head-review",
    "review-only",
    "alarm",
    "alert",
    "probe",
    "desktop-probe",
    "hermes-desktop-probe",
    "heartbeat",
    "ship-ceremony",
    "merge-gate",
    "reviewed-merge",
    "sync-recovery",
    "stash-recovery",
    "triage",
    "canary",
    "healthcheck",
    "health-check",
    "self-heal",
    "selfheal",
    "self-work",
    "self_work",
    "coach",
    "guard",
    "scout",
    "critic",
    "promoter",
    "retro",
    "shepherd",
    "accelerate",
    "vetter",
    "session-gotchas",
})

OVERHEAD_TAG_PREFIXES = (
    "meta:",
    "hermes:",
    "overhead:",
    "worker-scaler:",
    "auto_replan",
    "auto-replan",
    "selfheal",
    "self-heal",
    "ship-ceremony",
    "merge-gate",
    "desktop-probe",
)

# Ordered (label, regex) patterns matching pure meta/ceremony card titles.
OVERHEAD_TITLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "exact-head review",
        re.compile(
            r"\b(?:independent\s+)?exact-head\s+(?:[a-z0-9_-]+\s+){0,2}(?:re-?)?reviews?\b"
            r"|\bindependent\s+delta\s+review\b"
            r"|\bretro\s+exact-head\s+reviews?\b",
            re.I,
        ),
    ),
    (
        "repopt meta-role",
        re.compile(
            r"(?:^(?:\[[^\]]+\]\s*)?(?:scout|critic|promote|promoter|shepherd|accelerate)\s*:"
            r"|^(?:\[[^\]]+\]\s*)?(?:code\s+|[a-z0-9_-]+\s+)?retro\s*:"
            r"|\[repopt:saturate:(?:ideate|promote|critic|scout|retro|accelerate)[^\]]*\]"
            r"|\bsession-gotchas\b)",
            re.I,
        ),
    ),
    ("delta re-review", re.compile(r"\bdelta\s+re-?review\b", re.I)),
    (
        "PR review",
        re.compile(
            r"(?:^(?:\[[^\]]+\]\s*)?(?:independent\s+(?:code\s+)?review(?:\s*[:\-]|\s+for\b|\s+of\b|\s+pr\b|\s+#?\d+|\b)"
            r"|(?:pr\s+)?review(?:\s*[:\-]|\s+#?\d+|\s+pr\b|\s+for\s+pr\b))"
            r"|\bpr\s+#?\d+\s+review\b"
            r"|\bcode\s+review\s+(?:for|of)\s+(?:pr|commit|head)\b"
            r"|\bpost-merge\s+review\b"
            r"|\breview[- ]only\b)",
            re.I,
        ),
    ),
    ("auto_replan_prerequisite", re.compile(r"\bauto[_-]?replan(?:[_-]?prerequisite)?\b", re.I)),
    ("replan nonconverging card", re.compile(r"\breplan\s+nonconverging\s+card\b", re.I)),
    (
        "replan",
        re.compile(
            r"(?:^(?:\[[^\]]+\]\s*)?replan(?:\b|\s*:)"
            r"|\breplan\s+(?:card|task|stalled|stuck|blocked)\b)",
            re.I,
        ),
    ),
    (
        "alarm/alert",
        re.compile(
            r"(?:^(?:\[[^\]]+\]\s*)?(?:alarm|alert)(?:\s*[:\-]|\b)"
            r"|^(?:\[[^\]]+\]\s*)?pickup\s+(?:stalled|queue\s+full)\b"
            r"|\b(?:cloudwatch|pager|ops|fleet|worker|hub|gateway|disk|cpu|memory|quota|board|sync)\s+(?:alarm|alert)\b"
            r"|\b(?:alarm|alert)\s*:\s*)",
            re.I,
        ),
    ),
    ("selfheal-probe", re.compile(r"\bselfheal-probe\b", re.I)),
    ("desktop-probe", re.compile(r"\b(?:hermes-)?desktop-?probe\b", re.I)),
    (
        "probe/canary/healthcheck",
        re.compile(
            r"(?:^(?:\[[^\]]+\]\s*)?(?:probe|canary|health[_-]?check)\b"
            r"|\b(?:health|liveness|readiness|canary|smoke|synthetic)[_-]?(?:check|probe)\b"
            r"|\bcanary\s+(?:card|check|run|probe)\b"
            r"|\bworker-scaler[:\s]+(?:drain-stuck|canary)\b)",
            re.I,
        ),
    ),
    ("heartbeat", re.compile(r"\bheartbeat(?:\s+check)?\b", re.I)),
    (
        "ship-ceremony/merge-gate",
        re.compile(r"\b(?:ship[-_\s]?ceremony|merge[-_\s]?gate|reviewed-merge|ship-only-guard)\b", re.I),
    ),
    ("reconcile retained/skill", re.compile(r"\breconcile\s+(?:retained|.*\bskill)\b", re.I)),
    ("uncommitted hermes-mods edits", re.compile(r"\buncommitted\s+hermes-mods\s+edits\b", re.I)),
    ("skills sync", re.compile(r"\bskills\s+sync\s+needs\s+attention\b", re.I)),
    ("sync/stash recovery", re.compile(r"\b(?:stash|sync)\s+recovery\b|\bhermes-sync\b", re.I)),
    (
        "housekeeping/triage",
        re.compile(
            r"(?:^(?:\[[^\]]+\]\s*)?(?:housekeeping|triage)(?:\s*[:\-]|\b)"
            r"|\bhousekeeping\b"
            r"|\b(?:board|queue|inbox|card)\s+triage\b)",
            re.I,
        ),
    ),
    ("self-heal", re.compile(r"\bself-?heal(?:ing)?\b", re.I)),
    (
        "coach/guard",
        re.compile(
            r"(?:^(?:\[[^\]]+\]\s*)?(?:coach|guard)(?:\s*[:\-]|\s+(?:check|rule|gate|audit|violation)\b)"
            r"|\b(?:coach|guard)\s+(?:rule|check|gate|audit|violation|escalation)\b)",
            re.I,
        ),
    ),
)

# Strictly unambiguous machine-generated marker tokens in card body text.
# Avoid generic landing-checklist phrases ("independent exact-head review", "ship-only-guard")
# that appear in normal product/engineering card bodies.
OVERHEAD_BODY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("auto_replan_prerequisite", re.compile(r"\bauto_replan_prerequisite\b", re.I)),
    ("desktop-probe", re.compile(r"\bhermes-desktop-probe\b", re.I)),
    ("selfheal-probe", re.compile(r"\bselfheal-probe\b", re.I)),
    ("worker-scaler", re.compile(r"\bworker-scaler[:\s]+(?:drain-stuck|canary)\b", re.I)),
)

# Combined single-pass fast-path matchers so classifying thousands of cards per request is O(1) regex calls.
_OVERHEAD_TITLE_ANY = re.compile(
    "|".join(f"(?:{pat.pattern})" for _, pat in OVERHEAD_TITLE_PATTERNS),
    re.I,
)
_OVERHEAD_BODY_ANY = re.compile(
    "|".join(f"(?:{pat.pattern})" for _, pat in OVERHEAD_BODY_PATTERNS),
    re.I,
)


def normalize_lane(lane: Any) -> Optional[str]:
    if not isinstance(lane, str):
        return None
    s = lane.strip().lower()
    return s or None


def parse_tags(raw: Any) -> tuple[str, ...]:
    """Normalize tags/labels from an iterable, JSON array string, or comma-separated string."""
    if raw is None:
        return ()
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return ()
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    return tuple(str(x).strip().lower() for x in parsed if str(x).strip())
            except ValueError:
                pass
        return tuple(part.strip().lower() for part in s.split(",") if part.strip())
    if isinstance(raw, Iterable):
        out: list[str] = []
        for item in raw:
            if item is None:
                continue
            val = str(item).strip().lower()
            if val:
                out.append(val)
        return tuple(out)
    return ()


@lru_cache(maxsize=16384)
def _classify_text(title: str, body: str) -> tuple[bool, str]:
    t = title.strip()
    if t and _OVERHEAD_TITLE_ANY.search(t):
        for label, pat in OVERHEAD_TITLE_PATTERNS:
            if pat.search(t):
                return True, f"Overhead/housekeeping card ({label})"

    b = body.strip()
    if b and _OVERHEAD_BODY_ANY.search(b):
        for label, pat in OVERHEAD_BODY_PATTERNS:
            if pat.search(b):
                return True, f"Overhead/meta body ({label})"

    return False, ""


def classify_overhead_card(
    title: str = "",
    body: str = "",
    *,
    lane: Optional[str] = None,
    tags: Optional[Any] = None,
    role: Optional[str] = None,
    non_blocking: Optional[bool] = None,
) -> tuple[bool, str]:
    """Classify a card as Hermes/meta overhead (True, reason) vs product work (False, '')."""
    if non_blocking is True:
        return True, "Overhead/meta non-blocking card"

    if isinstance(role, str):
        norm_role = role.strip().lower()
        if norm_role in OVERHEAD_META_ROLES:
            return True, f"Overhead/meta role ({norm_role})"

    norm_lane = normalize_lane(lane)
    if norm_lane in OVERHEAD_LANES:
        return True, f"Overhead/meta lane ({norm_lane})"

    if tags is not None:
        for tag in parse_tags(tags):
            if tag in OVERHEAD_TAGS or tag.startswith(OVERHEAD_TAG_PREFIXES):
                return True, f"Overhead/meta tag ({tag})"

    return _classify_text(title or "", body or "")


def is_overhead_card(
    title: str = "",
    body: str = "",
    *,
    lane: Optional[str] = None,
    tags: Optional[Any] = None,
    role: Optional[str] = None,
    non_blocking: Optional[bool] = None,
) -> bool:
    return classify_overhead_card(
        title, body, lane=lane, tags=tags, role=role, non_blocking=non_blocking
    )[0]
