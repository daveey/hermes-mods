"""Explicit acquisition for the canonical Remote reducer; never a decision sender.

Installation-wide mail paths are captured by the serving lifecycle, not derived
from a profile label or rediscovered in the shared child. Profile-owned ledger,
state and Board paths remain bound to the authorized home.
"""
from contextlib import closing
import json
import math
from pathlib import Path
import re
import sqlite3
import time


def installation_paths():
    """Off-request descriptor construction, using the installation's supported paths."""
    from hermes_cli.kanban_capability_registry import hub_db_path
    mail = Path.home() / '.config' / 'hermes-mail'
    return {'hub_db': str(hub_db_path().resolve()),
            'mail_config': str((mail / 'config.json').resolve()),
            'key_file': str((mail / 'gateway.key').resolve()),
            'account_home': str(Path.home().resolve()),
            'working_directory': str(Path.cwd().resolve())}


class Sources:
    def __init__(self, core, remote_module, home, cfg, paths, profile):
        self.core, self.module = core, remote_module
        self.home, self.cfg, self.profile = Path(home), cfg, profile
        required = {'hub_db', 'mail_config', 'key_file'}
        optional = {'account_home', 'working_directory'}
        if (not isinstance(paths, dict) or not required.issubset(paths)
                or set(paths) - required - optional
                or any(not isinstance(v, str) or not Path(v).is_absolute() for v in paths.values())):
            raise OSError('Explicit remote installation sources unavailable')
        self.paths = {k: Path(v) for k, v in paths.items()}
        self.sync = cfg.get('kanban', {}).get('sync', {})
        self.view_module = remote_module.load_file(Path(__file__).resolve().parents[1] / 'hub-sync/hubview.py')

    def _connect(self):
        conn = self.core._ro_connect(self.paths['hub_db'], timeout=.5)
        conn.row_factory = sqlite3.Row
        return conn

    def gateway(self):
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT v FROM meta WHERE k='gateway'").fetchone()
        gateway = row[0] if row else None
        configured = self.sync.get('gateway')
        if (not isinstance(gateway, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', gateway)
                or configured is not None and configured != gateway):
            raise OSError('Explicit remote source gateway mismatch')
        return gateway

    def _machine(self, gateway, session, *, local_gateway, profile):
        # No cache: a recreated home or changed creation provenance is observed
        # by this pass. The reducer itself remains the canonical classifier.
        from hermes_cli.kanban_session_provenance import machine_sessions
        return bool(machine_sessions(gateway, [session], local_gateway=local_gateway,
                                     profile=profile, home=self.home))

    def cards(self, owner):
        if owner['profile'] != self.profile:
            raise OSError('Explicit remote owner profile mismatch')
        gateway = self.gateway()
        from hermes_cli.kanban_origin_ledger import project
        from hermes_cli.kanban_origin_obligations import preserve_origin_obligations
        from hermes_cli import kanban_session_activity as activity
        ledger = self.home / 'kanban/origin-ledger.db'
        # project() may advance the
        # producer-owned ledger from this exact explicit replica; never a journal
        # write or a command/answer delivery.
        origin = project(ledger, replica=self.paths['hub_db'], gateway=gateway,
                         profile=self.profile, home=self.home) if ledger.is_file() else []
        selected = self._legacy_links(gateway)
        if origin:
            from hermes_cli.kanban_origin_adapter import _resolve_session
            with closing(self.core._ro_connect(self.home / 'state.db', timeout=.5)) as conn:
                selected = activity._merge_origin_links(origin, selected,
                    lambda sid: _resolve_session(self.home / 'state.db', sid, conn))
        if self.sync.get('links_reader') == 'replica':
            from hermes_cli.kanban_chat_links import replica_cards
            from hermes_cli.kanban_session_activity import HUB_STALE_AFTER_S
            boards = self.core.kanban_boards(root=self.home)
            period = self.sync.get('interval_seconds', 0)
            if (type(period) not in (int, float) or not math.isfinite(period) or period < 0):
                raise ValueError('Explicit remote interval invalid')
            unreadable = []
            selected = replica_cards([owner['storedSessionId']], gateway, ('blocked', 'triage'),
                replicas=[(slug, self.home / 'kanban/sync-shadow' / (slug + '.db')) for slug, _ in boards],
                profile=self.profile, origin_cards=selected, stale_ok=False,
                stale_after_s=max(HUB_STALE_AFTER_S, 3 * period), unreadable_out=unreadable)
            if unreadable:
                raise OSError('Explicit remote Board membership unavailable')
            placement = self.cfg.get('kanban', {}).get('placement', {})
            if not isinstance(placement, dict):
                raise ValueError('Explicit placement configuration invalid')
            selected = preserve_origin_obligations(selected, origin, gateway=gateway,
                profile=self.profile, ids=[owner['storedSessionId']], statuses=('blocked', 'triage'),
                placement_config=placement, machine_check=self._machine)
        with closing(self._connect()) as conn:
            view = self.view_module.View(conn)  # no process-wide decoded cache or open_view/load_client
            if view.gateway != gateway or view.hub_stale() or view.offline_since:
                raise OSError('Explicit remote owner projection unavailable')
            return self.module.hydrate_linked_cards(owner, selected, view)

    def _legacy_links(self, gateway):
        """Canonical detached replica projection, with explicit origin profile."""
        from hermes_cli import kanban_session_activity as activity
        with closing(self._connect()) as conn:
            conn.execute('BEGIN')
            view = self.view_module.View(conn)
            if view.gateway != gateway or view.hub_stale() or view.offline_since:
                raise OSError('Explicit remote membership projection unavailable')
            columns = {row[1] for row in conn.execute('PRAGMA table_info(replica)')}
            version = 'version' if 'version' in columns else 'NULL'
            rows = conn.execute('SELECT gw,key,data,updated_at,' + version +
                                " FROM replica WHERE coll='tasks'").fetchall()
            info = conn.execute("SELECT gw,data FROM replica WHERE coll='gateway' AND key='info'").fetchall()
            return activity._project_replica(self.paths['hub_db'], time.time(), gateway,
                rows, info, view.last_ok, view.offline_since, origin_profile=self.profile)

    def _key_path(self):
        value = str(self.sync.get('key_file') or self.paths['key_file'])
        if value == '~' or value.startswith('~/'):
            account = self.paths.get('account_home')
            if account is None:
                raise OSError('Explicit remote account home unavailable')
            return account / value[2:] if value.startswith('~/') else account
        if value.startswith('~'):
            # A named account is explicitly configured, never inferred from the
            # producer's HOME or serving profile. POSIX matches Path.expanduser.
            try:
                import pwd
                name, _, suffix = value[1:].partition('/')
                return Path(pwd.getpwnam(name).pw_dir) / suffix
            except (ImportError, KeyError) as exc:
                raise OSError('Explicit remote named account unavailable') from exc
        path = Path(value)
        if path.is_absolute():
            return path
        directory = self.paths.get('working_directory')
        if directory is None:
            raise OSError('Explicit remote key directory unavailable')
        return directory / path

    def read(self, envelope, rid):
        """Only authenticated GET; no general courier import or queue/exchange API."""
        from hermes_cli.kanban_sync_client import Identity, Hub, HubError
        gateway = self.gateway()
        if envelope['args']['source']['gateway'] != gateway:
            raise OSError('Explicit remote receipt source mismatch')
        try:
            mail = json.loads(self.paths['mail_config'].read_text(encoding='utf-8-sig'))
        except FileNotFoundError:
            mail = {}
        if not isinstance(mail, dict):
            raise ValueError('Explicit mail configuration invalid')
        url = self.sync.get('url') or mail.get('hub_url') or mail.get('url')
        key_path = self._key_path()
        key = key_path.read_text(encoding='utf-8-sig').strip()
        if not isinstance(url, str) or not url or not key:
            raise OSError('Explicit remote authenticated receipt unavailable')
        hub = Hub(Identity(url.rstrip('/'), key, gateway), timeout=2, deadline=time.monotonic() + 2)
        try:
            result = hub._call('GET', '/v2/sync/requests/' + rid)
        except HubError as exc:
            if exc.status == 404:
                return None
            raise OSError('Explicit remote receipt unavailable') from exc
        finally:
            hub.close()
        if not isinstance(result, dict) or not isinstance(result.get('request'), dict):
            raise OSError('Explicit remote receipt invalid')
        return result['request']

    def local_state(self, rid):
        with closing(self._connect()) as conn:
            row = conn.execute('SELECT state FROM sent WHERE id=?', (rid,)).fetchone()
        return row[0] if row else None
