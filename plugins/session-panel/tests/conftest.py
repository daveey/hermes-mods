"""Put the Hermes core checkout on sys.path so the real-core reader tests run instead of skipping.

HERMES_CORE_DIR overrides the default ~/.hermes/hermes-agent (core needs ruamel.yaml: `--with ruamel.yaml`)."""
import os
import sys
from pathlib import Path

try:
    import hermes_cli  # noqa: F401
except ImportError:
    _root = Path(os.environ.get('HERMES_CORE_DIR') or Path.home() / '.hermes' / 'hermes-agent')
    if (_root / 'hermes_cli' / 'kanban_db.py').is_file():
        sys.path.insert(0, str(_root))


import tempfile

# The feed saves its snapshot under HERMES_HOME, also from an atexit hook after every test has finished: the whole
# test process points it at a throwaway directory, never the real Hermes home.
os.environ['HERMES_HOME'] = tempfile.mkdtemp(prefix='session-panel-test-home-')


import pytest


@pytest.fixture(autouse=True)
def _offline_aurora(monkeypatch):
    """Ambient worker/hub credentials must never select a production CP in tests.

    Aurora tests explicitly install fake clients and opt in after this fixture.
    Pin false as well as clearing URLs: core can otherwise discover an env file.
    """
    for key in tuple(os.environ):
        if key.startswith('HERMES_AURORA_') or key.startswith('HERMES_CP_') or key.startswith('HERMES_CONTROL_PLANE_'):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('HERMES_AURORA_PRIMARY', '0')
    monkeypatch.setenv('HERMES_AURORA_KANBAN', '0')


class EmptyBoardTemplate:
    """Copy only a closed, empty real-core schema; never connections or task data.

    This avoids hundreds of repeated durable CREATEs in reader fixtures. Each
    clone still enters the real connect/configuration/schema-owner/revision path.
    Tests of initialization itself continue to call core.connect on a fresh path.
    """
    def __init__(self, path):
        from hermes_cli.kanban_db_connect import connect
        self.path = Path(path)
        self.destinations = set()
        if self.path.exists():
            raise FileExistsError(self.path)
        conn = connect(self.path)
        try:
            # Copy schema only, never database custody identities or counters.
            # Remove triggers while clearing seed rows so one DELETE cannot
            # repopulate another table through a revision trigger. Keep only
            # table/index definitions; clone initialization reinstalls triggers.
            triggers = list(conn.execute("SELECT name,sql FROM sqlite_schema WHERE type='trigger'"))
            tables = [row[0] for row in conn.execute(
                "SELECT name FROM sqlite_schema WHERE type='table'")]
            conn.execute('BEGIN')
            for name, _ in triggers:
                conn.execute(f'DROP TRIGGER "{name}"')
            for name in tables:
                conn.execute(f'DELETE FROM "{name}"')
            # Reinstall triggers through real core initialization in each clone,
            # alongside its fresh custody identities and revision seed rows.
            conn.commit()
        finally:
            conn.close()

    def __call__(self, path):
        import shutil
        from hermes_cli.kanban_db_connect import connect
        path = Path(path).resolve()
        # A formerly initialized pathname may take core's warm-path shortcut.
        # This helper is for brand-new fixture destinations only, not replacement.
        if path in self.destinations:
            raise FileExistsError(path)
        self.destinations.add(path)
        with self.path.open('rb') as src, path.open('xb') as dst:
            shutil.copyfileobj(src, dst)
        return connect(path)


@pytest.fixture(scope='session')
def empty_board_template(tmp_path_factory):
    home = tmp_path_factory.mktemp('panel-empty-schema')
    # Template construction has its own home. Never inherit another test's
    # populated board; its closed bytes are read-only inputs for every clone.
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv('HERMES_HOME', str(home))
        return EmptyBoardTemplate(home / 'empty.db')


@pytest.fixture(scope='session')
def empty_synced_board_template(tmp_path_factory):
    sync = pytest.importorskip('hermes_cli.kanban_db_sync')
    home = tmp_path_factory.mktemp('panel-empty-sync-schema')
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv('HERMES_HOME', str(home))
        patch.setattr(sync, 'sync_config', lambda: dict(
            enabled=True, links_reader='replica', gateway='template-test'))
        # Retain only table/index definitions, including sync additions. Real
        # clone initialization still creates identities, counters and triggers.
        return EmptyBoardTemplate(home / 'empty.db')


@pytest.fixture(autouse=True)
def _own_hermes_home(tmp_path, monkeypatch):
    """Each test its own HERMES_HOME (snapshots never leak from one test into the next)."""
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'hermes-home'))


@pytest.fixture(autouse=True)
def _offline_rental_collectors(monkeypatch):
    """Keep real home/service reads, but never admit cloud collectors in panel tests.

    Legacy panel_inputs controls start the shared rental refresh. Its broker
    workers can survive that test and resolve the process ledger's ambient home
    while the next explicit-home test has global resolver tripwires installed.
    Provider collection belongs to compute-rentals' own injected-adapter tests.
    """
    import importlib.util

    path = Path(__file__).resolve().parents[2] / 'compute-rentals' / 'dashboard' / 'plugin_api.py'
    spec = importlib.util.spec_from_file_location('_panel_fixture_rentals_api', path)
    assert spec is not None and spec.loader is not None
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    backend = api._plugin()
    monkeypatch.setattr(backend, 'discover_adapters', lambda service, root=None: None)


@pytest.fixture(autouse=True)
def _mounted_panels_for_existing_lane_scenarios(request, monkeypatch):
    """Existing lane tests describe visible chats; sidebar-only coverage lives separately."""
    if request.module.__name__ not in {
        'test_board_lane', 'test_board_lane_core', 'test_board_coalesce',
        'test_replica_pull_capture',
    }:
        return
    from test_feed import feedmod
    original = feedmod.BoardLane.__init__
    def mounted(lane, feed, *args, **kwargs):
        feed._panel_subscribers.update({s: (s, float('inf')) for s in feed.interest})
        original(lane, feed, *args, **kwargs)
    monkeypatch.setattr(feedmod.BoardLane, '__init__', mounted)
