"""Repoptimizer bridge: repositories.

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

def _detect_subsystems_fallback(repo_dir: Path) -> list[str]:
    found: list[str] = []
    if (repo_dir / "Cargo.toml").exists():
        found.append("rust")
    if (repo_dir / "pyproject.toml").exists() or (repo_dir / "setup.py").exists():
        found.append("python")
    if (repo_dir / "package.json").exists():
        found.append("web")
    if (repo_dir / "Package.swift").exists():
        found.append("swift")
    if (repo_dir / "go.mod").exists():
        found.append("go")
    return sorted(found)


_GIT_REMOTE_URL_RE = re.compile(r"^\s*url\s*=\s*(.+?)\s*$")
_GITHUB_SLUG_RE = re.compile(r"github\.com[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$")
_UNCONF_SCAN_TTL_S = 120.0
_UNCONF_SCAN_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _read_git_origin_url(repo_dir: Path) -> str:
    """Read `[remote "origin"]` URL directly from `.git/config` without spawning git."""
    try:
        git_entry = repo_dir / ".git"
        cfg_path = git_entry / "config" if git_entry.is_dir() else None
        if cfg_path is None or not cfg_path.is_file():
            return ""
        in_origin = False
        for line in cfg_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            stripped = line.strip()
            if stripped.startswith("["):
                in_origin = stripped.lower() == '[remote "origin"]'
                continue
            if in_origin and (m := _GIT_REMOTE_URL_RE.match(line)):
                return m.group(1).strip()
    except OSError:
        pass
    return ""


def _read_git_origin_slug(repo_dir: Path) -> Optional[str]:
    """Read GitHub owner/repo directly from `.git/config` without spawning a git subprocess."""
    sm = _GITHUB_SLUG_RE.search(_read_git_origin_url(repo_dir))
    return sm.group(1) if sm else None


def _scan_unconfigured_repos(
    code_dir: Path,
    configured_paths: set[Path],
    configured_slugs: Optional[set[str]] = None,
) -> list[dict[str, Any]]:
    if not code_dir.is_dir():
        return []
    slug_set = {s.lower() for s in (configured_slugs or set()) if s}
    now = time.monotonic()
    key = str(code_dir)
    with _CACHE_LOCK:
        hit = _UNCONF_SCAN_CACHE.get(key)
        if hit is not None and (now - hit[0]) < _UNCONF_SCAN_TTL_S:
            return [
                r
                for r in hit[1]
                if Path(r["path"]) not in configured_paths
                and (not r.get("repo_slug") or str(r["repo_slug"]).lower() not in slug_set)
            ]

    scanned: list[dict[str, Any]] = []
    for child in sorted(code_dir.iterdir(), key=lambda p: p.name):
        if not child.is_dir() or child.name.startswith((".", "_")):
            continue
        if not (child / ".git").is_dir():
            continue
        try:
            resolved = child.resolve()
        except OSError:
            continue
        if (resolved / ".repopt" / "repo-loop.yaml").is_file() or (resolved / ".hermes" / "repo-loop.yaml").is_file():
            continue
        scanned.append({
            "name": child.name,
            "path": str(resolved),
            "repo_slug": _read_git_origin_slug(resolved),
            "has_non_loop_hermes_dir": (resolved / ".hermes").is_dir(),
            "detected_subsystems": _detect_subsystems_fallback(resolved),
        })
    with _CACHE_LOCK:
        _UNCONF_SCAN_CACHE[key] = (now, scanned)
    return [
        r
        for r in scanned
        if Path(r["path"]) not in configured_paths
        and (not r.get("repo_slug") or str(r["repo_slug"]).lower() not in slug_set)
    ]


def _repopt_submod(repopt: Any, name: str) -> Any:
    sub = getattr(repopt, name, None)
    if sub is not None:
        return sub
    return importlib.import_module(f"repoptimizer.{name}")


_DISCOVERY_LOCK = threading.Lock()
_DISCOVERY_CACHE: dict[tuple[str, str], tuple[float, Any, list[dict[str, Any]]]] = {}
_DISCOVERY_TTL_S = 35.0


def _discover_loops(hermes_home: Path, repopt: Any) -> list[dict[str, Any]]:
    if repopt is None:
        return []
    loop_registry = _repopt_submod(repopt, "loop_registry")
    code_dir = _code_root()
    home = Path(hermes_home).expanduser()
    key = (str(home), str(code_dir))
    # Discovery parses every repository manifest, including git-show fallbacks
    # for absent worktree files. Portfolio and per-lane refreshes share this
    # single flight; negative results are cached too. Never retain a failure.
    with _DISCOVERY_LOCK:
        hit = _DISCOVERY_CACHE.get(key)
        if hit is not None and hit[1] is loop_registry and time.monotonic() - hit[0] < _DISCOVERY_TTL_S:
            rows = hit[2]
        else:
            search_dirs = [code_dir] if code_dir.is_dir() else []
            rows = list(loop_registry.discover(home, search_dirs=search_dirs))
            if len(_DISCOVERY_CACHE) >= 32:
                _DISCOVERY_CACHE.clear()
            _DISCOVERY_CACHE[key] = (time.monotonic(), loop_registry, rows)
        # Mutation callers and enrichment must not modify discovery's cache.
        import copy
        return copy.deepcopy(rows)


def _validate_code_repo_dir(repo_path: str) -> Path:
    raw = str(repo_path or "").strip()
    if not raw:
        raise ValueError("repo_path is required")
    if "\x00" in raw or raw.startswith("-"):
        raise ValueError("invalid repo_path")
    if ".." in Path(raw).parts:
        raise ValueError("repo_path must not contain '..'")
    code_root = _code_root().expanduser().resolve()
    target = Path(raw).expanduser().resolve()
    if target == code_root or not target.is_relative_to(code_root):
        raise ValueError(f"repo_path must be inside {code_root}")
    if not target.is_dir():
        raise ValueError(f"repo_path is not an existing directory: {target}")
    return target


def _validate_repopt_repo_dir(repo_path: str) -> Path:
    target = _validate_code_repo_dir(repo_path)
    if not (
        (target / ".repopt" / "repo-loop.yaml").is_file()
        or (target / ".hermes" / "repo-loop.yaml").is_file()
    ):
        raise ValueError(f"repository has no .repopt/repo-loop.yaml manifest: {target}")
    return target


def _resolve_repo_dir(hermes_home: Path, payload: dict[str, Any]) -> tuple[Path, Optional[str]]:
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    raw_path = str(payload.get("repo_path") or "").strip()
    lane = str(payload.get("lane") or "").strip() or None
    if raw_path:
        return _validate_code_repo_dir(raw_path), lane
    if lane:
        repopt = _load_repoptimizer()
        if repopt is None:
            raise RuntimeError("repoptimizer is not available")
        discovered = _discover_loops(Path(hermes_home).expanduser(), repopt)
        matched = next((lp for lp in discovered if lp.get("lane") == lane), None)
        if not matched or not matched.get("repo_path"):
            raise ValueError(f"no local repository found for lane '{lane}'")
        return _validate_code_repo_dir(str(matched["repo_path"])), lane
    raise ValueError("repo_path or lane is required")


def preview_bootstrap(repo_path: str) -> dict[str, Any]:
    """Inspect a repo under `~/code` and preview `.repopt/` bootstrap settings."""
    repo_dir = _validate_code_repo_dir(repo_path)
    repopt = _load_repoptimizer()
    if repopt is None:
        raise RuntimeError("repoptimizer is not available")
    init_cmd = _repopt_submod(repopt, "init_cmd")

    remote_url = init_cmd.sanitize_remote_url(_read_git_origin_url(repo_dir))
    repo_slug = init_cmd.detect_github_slug(repo_dir) or f"softmax-universe/{repo_dir.name}"
    repo_name = repo_slug.split("/", 1)[-1]
    lane = re.sub(r"[^a-z0-9_-]", "-", repo_name.lower()).strip("-_") or "default"
    wf_info = init_cmd.scan_workflows(repo_dir)
    merge_mode = "merge_queue" if wf_info.get("uses_merge_queue") else "squash"
    subsystems, fast_check = init_cmd.detect_subsystems_and_check(repo_dir)

    has_repopt_dir = (repo_dir / ".repopt" / "repo-loop.yaml").is_file()
    has_legacy_loop = (repo_dir / ".hermes" / "repo-loop.yaml").is_file()
    has_non_loop_hermes_dir = (repo_dir / ".hermes").is_dir() and not has_legacy_loop

    probes = [
        {
            "id": f"{sname}_tests",
            "command": str(sdef.get("fast_check") or fast_check),
            "direction": "pass_required",
        }
        for sname, sdef in subsystems.items()
    ]

    return {
        "ok": True,
        "name": repo_dir.name,
        "repo_path": str(repo_dir),
        "remote_url": remote_url,
        "repo_slug": repo_slug,
        "lane": lane,
        "merge_mode": merge_mode,
        "uses_merge_queue": bool(wf_info.get("uses_merge_queue")),
        "workflows": list(wf_info.get("files") or []),
        "subsystems": subsystems,
        "detected_subsystems": sorted(subsystems.keys()),
        "fast_check": fast_check,
        "probes": probes,
        "has_repopt_dir": has_repopt_dir,
        "has_legacy_loop": has_legacy_loop,
        "has_non_loop_hermes_dir": has_non_loop_hermes_dir,
        "protected_live_checkout": repo_dir.name == "hermes-mods",
    }


def apply_bootstrap(hermes_home: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Initialize or migrate `.repopt/` in a repo under `~/code`, run doctor, and ensure Aurora lane."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    repo_dir = _validate_code_repo_dir(str(payload.get("repo_path") or ""))
    preview = preview_bootstrap(str(repo_dir))

    if repo_dir.name == "hermes-mods":
        return {
            "ok": False,
            "dry_run": True,
            "error": "Refusing to mutate live ~/code/hermes-mods checkout; run bootstrap in a detached worktree.",
            "preview": preview,
        }
    if bool(payload.get("dry_run")):
        return {
            "ok": True,
            "dry_run": True,
            "preview": preview,
        }

    repopt = _load_repoptimizer()
    if repopt is None:
        raise RuntimeError("repoptimizer is not available")
    init_cmd = _repopt_submod(repopt, "init_cmd")
    doctor = _repopt_submod(repopt, "doctor")
    loop_registry = _repopt_submod(repopt, "loop_registry")

    if (repo_dir / ".hermes" / "repo-loop.yaml").is_file() and not (repo_dir / ".repopt" / "repo-loop.yaml").is_file():
        action = "migrate"
        init_res = init_cmd.migrate_repo(repo_dir)
        manifest, _ = loop_registry.read_manifest(str(repo_dir))
        eff_lane = str((manifest or {}).get("lane") or payload.get("lane") or preview["lane"])
    else:
        action = "init"
        init_res = init_cmd.init_repo(
            repo_dir,
            repo_slug=payload.get("repo_slug") or None,
            lane=payload.get("lane") or None,
            merge_mode=payload.get("merge_mode") or None,
            merge_command=payload.get("merge_command") or None,
            force=bool(payload.get("force")),
            v2=bool(payload.get("v2", True)),
        )
        eff_lane = str(init_res.get("lane") or payload.get("lane") or preview["lane"])

    has_quiz = (repo_dir / ".repopt" / "pop-quiz.jsonl").is_file()
    doctor_res = doctor.run_doctor(repo_dir, run_probes=False, quiz=has_quiz)

    cp_lane: Optional[dict[str, Any]] = None
    cp_lane_error: Optional[str] = None
    cp_cfg = _cp_config(Path(hermes_home).expanduser())
    if cp_cfg is not None:
        base_url, token = cp_cfg
        lane_body: dict[str, Any] = {
            "actor": str(payload.get("actor") or "operator:desktop").strip() or "operator:desktop",
            "max_concurrent_runs": None,
        }
        try:
            cp_lane = _cp_request(
                base_url,
                token,
                "PUT",
                f"/v1/lanes/{urllib.parse.quote(eff_lane, safe='')}",
                body=lane_body,
                timeout=8.0,
            )
        except Exception as exc:
            cp_lane_error = str(exc)

    invalidate_cache(eff_lane)
    return {
        "ok": True,
        "action": action,
        "lane": eff_lane,
        "repo_path": str(repo_dir),
        "init": init_res,
        "doctor": doctor_res,
        "cp_lane": cp_lane,
        "cp_lane_error": cp_lane_error,
    }


def create_repo_idea(hermes_home: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Create a 1-page optimization idea under `<repo>/docs/ideas/`."""
    repo_dir, lane = _resolve_repo_dir(hermes_home, payload)
    if repo_dir.name == "hermes-mods":
        raise ValueError("Refusing to mutate live ~/code/hermes-mods checkout")
    title = str(payload.get("title") or "").strip()
    if not title:
        raise ValueError("title is required")

    slug_val: Optional[str] = None
    raw_slug = payload.get("slug")
    if raw_slug is not None:
        cand_slug = str(raw_slug).strip()
        if cand_slug:
            if (
                "/" in cand_slug
                or "\\" in cand_slug
                or ".." in cand_slug
                or Path(cand_slug).name != cand_slug
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,80}", cand_slug)
            ):
                raise ValueError("invalid idea slug")
            ideas_dir = (repo_dir / "docs" / "ideas").resolve()
            if (ideas_dir / f"{cand_slug}.md").resolve().parent != ideas_dir:
                raise ValueError("invalid idea slug")
            slug_val = cand_slug

    repopt = _load_repoptimizer()
    if repopt is None:
        raise RuntimeError("repoptimizer is not available")
    idea_mod = _repopt_submod(repopt, "idea")

    res = idea_mod.create_idea(
        repo_dir,
        title=title,
        slug=slug_val,
        priority=str(payload.get("priority") or "medium").strip() or "medium",
        source=str(payload.get("source") or "desktop").strip() or "desktop",
        summary=str(payload.get("summary") or "").strip(),
        create_github_issue=bool(payload.get("create_github_issue")),
    )
    invalidate_cache(lane)
    return {"ok": True, **res}


def run_repo_doctor(hermes_home: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Run `repoptimizer.doctor.run_doctor` for a repo and invalidate its cache."""
    repo_dir, lane = _resolve_repo_dir(hermes_home, payload)
    repopt = _load_repoptimizer()
    if repopt is None:
        raise RuntimeError("repoptimizer is not available")
    doctor_mod = _repopt_submod(repopt, "doctor")

    has_quiz = (
        bool(payload["run_quiz"])
        if "run_quiz" in payload and payload["run_quiz"] is not None
        else (repo_dir / ".repopt" / "pop-quiz.jsonl").is_file()
    )
    res = doctor_mod.run_doctor(
        repo_dir,
        run_probes=bool(payload.get("run_probes")),
        quiz=has_quiz,
    )
    invalidate_cache(res.get("lane") or lane)
    return res
