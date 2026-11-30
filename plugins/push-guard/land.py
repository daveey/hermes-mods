#!/usr/bin/env python3
"""Immediate, exact-head PR landing. Never changes direct-push or server policy.

CLI entry is launch/display-only: it sends data selectors to the terminal tool's parent-owned launch and
prints the parent's final-effect receipt. Everything above ENV_KEY is the pre-shim implementation, kept for
its regression tests; main() never calls it.
"""
from __future__ import annotations

import argparse
import array
import contextlib
from datetime import datetime
import json
import os
from pathlib import Path
import re
import runpy
import socket
import subprocess
import sys

REPO = "daveey/hermes-mods"
BRANCH = "main"
landing_repos = runpy.run_path(str(Path(__file__).with_name("guard.py")))["landing_repos"]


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


def ci(read, head, repo=REPO):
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
        value = (run["id"], run.get("status") == "completed" and run.get("conclusion") == "success")
        if key not in latest or value[0] > latest[key][0]:
            latest[key] = value
    for status in statuses:
        if not identity(status.get("context")) or not positive_id(status.get("id")):
            raise Refused("Malformed commit status")
        key = (status["context"], None, "status", None)
        value = (status["id"], status.get("state") == "success")
        if key not in latest or value[0] > latest[key][0]:
            latest[key] = value
    if not latest:
        raise Refused("No exact-head CI evidence")
    if required:
        for name, app in required:
            matches = [ok for (n, a, _, _), (_, ok) in latest.items()
                       if n == name and (app in (None, -1) or a == app)]
            if not matches or not all(matches):
                raise Refused(f"Required check {name!r} is missing or not successful")
    elif not all(ok for _, ok in latest.values()):
        raise Refused("No required checks configured: ALL exact-head checks/statuses must succeed")
    return {"mode": "required" if required else "all", "observed": len(latest)}


def reviews(read, number, head, pr, repo=REPO):
    effective = {}
    for review in pages(read, f"repos/{repo}/pulls/{number}/reviews"):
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


def points_answered(read, number, receipt, repo=REPO):
    """Refuse while the approving review card lists non-blocking points that no non-bot PR comment marked
    REVIEW_REPLY_MARKER answers after the review completed (hermes-core-wt-land review_reply_guard's rule).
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
    for comment in pages(read, f"repos/{repo}/issues/{number}/comments"):
        user = comment.get("user") if isinstance(comment.get("user"), dict) else {}
        login = user.get("login")
        bot = user.get("type") != "User" or not identity(login) or login.endswith("[bot]")
        at = _epoch(comment.get("created_at"))
        if not bot and REVIEW_REPLY_MARKER in str(comment.get("body") or "") and at is not None and at > done:
            return
    quoted = "; ".join(f'"{p}"' for p in points)
    raise Refused(f"Unanswered review points: {quoted}. Answer each in PR #{number} with a comment containing "
                  f'{REVIEW_REPLY_MARKER} ("fixed in <sha>", "declined: <reason>", "follow-up <card>" or '
                  '"refuted: <evidence>") posted after the review completed')


def approval(read, number, head, pr, review_task, implementation_task, repo=REPO, worktree=""):
    effective = reviews(read, number, head, pr, repo)
    if review_task:
        # The established validator checks run/session independence and authenticated remote
        # execution custody. No caller-supplied receipt or COMMENT prose is an approval.
        candidates = [Path.home() / ".hermes/lib/core-tools/hermes-core-wt-land",
                      Path.home() / ".hermes/bin/hermes-core-wt-land",
                      Path.home() / "code/hermes/home/bin/hermes-core-wt-land"]
        path = next((p for p in candidates if p.is_file()), None)
        if path is None:
            raise Refused("Installed Kanban review validator unavailable; use independent GitHub approval")
        validator = runpy.run_path(str(path), run_name="push_guard_review_validator")

        class Reader:
            cwd = worktree

            def json(self, *args, **kwargs):
                try:
                    return read(*args), None
                except Exception as exc:
                    return None, str(exc)

        receipt = validator["review_gate"](Reader(), repo, {"number": number}, head,
                                           pr["head"]["ref"], BRANCH, review_task,
                                           impl_task=implementation_task,
                                           approved_sha="", pr_reuse_s=0.0)
        if (receipt.get("verdict") != "approve" or receipt.get("reviewed_sha") != head
                or receipt.get("reviewed_pr") != f"https://github.com/{repo}/pull/{number}"):
            raise Refused("Invalid review receipt")
        points_answered(read, number, receipt, repo)
        thread_guard = validator.get("review_reply_guard")
        if callable(thread_guard):
            # Parity with hermes-core-wt ship: the installed guard also reads every PR review body for points.
            # It never posts here (empty reply); its progress lines go to stderr so stdout stays one JSON line.
            with contextlib.redirect_stdout(sys.stderr):
                code, why = thread_guard(Reader(), repo, {"number": number}, receipt, "")
            if code is not None:
                raise Refused(f"Unanswered review points: {why}")
        return receipt
    author = pr.get("user", {}).get("login")
    user = read("api", "user")
    lander = user.get("login") if isinstance(user, dict) else None
    if not identity(author) or not identity(lander):
        raise Refused("Cannot establish author/lander independence")
    excluded = {author.lower(), lander.lower()}
    for login, review in effective.items():
        if (login not in excluded and review["state"] == "APPROVED"
                and review.get("commit_id") == head and review["user"].get("type") == "User"):
            return {"source": "github", "id": review["id"], "reviewed_sha": head}
    raise Refused("No independent review approves the current exact head")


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


def land(number, head, review_task="", implementation_task="", read=gh, repo=REPO, worktree=""):
    if repo not in landing_repos():
        raise Refused("Repository is not configured for this landing path")
    if not re.fullmatch(r"[0-9a-f]{40}", head) or number <= 0:
        raise Refused("A positive PR number and full lowercase 40-hex head are required")
    if review_task and (not implementation_task or review_task == implementation_task):
        raise Refused("Kanban review requires a distinct implementation task identity")
    worktree = verified_worktree(worktree, head)
    pr = current_pr(read, number, head, repo)
    checks = ci(read, head, repo)
    review = approval(read, number, head, pr, review_task, implementation_task, repo, worktree)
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


ENV_KEY = "HERMES_ORIGIN_CLI_BRIDGE"
_PACKET_LIMIT = 65536
_UNKNOWN = "CLI bridge outcome unknown; do not retry automatically"


def _locator(raw):
    """Parse the inherited launch locator. A locator is a channel, never a grant."""
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise Refused("No managed launch is offered to this process; landing runs only through the terminal "
                      "tool's parent-owned launch") from exc
    if (not isinstance(value, dict) or type(value.get("fd")) is not int or value["fd"] < 0
            or not isinstance(value.get("nonce"), str)):
        raise Refused(_UNKNOWN)
    return value


def launch_request(raw, args, timeout=60):
    """One attempt over the inherited parent socket; the parent is the only authority.

    No retry and no fallback to any direct GitHub path: an offered-but-broken channel is an unknown outcome.
    """
    value = _locator(raw)
    data = json.dumps({"nonce": value["nonce"], "args": args, "operation": "mods_land"},
                      separators=(",", ":")).encode("utf-8")
    if len(data) > _PACKET_LIMIT:
        raise Refused("Landing request is too large")
    try:
        duplicate = os.dup(value["fd"])
        try:
            channel = socket.socket(fileno=duplicate)
        except OSError:
            os.close(duplicate)
            raise
        with channel:
            if channel.family != socket.AF_UNIX or channel.type != socket.SOCK_SEQPACKET:
                raise Refused(_UNKNOWN)
            reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            with reader, writer:
                reader.settimeout(timeout)
                channel.settimeout(timeout)
                channel.sendmsg([data], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [writer.fileno()]))])
                writer.close()  # only the parent may keep the reply endpoint alive
                response, _, flags, _ = reader.recvmsg(_PACKET_LIMIT)
                if flags & socket.MSG_TRUNC:
                    raise Refused(_UNKNOWN)
        result = json.loads(response)
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        raise Refused(_UNKNOWN) from exc
    if not isinstance(result, dict):
        raise Refused(_UNKNOWN)
    return result


def _selectors(args, gh_read):
    """Validate data selectors only. Base is read as a hint when absent; the parent service verifies it."""
    repo = args.repo
    if repo not in landing_repos():
        raise Refused("Repository is not configured for this landing path")
    if not re.fullmatch(r"[0-9a-f]{40}", args.head) or args.pr <= 0:
        raise Refused("A positive PR number and full lowercase 40-hex head are required")
    if args.worktree:
        raise Refused("Managed landing does not accept --worktree yet (delta review chains are not ported)")
    if bool(args.review_task) != bool(args.implementation_task) or args.review_task == args.implementation_task != "":
        raise Refused("Kanban review requires a distinct implementation task identity")
    base = args.base
    if not base:
        pr = gh_read("api", f"repos/{repo}/pulls/{args.pr}")
        base = pr.get("base", {}).get("sha") if isinstance(pr, dict) and isinstance(pr.get("base"), dict) else None
    if not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{40}", base):
        raise Refused("Cannot establish the PR base selector; pass --base <40-hex>")
    return {"repo": repo, "pr": args.pr, "head": args.head, "base": base,
            "implementation_task": args.implementation_task, "review_task": args.review_task}


def run(argv, environ, stdout, stderr, gh=gh):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=REPO)
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--head", required=True)
    parser.add_argument("--base", default="")
    parser.add_argument("--review-task", default="")
    parser.add_argument("--implementation-task", default="")
    parser.add_argument("--worktree", default="")
    args = parser.parse_args(argv)
    try:
        selectors = _selectors(args, gh)
        result = launch_request(environ.get(ENV_KEY, ""), selectors)
        # Success is the parent's final-effect receipt only; nothing the child process knows can merge.
        if result.get("ok") is not True or result.get("outcome") != "merged_verified":
            raise Refused(str(result.get("error") or f"landing did not complete (outcome={result.get('outcome')})"))
    except Refused as exc:
        print(f"PR LANDING REFUSED: {exc}", file=stderr)
        return 1
    print(json.dumps(result, sort_keys=True), file=stdout)
    return 0


def main():
    return run(sys.argv[1:], os.environ, sys.stdout, sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
