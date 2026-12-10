"""Load the plugin package under a fixed name (its directory is not on sys.path as a package)."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "throughput_under_test"

if NAME not in sys.modules:
    spec = importlib.util.spec_from_file_location(NAME, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[NAME] = mod
    spec.loader.exec_module(mod)


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_hub_link(tmp_path, monkeypatch):
    """Never read this machine's hermes-hub replica: the throttle's fleet level comes from a test's own fixture."""
    monkeypatch.setenv("HERMES_HUB_STATE", str(tmp_path / "no-hub-link"))
    monkeypatch.setenv("HERMES_AURORA_VALUE", "0")
    # The throttle classifies a call by these (card run vs chat): a test run inside a card must not inherit them.
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_WORKER_TASK", raising=False)
    from throughput_under_test import runway, slotgate
    # Core-backed runs resolve pacing via kanban_home(), which is this host's live file. Keep it in the test root
    # so a budget-publish host cannot rewrite the fixture level during sampler._loop.
    monkeypatch.setattr(runway, "pacing_path", lambda root: Path(root) / "llm_pacing.json")
    # Core's active_card_runs() is this machine's live count. Without this, Gate.start_gate takes the slot-gate
    # path (token_slots) instead of the rate-rule tests' token_throttle / None.
    monkeypatch.setattr(slotgate, "active_runs", lambda: None)


@pytest.fixture
def pool_minutes(monkeypatch):
    """Explicit canonical pool telemetry, isolated by Store path and query window.

    Do not derive this from legacy token rows: those may coexist during migration,
    but must never become a fallback for missing pool telemetry.
    """
    from throughput_under_test.store import Store

    by_path = {}

    def read(self, since, until):
        return {
            key: {minute: value for minute, value in minutes.items()
                  if since <= minute < until}
            for key, minutes in by_path.get(self.path.resolve(), {}).items()
            if any(since <= minute < until for minute in minutes)
        }

    monkeypatch.setattr(Store, "pool_minutes", read)
    return by_path


@pytest.fixture
def local_api_stores(monkeypatch, sqlite_stores):
    """UI/business tests use explicit nonlive paths, never a live backend opt-out.

    Storage admission and CP failure tests deliberately do not request this fixture.
    Patch path constructors (not routing or connection functions), preserving the
    actual Store/ValueStore implementations and all API business behavior.
    """
    import importlib
    def install(package):
        sqlite_stores(package)
        sampler = importlib.import_module(package.__name__ + '.sampler')
        values = importlib.import_module(package.__name__ + '.value_store')
        monkeypatch.setattr(sampler, 'series_path', lambda root: Path(root) / 'cache/throughput/fixture-series.sqlite')
        monkeypatch.setattr(values, 'value_path', lambda root: Path(root) / 'cache/throughput/fixture-value.sqlite')
        cards = importlib.import_module(package.__name__ + '.cards')
        def card_snapshot(_url, _token, method, path, **kwargs):
            assert method == 'GET' and path == '/v1/cards/throughput'
            return {'created': [], 'done': []}
        monkeypatch.setattr(cards, '_cp_request', card_snapshot)
    install(sys.modules[NAME])
    return install

@pytest.fixture
def sqlite_stores(monkeypatch, tmp_path):
    """Explicit test-only CP reference backend. Production never admits these paths.

    This fixture is opted into by consumer/algorithm tests. Authority, routing,
    transport and cutover tests do not use it. The production Store methods still
    execute their CP forwarding/response shaping, with a local reference service.
    """
    import importlib
    import sqlite3
    from urllib.parse import unquote
    from series_backend import Store as ReferenceStore
    from throughput_under_test import value_store

    backends = {}

    def install(package):
        store = importlib.import_module(package.__name__ + '.store')
        values = importlib.import_module(package.__name__ + '.value_store')

        def config(path):
            path = Path(path).resolve()
            if not path.is_relative_to(tmp_path):
                raise AssertionError('test backend refuses nonfixture path')
            return ('http://fixture.invalid', 'fixture', str(path))

        def request(self, method, endpoint, *, payload=None, params=None):
            path = self.path.resolve()
            config(path)
            backend = backends.setdefault(str(path), ReferenceStore(path))
            args = payload if payload is not None else params or {}
            if '/meta/' in endpoint:
                key = unquote(endpoint.split('/meta/', 1)[1])
                if method == 'GET':
                    return {'value': backend.get_meta(key)}
                backend.set_meta(key, args['value'])
                return {}
            route = endpoint.rsplit('/', 1)[-1]
            if route == 'put':
                backend.put(args['gateway'], args['metric'], args['rows'], replace=args['replace'])
            elif route == 'observe-counter':
                backend.observe_counter(args['gateway'], args['metric'], args['minute'], args['value'], args['at'])
            elif route == 'observe-token-counter':
                backend.observe_token_counter(args['gateway'], args['kind'], args['minute'], args['value'], args['at'], args['models'])
            elif route == 'prune':
                backend.prune(args['cutoff'] + store.RETENTION_S)
            elif route == 'reporters':
                return {'reporters': sorted(backend.reporters(args['cutoff'] + store.RETENTION_S))}
            elif route == 'model-minutes':
                return {'kinds': backend.model_minutes(args['since'], args['until'])}
            elif route == 'bucketed-sampled':
                sums, sampled = backend.bucketed_sampled(args['since'], args['until'], args['bucket_s'])
                return {'rows': [[g, m, i, total, sampled[g, m][i]]
                                 for (g, m), arr in sums.items() for i, total in enumerate(arr)]}
            else:
                raise AssertionError('unknown test CP route: ' + endpoint)
            return {}

        def open_value(path, *args, **kwargs):
            path = Path(path).resolve()
            config(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(path, timeout=10, isolation_level=None)
            c.row_factory = sqlite3.Row
            # SQLite's context manager cannot emulate the bridge's BEGIN-on-enter;
            # explicitly start multi-statement transactions in the wrapper below.
            class Connection:
                def __getattr__(self, name):
                    return getattr(c, name)
                def execute(self, sql, params=(), **ignored):
                    return c.execute(sql, params)
                def __enter__(self):
                    c.execute('BEGIN IMMEDIATE')
                    return self
                def __exit__(self, typ, exc, tb):
                    c.rollback() if typ else c.commit()
            return Connection()

        cards = importlib.import_module(package.__name__ + '.cards')
        monkeypatch.setattr(cards, '_aurora_throughput_config', config)
        monkeypatch.setattr(store, '_aurora_throughput_config', config)
        def worker_usage(_url, _token, method, endpoint, **kwargs):
            assert method == 'GET' and endpoint == '/v1/workers/usage'
            # Consumer fixtures have one known idle worker even before any
            # minute was sampled. Outage/membership tests override this explicitly.
            return {'workers': [{'worker_id': 'hub', 'busy_s_window': 0.0}]}

        monkeypatch.setattr(store, '_cp_request', worker_usage)
        monkeypatch.setattr(store.Store, '_cp', request)
        monkeypatch.setitem(values._PG, 'open_store', open_value)
        scorer = importlib.import_module(package.__name__ + '.value_scorer')
        monkeypatch.setattr(scorer, 'aurora_config', lambda root=None: ('http://fixture.invalid', 'fixture'))

    install(sys.modules[NAME])
    return install
