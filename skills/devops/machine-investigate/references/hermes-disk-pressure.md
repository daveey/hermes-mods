# Hermes host disk pressure (Linux hub)

Read when a Hermes host (not a Mac) is low on disk, including the "Low disk · /autoprune on|off|later" toast.

## Order

1. **Find open disk cards first.** On a pool worker, start with `incident.card` in its
   `~/.hermes/state/worker-disk-pressure.json`: that detector card owns the episode and carries any blocked
   volume-growth ask, and a title search can miss it. Then search every board for open cards whose title mentions
   disk, gc, prune or retention. A search that errors or returns unparseable output is not a "no card" result: fix
   it before filing anything. An approved cleanup card can carry an exact scope (paths it must never touch), and a
   blocked capacity ask may already exist. Comment your findings on those cards; don't open duplicates.
2. **Check whether the toast's fix would help at all.** The toast comes from `hermes_cli/prune_advisor.py`. Run
   `python -c 'from hermes_cli import prune_advisor as p; a=p.advise(); print(a)'` in the hermes-agent venv.
   `prunable_sessions=0` means `/autoprune` frees nothing: something else is filling the disk.
3. **Get sizes without timing out.** Never run `du` or `find` over `/` or `$HOME` in a foreground call: on a
   ~400 GB root it runs past the 300 s tool limit. Background `collect.py report` (with `notify`), then `du` only
   the large subtrees it names, at depth 2 and under `timeout`. The big Hermes subtrees are
   `~/.hermes/kanban/{workspaces,evidence}`, `~/.hermes/cache/{scratch,gc-trash}` and `~/.hermes/installs`.
4. **Map each directory to its owning card's status.** Workspace and evidence directories are named by task id.
   Read the `tasks` table from `~/.hermes/kanban.db` and every `~/.hermes/kanban/**/kanban.db`, opened
   read-only (`file:...?mode=ro`). A directory with no task row is unknown, not abandoned.
5. **Take the fill rate and the writers from the disk guard's journal first** (hub:
   `journalctl -u hub-disk-guard.service -o short-unix --since -10h`). Its JSON `usage` events give free space
   after each pass, and its `writers` events the top writers per pass. Fit the rate over hours of post-pass values
   before quoting days-to-floor: free space swings by GBs between passes (write bursts, ~1 GB reclaims), so two
   samples minutes apart can misstate a slow trend several-fold. For a writer the journal doesn't name, sample
   `/proc/<pid>/io` `write_bytes` twice, 20 s apart. Directory mtimes alone don't show which process is writing. Capture ancestry, cwd, owned service and open-file allocation in the same
   bounded sample: a short-lived runner can disappear before a later pass. IO deltas are not retained disk growth;
   compare simultaneous filesystem deltas and deduplicate regular-file device/inode allocation, excluding memfd.
6. **Delete a "redundant" copy only from an exact manifest.** List every exact path first (a `.gz` beside its
   snapshot, a relocation's source). Verify each kept destination exists, its sha256 matches the mapping
   (`manifest.json` where there is one), and no process has either path as cwd or open fd. A relocation receipt
   or an original-path symlink is not deletion authorization: keep existing holds until the manifest names each
   path, then comment on any open card that references it.

For alert-owner rearming, bind the observed scheduled status and park-event identity to the supported lifecycle
writer's transaction precondition. A separate status SELECT followed by generic unblock can release a changed
blocked owner or a successor park. Preserve normal unread-comment/spend/parent/review/worker gates; record a
successful delivery marker atomically with the admitted lifecycle change. Exercise real disposable-board
interleavings, not only subprocess mocks, and do not count parent-gated or review-only outcomes as live delivery.

## Worker nodes (worker-N)

- Reclaim is the `hermes-worker-disk-pressure` systemd timer (`~/bin/worker-disk-pressure`, code in
  `~/.hermes/repos/hermes-state/hosts/hermes-workers/`). It only reclaims below `--warn-gib` (default 30) and
  otherwise keeps done-card workspaces for the 7-day retention. Map `kanban/workspaces/<tid>` to status with
  `~/.hermes/kanban.db`, `kanban/boards/*/kanban.db` AND `kanban/sync-shadow/*.db` (hub-board rows live only in
  the shadows; without them most dirs look row-less).
- **Never run `worker-disk-pressure` (or anything that calls core `remove_archived`) from a Kanban worker
  shell.** The worker's descendants carry `HERMES_DELEGATED_CHILD_CONTEXT`, so every detach fails with
  `error:PermissionError` AFTER the archive is built: nothing is freed, and each tree leaves a complete archive
  with a stale `detach-*.json` intent (custody then refuses it `upload:recovery_intent`). If that happened:
  confirm each intent's `original` exists and its `detached` path does not, then report the exact archive/intent list to the existing recovery owner. Do not move custody archives into auto-expiring scratch or rely on the 24 h prune as an indirect deletion. Any relocation/deletion needs its original custody/reference checks and independently approved exact scope. Do not bypass the guard via `systemd-run` or remote execution.

- **Reaching worker-N from another worker:** there is no direct ssh key. Use `ssh hub-admin 'ssh -o BatchMode=yes hermes-worker-N <cmd>'`. Headless runs block `python3 -c`, heredocs and `sudo -n`, so write the script to a local file and pipe it in: `ssh hub-admin 'ssh hermes-worker-N python3 -' < script.py`.
- **Distinguish pass start from completion.** The worker log's `ts` is the pass start; `seconds` is elapsed duration, and the row is appended after `run_pass` returns. A pass beginning before cleanup can still contain post-cleanup free-space observations. Inspect installed timestamp semantics, completed-row contents and fresh statvfs rather than requiring `ts` alone to exceed cleanup time.
- **Read the pass log before blaming a producer.** If `removed` is `[]` and `reclaimed_count` counts only expired archives, while refusals show `archive_exceeds_budget` at about 5 MiB/s, then the archiver is CPU-starved (Nice=10 under load). It is not a new writer. Done trees full of regenerable caches (fake-home `tools/python-3.*`, `installs/*/environments`, venvs, node_modules, `__pycache__`, uv) are the bulk. Until the reclaimer prunes them itself (card t_01a1d342b83eb2cd / PR #1889), run a manual prune: worker-4 `~/.hermes/kanban/evidence/worker-disk-t_01a1d638ce42daab/prune_regenerable.py`, dry-run first. It freed 44.8 GiB from 198 trees. It skips trees with a live cwd, a mount inside, an archive or `.partial` in progress, or a status that is non-terminal in any DB.
- The same prune historically freed 49.4 GiB from 154 trees on another worker. Remote execution is not an exception to delegated-child, custody or approval fences: never move execution over SSH to evade a refusal. Use the supported reclaimer/supervisor route with the original task identity, dry-run and exact approved scope, or preserve the refusal for its existing owner.
- For a long prune, copy the script over in one ssh call (`cat > f`), then launch it in a second call with `(nohup python3 f [--apply] > out.txt 2>&1 < /dev/null &)`. If `cat > f && ... &` is backgrounded as one list, its stdin is /dev/null, so it writes an empty script and the run does nothing (sha256 e3b0c442…). A detached run also survives a gateway restart.
- On a busy worker, one prune lasts about an hour: worker-6 fell from 49.6 to 29.8 GiB free in 40 min after one. A second prune then only finds about 7 GiB, because the regrowth is in new and running card trees. Don't repeat the prune hoping for more. Point at the producer-fix cards.
- worker-1 needed the same prune (36 GiB from 181 trees, 28 → 59 GiB free). If the producer-fix card is still sitting in triage/hold, check for a landing card (t_01a1d67ef17bc13a: rebase #1889, fresh exact-head review, merge, deploy) before opening another.
- The producer-fix card t_01a1d342b83eb2cd lives on worker-2, and kanban_comment/cross_task refuse foreign cards from another worker. Relay evidence with `kanban_supervisor_request(ops=[{op:'operator', action:'comment', task_id, text}])`.
- A repeating `prior_archive_evidence` task id plus `upload:recovery_intent` refusals means stale detach intents (see above). They also waste the oversize slot, so quarantine them first.

## Claim-watch disk recovery verification

For pinned-ready claim alerts, correlate the dispatcher's exact `worker_disk_below_floor` defer with the reclaimer's available-byte receipt and the installed admission floor before blaming gateway, slots or sync. After another session cleans generated caches, independently read statvfs and each original card's same-host Board lease/run; a provider-quota retry after a successful claim is a separate failure, not continued lease starvation. Match subsequent executor progress, not merely the watcher's generic recovery comment. Leave permanent disk-growth remediation with the existing disk incident rather than describing cache containment as a producer fix.

## Cold-volume pressure

Inventory cold manifests and migration ages before recursively sizing every archive. When all entries are younger than the expiry, an empty expiry report is expected, not proof of a broken collector; compare quarantine duration with volume capacity. Size only the top-level tiers first, and keep partial `du` output on timeouts. A shorter pressure TTL must preserve the existing source/repository/evidence guards, be tested at age and free-space boundaries, and pass independent review before live expiration. Verify actual filesystem reclaim separately from reported per-file bytes (hardlinks affect accounting).

Before relocating root evidence to a cold volume, compute the guard's actual percentage (`used / (used + available)`, not raw device capacity or rounded `df` output) and trace every threshold side effect. Crossing a warning line can shorten expiry for unrelated retained entries even when the new destination is outside pruning globs. Bound each approved copy against all remaining approved bytes plus a margin; never change thresholds or TTLs merely to make a move fit. For custody-preserving relocation, require an independently approved exact list, fresh all-gateway required-reference/status and privileged no-user checks, then copy+fsync+SHA256 verification before atomic original-path symlink replacement. Preserve metadata, non-listed hashes and parent inode; give the destination no automatic expiry and read back a later natural guard pass. Exclude SQLite WAL databases unless sidecar and reader-resolution semantics are explicitly reviewed. A byte-preserving move does not waive custody or add redundancy.

## Native proof fixture inventory

Size immediate proof-fixture directories separately from Cargo targets. Repeated `cabi*` homes can each retain a private executable of roughly 120–160 MB, accumulating tens of GB without a Cargo target leak. Count and sum those directories programmatically, map them to the existing proof owner, and preserve unique proof evidence; a large retained inventory alone does not establish an active writer or permission to delete it. Capture writer ancestry/environment in the same sampling script as `/proc/*/io` deltas: short-lived test runners may exit before a later ownership pass.

## Cargo verification output pressure

Inventory per-card `repo/target` and per-subagent custom `CARGO_TARGET_DIR` trees before blaming the archiver. A single Coglet verification target can retain over 30 GiB across debug artifacts and incremental state; restarting a card on another worker leaves the old derived output behind. Cargo versions may place ordinary crate artifacts under `target/debug/build/<crate>`, so that directory name alone does not prove a recursive build-script leak. Match pass timestamps to producer task runs and sample `/proc/*/io`; a quiet later sample cannot retrospectively identify the exact writer of a past burst.

For safe containment, use native `cargo clean --manifest-path <repo>/Cargo.toml --target-dir <exact-target>` only on a verified regenerable, inactive target directory. Check local processes' cwd, exe, command line, environment (including custom target dirs), maps and open fds for references first; refuse on active use or unresolved ownership. Preserve source, Git, logs and conformance evidence, and compare Git status before/after. Record allocated target bytes and filesystem available bytes separately from Cargo's logical removed-byte report. Notify the existing owner that a future verification needs a rebuild. Do not remove a whole worktree or foreign active card's target as cache cleanup. If a parent `target/` lacks CACHEDIR.TAG, inventory independently tagged nested custom target dirs rather than assuming the entire parent is disposable; native `cargo clean --profile dev --target-dir <exact-tagged-child>` can retain release/proof siblings. Compare complete Git status excluding only the exact generated paths being cleaned, and preserve all other untracked source/evidence. Run a privileged read-only holder census when same-UID non-dumpable services make `/proc` incomplete; never interpret an unreadable process as no holder. Invoke that census separately from shell commands containing target paths, or its own launcher command line becomes a false-positive holder.

Use `cargo clean --profile dev` when only the verified inactive debug profile is disposable and sibling `guests`, `factory-unknown` or release directories may carry required artifacts. Save and compare complete Git status before/after; a dirty source tree is not permission to reset it. Large `cabi*` fixture homes can be dominated by unique `state.wal` proof files rather than caches: inspect their largest files and preserve them under their evidence owner's retention contract. Parent `/proc/<pid>/io` can include waited-child IO, so do not sum parent and child deltas as independent filesystem growth.

Cache removal is containment, not a permanent producer fix. Qualify smaller disposable verification profiles (e.g. disabled incremental output and reduced dev/test debug info) with unchanged tests and required profile semantics before rolling them out. Never silently alter global Cargo profiles or share writable target directories across concurrent owners. Keep per-build bounding with the product/tooling owner rather than duplicating a generic disk card.

A disposable-profile check that `cargo test --release` also compiles must not require `debug_assertions` in order to build. `--release` uses the bench profile, whose default `debug_assertions` is false; an unconditional `const _: () = assert!(cfg!(debug_assertions))` fails with E0080. Leave `[profile.release]` and `[profile.bench]` unset. Prove `debug = 0` with an external effect (`readelf -S` has no `.debug_info`) or by parsing the config, not with a `cfg!(debug_assertions)` gate. `cargo config get` is nightly-only on stable 1.100, so do not depend on it. Native `cargo clean` of a non-cache directory aborts without `CACHEDIR.TAG`; do not `rm -rf` past that refusal.

For bounded Cargo gates, put `CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0` inline on every foreground/background command: a background terminal may not inherit an earlier foreground export. Verify the actual build log says `[unoptimized]`, not `[unoptimized + debuginfo]`, and measure the resulting target and incremental contents. A log filename containing `low-disk` is not proof the settings took effect. Preserve assertions/overflow checks and required profile semantics; let the producer owner qualify the changed disposable build settings against unchanged tests and strict Clippy. Before cleaning a default target, also confirm `git ls-files target` is empty; preserve untracked files outside that generated cache.

## Repeated scanner/mutation fixture pressure

When a mutation batch fills root, inventory its child TMPDIRs and private executable copies before attributing the burst to VM images. A test module's import-time `mkdtemp` can retain two copies of a ~22MB scanner executable per fixture world; rerunning the full suite per clause multiplies retained homes into GBs. Correlate parent/reviewer launch times, file timestamps and final partial copies with real ENOSPC lines; a later quiet process census cannot identify the old writer, and the retained inventory is not a historical IO rate. Give each suite invocation a fresh lifecycle-owned TemporaryDirectory TMPDIR and join the direct child before cleanup; preserve reports outside it and never glob-delete historical evidence. Test repeated real children and actual timeout cleanup with pre-existing sibling evidence markers. Direct-child wait does not fence descendants or abrupt parent death, and this bounds inter-invocation retention, not single-suite peak. Land at the active producer source, not only a reachable stale workspace copy. When replacing subprocess.run with a lifecycle wrapper, validate every persisted driver's import prefix from its own path and bind its AST-selected wrapper calls against inspect.signature; import-only wiring checks miss mandatory keyword-only arguments such as cwd. Exercise these checks without executing mutation bodies. Match the reviewed helper, tests and drivers to the final committed active source before starting a required post-deployment window; an earlier green revision does not qualify a later amendment.

## Account-global research downloads

Before enrolling a dataset download, read the actual downstream loader and reproduction instructions: a retained processed artifact may make the original archive redundant for normal reads, but an explicit manual re-download is not an automatic cache-miss recovery path. Preserve processed data and frozen metadata; constrain expiry to the exact upstream filename, size and verified content digest, with strict holder and identity checks. Fetch upstream record metadata independently before claiming reproducibility. When full-content validation checks an atime-based expiry candidate, use a no-atime read or validation itself can renew the retention floor forever; exercise repeated production-shaped dry runs and verify the complete candidate stat stays unchanged. Keep retained-download lifecycle coverage distinct from attribution of current filesystem growth or a cleared pressure threshold.

## npm-exec install caches

Inventory `~/.npm/_npx` separately from `_cacache`: npm 10's `npm cache clean` does not expire hash-named npm-exec installations. Preserve unknown layouts and check JS command-line arguments as well as cwd/exe/fd/maps; Node may close its script fd after startup. Qualify any retention tier with a local offline `npm pack` → `npm exec` → collector removal → `npm exec` regeneration fixture using the real strict census. Close the collector's own cache directory fd before that census, then reopen no-follow and revalidate identity. Verify the live filesystem is `relatime`, retain recent regular-file atimes, and use no-atime metadata reads so dry runs cannot renew the expiry themselves. This bounds one cache, not aggregate disk pressure.

## Per-checkout managed test-runtime pressure

Inspect `~/.hermes/installs` separately from account uv caches: native uv pruning does not remove installed PM/test environments. Map a store to its producer by reading the deployed `pm.environments.install_key` function, hashing the canonical source-root path, then matching recorded session tool launches and store directory birth time. A removed exploratory worktree can leave a managed store; that observation alone proves neither an erroneous retention policy nor permission to delete it. Use birth time to establish that a store was new during the incident; mtime/ctime-selected current file allocation is not net growth. Deduplicate device/inode allocation across the complete compared root set before adding bytes: separate `du` invocations and a multi-root `du` assign cross-root hardlinks differently. Preserve those installs unless the task's approved cleanup scope explicitly covers them.

## Account uv cache pressure

Inventory both `~/.cache/uv` and `~/.hermes/cache/uv`; runtime configuration can select either. When ordinary `uv cache prune` leaves a large download/archive cache, use native `uv cache prune --ci --offline --cache-dir <exact-account-cache>` without `--force` for safe regenerable-cache containment. Preserve uv's in-use checks and installed environments. Measure allocated cache bytes and filesystem available bytes before/after separately: native removed-file totals are not exact reclaimed disk bytes. This is cache containment, not proof of a producer leak or a runtime storage quota; verify owned fixture growth independently. For a native lifecycle fixture, build a minimal local wheel with zipfile, create a venv using `uv venv --offline --python <existing-python>`, and install the wheel with `uv pip install --offline --no-deps --cache-dir <fixture-cache> --python <venv-python>`. Prove the cache actually contains its module before pruning. Hold the cache's `.lock` with a shared flock to verify active-use preservation under the bounded native invocation, then release it and prove pruning removes the cached module while the installed environment still imports it. A native offline reinstall must regenerate the cached module. Successful native command counts are not reclaimed-byte or deletion receipts.

## Producers the existing GC misses

- **Fake-HOME test homes in running review/mutant cards.** These cards run `env -i HOME=<card>/home-<side> bash scripts/run_tests.sh`, one home per PR side (`home-new2571`, `home-old2571`, ...). Each home costs about 600 MiB of private `.hermes/installs/*/test-environment` venv plus its own uv cache. `pm.environments.account_home_root()` follows `$HOME`, so under a fake HOME it never shares the account's `cache/uv`. run_tests.sh's tool-store borrow does use `getent passwd`, but that covers only `tools/`. A 10-PR sweep holds about 7 GiB while it runs. The fix card is t_01a1d7027fa9e3b6. To find these homes, sample `/proc/<pid>/environ` HOME on the top writers.
- **Measure private bytes with full inode accounting.** A byte is private when every link to its inode is inside the tree. Don't count only files with `nlink==1`: venv files are hard-linked to the home's own uv cache (nlink 3, all inside the home), so `nlink==1` reported 215 MiB for a home that held 599 MiB private.

- **Test-run homes in `cache/scratch`** (for example `coach-collection-*`, ~400 MB each). A conftest that uses a
  `TemporaryDirectory` as `tempfile.tempdir` puts the pytest basetemp inside it, and the directory leaks when the
  run is killed. Only the 24 h idle scratch prune removes it. Delete one only after checking that no process has
  it as cwd or an open fd. Fix it at the source with a pid-tagged name plus a sweep of dead siblings.
- **`cache/gc-trash`**: `purge_trash` only runs when that GC pass moved something, so old entries can sit there.
  Its contents are already marked for deletion.
- **`kanban/evidence/<task>`**: nothing cleans it up. Delete redundant copies there only by Order step 6.

Most of the remaining space is usually live work: research artifacts, open-card workspaces, models and containers.
When cleanups keep landing above ~80% used, the lasting fix is capacity (a David-only spend ask), not another
deletion pass.

## Growing the hub root volume (once David approves)

This can be done online, with no reboot.

1. The instance role `hermes-hub` cannot call `ec2:ModifyVolume`. Run the resize with the auto-tier scope, pinned
   to the one volume:
   `token-broker exec --scope aws.write.hermes --reason "..." --resource arn:aws:ec2:<region>:<acct>:volume/<vol> -- aws ec2 modify-volume --region <region> --volume-id <vol> --size <GiB>`.
2. Don't poll `describe-volumes-modifications`. The instance role is denied that call too. `lsblk -no SIZE /dev/nvme0n1`
   shows the new size within seconds.
3. `sudo parted -s /dev/nvme0n1 unit s print`: the root partition must be the last one on the disk (on the hub it is
   p1, after p14–p16). Then run `sudo growpart /dev/nvme0n1 1 && sudo resize2fs /dev/nvme0n1p1` (ext4; check it
   with `findmnt -no FSTYPE /`).
4. Post the `df -h /` before/after on the capacity card. Then archive that card: unblocking it would dispatch a
   worker to repeat the resize.
