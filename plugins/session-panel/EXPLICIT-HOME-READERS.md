# Explicit-home readers

The server supplies a `PanelHomeContext` with a canonical home and lifecycle and
authorization generations. The provider binds this context before reading. Browser
payload fields cannot retarget the reader.

| Reader | Scoped behavior |
|---|---|
| Session lineage and stamps | Read the named home's `state.db`. Explicit-home lineage uses the file directly because core's typed reader also resolves ambient provider configuration. |
| Local boards and card details | Enumerate the explicit home's boards and open them read-only. Outside-home targets are refused. Card status remains display evidence. |
| Decision and panel inputs | Validate the install identity. Explicit request reads contribute no Aurora authority. Outcomes and process/sub-agent inventories are empty. |
| External inventory | Contributes no rows. An unresolved external reference has unknown coverage. |
| Snapshot and timing paths | Namespace by canonical home, lifecycle generation and authorization generation. |

Hub DB, mail configuration and explicit runtime probing raise
`UnsupportedHomeAdapter`. The tests in `test_explicit_home_context.py`,
`test_explicit_home_acquisition.py` and `test_explicit_home_sentinel.py`
cover populated homes, outside-home refusal and ambient resolver isolation.
