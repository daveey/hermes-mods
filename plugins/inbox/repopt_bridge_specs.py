"""Repoptimizer bridge: specs.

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

def _update_markdown_frontmatter(raw_doc: str, updates: dict[str, Any], *, drop_keys: tuple[str, ...] = ()) -> str:
    """Update top-level scalar YAML frontmatter keys in a markdown document while preserving body and unknown keys."""
    m = _FRONTMATTER_BLOCK_RE.match(raw_doc)
    fmt_val = lambda v: "null" if v is None else ("true" if v is True else ("false" if v is False else str(v)))
    if not m:
        lines = [f"{k}: {fmt_val(v)}" for k, v in updates.items() if k not in drop_keys]
        return "---\n" + "\n".join(lines) + "\n---\n\n" + raw_doc.lstrip("\r\n")

    fm_block = m.group(1)
    rest = raw_doc[m.end():]
    seen: set[str] = set()
    out_lines: list[str] = []
    for line in fm_block.splitlines():
        km = _FRONTMATTER_KV_RE.match(line)
        if km:
            key = km.group(1)
            if key in drop_keys:
                seen.add(key)
                continue
            if key in updates:
                out_lines.append(f"{key}: {fmt_val(updates[key])}")
                seen.add(key)
                continue
        out_lines.append(line)
    for k, v in updates.items():
        if k not in seen and k not in drop_keys:
            out_lines.append(f"{k}: {fmt_val(v)}")
    return "---\n" + "\n".join(out_lines) + "\n---\n" + rest


def _sync_ideas_readme_status(repo_dir: Path, *, slug: str, title: str, status: str, priority: str = "medium", issue: Any = None, source: str = "spec-review") -> None:
    repopt = _load_repoptimizer()
    if repopt is not None:
        try:
            issue_int = int(issue) if issue not in (None, "", "null") and str(issue).isdigit() else None
            _repopt_submod(repopt, "idea").sync_ideas_readme_row(
                repo_dir,
                slug=slug,
                title=title,
                status=status,
                priority=priority,
                issue=issue_int,
                source=source,
            )
            return
        except Exception:
            pass
    readme_path = repo_dir / "docs" / "ideas" / "README.md"
    if not readme_path.is_file() or readme_path.is_symlink():
        return
    txt = readme_path.read_text(encoding="utf-8", errors="replace")
    link_tok = f"({slug}.md)"
    if link_tok in txt:
        new_lines = []
        for line in txt.splitlines():
            if link_tok in line and line.lstrip().startswith("|"):
                cells = line.split("|")
                if len(cells) >= 4:
                    cells[2] = f" `{status}` "
                    line = "|".join(cells)
            new_lines.append(line)
        readme_path.write_text("\n".join(new_lines) + ("\n" if txt.endswith("\n") else ""), encoding="utf-8")
        return
    row = f"| [{title}]({slug}.md) | `{status}` | {priority} | — | `{source}` |\n"
    if not txt.endswith("\n"):
        txt += "\n"
    readme_path.write_text(txt + row, encoding="utf-8")


_SPEC_DECISION_LOCK = threading.Lock()


def decide_proposed_spec(hermes_home: Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Approve, defer (backlog), or reject a proposed spec (`docs/specs/proposed/`) or pending idea (`docs/ideas/`)."""
    with _SPEC_DECISION_LOCK:
        return _decide_proposed_spec_locked(hermes_home, payload)


def _decide_proposed_spec_locked(hermes_home: Path, payload: dict[str, Any]) -> dict[str, Any]:
    repo_dir, lane = _resolve_repo_dir(hermes_home, payload)
    if repo_dir.name == "hermes-mods":
        raise ValueError("Refusing to mutate live ~/code/hermes-mods checkout")

    raw_spec_ref = str(payload.get("spec_file") or payload.get("file") or "").strip().replace("\\", "/").lstrip("/")
    if not raw_spec_ref or ".." in raw_spec_ref.split("/"):
        raise ValueError("spec_file must reference a .md file inside docs/specs/proposed/ or docs/ideas/")

    spec_file = Path(raw_spec_ref).name
    if (
        not spec_file
        or spec_file == "README.md"
        or not spec_file.endswith(".md")
        or "/" in spec_file
        or "\\" in spec_file
        or ".." in spec_file
    ):
        raise ValueError("spec_file must be a non-README .md filename inside docs/specs/proposed/ or docs/ideas/")

    raw_decision = str(payload.get("decision") or "").strip().lower()
    if raw_decision == "backlog":
        raw_decision = "defer"
    if raw_decision not in ("approve", "defer", "reject"):
        raise ValueError("decision must be 'approve', 'defer' ('backlog'), or 'reject'")
    decision = raw_decision

    proposed_dir = (repo_dir / "docs" / "specs" / "proposed").resolve()
    ideas_dir = (repo_dir / "docs" / "ideas").resolve()

    src: Path | None = None
    source_kind = "spec"
    if raw_spec_ref.startswith("docs/ideas/"):
        if raw_spec_ref != f"docs/ideas/{spec_file}":
            raise ValueError("spec_file inside docs/ideas/ must not contain nested subdirectories")
        cand = ideas_dir / spec_file
        if not cand.is_symlink() and cand.is_file() and cand.resolve().parent == ideas_dir:
            src = cand
            source_kind = "idea"
    elif raw_spec_ref.startswith("docs/specs/proposed/"):
        if raw_spec_ref != f"docs/specs/proposed/{spec_file}":
            raise ValueError("spec_file inside docs/specs/proposed/ must not contain nested subdirectories")
        cand = proposed_dir / spec_file
        if not cand.is_symlink() and cand.is_file() and cand.resolve().parent == proposed_dir:
            src = cand
            source_kind = "spec"
    elif "/" not in raw_spec_ref:
        cand_spec = proposed_dir / spec_file
        cand_idea = ideas_dir / spec_file
        if not cand_spec.is_symlink() and cand_spec.is_file() and cand_spec.resolve().parent == proposed_dir:
            src = cand_spec
            source_kind = "spec"
        elif not cand_idea.is_symlink() and cand_idea.is_file() and cand_idea.resolve().parent == ideas_dir:
            src = cand_idea
            source_kind = "idea"
    else:
        raise ValueError("spec_file must live inside docs/specs/proposed/ or docs/ideas/")

    if src is None:
        raise FileNotFoundError(f"Pending spec or idea not found: {raw_spec_ref}")

    if source_kind == "idea":
        raw_idea = src.read_text(encoding="utf-8", errors="replace")
        title_match = re.search(r"^#\s+(.+)$", raw_idea, re.M)
        title = title_match.group(1).strip() if title_match else Path(spec_file).stem
        prio_match = re.search(r"^priority:\s*(\S+)", raw_idea, re.M)
        priority = prio_match.group(1).strip() if prio_match else "medium"
        issue_match = re.search(r"^issue:\s*(\S+)", raw_idea, re.M)
        issue_val = issue_match.group(1).strip() if issue_match else None
        slug = Path(spec_file).stem

        if decision == "approve":
            next_status = "ready"
            updated = _update_markdown_frontmatter(
                raw_idea,
                {"status": next_status, "approved_by": "david"},
                drop_keys=("requires_human_choice",),
            )
        elif decision == "defer":
            next_status = "idea"
            updated = _update_markdown_frontmatter(
                raw_idea,
                {"status": next_status},
                drop_keys=("requires_human_choice", "approved_by"),
            )
        else:
            next_status = "rejected"
            updated = _update_markdown_frontmatter(
                raw_idea,
                {"status": next_status},
                drop_keys=("requires_human_choice", "approved_by"),
            )
            reason_txt = str(payload.get("reason") or "").strip()
            if reason_txt and "## Rejection Note" not in updated:
                if not updated.endswith("\n"):
                    updated += "\n"
                updated += f"\n## Rejection Note\n\n{reason_txt}\n"

        src.write_text(updated, encoding="utf-8")
        _sync_ideas_readme_status(
            repo_dir,
            slug=slug,
            title=title,
            status=next_status,
            priority=priority,
            issue=issue_val,
            source="idea-review",
        )
        invalidate_cache(lane)
        return {
            "ok": True,
            "decision": decision,
            "source_kind": "idea",
            "status": next_status,
            "spec_file": spec_file,
            "dest": f"docs/ideas/{spec_file}",
        }

    if decision == "approve":
        active_dir = repo_dir / "docs" / "specs" / "active"
        active_dir.mkdir(parents=True, exist_ok=True)
        dst = active_dir / spec_file
        if dst.exists():
            raise FileExistsError(f"Active spec already exists: docs/specs/active/{spec_file}")
        shutil.move(str(src), str(dst))
        invalidate_cache(lane)
        return {
            "ok": True,
            "decision": "approve",
            "source_kind": "spec",
            "spec_file": spec_file,
            "dest": f"docs/specs/active/{spec_file}",
        }

    # Defer or Reject on docs/specs/proposed/<spec_file>: record in docs/ideas/<slug>.md with status 'idea' or 'rejected'
    target_idea_status = "idea" if decision == "defer" else "rejected"
    raw_spec = src.read_text(encoding="utf-8", errors="replace")
    title_match = re.search(r"^#\s+(.+)$", raw_spec, re.M)
    title = title_match.group(1).strip() if title_match else Path(spec_file).stem
    default_note = "Deferred to idea backlog during proposed spec review." if decision == "defer" else "Rejected during proposed spec review."
    reason = str(payload.get("reason") or "").strip() or default_note

    stem = Path(spec_file).stem
    repopt = _load_repoptimizer()
    base_slug = (
        _repopt_submod(repopt, "idea").slugify(stem)
        if repopt is not None
        else (re.sub(r"[^a-z0-9]+", "-", stem.strip().lower()).strip("-")[:64] or "reviewed-spec")
    )

    ideas_dir_out = repo_dir / "docs" / "ideas"
    ideas_dir_out.mkdir(parents=True, exist_ok=True)
    eff_slug = base_slug
    idx = 2
    while (ideas_dir_out / f"{eff_slug}.md").exists():
        eff_slug = f"{base_slug}-{idx}"
        idx += 1

    today_str = date.today().isoformat()
    doc_path = ideas_dir_out / f"{eff_slug}.md"
    prio_match = re.search(r"^priority:\s*(\S+)", raw_spec, re.M)
    spec_priority = prio_match.group(1).strip() if prio_match else "medium"
    issue_match = re.search(r"^issue:\s*(\S+)", raw_spec, re.M)
    spec_issue = issue_match.group(1).strip() if issue_match else None
    if decision == "defer":
        fm_updates: dict[str, Any] = {
            "status": "idea",
            "deferred_from": f"docs/specs/proposed/{spec_file}",
        }
        if not prio_match:
            fm_updates["priority"] = "medium"
        if not re.search(r"^created:\s*\S+", raw_spec, re.M):
            fm_updates["created"] = today_str
        doc_content = _update_markdown_frontmatter(
            raw_spec,
            fm_updates,
            drop_keys=("requires_human_choice", "approved_by"),
        )
        explicit_reason = str(payload.get("reason") or "").strip()
        if explicit_reason and "## Deferral Note" not in doc_content:
            if not doc_content.endswith("\n"):
                doc_content += "\n"
            doc_content += f"\n## Deferral Note\n\n{explicit_reason}\n"
    else:
        doc_content = f"""---
status: {target_idea_status}
priority: {spec_priority}
issue: {spec_issue or 'null'}
source: spec-review
created: {today_str}
---

# {title}

## Rejected Spec

Originally proposed as `docs/specs/proposed/{spec_file}`.

## Evidence & Outcome

{reason}
"""
    doc_path.write_text(doc_content, encoding="utf-8")
    _sync_ideas_readme_status(
        repo_dir,
        slug=eff_slug,
        title=title,
        status=target_idea_status,
        priority=spec_priority,
        issue=spec_issue,
        source="spec-review",
    )

    src.unlink()
    invalidate_cache(lane)
    return {
        "ok": True,
        "decision": decision,
        "source_kind": "spec",
        "status": target_idea_status,
        "spec_file": spec_file,
        "slug": eff_slug,
        "idea_path": f"docs/ideas/{eff_slug}.md",
    }


