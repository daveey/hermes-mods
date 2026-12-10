# Production source LOC ratchet

Required invariant: a new hand-written production source file has at most 1,000
physical lines. Existing oversized files may only shrink. Comments, blank lines,
and an unterminated last line count; LF, CRLF and CR count identically. This is a
maintainability regression check, not a security boundary or a logical-code metric.

`scripts/check_loc.py` uses only Python's standard library and Git. It checks all
tracked and nonignored untracked production source files, including plugins, Desktop plugins, tools,
skill scripts, repository scripts and hooks. Source extensions are listed in
`SOURCE_SUFFIXES`; extensionless shebang scripts are included too. New source
languages must be added there in the same change that introduces them.

Tests (`test`/`tests` directories, `test_*`, `tests_*`, `*_test.py`, `*_tests.py`,
`.test.*`, `.spec.*`), fixture/snapshot directories, repository-root generated/vendor trees,
build output, minified/generated/protobuf outputs and lock/snapshot files are
excluded by explicit path/name rules in the checker. Markdown, manifests and data
are not production source. A comment claiming a file is generated does not exempt
it. Review any source-policy change as carefully as a baseline change.

## Check and shrink

From an isolated checkout (new nonignored source files are included before staging):

    git fetch origin main
    python3 -B scripts/check_loc.py --base origin/main
    python3 -B -m unittest discover -v -s tests -p test_loc_ratchet.py

`scripts/loc_baseline.json` is a sorted path-to-line-count JSON object containing
only currently oversized files. Each number must equal the current line count;
unused headroom is forbidden. If an exempt file shrinks, lower its entry in the
same change; remove the entry when it reaches 1,000 lines or is deleted. Suggested
mechanism after splitting/shrinking files:

    python3 -B scripts/check_loc.py --base origin/main --update-baseline

The updater is not a bypass: it validates the same downward-only rules before
writing. Neither hand editing nor the updater may add exemptions or raise a
ceiling relative to the trusted base. Renaming an oversized file does not transfer
its exemption; split it first. After removal, an exemption cannot be reintroduced.

On first adoption only, the checker derives the allowed ceilings from source
blobs in the trusted pre-change base commit, never the candidate tree. Thus the
initial baseline cannot grandfather newly added/grown monoliths. An invalid or
unavailable or non-ancestor base fails, as do malformed, unsorted or duplicate baseline entries,
stale ceilings and unreadable tracked files. Symlinks are not double-counted;
tracked targets are checked at their own paths. Submodule contents are external.

## CI

The existing fast `repo-guards` workflow runs this check on every pull request and
push to main, on Python 3.11 and 3.14, before the repository guard tests. Checkout
fetches full history. The explicit trusted comparison is the pull request's event
base SHA or the push event's before SHA, not the candidate's editable baseline or
an opportunistic HEAD-parent guess. A missing base does not silently disable the
check. Unit tests run offline with temporary Git repositories and exercise first
adoption, growth, ceiling tampering, shrink/removal, rename, exclusions, scripts,
line endings, malformed baselines and fail-closed errors.
