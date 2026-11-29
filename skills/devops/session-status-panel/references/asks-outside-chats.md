# Asks outside chats (lanes sidebar section)

The lanes plugin's **Asks outside chats** section (formerly "Unlinked asks") lists human asks not covered by a visible red owner row. Check canonical outcome ask items as well as `needs_you` refs: annotation expiry can remove `needs_you` while the canonical outcome still paints that ask red. Card linkage, producer attention rows and rendered fallback rows are distinct inventories.

## Procedure

1. Dump the producer rows on the hub. Load `plugins/lanes/dashboard/plugin_api.py` with the core venv python and call `_lane_view(6.0, '6h', True)['attention']`. Each row has `links` (chat_gateway, chat_profile, chat_session) and `target.board`.
2. Read the renderer's input read-only on the Mac. Use rend-eval (skill inspecting-hermes-desktop-dom) on the `UnlinkedAsks` fiber's hook state: the sidebar session list plus the attention view. For each linked session, read its `connection_id`, canonical outcome ask items, `needs_you` refs and painted outcome stripe.
3. Compare coverage predicates against the same captured renderer snapshot; producer attention count is not the outside-chat count. Then sample again for live convergence, keeping observation times separate.
4. Close the inspector you opened, and confirm the app still has the same PID.

## Known cause classes

- **Two gateways share a headless owner-chat id** (`kanban_owner_*`). A list keyed by session id alone shows the wrong gateway's copy, so sidebar identity must be owner-qualified (gateway + id).
- **The attention row has a null board.** It matches against `default/<id>`, so a `bb/` ask never covers.
- **The linked chat is muted or offline-cached.** It is absent from the list. It must still render red, with a reason.
- **A link shows up twice in `links`.** This is cosmetic, but dedupe by (gateway, profile, session).
- **The backend annotation snapshot is unavailable although canonical status still paints red.** Read `needs_you` and `kanban_unknown` from both the SDK row and the exact session API on its connection/profile. If both lack annotation refs and report unknown, trace the upstream annotation failure separately from the coverage matcher. A matcher relying only on those refs can also be wrong when the canonical outcome still identifies the ask and paints its owner red. A fresh-process annotation probe is not equivalent to the long-lived server. Sample that server read-only: a bounded annotation helper can finish counts and then stall in a waiting-source plugin's remote inventory gate. Snapshot state is thread-local; establish `one_annotation_snapshot()` on the reading helper itself, not only its caller, so waiting adapters reuse the same strict links/origin read rather than reacquiring the gate. Verify changed cards and origin rows become visible on the next refresh. For coverage, use the same canonical ask evidence that paints the stripe; this does not repair annotation staleness or authorize decision execution. Keep source read age, publication provenance and decision-delivery gates unchanged. Check inspector closure and unchanged app birth separately from recovery.
