#!/usr/bin/env python3
"""Immediate, exact-head PR landing. Never changes direct-push or server policy."""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import runpy
import stat
import subprocess
import sys
import types

REPO = "daveey/hermes-mods"
BRANCH = "main"
_SHA64_RE = re.compile(r"^[0-9a-f]{64}$")
VALIDATOR_SHA_ENV = "PUSH_GUARD_VALIDATOR_SHA256"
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


_guard_policy = _load_helper_vars(str(Path(__file__).with_name("guard.py")))
landing_repos = _guard_policy["landing_repos"]
strict_review_repos = _guard_policy["strict_review_repos"]


class Refused(RuntimeError):
    pass


def positive_id(value):
    return type(value) is int and value > 0


def identity(value):
    return isinstance(value, str) and bool(value.strip())


def gh(*args):
    result = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise Refused(f"GitHub read/write failed: {result.stderr.strip()[:300]}")
    try:
        return json.loads(result.stdout)
    except ValueError as exc:
        raise Refused("GitHub returned invalid JSON") from exc


def pages(read, endpoint, key=None):
    rows = []
    for page in range(1, 31):
        data = read("api", f"{endpoint}{'&' if '?' in endpoint else '?'}per_page=100&page={page}")
        batch = data.get(key) if key and isinstance(data, dict) else data if not key else None
        if not isinstance(batch, list) or any(not isinstance(row, dict) for row in batch):
            raise Refused("Unreadable or malformed paginated GitHub inventory")
        rows.extend(batch)
        if len(batch) < 100:
            return rows
    raise Refused("GitHub inventory exceeds bounded pagination")


def current_pr(read, number, head, repo=REPO):
    pr = read("api", f"repos/{repo}/pulls/{number}")
    if (not isinstance(pr, dict) or pr.get("number") != number or pr.get("state") != "open"
            or pr.get("draft") is not False or pr.get("merged") is not False
            or pr.get("head", {}).get("sha") != head
            or pr.get("base", {}).get("ref") != BRANCH
            or pr.get("base", {}).get("repo", {}).get("full_name", "").lower() != repo):
        raise Refused("PR is not an open, non-draft main PR at the requested exact head")
    return pr


def requirements(read, repo=REPO):
    # Branch summary includes classic protection; branch rules includes applicable rulesets.
    branch = read("api", f"repos/{repo}/branches/{BRANCH}")
    protection = branch.get("protection") if isinstance(branch, dict) else None
    checks = protection.get("required_status_checks") if isinstance(protection, dict) else None
    if not isinstance(checks, dict) or not isinstance(checks.get("contexts"), list):
        raise Refused("Cannot establish classic required-check inventory")
    required = [(name, None) for name in checks["contexts"]]
    def identities(rows, app_key):
        if not isinstance(rows, list):
            raise Refused("Malformed required-check list")
        for check in rows:
            if not isinstance(check, dict):
                raise Refused("Malformed required-check entry")
            app = check.get(app_key)
            if app is not None and (type(app) is not int or app < -1 or app == 0):
                raise Refused("Malformed required-check app identity")
            required.append((check.get("context"), app))

    identities(checks.get("checks", []), "app_id")
    for rule in pages(read, f"repos/{repo}/rules/branches/{BRANCH}"):
        if not identity(rule.get("type")):
            raise Refused("Malformed branch rule identity")
        if rule["type"] == "required_status_checks":
            params = rule.get("parameters")
            if not isinstance(params, dict):
                raise Refused("Malformed required-check rule parameters")
            identities(params.get("required_status_checks"), "integration_id")
    if any(not identity(name) for name, _ in required):
        raise Refused("Malformed required-check identity")
    return set(required)


_CARD_RE = re.compile(r"t_[0-9a-f]{16}")


def control_plane_card(card_id):
    """Authenticated CP read; reuse the shared isolated-test/config transport."""
    helper = _load_helper_vars(Path(__file__).resolve().parents[1] / "aurora_cp.py")
    cfg = helper["config"]()
    if not cfg:
        raise Refused("Scoped CI requires authenticated Control Plane configuration")
    return helper["get_card"](*cfg, card_id)


def legacy_rulings():
    """Reviewed, deployed translations only; no CLI path or mutable per-home policy."""
    return json.loads(Path(__file__).with_name("scoped-ci-rulings.json").read_text())


def gh_bytes(*args):
    result = subprocess.run(["gh", *args], capture_output=True, timeout=30)
    if result.returncode or len(result.stdout) > 2_000_000:
        raise Refused("Cannot read bounded hosted suite artifact")
    return result.stdout


def hosted_suite(read, head, repo, name, evidence, binary_read=None):
    """Verify immutable Actions artifact, exact workflow head and a successful suite result."""
    import io
    import zipfile
    try:
        artifact_id, run_id = evidence["artifact_id"], evidence["run_id"]
        digest = evidence["sha256"]
        if not positive_id(artifact_id) or not positive_id(run_id) or not _SHA64_RE.fullmatch(digest):
            raise ValueError("malformed artifact pin")
        endpoint = f"repos/{repo}/actions/artifacts/{artifact_id}"
        meta = read("api", endpoint)
        if (meta.get("id") != artifact_id or meta.get("expired") is not False
                or type(meta.get("size_in_bytes")) is not int or not 0 < meta["size_in_bytes"] <= 2_000_000
                or meta.get("digest") != "sha256:" + digest
                or meta.get("workflow_run", {}).get("id") != run_id
                or meta.get("workflow_run", {}).get("head_sha") != head):
            raise ValueError("artifact is not pinned exact-head workflow evidence")
        blob = (binary_read or gh_bytes)("api", endpoint + "/zip")
        if len(blob) != meta["size_in_bytes"] or hashlib.sha256(blob).hexdigest() != digest:
            raise ValueError("artifact content digest/size mismatch")
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            entries = [e for e in archive.infolist() if e.filename == "results.json"]
            if len(entries) != 1 or entries[0].file_size > 2_000_000:
                raise ValueError("missing/ambiguous/oversize results.json")
            result = json.loads(archive.read(entries[0]))
        rows = result["suites"]
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise ValueError("malformed suite inventory")
        matches = [r for r in rows if r.get("name") == name]
        if len(matches) != 1:
            raise ValueError("missing/ambiguous owned suite")
        row = matches[0]
        if (row.get("status") != "PASS" or type(row.get("rc")) is not int or row["rc"] != 0
                or not positive_id(row.get("passed")) or row.get("failed") != 0 or row.get("errors") != 0):
            raise ValueError("owned suite is not successful")
        return {k: row.get(k) for k in ("name", "status", "passed", "skipped")}
    except Exception as exc:
        raise Refused(f"Cannot verify owned suite {name!r}: {exc}") from exc


def scoped_policy(ref, owned, allowed, number, head, repo, cp_read=None):
    if (not isinstance(ref, str) or not re.fullmatch(r"t_[0-9a-f]{16}:[1-9][0-9]*", ref)
            or not isinstance(owned, list) or not owned or any(not identity(n) for n in owned)
            or len(set(owned)) != len(owned) or not isinstance(allowed, dict) or not allowed
            or any(not identity(n) or not isinstance(c, str) or not _CARD_RE.fullmatch(c)
                   for n, c in allowed.items()) or set(owned) & set(allowed)):
        raise Refused("Malformed or overlapping scoped CI ruling/owned checks/allowed red")
    card_id, comment_id = ref.split(":")
    try:
        doc = (cp_read or control_plane_card)(card_id)
        if not isinstance(doc, dict) or doc.get("card", {}).get("id") != card_id:
            raise ValueError("wrong card")
        comments = doc.get("comments")
        if not isinstance(comments, list) or any(not isinstance(c, dict) for c in comments):
            raise ValueError("unreadable comments")
        matches = [c for c in comments if type(c.get("id")) is int and c["id"] == int(comment_id)]
        if len(matches) != 1 or matches[0].get("author_kind") not in ("user", "human"):
            raise ValueError("ruling is not a unique human-authored comment")
        body = matches[0].get("body", "")
        if not isinstance(body, str):
            raise ValueError("unreadable human ruling body")
        def unique_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate policy field")
                result[key] = value
            return result
        if body.startswith("scoped-ci-v1\n"):
            policy = json.loads(body[len("scoped-ci-v1\n"):], object_pairs_hook=unique_pairs)
        else:
            entry = legacy_rulings().get(ref, {})
            if entry.get("body_sha256") != hashlib.sha256(body.encode()).hexdigest():
                raise ValueError("no reviewed translation of this exact human ruling")
            policy = entry.get("policy")
        if not isinstance(policy, dict):
            raise ValueError("malformed scoped policy")
        evidence = policy.get("suite_evidence", {})
        suite_names = {n for n in owned if n.startswith("suite:")}
        if not isinstance(evidence, dict) or set(evidence) != suite_names:
            raise ValueError("every owned suite needs pinned hosted evidence")
        for ev in evidence.values():
            if not isinstance(ev, dict) or ev.get("check") not in allowed:
                raise ValueError("suite evidence must identify its allowed-red parent check")
        expected = {"repo": repo, "pr": number, "head": head,
                    "owned_checks": owned, "allowed_red": allowed}
        if evidence:
            expected["suite_evidence"] = evidence
        if policy != expected or type(policy.get("pr")) is not int:
            raise ValueError("ruling does not authorize this exact PR/head/check scope")
    except Exception as exc:
        raise Refused(f"Cannot verify scoped CI human ruling: {exc}") from exc
    return {"ruling": ref, "owned_checks": owned, "allowed_red": allowed,
            "suite_evidence": evidence,
            "ruling_body_sha256": hashlib.sha256(body.encode()).hexdigest()}


def ci(read, head, repo=REPO, *, scoped=None):
    required = requirements(read, repo)
    runs = pages(read, f"repos/{repo}/commits/{head}/check-runs?filter=latest", "check_runs")
    statuses = pages(read, f"repos/{repo}/commits/{head}/statuses")
    latest = {}
    for run in runs:
        if run.get("head_sha") != head or not identity(run.get("name")) or not positive_id(run.get("id")):
            raise Refused("Check run does not identify the exact head")
        # Same-named jobs in distinct workflows are independent evidence.
        suite_data = run.get("check_suite")
        suite = suite_data.get("id") if isinstance(suite_data, dict) else None
        if not positive_id(suite):
            raise Refused("Check run lacks check-suite identity")
        app = run.get("app")
        if not isinstance(app, dict) or not positive_id(app.get("id")):
            raise Refused("Check run lacks app identity")
        key = (run["name"], app["id"], "check", suite)
        value = (run["id"], run.get("status") == "completed" and run.get("conclusion") == "success",
                 run.get("status") == "completed" and run.get("conclusion") in ("failure", "cancelled", "timed_out", "action_required", "startup_failure"))
        if key not in latest or value[0] > latest[key][0]:
            latest[key] = value
    for status in statuses:
        if not identity(status.get("context")) or not positive_id(status.get("id")):
            raise Refused("Malformed commit status")
        key = (status["context"], None, "status", None)
        value = (status["id"], status.get("state") == "success", status.get("state") in ("failure", "error"))
        if key not in latest or value[0] > latest[key][0]:
            latest[key] = value
    if not latest:
        raise Refused("No exact-head CI evidence")
    if required:
        for name, app in required:
            matches = [ok for (n, a, _, _), (_, ok, _) in latest.items()
                       if n == name and (app in (None, -1) or a == app)]
            if not matches or not all(matches):
                raise Refused(f"Required check {name!r} is missing or not successful")
    elif scoped:
        suite_results = {}
        for name in scoped["owned_checks"]:
            if name.startswith("suite:"):
                ev = scoped["suite_evidence"][name]
                parents = [r for r in runs if r["name"] == ev["check"]
                           and r.get("status") == "completed"
                           and r.get("details_url", "").startswith(
                               f"https://github.com/{repo}/actions/runs/{ev['run_id']}/job/")
                           and any(r["id"] == row[0] for row in latest.values())]
                if len(parents) != 1:
                    raise Refused("Owned suite lacks current completed parent check")
                suite_results[name] = hosted_suite(read, head, repo, name[len("suite:"):], ev)
                continue
            matches = [ok for (n, _, _, _), (_, ok, _) in latest.items() if n == name]
            if not matches or not all(matches):
                raise Refused(f"Owned check {name!r} is missing or not successful")
        for (name, _, _, _), (_, ok, terminal_red) in latest.items():
            if not ok and (not terminal_red or name not in scoped["allowed_red"]):
                raise Refused(f"Unlisted failure or unfinished check {name!r}")
        return {"mode": "scoped", "observed": len(latest), **scoped, "owned_suite_results": suite_results}
    elif not all(ok for _, ok, _ in latest.values()):
        raise Refused("No required checks configured: ALL exact-head checks/statuses must succeed")
    return {"mode": "required" if required else "all", "observed": len(latest)}


def reviews(read, number, head, pr, repo=REPO, *, all_reviews=None):
    effective = {}
    inventory = all_reviews if all_reviews is not None else pages(read, f"repos/{repo}/pulls/{number}/reviews")
    for review in inventory:
        if review.get("state") in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            user = review.get("user")
            login = user.get("login") if isinstance(user, dict) else None
            if not identity(login) or not positive_id(review.get("id")):
                raise Refused("Malformed review identity")
            stamp = review.get("submitted_at")
            if not isinstance(stamp, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", stamp):
                raise Refused("Malformed review timestamp")
            try:
                timestamp = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
            except ValueError as exc:
                raise Refused("Malformed review timestamp") from exc
            previous = effective.get(login.lower())
            key = (timestamp, review["id"])
            if previous is None or key > (datetime.strptime(previous["submitted_at"], "%Y-%m-%dT%H:%M:%SZ"), previous["id"]):
                effective[login.lower()] = review
    if any(r["state"] == "CHANGES_REQUESTED" for r in effective.values()):
        raise Refused("Effective changes-requested review must be resolved")
    return effective


REVIEW_REPLY_MARKER = "<!-- hermes-review-reply -->"
_DISPOSITION_RE = re.compile(
    r"\b(?:fixed\s+in\s+[0-9a-f]{7,40}|declined\s*:\s*\S|follow[- ]?up\s+\S|refuted\s*:\s*\S)",
    re.IGNORECASE,
)
_REVIEW_POINT_LINE_RE = re.compile(
    r"^\s*(?:[-*+]\s+|\d+[.)]\s+)(.+)$"
)
_REVIEW_POINT_CUE_RE = re.compile(
    r"\b(?:nit|non[- ]?blocking|suggestion|minor|note|todo|fix|consider|should|must|missing|warning|issue|bug|edge\s+case)\b",
    re.IGNORECASE,
)
_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "when", "only", "also",
    "non", "blocking", "nit", "nits", "nitpick", "nitpicks", "suggestion", "minor", "note", "review", "point", "please",
    "fixed", "declined", "follow", "refuted", "should", "must", "could", "would",
})


def _epoch(stamp):
    """Epoch seconds of a Kanban completion stamp (seconds, milliseconds or ISO-8601 UTC), else None."""
    if isinstance(stamp, bool):
        return None
    if isinstance(stamp, str) and re.fullmatch(r"\d+(\.\d+)?", stamp.strip()):
        stamp = float(stamp)
    if isinstance(stamp, (int, float)):
        return float(stamp) / 1000 if stamp > 1e11 else float(stamp) if stamp > 0 else None
    if isinstance(stamp, str) and stamp.strip():
        try:
            parsed = datetime.fromisoformat(stamp.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed.timestamp() if parsed.tzinfo else None
    return None


def _point_keywords(point: str) -> set[str]:
    tokens = re.findall(r"[A-Za-z0-9_]+", point.lower())
    return {t for t in tokens if t not in _STOPWORDS}


def _line_has_disposition(text: str) -> bool:
    return bool(_DISPOSITION_RE.search(text))


def _point_addressed_by_replies(index: int, point: str, total: int, reply_bodies: list[str]) -> bool:
    """F5: Require substantive disposition accounting per point, never an unrelated marked comment."""
    valid_bodies = [b for b in reply_bodies if _line_has_disposition(b)]
    if not valid_bodies:
        return False
    keywords = _point_keywords(point)
    # Match all distinctive words on the disposition line. Ordinals alone are
    # ambiguous across multiple review bodies/cards, each of which starts at 1.
    for body in valid_bodies:
        for line in body.splitlines():
            if not _line_has_disposition(line):
                continue
            line_words = _point_keywords(line)
            if keywords and keywords <= line_words:
                return True
            if not keywords:
                # A labelled point consisting only of common words still needs
                # an answerable identity. Require its complete token sequence,
                # not an ordinal or an arbitrary disposition-only reply.
                quoted = re.findall(r"[A-Za-z0-9_]+", point.lower())
                words = re.findall(r"[A-Za-z0-9_]+", line.lower())
                if quoted and any(words[i:i + len(quoted)] == quoted
                                  for i in range(len(words) - len(quoted) + 1)):
                    return True
    return False


def _non_bot_marked_replies_after(read, number, since_epoch: float, repo=REPO) -> list[str]:
    bodies: list[str] = []
    for comment in pages(read, f"repos/{repo}/issues/{number}/comments"):
        user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
        login = user.get("login")
        bot = user.get("type") != "User" or not identity(login) or login.endswith("[bot]")
        at = _epoch(comment.get("created_at"))
        body = str(comment.get("body") or "")
        if not bot and REVIEW_REPLY_MARKER in body and at is not None and at > since_epoch:
            bodies.append(body)
    return bodies


def points_answered(read, number, receipt, repo=REPO):
    """Refuse while the approving review card lists non-blocking points not substantively answered
    by non-bot PR comments marked REVIEW_REPLY_MARKER posted after the review completed.
    Reply forms: "fixed in <sha>", "declined: <reason>", "follow-up <card>", "refuted: <evidence>"."""
    points = receipt.get("non_blocking")
    if not points:
        return
    if not isinstance(points, list):
        raise Refused("Malformed review points in the review receipt")
    done = _epoch(receipt.get("completed_at"))
    if done is None:
        raise Refused("Review lists non-blocking points but its completion time is unreadable; "
                      "no PR reply can be shown to answer them")
    replies = _non_bot_marked_replies_after(read, number, done, repo)
    unanswered = [
        str(p) for idx, p in enumerate(points, start=1)
        if not _point_addressed_by_replies(idx, str(p), len(points), replies)
    ]
    if not unanswered:
        return
    quoted = "; ".join(f'"{p}"' for p in unanswered)
    raise Refused(f"Unanswered review points: {quoted}. Answer each in PR #{number} with a comment containing "
                  f'{REVIEW_REPLY_MARKER} ("fixed in <sha>", "declined: <reason>", "follow-up <card>" or '
                  '"refuted: <evidence>") posted after the review completed')


# Review-label parser retained from the installed authoritative landing helper.
# Keep its clean-verdict/Markdown/negation semantics on the GitHub-only route too.
_NIT_PREFIX = re.compile(r"\s*(nit|nits|nitpick)\b", re.IGNORECASE)
_NON_BLOCKING = re.compile(r"non[- ]?blocking", re.IGNORECASE)
# Only a negation directly governing the phrase ("no non-blocking findings", "not a non-blocking concern") makes it a
# verdict; one elsewhere in the clause ("No test for the 404 path (non-blocking).") leaves it a point (PR #1557 review).
_NEGATION = re.compile(r"\b(no|zero|not(?: an?| any)?|without(?: any)?)\s+(?:(?:new|other|further|remaining|additional) )?$",
                       re.IGNORECASE)
# A numeric zero tally counts too: "Findings: none (0 blocking, 0 non-blocking)." is a clean verdict (PR #3071's
# review 5906175211 forced a pointless reply round). The 0 must be a whole number of its own (text start, whitespace,
# "(" or "[" before it), judged on the unsplit text: the clause split cuts "1.0" at its dot and leaves a bare "0", so
# "1.0", "10.0" or "Version 2.0 non-blocking" read as zero and the point landed unanswered (PR #3103 review
# 5907391083). "1 non-blocking" and "10 non-blocking" stay points.
_ZERO_TALLY = re.compile(r"(?:^|(?<=[\s(\[]))0+\s+(?:other |further |remaining )?$")
# Coordinated verdict categories share the negator: "no blocking defects or
# non-blocking nits". Restrict the intervening noun phrases to verdict categories,
# not arbitrary prose ("no tests or documentation for this non-blocking defect").
# Counts, adversatives and sentence boundaries cannot be crossed.
_VERDICT_CATEGORY = (r"(?:blocking(?:\s+(?:correctness|behaviour))?|cosmetic|production changes|findings?)"
                     r"(?:\s+(?:defects?|findings?|issues?|nits?|points?|concerns?))?")
_COORDINATED_NEGATION = re.compile(
    r"\b(?:(?:no|neither|zero|without(?: any)?)\s+|none\s*,\s*)"
    r"(?:(?:new|other|further|remaining|additional)\s+)?"
    r"(?:" + _VERDICT_CATEGORY + r"\s*(?:\b(?:or|and|nor)\b|[,/])\s*)+"
    r"(?:(?:new|other|further|remaining|additional|actionable)\s+)?$", re.IGNORECASE)
# The final coordinated member must itself be a verdict category, not a missing
# "non-blocking test" or a fresh "non-blocking: rename x" clause.
_VERDICT_TAIL = re.compile(
    r"(?:\s+(?:(?:cosmetic|minor|actionable)\s+)?"
    # "defect findings" / "defect issues" is one category noun phrase ("No blocking or non-blocking defect
    # findings." refused the land of hermes-hub PR #156, an approval with no findings, review 5952758944).
    r"(?:defects?\s+)?(?:defects?|findings?|issues?|nits?|points?|concerns?|action items?)\b"
    r"(?:\s+(?:identified|found)(?:\s+in the reviewed change)?|\s+items)?|"
    r"\s+(?:or|and|nor)\s+(?:nit|blocking|cosmetic)\s+(?:items?|findings?|issues?)\b)?"
    r"\s*(?:[.!?;)\]]|$)",
    re.IGNORECASE)


def _is_review_point(finding: str, *, verdict_context: bool = False) -> bool:
    """A finding that asks for an answer: it opens with "Nit" ("Nit:", "Nit (non-blocking):", "Nits", "Nitpick"),
    or says "non-blocking" not directly negated ("no/zero/0/not a/without [other] non-blocking", the 0 a whole
    number: "1.0 non-blocking" is a point). "No non-blocking findings." is a verdict, not a point (PR #1540 review);
    "No test for the 404 path (non-blocking)." is a point."""
    # A canonical verdict may follow another sentence on the same line. Remove
    # only that complete sentence, never the rest of the paragraph (which may
    # still contain a real point).
    finding, verdicts_removed = re.subn(
        r"(?:^|(?<=[.!?])\s+|(?<=\n)[ \t]*)(?:Non-blocking:\s*none|Nits?:\s*none(?: new)?)\.(?=\s|$)",
        "", finding, flags=re.IGNORECASE)
    if _NO_POINTS.fullmatch(finding):
        return False
    # Negation governs only its clause, not a later labelled point. Recognize
    # clause boundaries, Markdown/list leads and positive count labels together;
    # otherwise a harmless presentation change can erase an actionable remainder.
    # Keep unrelated prose-only paragraphs on the existing leading-label path.
    if _NIT_PREFIX.match(finding) or ((verdict_context or verdicts_removed or _NON_BLOCKING.search(finding)) and re.search(
            r"(?:^|[.!?;\n])\s*(?:>\s*|[-*+]\s+|\d+[.)]\s+|\[[ xX]\]\s+)*[*_`]*"
            r"(?:(?:one|two|three|four|five|six|seven|eight|nine|ten|[1-9]\d*)\s+)?"
            r"(?:nit|nits|nitpicks?)(?=[\W_]|$)|"
            # An explicit label remains a label with a discourse/count prefix
            # ("However, one minor **nit:**"). Do not enumerate that free prose.
            r"(?<!\w)(?:nits?|nitpicks?)(?=[\W_]|$)[*_`]*"
            r"(?:\s*\([^)]*\)|\s+\d+)?\s*[*_`]*\s*[:—–]", finding, re.IGNORECASE)):
        return True
    for m in _NON_BLOCKING.finditer(finding):
        before = finding[:m.start()]
        clause = re.split(r"[.;:!?\n]", before)[-1]
        if not (_NEGATION.search(clause) or _ZERO_TALLY.search(before)
                or (_COORDINATED_NEGATION.search(clause) and _VERDICT_TAIL.match(finding[m.end():]))):
            return True
    return False

# A review-body paragraph or bullet that only says there are none ("Nits: none.", "Non-blocking: n/a").
_NO_POINTS = re.compile(r"\s*(nits?|nitpicks?|non[- ]?blocking(?: (?:points?|findings?|nits?))?)\s*(\([^)]*\))?\s*:\s*"
                        r"(none|n/?a|nothing)\s*[.!]?\s*$", re.IGNORECASE)
_MD_LEAD = re.compile(r"^\s*(?:>\s*)*(?:#{1,6}\s+)?(?:[-*+]\s+|\d+[.)]\s+)?(?:\[[ xX]\]\s+)?")
# Recognize emphasis before a label even when it wraps a qualifier or the whole
# item. Never globally strip '*'/'_': point text may contain `**kwargs`.
_MD_LABEL = re.compile(r"^([*]{1,3}|[_]{1,3})(?=(?:nits?|nitpicks?|non[- ]?blocking)(?:[\W_]|$))", re.IGNORECASE)
_MD_LABEL_END = re.compile(
    r"^(?:nits?|nitpicks?|non[- ]?blocking(?: (?:points?|findings?|nits?))?)"
    r"(?:\s*\([^)]*\)|\s+\d+)?\s*[—–-]?\s*:?", re.IGNORECASE)


def _review_body_text(text: str) -> str:
    # Leads nest ("- > - [ ] Nit: ..."): strip until none is left, or the label behind the second one is never
    # seen and the item is judged only by whatever verdict sentence shares its paragraph (PR #3592 review 5953020395).
    while True:
        stripped = _MD_LEAD.sub("", text, count=1).strip()
        if stripped == text:
            break
        text = stripped
    opening = _MD_LABEL.match(text)
    if not opening:
        return text
    mark = opening[1]
    text = text[opening.end():]
    label = _MD_LABEL_END.match(text)
    if label and text[label.end():].startswith(mark):
        text = text[:label.end()] + text[label.end() + len(mark):]
    elif text.endswith(mark):
        text = text[:-len(mark)]
    # An unmatched leading emphasis marker must not hide an actionable label.
    return text.strip()


def review_body_points(body: str) -> list[str]:
    """The non-blocking points in one GitHub review body: each paragraph or list item that, with its markdown lead
    (quote, bullet, number, bold) stripped, is a review point by _is_review_point ("Nit (non-blocking): ...", or
    "non-blocking" un-negated). Why: PR #2571 merged with three such points unanswered. Two were in an earlier
    approval carried to the merged head by range-diff, one in the final approval's body while its card said only
    `nits: 1`; ship read only the final card's metadata."""
    out: list[str] = []
    for para in re.split(r"\n\s*\n", str(body or "")):
        lines = para.splitlines()
        # Splitting an own-line none verdict must not erase the context used to
        # recognize an adjacent "One nit:" or discourse-prefixed explicit label.
        # Scope that context to this paragraph, not unrelated prose elsewhere.
        # Split from a clean coordinated verdict, "- One nit: rename x." has no label of its own that the
        # classifier accepts, and nothing of the paragraph was left (PR #3592 review 5953153713). So a line of
        # this paragraph that is itself a clean non-blocking verdict sets the context too, like a canonical none
        # line. A line that merely mentions non-blocking does not (the frozen corpus pins such paragraphs), and a
        # later paragraph keeps its own scope ("Approved. One nit: already fixed in the previous round.").
        verdict_context = any(_NO_POINTS.fullmatch(text) or (_NON_BLOCKING.search(text) and not _is_review_point(text))
                              for text in map(_review_body_text, lines))
        items: list[str] = []
        for line in lines:
            normalized = _review_body_text(line)
            if (re.match(r"^\s*(?:>\s*)*(?:[-*+]|\d+[.)])\s+", line) or not items
                    or _NO_POINTS.fullmatch(normalized)
                    or _is_review_point(normalized, verdict_context=verdict_context)):
                # Keep explicit none-verdicts as their own items too: joining a
                # canonical line onto an unpunctuated header destroys its boundary.
                items.append(line)
            else:
                items[-1] += " " + line.strip()
        for item in items:
            s = _review_body_text(item)
            if s and not _NO_POINTS.match(s) and _is_review_point(s, verdict_context=verdict_context):
                out.append(s)
    return list(dict.fromkeys(out))

def extract_review_body_points(all_reviews: list[dict], head: str) -> list[tuple[float, str]]:
    """F3: Extract actionable/non-blocking review-body points from APPROVED, CHANGES_REQUESTED,
    and COMMENTED reviews by BOTH human users and bots."""
    extracted: list[tuple[float, str]] = []
    for review in all_reviews:
        if not isinstance(review, dict):
            continue
        state = review.get("state")
        if state not in ("APPROVED", "CHANGES_REQUESTED", "COMMENTED"):
            continue
        if review.get("commit_id") and review.get("commit_id") != head:
            continue
        body = str(review.get("body") or "").strip()
        if not body:
            continue
        at = _epoch(review.get("submitted_at"))
        points = review_body_points(body)
        # Preserve the overlay's extra actionable cues, without reclassifying
        # authoritative clean nit/non-blocking verdicts as findings.
        for raw_line in body.splitlines():
            line = _review_body_text(raw_line)
            if re.search(r"\b(?:nits?|nitpicks?|non[- ]?blocking)\b", line, re.IGNORECASE):
                continue
            m = _REVIEW_POINT_LINE_RE.match(raw_line)
            if (_REVIEW_POINT_CUE_RE.search(line) and
                    (m or ":" in line or "?" in line)):
                points.append(line)
        if points:
            if at is None:
                raise Refused("Actionable review body has unreadable submission time")
            extracted.extend((at, point) for point in dict.fromkeys(points))
    return extracted


def review_body_points_answered(read, number, all_reviews: list[dict], head: str, repo=REPO) -> None:
    """F3 + F5: Shared review-body point accounting across BOTH GitHub and Kanban approval routes."""
    points = extract_review_body_points(all_reviews, head)
    if not points:
        return
    # Group by review timestamp so each point must be answered strictly after its review was submitted.
    by_time: dict[float, list[str]] = {}
    for at, text in points:
        by_time.setdefault(at, []).append(text)
    for at, group in sorted(by_time.items()):
        replies = _non_bot_marked_replies_after(read, number, at, repo)
        unanswered = [
            p for idx, p in enumerate(group, start=1)
            if not _point_addressed_by_replies(idx, p, len(group), replies)
        ]
        if unanswered:
            quoted = "; ".join(f'"{p}"' for p in unanswered)
            raise Refused(
                f"Unanswered review body points: {quoted}. Answer each in PR #{number} with "
                f'{REVIEW_REPLY_MARKER} and a substantive disposition after the review was submitted'
            )


def _verify_safe_parent_chain(path: Path) -> None:
    uid = os.getuid()
    checked: set[Path] = set()
    for base in (path.parent, path.parent.resolve()):
        cur = base
        while True:
            if cur not in checked:
                checked.add(cur)
                st = os.lstat(cur)
                if stat.S_ISLNK(st.st_mode):
                    if st.st_uid not in (0, uid):
                        raise Refused(f"Foreign owner on validator parent symlink {cur}")
                    st = os.stat(cur)
                if not stat.S_ISDIR(st.st_mode) or st.st_uid not in (0, uid):
                    raise Refused(f"Unsafe validator parent directory {cur}")
                if (st.st_mode & 0o022) and not (st.st_mode & stat.S_ISVTX):
                    raise Refused(f"Unsafe writable validator parent directory {cur}")
            if cur.parent == cur:
                break
            cur = cur.parent


def _load_verified_validator(path: Path) -> tuple[dict, str]:
    """F1: Read validator bytes once via O_NOFOLLOW + fstat + parent-chain checks, verify optional
    PUSH_GUARD_VALIDATOR_SHA256 pin, and execute those exact bytes (never re-reading mutable paths)."""
    try:
        _verify_safe_parent_chain(path)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or (info.st_mode & 0o022):
                raise Refused("Selected review validator failed local custody/permissions checks")
            source = stream.read()
    except Refused:
        raise
    except OSError as exc:
        raise Refused(f"Cannot safely read review validator: {exc}") from exc
    digest = hashlib.sha256(source).hexdigest()
    pinned = os.environ.get(VALIDATOR_SHA_ENV)
    if pinned is not None:
        if not isinstance(pinned, str) or not _SHA64_RE.fullmatch(pinned):
            raise Refused(f"Malformed {VALIDATOR_SHA_ENV} digest pin")
        if not hmac.compare_digest(digest, pinned):
            raise Refused("Selected review validator SHA-256 digest mismatch")
    return _exec_validator(source, path), digest


def _exec_validator(source: bytes, path: Path) -> dict:
    """Execute only the checked bytes, with run_path-compatible module identity."""
    name = "push_guard_review_validator"
    module = types.ModuleType(name)
    module.__file__ = str(path)
    module.__package__ = None
    previous = sys.modules.get(name)
    sys.modules[name] = module
    try:
        exec(compile(source, str(path), "exec"), module.__dict__)
    except (Exception, SystemExit) as exc:
        raise Refused(f"Selected review validator failed to load: {exc}") from exc
    finally:
        if previous is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = previous
    return module.__dict__


_HIGH_RISK_BOUNDARIES = (
    (
        "security-auth",
        re.compile(
            r"(?:^|[/_.-])(?:"
            r"auth[nz]?|authenticat\w*|authoriz\w*|oauth2?|oidc|saml|sso|jwt|jwks|rbac|acl|iam|mfa|totp|webauthn|passkey|"
            r"security|secrets?|credentials?|passwords?|passwd|kms|hsm|crypto(?:graphy)?|cipher|"
            r"encrypt(?:ion)?|decrypt(?:ion)?|signing|signer|signatures?|vault|keychain|keystore|"
            r"private[_-]?key|public[_-]?key|pubkey|ssh[_-]?key|api[_-]?key|secret[_-]?key|signing[_-]?key|"
            r"token[_-]?broker|(?:access|refresh|auth|bearer|session|github|oauth|api)[_-]?tokens?|"
            r"token[_-]?(?:store|vault|auth|refresh|mint|sign|exchange|revok\w*|rotat\w*|secret|cred\w*)|"
            r"tls|ssl|mtls|certs?|certificates?|x509|gpg|pgp|csrf|xsrf|cors|csp|sandbox|"
            r"permissions?|privileges?|sudoers|gitleaks|denylist"
            r")(?:[/_.-]|$)"
            r"|(?:^|/)\.env(?:\.[^/]+)?$"
            r"|(?:^|/)auth\.json$"
            r"|\.(?:pem|key|p12|pfx|jks)$",
            re.IGNORECASE,
        ),
    ),
    (
        "money-spend",
        re.compile(
            r"(?:^|[/_.-])(?:"
            r"money|spend(?:ing)?|bill(?:ing|able)|invoices?|budgets?|costs?|costing|"
            r"pricing|prices?|payments?|payouts?|stripe|subscriptions?|quotas?|credits?|"
            r"wallet|charges?|refunds?|rentals?|compute[_-]?rentals?|gpu[_-]?rentals?|"
            r"vast[_-]?ai|runpod|lambda[_-]?labs|metering|usage[_-]?bill\w*|pacer|pacing|rate[_-]?limit\w*"
            r")(?:[/_.-]|$)",
            re.IGNORECASE,
        ),
    ),
    (
        "db-schema",
        re.compile(
            r"\.(?:sql|ddl)$"
            r"|(?:^|[/_.-])(?:"
            r"migrations?|alembic|flyway|liquibase|prisma|drizzle|ddl|cutover|backfill|"
            r"schemas?|aurora|rds|postgres(?:ql)?|"
            r"sqlite[_-]?(?:migrat\w*|schema|cutover|wal|lock)|"
            r"db[_-]?(?:migrat\w*|schema|cutover|init|bootstrap)|"
            r"database[_-]?(?:migrat\w*|schema|cutover)|"
            r"persistence[_-]?(?:schema|migrat\w*|cutover)"
            r")(?:[/_.-]|$)",
            re.IGNORECASE,
        ),
    ),
    (
        "deploy-infra",
        re.compile(
            r"^\.github/"
            r"|(?:^|/)(?:deploy|infra|terraform|ansible|helm|k8s|kubernetes|pulumi|cloudformation|"
            r"systemd|launchd|launch[_-]?agents|launch[_-]?daemons|hosts)/"
            r"|(?:^|/)scripts/ci/"
            r"|^scripts/(?:ci-|pre-push|test-all|deploy|release|install)"
            r"|^install\.sh$"
            r"|(?:^|/)Dockerfile(?:\.[^/]+)?$"
            r"|(?:^|/)(?:docker-)?compose[^/]*\.ya?ml$"
            r"|\.(?:tf|tfvars|hcl|service|timer|socket|plist)$"
            r"|(?:^|/)hermes[-_]sync(?:$|[./_-])"
            r"|(?:^|/)update_[a-z0-9_.-]+"
            r"|(?:^|/)hermes[-_]core[-_]update"
            r"|(?:^|/)core/patches/"
            r"|(?:^|/)home/plugins-(?:enabled|every-host)\.txt$",
            re.IGNORECASE,
        ),
    ),
    (
        "policy-guards",
        re.compile(
            r"^\.githooks/"
            r"|(?:^|/)ship[-_]only[-_]guard(?:/|$|\.)"
            r"|(?:^|/)push[-_]guard(?:/|$|\.)"
            r"|(?:^|/)live[-_]checkout[-_]guard(?:/|$|\.)"
            r"|(?:^|/)kanban[_-]selfwork[_-]risk"
            r"|(?:^|/)hermes[-_]core[-_]wt[-_]land"
            r"|(?:^|/)hermes[-_]core[-_]wt(?:$|\.)"
            r"|(?:^|/)commit[-_]scope[-_]guard"
            r"|(?:^|/)risk[-_]policy"
            r"|(?:^|/)review[-_](?:gate|policy|validator|chain)"
            r"|(?:^|/)gh[-_]shim(?:$|\.)",
            re.IGNORECASE,
        ),
    ),
)


def _normalize_risk_path(path):
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", path))


def _valid_risk_path(path):
    return (
        isinstance(path, str) and bool(path) and not path.startswith("/")
        and "\\" not in path
        and all(ord(c) >= 32 and ord(c) != 127 for c in path)
        and all(part not in {"", ".", ".."} for part in path.split("/"))
    )


def classify_pr_risk(files, cap=None):
    """Fail-closed high-risk boundary classifier over a PR's changed file inventory.

    Returns dict {"high_risk": bool, "reasons": list[str], "files": list[str]}.
    Missing, empty, malformed, or potentially truncated file lists fail closed as high-risk.
    """
    if not isinstance(files, list) or not files:
        return {"high_risk": True, "reasons": ["unreadable or empty PR file inventory"], "files": []}
    if cap is not None and len(files) >= cap:
        return {"high_risk": True, "reasons": [f"PR file inventory reached cap ({len(files)} >= {cap})"], "files": []}
    paths = []
    for entry in files:
        if isinstance(entry, str):
            cands = [entry]
        elif isinstance(entry, dict):
            primary = entry.get("filename") if "filename" in entry else entry.get("path")
            cands = [primary]
            prev = entry.get("previous_filename") or entry.get("previous_path")
            if prev is not None:
                cands.append(prev)
        else:
            return {"high_risk": True, "reasons": ["malformed PR file entry"], "files": []}
        for p in cands:
            if not _valid_risk_path(p):
                return {"high_risk": True, "reasons": ["invalid or missing PR file path"], "files": []}
            paths.append(p)
    reasons = []
    for p in paths:
        norm = _normalize_risk_path(p)
        for category, pattern in _HIGH_RISK_BOUNDARIES:
            if pattern.search(norm):
                reasons.append(f"{category}:{p}")
                break
    return {"high_risk": bool(reasons), "reasons": reasons, "files": paths}


def pr_files(read, number, pr, repo=REPO):
    """Fetch bounded PR changed files inventory; return None on any read/truncation failure (fail closed)."""
    try:
        rows = pages(read, f"repos/{repo}/pulls/{number}/files")
    except Refused:
        return None
    expected = pr.get("changed_files")
    if isinstance(expected, int) and not isinstance(expected, bool) and expected > len(rows):
        return None
    return rows


def approval(read, number, head, pr, review_task, implementation_task, repo=REPO, worktree=""):
    all_reviews = pages(read, f"repos/{repo}/pulls/{number}/reviews")
    effective = reviews(read, number, head, pr, repo, all_reviews=all_reviews)
    if review_task:
        # F1: Prefer installed read-only/owned paths only; reject mutable checkout fallback unless pinned.
        installed_candidates = [
            Path.home() / ".hermes/lib/core-tools/hermes-core-wt-land",
            Path.home() / ".hermes/bin/hermes-core-wt-land",
        ]
        checkout_fallback = Path.home() / "code/hermes/home/bin/hermes-core-wt-land"
        path = next((p for p in installed_candidates if p.is_file()), None)
        if path is None:
            if checkout_fallback.is_file() and os.environ.get(VALIDATOR_SHA_ENV):
                path = checkout_fallback
            else:
                raise Refused("Installed Kanban review validator unavailable (mutable checkout fallback "
                              "requires PUSH_GUARD_VALIDATOR_SHA256); use independent GitHub approval")
        validator, validator_sha = _load_verified_validator(path)

        class Reader:
            cwd = worktree

            def json(self, *args, **kwargs):
                try:
                    return read(*args), None
                except Exception as exc:
                    return None, str(exc)

        gate = validator.get("review_gate")
        if not callable(gate):
            raise Refused("Selected review validator lacks callable review_gate")
        receipt = gate(Reader(), repo, {"number": number}, head,
                       pr["head"]["ref"], BRANCH, review_task,
                       impl_task=implementation_task,
                       approved_sha="", pr_reuse_s=0.0)
        if (not isinstance(receipt, dict) or receipt.get("verdict") != "approve"
                or receipt.get("reviewed_sha") != head
                or receipt.get("reviewed_pr") != f"https://github.com/{repo}/pull/{number}"):
            raise Refused("Invalid review receipt")
        # F4: Missing or non-callable review_reply_guard MUST refuse (never silently skip).
        thread_guard = validator.get("review_reply_guard")
        if not callable(thread_guard):
            raise Refused("Selected review validator lacks callable review_reply_guard")
        points_answered(read, number, receipt, repo)
        review_body_points_answered(read, number, all_reviews, head, repo)
        with contextlib.redirect_stdout(sys.stderr):
            code, why = thread_guard(Reader(), repo, {"number": number}, receipt, "")
        if code is not None:
            raise Refused(f"Unanswered review points: {why}")
        return {**receipt, "validator_sha256": validator_sha}
    author = pr.get("user", {}).get("login")
    user = read("api", "user")
    lander = user.get("login") if isinstance(user, dict) else None
    if not identity(author) or not identity(lander):
        raise Refused("Cannot establish author/lander independence")
    excluded = {author.lower(), lander.lower()}
    for login, review in effective.items():
        if (login not in excluded and review["state"] == "APPROVED"
                and review.get("commit_id") == head and review["user"].get("type") == "User"):
            # F3: Independent GitHub approval MUST also pass the shared review-body reply gate.
            review_body_points_answered(read, number, all_reviews, head, repo)
            return {"source": "github", "id": review["id"], "reviewed_sha": head}
    files = pr_files(read, number, pr, repo)
    risk = classify_pr_risk(files)
    if not risk["high_risk"] and repo not in strict_review_repos():
        review_body_points_answered(read, number, all_reviews, head, repo)
        return {
            "source": "routine-waived",
            "reviewed_sha": head,
            "risk": "routine",
            "files_checked": len(risk["files"]),
        }
    summary = ", ".join(risk["reasons"][:4])
    if len(risk["reasons"]) > 4:
        summary += f" (+{len(risk['reasons']) - 4} more)"
    raise Refused(f"No independent review approves the current exact head (high-risk: {summary})")


def unresolved_threads(read, number, repo):
    """An approval never silently overrides unresolved inline findings."""
    owner, name = repo.split('/')
    cursor = ""
    for _ in range(30):
        query = ('query($owner:String!,$name:String!,$number:Int!,$cursor:String){'
                 'repository(owner:$owner,name:$name){pullRequest(number:$number){'
                 'reviewThreads(first:100,after:$cursor){nodes{isResolved}'
                 'pageInfo{hasNextPage endCursor}}}}}')
        args = ['api', 'graphql', '-f', f'query={query}', '-f', f'owner={owner}',
                '-f', f'name={name}', '-F', f'number={number}']
        if cursor:
            args.extend(['-f', f'cursor={cursor}'])
        data = read(*args)
        try:
            if data.get('errors'):
                raise ValueError('GraphQL errors')
            threads = data['data']['repository']['pullRequest']['reviewThreads']
            nodes, page = threads['nodes'], threads['pageInfo']
            if not isinstance(nodes, list) or type(page['hasNextPage']) is not bool:
                raise ValueError('bad inventory')
            if any(not isinstance(n, dict) or n.get('isResolved') is not True for n in nodes):
                raise Refused('Unresolved or unreadable PR review threads')
            if not page['hasNextPage']:
                return
            next_cursor = page['endCursor']
            if not identity(next_cursor) or next_cursor == cursor:
                raise ValueError('bad cursor')
            cursor = next_cursor
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise Refused('Unreadable PR review thread inventory') from exc
    raise Refused('PR review thread inventory exceeds bounded pagination')


def verified_worktree(worktree, head):
    """Opt-in Git context for the installed chain verifier; never infer cwd."""
    if not worktree:
        return ""
    try:
        path = str(Path(worktree).resolve(strict=True))
        result = subprocess.run(["git", "-C", path, "rev-parse", "--verify", "HEAD"],
                                capture_output=True, text=True, timeout=30)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        raise Refused(f"Cannot read review worktree: {exc}") from exc
    if result.returncode or result.stdout.strip() != head:
        raise Refused("Review worktree must be a Git checkout at the requested exact head")
    return path


def land(number, head, review_task="", implementation_task="", read=gh, repo=REPO, worktree="",
         *, scoped_ci_ruling="", owned_checks=None, allowed_red=None, cp_read=None):
    if repo not in landing_repos():
        raise Refused("Repository is not configured for this landing path")
    if not re.fullmatch(r"[0-9a-f]{40}", head) or number <= 0:
        raise Refused("A positive PR number and full lowercase 40-hex head are required")
    if review_task and (not implementation_task or review_task == implementation_task):
        raise Refused("Kanban review requires a distinct implementation task identity")
    worktree = verified_worktree(worktree, head)
    pr = current_pr(read, number, head, repo)
    scoped = None
    if scoped_ci_ruling or owned_checks is not None or allowed_red is not None:
        scoped = scoped_policy(scoped_ci_ruling, owned_checks, allowed_red, number, head, repo, cp_read)
    checks = ci(read, head, repo, scoped=scoped)
    review = approval(read, number, head, pr, review_task, implementation_task, repo, worktree)
    if checks["mode"] == "scoped" and review.get("source") == "routine-waived":
        raise Refused("Scoped CI always requires independent exact-head approval")
    if worktree and review.get("review_kind") == "delta":
        # review_chain fetches origin/main best-effort. A stale/foreign mirror can
        # otherwise widen the root's file coverage by supplying an older fork point.
        # Check after approval: this is the ref the chain just used, not a pre-fetch ref.
        base_ref = subprocess.run(["git", "-C", worktree, "rev-parse", "--verify",
                                   f"refs/remotes/origin/{BRANCH}"],
                                  capture_output=True, text=True, timeout=30)
        if base_ref.returncode or base_ref.stdout.strip() != pr["base"].get("sha"):
            raise Refused("Review worktree origin/main must match the authoritative PR base")
    unresolved_threads(read, number, repo)
    # Refuse base/head movement during preflight. The REST SHA is a server-side head CAS.
    fresh = current_pr(read, number, head, repo)
    if fresh["base"].get("sha") != pr["base"].get("sha"):
        raise Refused("Base moved during preflight; retry against fresh evidence")
    result = read("api", f"repos/{repo}/pulls/{number}/merge", "--method", "PUT",
                  "-f", f"sha={head}", "-f", "merge_method=rebase")
    if not isinstance(result, dict) or result.get("merged") is not True:
        raise Refused("Merge was not confirmed")
    after = read("api", f"repos/{repo}/pulls/{number}")
    if after.get("merged") is not True or after.get("head", {}).get("sha") != head:
        raise Refused("Merge response succeeded but exact PR readback is unverified; do not retry blindly")
    return {"repo": repo, "pr": number, "head": head, "merged": True,
            "merge_commit_sha": after.get("merge_commit_sha"), "checks": checks, "review": review}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=REPO)
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--head", required=True)
    parser.add_argument("--review-task", default="")
    parser.add_argument("--implementation-task", default="")
    parser.add_argument("--worktree", default="",
                        help="Git checkout at --head for verifying delta Kanban review chains")
    parser.add_argument("--scoped-ci-ruling", default="", help="Human CP card_id:comment_id scoped-ci-v1 policy")
    parser.add_argument("--owned-checks", action="append", help="Exact owned check name; repeat (commas are literal)")
    parser.add_argument("--allowed-red", action="append", help="Exact check name=attributing_card_id; repeat")
    args = parser.parse_args()
    try:
        allowed = None
        if args.allowed_red is not None:
            allowed = {}
            for entry in args.allowed_red:
                name, sep, card = entry.rpartition("=")
                if not sep or name in allowed:
                    raise Refused("Malformed or duplicate --allowed-red")
                allowed[name] = card
        result = land(args.pr, args.head, args.review_task, args.implementation_task,
                      repo=args.repo, worktree=args.worktree, scoped_ci_ruling=args.scoped_ci_ruling,
                      owned_checks=args.owned_checks, allowed_red=allowed)
    except Exception as exc:
        print(f"PR LANDING REFUSED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
