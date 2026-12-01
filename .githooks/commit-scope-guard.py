#!/usr/bin/env python3
"""Refuse commits that span unrelated mods or overlap a retained stash.

Why: hermes-mods is a shared working tree. Another session's staged edits/deletions ride into your commit
if you don't check `git diff --cached`. Commit 74e8c4e (session-panel) silently deleted
plugins/session-mentions/shepherd.py for a concurrent session, leaving main broken until its sibling landed.
Likewise, a retained `git stash` overlapping the mod you are committing often means half a change
(e.g. tests without code, or code without tests) was left behind in the stash.

Signal: a "mod" is plugins/<n>, desktop-plugins/<n> (same <n> = same mod, so a plugin and its Desktop half may
travel together) or skills/<cat>/<n>. Files elsewhere (tests/, core/, README.md, ...) are neutral.
- Two or more distinct mods staged -> refuse. Override: HERMES_MODS_ALLOW_MULTI_MOD=1.
- Any retained stash touches a staged mod -> refuse (even with HERMES_MODS_ALLOW_MULTI_MOD=1).
  Override: HERMES_MODS_IGNORE_STASH=1.
Usage: commit-scope-guard.py [--staged-from-stdin] [--check-stash]
       (default reads `git diff --cached --name-status` and checks stashes).
"""
import os
import subprocess
import sys


def mod_of(path):
    p = path.split("/")
    if p[0] in ("plugins", "desktop-plugins") and len(p) > 2:
        return p[1].replace("_", "-")
    if p[0] == "skills" and len(p) > 3:
        return p[2].replace("_", "-")
    return None


def check(name_status_lines):
    """Return (mods, deleted_by_mod) from `git diff --name-status` lines."""
    mods, deleted = {}, {}
    for line in name_status_lines:
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status, paths = parts[0], parts[1:]
        for path in paths:
            m = mod_of(path)
            if m is None:
                continue
            mods.setdefault(m, []).append(path)
            if status.startswith("D"):
                deleted.setdefault(m, []).append(path)
    return mods, deleted


def list_stashes():
    """Return list of (ref, oid, subject) from `git stash list`."""
    proc = subprocess.run(["git", "stash", "list", "--format=%gd%x09%H%x09%s"],
                          capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    out = []
    for line in proc.stdout.splitlines():
        parts = line.split("\t", 2)
        if len(parts) < 2:
            continue
        ref, oid = parts[0], parts[1]
        subject = parts[2] if len(parts) > 2 else ""
        out.append((ref, oid, subject))
    return out


def stash_paths(oid):
    """Return sorted unique file paths stored in stash commit `oid` (including untracked ^3 if present)."""
    paths = set()
    diff = subprocess.run(["git", "diff", "--name-only", "--no-renames", f"{oid}^1", oid],
                          capture_output=True, text=True, check=False)
    if diff.returncode == 0:
        paths.update(p for p in diff.stdout.splitlines() if p)
    untracked = subprocess.run(["git", "ls-tree", "-r", "--name-only", f"{oid}^3"],
                               capture_output=True, text=True, check=False)
    if untracked.returncode == 0:
        paths.update(p for p in untracked.stdout.splitlines() if p)
    return sorted(paths)


def check_stash_overlaps(staged_mods, stashes):
    """Return list of (ref, subject, overlapping_mods, overlapping_paths) for stashes overlapping staged_mods."""
    staged = set(staged_mods)
    if not staged:
        return []
    overlaps = []
    for ref, subject, paths in stashes:
        ov_paths = [p for p in paths if mod_of(p) in staged]
        if not ov_paths:
            continue
        ov_mods = sorted({mod_of(p) for p in ov_paths})
        overlaps.append((ref, subject, ov_mods, ov_paths))
    return overlaps


def find_stash_overlaps(staged_mods):
    """Inspect real git stashes and return overlaps with `staged_mods`."""
    entries = list_stashes()
    if not entries:
        return []
    stashes = [(ref, subject, stash_paths(oid)) for ref, oid, subject in entries]
    return check_stash_overlaps(staged_mods, stashes)


def main():
    from_stdin = "--staged-from-stdin" in sys.argv
    if from_stdin:
        lines = sys.stdin.read().splitlines()
    else:
        lines = subprocess.run(["git", "diff", "--cached", "--name-status"], capture_output=True, text=True,
                               check=True).stdout.splitlines()
    mods, deleted = check(lines)
    if len(mods) >= 2 and os.environ.get("HERMES_MODS_ALLOW_MULTI_MOD") != "1":
        err = sys.stderr.write
        err("pre-commit: staged changes span %d unrelated mods: %s\n" % (len(mods), ", ".join(sorted(mods))))
        for m in sorted(mods):
            err("  %s: %d file(s)%s\n" % (m, len(mods[m]), "  (%d DELETED: %s)" % (len(deleted[m]), ", ".join(deleted[m]))
                                        if m in deleted else ""))
        err("Another session's staged work may have ridden in. Unstage what is not yours (`git restore --staged <path>`),\n"
            "or `git commit -- <your paths>`. If this really is one change: HERMES_MODS_ALLOW_MULTI_MOD=1 git commit ...\n")
        return 1

    check_stash = (not from_stdin) or ("--check-stash" in sys.argv)
    if check_stash and mods and os.environ.get("HERMES_MODS_IGNORE_STASH") != "1":
        overlaps = find_stash_overlaps(mods)
        if overlaps:
            err = sys.stderr.write
            all_mods = sorted({m for _, _, ms, _ in overlaps for m in ms})
            err("pre-commit: retained stash overlaps staged mod(s): %s\n" % ", ".join(all_mods))
            for ref, subject, ov_mods, ov_paths in overlaps:
                err("  %s: %s  [mods: %s]\n" % (ref, subject, ", ".join(ov_mods)))
                for p in ov_paths[:10]:
                    err("    %s\n" % p)
                if len(ov_paths) > 10:
                    err("    ... (+%d more)\n" % (len(ov_paths) - 10))
            err("Half a change (e.g. tests without code, or code without tests) may be sitting in the stash.\n"
                "Pop or drop the stash first (`git stash pop` / `git stash drop`), or override explicitly:\n"
                "  HERMES_MODS_IGNORE_STASH=1 git commit ...\n")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
