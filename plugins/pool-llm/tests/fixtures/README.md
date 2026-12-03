# Inline launcher publication fixture

`inline_launchers.py.txt` contains the literal `PIN_DEFAULT_HOME_FLAG`,
`_CLOSURE_REPAIR`, `ENTRY_POINTS` assignments and the complete `_launcher_script`
function extracted with AST source segments from managed core commit
`3d6ef8a502422cb4f40d5ef9e3212ed1b03a8f5c` (Hermes Agent, MIT).
`inline_recovery.py.txt` contains that commit's five recovery constant assignments.
The fixtures are parsed as data; the publisher module is never imported.

`inline_program.py.txt` is an independent oracle taken from the actual installed
POSIX launcher's `-c` argument, not generated using `runtime_binding.render`.
Its four occurrences of the installation root's repr were replaced with
`'__FIXTURE_CORE_ROOT__'`. The test substitutes its disposable root's repr and
requires full program equality. There are no credentials or provider operations.

To refresh, extract the same AST nodes from a recorded committed clean core,
read the canonical installed shell launcher's argument with `shlex.split`, and
replace only the repr of the exact core root. Confirm the new fixture matches
its own installed launcher via offline `binding` before claiming compatibility.
The fixture pins a supported grammar; it is not whole-core approval.
