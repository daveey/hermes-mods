#!/usr/bin/env python3
"""Physical-line production source ratchet; stdlib only, Git-discovered files.

This is a regression check, not a security boundary. Source/exclusion policy
changes still need review. Blank lines and comments count toward the ceiling.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BASELINE = "scripts/loc_baseline.json"
MAX_LINES = 1000
SOURCE_SUFFIXES = {
    ".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts",
    ".sh", ".bash", ".zsh", ".swift", ".c", ".h", ".cc", ".cpp", ".hpp",
    ".m", ".mm", ".rs", ".go", ".java", ".kt", ".rb", ".pl", ".php",
    ".lua", ".r", ".css", ".scss", ".html", ".vue", ".svelte", ".sql", ".graphql",
    ".gql", ".proto", ".ps1", ".psm1", ".fish", ".awk", ".dart", ".zig", ".hs",
    ".ex", ".exs", ".erl", ".jl", ".clj", ".cljs", ".scala",
}
EXCLUDED_DIRS = {
    "test", "tests", "__tests__", "fixtures", "__fixtures__", "snapshots",
    "__snapshots__",
}
# Only conventional repository-root output/vendor trees are exempt. A nested
# module named build/generated/vendor may still be hand-written production code.
EXCLUDED_ROOTS = {
    "vendor", "vendored", "third_party", "node_modules",
    "generated", "__generated__", "dist", "build",
}


def git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(root), *args], stderr=subprocess.PIPE)


def is_source(path: str, content: bytes = b"") -> bool:
    """Include source anywhere (including skills/tools/hooks), not only plugins.

    Generated/vendored exclusions are path-based, not self-declared comments.
    Extensionless executable scripts are identified by their shebang.
    """
    p = PurePosixPath(path)
    name = p.name.lower()
    if (any(part.lower() in EXCLUDED_DIRS for part in p.parts[:-1])
            or p.parts[0] in EXCLUDED_ROOTS):
        return False
    if (name.startswith(("test_", "tests_")) or name.endswith(("_test.py", "_tests.py"))
            or any(tag in name for tag in (".test.", ".spec.", ".min.", ".generated.", ".snapshot.", ".lock."))
            or name.endswith((".lock", ".snap", "_pb2.py", "_pb2_grpc.py"))):
        return False
    return p.suffix.lower() in SOURCE_SUFFIXES or (not p.suffix and content.startswith(b"#!"))


def line_count(content: bytes) -> int:
    # Universal physical newlines, without treating other control bytes as lines.
    normalized = content.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return normalized.count(b"\n") + int(bool(normalized) and not normalized.endswith(b"\n"))


def source_counts(root: Path, ref: str | None = None) -> dict[str, int]:
    counts = {}
    if ref is None:
        paths = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").decode().split("\0")
        for path in sorted(set(filter(None, paths))):
            file = root / path
            if file.is_symlink():
                continue  # A tracked target is checked at its own path.
            if file.is_dir():
                continue  # Git submodule, not hand-written source in this repo.
            data = file.read_bytes()  # Missing/unreadable tracked files fail closed.
            if is_source(path, data):
                counts[path] = line_count(data)
    else:
        tree = git(root, "ls-tree", "-rz", ref).split(b"\0")
        entries = []
        for entry in filter(None, tree):
            meta, raw_path = entry.split(b"\t", 1)
            mode, kind, oid = meta.split()
            if kind == b"blob" and mode != b"120000":
                entries.append((raw_path.decode(), oid))
        # One process for all blobs, avoiding a Git invocation per source file.
        result = b"" if not entries else subprocess.check_output(
            ["git", "-C", str(root), "cat-file", "--batch"],
            input=b"\n".join(oid for _, oid in entries) + b"\n", stderr=subprocess.PIPE)
        offset = 0
        for path, _ in entries:
            end = result.index(b"\n", offset)
            size = int(result[offset:end].split()[-1])
            data = result[end + 1:end + 1 + size]
            offset = end + size + 2
            if is_source(path, data):
                counts[path] = line_count(data)
    return dict(sorted(counts.items()))


def parse_baseline(data: bytes) -> dict[str, int]:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(f"duplicate baseline entry: {key}")
            result[key] = value
        return result

    baseline = json.loads(data, object_pairs_hook=pairs)
    if not isinstance(baseline, dict):
        raise ValueError("baseline must be a JSON object of path: line ceiling")
    if list(baseline) != sorted(baseline):
        raise ValueError("baseline paths must be sorted")
    for path, count in baseline.items():
        if (not path or str(PurePosixPath(path)) != path or path.startswith("/")
                or ".." in PurePosixPath(path).parts or type(count) is not int or count <= MAX_LINES):
            raise ValueError(f"invalid baseline entry: {path!r}: {count!r}")
    return baseline


def oversized(counts: dict[str, int]) -> dict[str, int]:
    return {path: count for path, count in counts.items() if count > MAX_LINES}


def previous_baseline(root: Path, base: str) -> dict[str, int]:
    # Resolve first: an invalid/missing/shallow ref must not look like first adoption.
    commit = git(root, "rev-parse", "--verify", f"{base}^{{commit}}").decode().strip()
    git(root, "merge-base", "--is-ancestor", commit, "HEAD")
    names = git(root, "ls-tree", "--name-only", commit, "--", BASELINE).decode().splitlines()
    if BASELINE in names:
        return parse_baseline(git(root, "show", f"{commit}:{BASELINE}"))
    # First adoption can grandfather only files already oversized in the base tree.
    return oversized(source_counts(root, commit))


def violations(counts: dict[str, int], baseline: dict[str, int], previous: dict[str, int]) -> list[str]:
    errors = []
    for path, ceiling in baseline.items():
        if path not in previous:
            errors.append(f"{path}: cannot add a baseline exemption")
        elif ceiling > previous[path]:
            errors.append(f"{path}: baseline ceiling grew {previous[path]} -> {ceiling}")
    for path, count in counts.items():
        ceiling = min(MAX_LINES if path not in previous else previous[path], baseline.get(path, MAX_LINES))
        if count > ceiling:
            errors.append(f"{path}: {count} lines exceeds ceiling {ceiling}")
    expected = oversized(counts)
    for path in sorted(set(expected) | set(baseline)):
        if baseline.get(path) != expected.get(path):
            errors.append(f"{path}: baseline must record current oversized count {expected.get(path)!r}; "
                          "lower/remove its entry when the file shrinks")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--base", default="origin/main", help="trusted pre-change Git ref (CI passes event base SHA)")
    parser.add_argument("--update-baseline", action="store_true", help="write current counts, only if downward-only")
    args = parser.parse_args(argv)
    try:
        previous = previous_baseline(args.root, args.base)
        counts = source_counts(args.root)
        baseline = oversized(counts) if args.update_baseline else parse_baseline((args.root / BASELINE).read_bytes())
        errors = violations(counts, baseline, previous)
        if errors:
            print("LOC ratchet failed:\n" + "\n".join(errors), file=sys.stderr)
            return 1
        if args.update_baseline:
            (args.root / BASELINE).parent.mkdir(parents=True, exist_ok=True)
            (args.root / BASELINE).write_text(json.dumps(baseline, indent=2, sort_keys=True) + "\n")
        print(f"LOC ratchet passed: {len(counts)} production files; {len(baseline)} downward-only exemptions; "
              f"default ceiling {MAX_LINES} lines")
        return 0
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"LOC ratchet error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
