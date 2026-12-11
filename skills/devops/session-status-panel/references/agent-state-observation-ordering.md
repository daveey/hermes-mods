# Sequenced agent-state observation ordering

Required invariants:
- Treat a selected report's `revision` as source-semantic identity, not a global projection cursor. Releasing a newer blocked holder can legitimately select an older surviving working source. Order in-flight viewer responses by request issue and compare seq/revision only within a source; keep list seeds from reviving a superseded selection. Test release fallback with a lower revision plus stale higher-revision responses.
- Drive completion ACK from the assistant-ui displayed runtime snapshot, not the incoming transcript atom. The incremental adapter installs its repository in a parent passive effect, so a child ACK effect can run while old transcript DOM remains. Match the displayed normalized content/metadata identity to the intended repository to fence reused row/renderer IDs on owner or history changes. Test by sampling rendered DOM synchronously inside the ACK RPC spy for append, history return, and owner switch. Preserve hidden/suppressed/route/transcript identity fences.
- Regenerate both gateway contracts and the HTTP handler ledger after adding fields or handlers; full static guards alone may not run their generated-file behavioral tests.

Suggested local qualification:
- Source `./activate` for lock-pinned pnpm. Desktop's package name is `hermes`, not `@hermes/desktop`; use `--filter hermes...` or the workspace path. Full Desktop typecheck also reads bootstrap-installer and root-tests dependencies: install their workspace filters from the frozen root lockfile rather than weakening typecheck.
