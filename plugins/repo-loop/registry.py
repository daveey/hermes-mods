"""Loop registry: which lanes run a repo-optimization loop, and where.

Union of (a) cron jobs whose ``skills`` contain ``repo-manager`` (workdir -> repo path -> ``.hermes/repo-loop.yaml``
-> lane) and (b) the private ``<HERMES_HOME>/repo-loop/loops.yaml`` (``[{lane, repo_path}]``) for loops the hub
cannot infer. Pure file reads; no network, no git.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

MANIFEST = Path(".hermes") / "repo-loop.yaml"


def _yaml_load(text: str) -> Any:
    try:
        import yaml  # type: ignore
    except ImportError:  # pragma: no cover - yaml ships with Hermes
        return None
    try:
        return yaml.safe_load(text)
    except Exception:
        return None


def read_manifest(repo_path: Optional[str]) -> tuple[Optional[dict], bool]:
    """Return ``(manifest, ok)``; ok is False when the file is missing or not a mapping with a lane."""
    if not repo_path:
        return None, False
    p = Path(repo_path).expanduser() / MANIFEST
    try:
        data = _yaml_load(p.read_text(encoding="utf-8"))
    except OSError:
        return None, False
    if not isinstance(data, dict):
        return None, False
    return data, isinstance(data.get("lane"), str) and bool(data.get("lane"))


def cron_jobs(home: Path) -> list[dict]:
    try:
        data = json.loads((home / "cron" / "jobs.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    jobs = data.get("jobs") if isinstance(data, dict) else data
    return [j for j in jobs or [] if isinstance(j, dict)]


def private_loops(home: Path) -> list[dict]:
    try:
        data = _yaml_load((home / "repo-loop" / "loops.yaml").read_text(encoding="utf-8"))
    except OSError:
        return []
    if isinstance(data, dict):
        data = data.get("loops")
    return [x for x in data or [] if isinstance(x, dict)]


def _repo_slug(manifest: Optional[Mapping[str, Any]], repo_path: Optional[str]) -> Optional[str]:
    if manifest and isinstance(manifest.get("repo"), str):
        return manifest["repo"]
    return Path(repo_path).name if repo_path else None


def _job_pass(job: Mapping[str, Any]) -> dict:
    return {
        "cron_job_id": job.get("id"),
        "schedule": job.get("schedule_display") or job.get("schedule"),
        "enabled": bool(job.get("enabled", True)) and not job.get("paused_at"),
        "last_run_at": job.get("last_run_at"),
        "next_run_at": job.get("next_run_at"),
        "last_status": job.get("last_status"),
        "last_error": job.get("last_error"),
    }


def discover(home: Path, *, jobs: Optional[Iterable[Mapping[str, Any]]] = None,
             extra: Optional[Iterable[Mapping[str, Any]]] = None) -> list[dict]:
    """One entry per lane. A cron-derived entry wins over a private entry for the same lane."""
    jobs = cron_jobs(home) if jobs is None else list(jobs)
    extra = private_loops(home) if extra is None else list(extra)
    out: dict[str, dict] = {}
    for job in jobs:
        skills = job.get("skills") or ([job["skill"]] if job.get("skill") else [])
        if "repo-manager" not in skills:
            continue
        repo_path = job.get("workdir")
        manifest, ok = read_manifest(repo_path)
        lane = (manifest or {}).get("lane") if ok else None
        if not lane:
            continue
        out.setdefault(lane, {
            "lane": lane, "repo": _repo_slug(manifest, repo_path), "repo_path": repo_path, "manifest_ok": ok,
            "manager_session_id": (manifest or {}).get("manager_session"),
            "merge_mode": (manifest or {}).get("merge_mode"), "source": "cron", "pass": _job_pass(job),
        })
    for item in extra:
        repo_path = item.get("repo_path")
        manifest, ok = read_manifest(repo_path)
        lane = item.get("lane") or ((manifest or {}).get("lane") if ok else None)
        if not isinstance(lane, str) or not lane or lane in out:
            continue
        out[lane] = {
            "lane": lane, "repo": item.get("repo") or _repo_slug(manifest, repo_path), "repo_path": repo_path,
            "manifest_ok": ok, "manager_session_id": item.get("manager_session") or (manifest or {}).get(
                "manager_session"),
            "merge_mode": (manifest or {}).get("merge_mode"), "source": "registry",
            "pass": {"cron_job_id": None, "schedule": None, "enabled": False, "last_run_at": None,
                     "next_run_at": None, "last_status": None, "last_error": None},
        }
    return sorted(out.values(), key=lambda x: x["lane"])
