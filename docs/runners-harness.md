# Runners harness qualification

Use the canonical whole-suite entry point, selecting the actual interpreter:

    HERMES_MODS_PYTHON=/absolute/path/to/python3.11 scripts/test-all --no-core --exact -k plugins/runners -j 1 --output-dir /path/to/logs --json /path/to/results.json

Repeat with Python 3.14. The runners override passes the already-selected Python
(including the clean no-core venv) to uv; it does not choose a second Python
version. Both lanes use the unchanged scripts/test-constraints.txt and the full
plugins/runners/tests directory. Telemetry dependencies and inventory budget
assertions remain enabled.

Canonical no-core runs explicitly provision only hermes_cli/web_server.py from
NousResearch/hermes-agent revision ef75bc708867e3884cb40a91363be6dc6fddc034,
SHA256 c3f4c505836712f809debdd3ccc6f03e65c38505135e9e1001e8828157da84ef.
The cache is beside the selected test dependency site, not on PYTHONPATH. Every
cached read is hash checked; download/hash errors fail the suite. The standalone
runners workflow uses the same revision/hash. No full core checkout or installed
editable core is added in no-core mode; optional integrations keep their honest
missing-core skips. The API fixture executes the real auth guards from the file.
Direct pytest use still requires explicit RUNNERS_CORE_WEB_SERVER or a selected
core root; unprovisioned auth is an error, not a suite-wide skip.

For a core-backed qualification, replace --no-core with --hermes-core pointing to
the exact checkout being qualified. The harness sets HERMES_CORE_SOURCE and the
auth filename to that checkout, superseding inherited runner auth configuration.
The runners override still excludes core from its initial PYTHONPATH to avoid
shadowing this repository's plugins package; the API fixture admits the explicitly
selected checkout when testing its core-backed auth dependencies.

AF_UNIX tests require a short private per-run pytest basetemp. Set
PYTEST_ADDOPTS=--basetemp=/your/short/private/run/p using an owned disposable
location; TMPDIR alone may gain pytest user/run components. Do not weaken socket
path/privacy assertions or kernel credential checks. Keep failed runs and full
logs even if a later replay passes; a passing replay does not attribute earlier
absolute CPU-budget misses. Quiet-hardware acceptance and aggregate CI remain
separate gates.

The stdlib repository guards run with:

    /absolute/path/to/python -m unittest discover -v -s tests

Publication fixtures copy the real constraints bytes along with test-all, so
nested canonical gates enforce the same dependency contract as normal runs.
