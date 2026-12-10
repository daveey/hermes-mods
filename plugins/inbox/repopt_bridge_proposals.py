"""Repoptimizer bridge: proposals.

Loaded privately by repopt_bridge to preserve its per-instance namespace.
Cross-component names are resolved in that facade, including monkeypatches.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import importlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable, Optional
import urllib.error
import urllib.parse

log = logging.getLogger("inbox.repopt_bridge")

def mirror_discuss_comment(
    hermes_home: Path,
    card_id: str,
    text: str,
    author: str = "operator:inbox-discuss",
) -> bool:
    """Best-effort mirror of an Inbox discussion note onto an Aurora CP card."""
    cid = str(card_id or "").strip()
    body_text = str(text or "").strip()[:1500]
    if not cid or not body_text:
        return False
    try:
        cp_cfg = _cp_config(Path(hermes_home).expanduser())
        if cp_cfg is None:
            return False
        base_url, token = cp_cfg
        _cp_request(
            base_url,
            token,
            "POST",
            f"/v1/cards/{urllib.parse.quote(cid, safe='')}/comments",
            body={
                "author": str(author or "operator:inbox-discuss").strip() or "operator:inbox-discuss",
                "body": body_text,
                "cb_exempt": True,
            },
            timeout=5.0,
        )
        return True
    except Exception:
        log.debug("repopt_bridge: mirror_discuss_comment failed for %s", cid, exc_info=True)
        return False


_APPROVAL_EXACT_CHOICES: frozenset[str] = frozenset({
    "approve",
    "approve_build",
    "approve_backlog",
    "accept",
    "yes",
})
_NON_APPROVAL_PREFIXES: tuple[str, ...] = ("reject", "deny", "defer", "cancel", "archive", "dismiss", "skip")
_DECOMPOSE_SLICE_COUNT_RE = re.compile(r"->\s*(\d+)\s+builder\s+slice", re.IGNORECASE)


def is_proposal_approval_choice(
    choice_id: Optional[str],
    choice_action: Optional[str] = None,
) -> bool:
    """Return True when a decision choice represents an explicit approval."""
    cid = str(choice_id or "").strip().lower()
    act = str(choice_action or "").strip().lower()
    if cid:
        if cid in _APPROVAL_EXACT_CHOICES or cid.startswith(("approve_", "approve-")):
            return True
        if cid == "no" or any(cid == p or cid.startswith((f"{p}_", f"{p}-")) for p in _NON_APPROVAL_PREFIXES):
            return False
    return act == "approve"


def _iter_proposal_context_dicts(ask_context: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect candidate metadata dicts from an Inbox ask/decision context."""
    dicts: list[dict[str, Any]] = []
    seen: set[int] = set()

    def _visit(obj: Any, depth: int = 0) -> None:
        if not isinstance(obj, dict) or id(obj) in seen or depth > 3:
            return
        seen.add(id(obj))
        dicts.append(obj)
        for key in ("metadata", "context", "ask", "card", "result", "repopt_proposal", "fields"):
            sub = obj.get(key)
            if isinstance(sub, dict):
                _visit(sub, depth + 1)

    _visit(ask_context)
    return dicts


def _extract_proposal_fields(ask_context: dict[str, Any]) -> tuple[str, str, str]:
    """Return `(spec_path, repo_path, lane)` extracted from `ask_context` and nested metadata."""
    spec_path = ""
    repo_path = ""
    lane = ""
    for d in _iter_proposal_context_dicts(ask_context):
        if not spec_path:
            for k in ("spec_path", "proposal_path"):
                v = d.get(k)
                if isinstance(v, str) and v.strip():
                    spec_path = v.strip()
                    break
        if not repo_path:
            v = d.get("repo_path")
            if isinstance(v, str) and v.strip():
                repo_path = v.strip()
        if not lane:
            v = d.get("lane")
            if isinstance(v, str) and v.strip():
                lane = v.strip()
        if spec_path and (repo_path or lane):
            break
    return spec_path, repo_path, lane


def has_proposal_spec_path(ask_context: Optional[dict[str, Any]]) -> bool:
    """Return True if `ask_context` already carries a `proposal_path` or `spec_path`."""
    if not isinstance(ask_context, dict):
        return False
    spec_path, _, _ = _extract_proposal_fields(ask_context)
    return bool(spec_path)


def _find_repopt_bin() -> str:
    found = shutil.which("repopt")
    if found:
        return found
    for cand in (
        Path(sys.executable).parent / "repopt",
        Path.home() / ".local" / "bin" / "repopt",
    ):
        try:
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand)
        except OSError:
            continue
    return "repopt"


def _parse_spawned_card_count(result: Any) -> Optional[int]:
    """Extract spawned builder card count from a decompose runner result or CompletedProcess."""
    if isinstance(result, dict):
        created = result.get("created_card_ids")
        if isinstance(created, list):
            return len(created)
        if result.get("slice_count") is not None:
            try:
                return int(result["slice_count"])
            except (TypeError, ValueError):
                pass
        slices = result.get("slices")
        if isinstance(slices, list):
            return len(slices)
        return None

    raw_text = ""
    if isinstance(result, str):
        raw_text = result
    elif hasattr(result, "stdout") and isinstance(result.stdout, str):
        raw_text = result.stdout
    raw_text = raw_text.strip()
    if not raw_text:
        return None
    try:
        parsed = json.loads(raw_text)
        if isinstance(parsed, dict):
            return _parse_spawned_card_count(parsed)
    except Exception:
        pass
    m = _DECOMPOSE_SLICE_COUNT_RE.search(raw_text)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    return None


def maybe_trigger_proposal_decompose(
    ask_context: Optional[dict[str, Any]],
    *,
    hermes_home: Path,
    runner: Optional[Callable[[list[str], Path], Any]] = None,
) -> Optional[threading.Thread]:
    """If an approved Inbox ask identifies a Repoptimizer proposal, decompose it in a daemon thread.

    Strictly validates that `spec_path` resolves inside the target repo root (rejecting `..`
    traversal and symlink escapes), never raises on decompose errors, and logs the spawned card
    count. Returns the started daemon `Thread` when triggered, or `None` on no-op/rejection.
    """
    if not isinstance(ask_context, dict):
        return None

    raw_choice = (
        ask_context.get("choice_id")
        or ask_context.get("choiceId")
        or ask_context.get("decision")
        or ask_context.get("action")
    )
    raw_choice_action = ask_context.get("choice_action") or ask_context.get("choiceAction")
    if (raw_choice is not None and str(raw_choice).strip()) or (
        raw_choice_action is not None and str(raw_choice_action).strip()
    ):
        if not is_proposal_approval_choice(
            str(raw_choice) if raw_choice is not None else None,
            str(raw_choice_action) if raw_choice_action is not None else None,
        ):
            return None

    raw_spec, raw_repo, raw_lane = _extract_proposal_fields(ask_context)
    if not raw_spec:
        return None

    if "\x00" in raw_spec or ".." in Path(raw_spec).parts:
        log.warning("repopt_bridge: rejecting unsafe proposal spec_path=%r", raw_spec)
        return None

    home = Path(hermes_home).expanduser()
    try:
        repo_dir, eff_lane = _resolve_repo_dir(home, {"repo_path": raw_repo, "lane": raw_lane})
    except Exception as exc:
        log.warning(
            "repopt_bridge: cannot resolve repo for proposal %r (repo_path=%r, lane=%r): %s",
            raw_spec,
            raw_repo,
            raw_lane,
            exc,
        )
        return None

    try:
        spec_cand = Path(raw_spec).expanduser()
        resolved_spec = (spec_cand if spec_cand.is_absolute() else (repo_dir / spec_cand)).resolve()
    except OSError as exc:
        log.warning("repopt_bridge: failed resolving proposal spec_path=%r: %s", raw_spec, exc)
        return None

    if resolved_spec == repo_dir or not resolved_spec.is_relative_to(repo_dir):
        log.warning(
            "repopt_bridge: rejecting proposal spec_path outside repo root (%s not in %s)",
            resolved_spec,
            repo_dir,
        )
        return None

    rel_spec = resolved_spec.relative_to(repo_dir).as_posix()
    cp_cfg = _cp_config(home)
    if cp_cfg:
        cp_url, cp_token = cp_cfg
    else:
        cp = _aurora_cp()
        # Keep the fallback process-env-only; do not enable file or alias lookup.
        cp_url = str(ask_context.get("cp_url") or cp.env_value(cp.URL_KEYS[0]) or "").strip()
        cp_token = cp.env_value(cp.TOKEN_KEYS[0])

    cmd: list[str] = [_find_repopt_bin(), "decompose", rel_spec]
    if cp_url:
        cmd.extend(["--cp-url", cp_url])
    cmd.extend(["--post-cards", "--json"])

    def _run_decompose() -> None:
        try:
            if runner is not None:
                res = runner(cmd, repo_dir)
            else:
                env = os.environ.copy()
                cp = _aurora_cp()
                if cp_url:
                    env[cp.URL_KEYS[0]] = cp_url
                if cp_token:
                    env[cp.TOKEN_KEYS[0]] = cp_token
                res = subprocess.run(
                    cmd,
                    cwd=str(repo_dir),
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
            rc = getattr(res, "returncode", 0)
            if isinstance(rc, int) and rc != 0:
                err_txt = str(getattr(res, "stderr", "") or getattr(res, "stdout", "")).strip()[:500]
                log.warning(
                    "repopt_bridge: repopt decompose failed for %s (lane=%s, rc=%s): %s",
                    rel_spec,
                    eff_lane or repo_dir.name,
                    rc,
                    err_txt,
                )
                return
            card_count = _parse_spawned_card_count(res)
            log.info(
                "repopt_bridge: instant proposal decompose succeeded for %s (lane=%s, spawned_cards=%s)",
                rel_spec,
                eff_lane or repo_dir.name,
                card_count if card_count is not None else "unknown",
            )
            invalidate_cache(eff_lane)
        except Exception:
            log.warning(
                "repopt_bridge: instant proposal decompose errored for %s (lane=%s)",
                rel_spec,
                eff_lane or repo_dir.name,
                exc_info=True,
            )

    t = threading.Thread(target=_run_decompose, name="inbox-proposal-decompose", daemon=True)
    t.start()
    return t


def maybe_trigger_card_proposal_decompose(
    card_id: str,
    ask_context: Optional[dict[str, Any]],
    *,
    hermes_home: Path,
    runner: Optional[Callable[[list[str], Path], Any]] = None,
) -> Optional[threading.Thread]:
    """Fetch Aurora CP card metadata for `card_id` and delegate to `maybe_trigger_proposal_decompose`."""
    cid = str(card_id or "").strip()
    if not cid:
        return None
    home = Path(hermes_home).expanduser()
    cp_cfg = _cp_config(home)
    if cp_cfg is None:
        return None
    base_url, token = cp_cfg
    try:
        resp = _aurora_cp().get(
            base_url,
            token,
            f"/v1/cards/{urllib.parse.quote(cid, safe='')}",
            timeout=5.0,
        )
    except Exception:
        log.debug("repopt_bridge: card metadata fetch failed for %s", cid, exc_info=True)
        return None
    if not isinstance(resp, dict):
        return None
    card_obj = resp.get("card") if isinstance(resp.get("card"), dict) else resp
    merged: dict[str, Any] = dict(ask_context or {})
    merged["card"] = card_obj
    return maybe_trigger_proposal_decompose(merged, hermes_home=home, runner=runner)
