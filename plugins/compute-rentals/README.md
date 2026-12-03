# compute-rentals

A read-only inventory of the GPU and compute you're renting, across clouds, in one Desktop panel.
It also keeps a local registry that records which Hermes session started which box, so idle boxes
can be traced back to a session. It never creates, stops or changes anything in a cloud.

Desktop half: [desktop-plugins/compute-rentals](../../desktop-plugins/compute-rentals/). The panel reads
`/inventory` every 30 s and shares its last answer read-only as `window.__computeRentals.inventory`
(`{ connectionId, profile, at, data }`); session-tasks' machine chips use it while it is under 30 s old for the same
connection and profile instead of reading the same route themselves (tests: `tests/plugin.test.mjs`, "the last
inventory answer is shared"; `desktop-plugins/session-tasks/test/shared-sources.test.mjs`).

## Providers

| id | What it reads | Credentials |
|---|---|---|
| `vast` | Vast.ai instances | `VAST_API_KEY`, else `~/.config/vastai/vast_api_key` |
| `runpod` | RunPod pods | `RUNPOD_API_KEY` (or vended by `broker.command`) |
| `lambda` | Lambda Cloud on-demand instances (USD list price from the instance type; `ssh ubuntu@<ip>`) | `LAMBDA_API_KEY` (or vended by `broker.command`; worker module `providers/lambdacloud.py`) |
| `modal` | Modal apps, tasks and sandboxes | `MODAL_TOKEN_ID` + `MODAL_TOKEN_SECRET` (or vended by `broker.command`); needs the `modal` package |
| `primeintellect` | Prime Intellect pods | `PRIME_API_KEY` (or vended by `broker.command`) |
| `sfcompute` | SF Compute marketplace instances | `SF_API_TOKEN` / `SF_API_KEY`; reports `unconfigured` without one |
| `ec2` | EC2 instances in every region, per AWS profile | the AWS CLI and your profiles |
| `slurm` | Slurm nodes and jobs on hosts you list, over ssh | your ssh keys; reports `unconfigured` with no hosts |

A provider you have no credentials for reports `unconfigured` or `error`, never an empty "ok".

## Configuration

Everything is optional. With no config file you get the defaults below. The file is
`~/.hermes/compute-rentals.yaml` (`$HERMES_HOME/compute-rentals.yaml`); set
`COMPUTE_RENTALS_CONFIG` to use another path.

```yaml
# Extra providers (see below). Default: ~/.hermes/compute-rentals/providers
extra_providers_dir: ~/.hermes/compute-rentals/providers
extra_providers: {}          # {file.py: sha256}: only these files of that directory are executed

ec2:
  profiles: [default]        # AWS CLI profiles to scan. Default: [$AWS_PROFILE or "default"]
  cache_seconds: 300         # EC2 results are cached this long

slurm:
  hosts: "gpu[0-3]"          # list, or Slurm hostlist syntax. Empty = provider unconfigured
  user: ops                  # ssh user (default: your ssh config)
  control_host: gpu0         # where scontrol/squeue run; must be one of hosts

broker:
  # Optional argv prefix that runs the runpod/lambda/modal/primeintellect worker with its API key
  # injected, e.g. a secrets manager. "{provider}" is replaced with the provider id.
  command: [op, run, --env-file, "~/.config/{provider}.env", --]
  python: null               # interpreter for that worker (default: .extra-runtime/bin/python, else Hermes's)
```

The worker runs as `python -I -c <bootstrap> <plugin dir> providers.<module> --worker`: isolated mode ignores
`PYTHONPATH`/`PYTHON*`, the user site and the working directory, so only this plugin's own `providers/` package
is imported. The directly launched pid is recorded in Hermes' spawn ledger (purpose
`compute-rentals-worker`) and is killed and reaped on timeout. With a non-exec broker prefix,
this pid is the wrapper: use a wrapper that execs the worker or manages its own descendants.
The collector closes its pipes without waiting for wrapper descendants to exit.

Unknown top-level keys are kept, so an extra provider can read its own section through
`providers.config.load_config()`. An invalid file raises an error naming the bad key.

## Extra (private) providers

Every file named in `extra_providers` (with its SHA-256) inside `extra_providers_dir` is loaded as a
submodule of this plugin's `providers` package. **Nothing else in that directory runs**: an unpinned
`*.py` is logged and skipped, a symlink or a file whose digest differs is refused before any of its
code executes, and the verified bytes are the ones executed. Extra providers are code outside the
reviewed plugin bytes: the pins in the config file are your attestation, so keep that file owner-writable only.
Re-pin after every edit (`sha256sum my_cluster.py`). Names starting with `_` or `test_` are refused.

```yaml
extra_providers:
  my_cluster.py: 3b1f...64 hex characters...
```

A module defines:

```python
from .common import result          # relative imports resolve inside the plugin's providers package

PROVIDER = 'my_cluster'              # [a-z0-9][a-z0-9_-]*, must not clash with a built-in
LABEL = 'My cluster'                 # optional display name

def build_collector():
    def collect():
        return result(PROVIDER, [...], scope="...", errors=[])
    return collect
```

`collect()` returns `{provider, machines, status, error, scope, observed_at}`, the same as the
built-ins. A module that fails to import or build is logged and shows up as that provider with
status `error`; the other providers keep working. This is how I keep providers for internal
clusters out of this public repo.

## Python dependencies

`modal` (for the Modal provider) isn't in the Hermes runtime. The config file is parsed with PyYAML
or, failing that, ruamel.yaml (which Hermes ships); with neither, it must be JSON. The broker
worker runs from `.extra-runtime/` in this folder if it exists:

```bash
cd ~/.hermes/plugins/compute-rentals
uv venv .extra-runtime --python 3.12 && uv pip install --python .extra-runtime/bin/python modal httpx pyyaml
```

## Tests

```bash
cd ~/.hermes/plugins/compute-rentals
uv run --with pytest --with pyyaml --with fastapi --with httpx \
  python -m pytest -q -p no:cacheprovider tests                                # backend
node --test tests/plugin.test.mjs   # Desktop panel; needs Node >= 22 (jsdom uses require(esm))
```

## Aurora primary persistence

The live `$HERMES_HOME/compute-rentals/registry.db` path uses the CP
`compute_rentals` schema when PRIMARY is enabled in the environment, `.env`, or
`aurora-cp.env`. Credentials and URL follow the same precedence. CP failures or
missing credentials never fall back to SQLite. Explicit scratch paths remain
local SQLite, including tests. Aurora owns compaction; client VACUUM is skipped.

The sibling `pg_bridge.py` is also the shared sqlite-compatible adapter for the
worker scaler ledger (`worker_scaler` schema). Install the CP migration and
backfill before deploying primary callers; keep SQLite untouched for a 24-hour
mtime watch before quarantine. No automatic backfill or deletion occurs on open.
