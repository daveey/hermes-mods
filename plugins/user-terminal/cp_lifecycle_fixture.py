"""In-memory CP transport for lifetime tests, not a test of server authentication."""
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import sys
import time
from types import ModuleType, SimpleNamespace
from uuid import UUID


def run_id(number):
    return str(UUID(int=number))


def stamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


@dataclass(frozen=True)
class Witness:
    store_id: str
    session_id: str
    card_id: str
    job_id: str
    profile_name: str
    run_id: str
    worker_id: str
    card_version: int


@dataclass(frozen=True)
class Lease:
    origin: Witness
    current: Witness


class Board:
    def __init__(self, home):
        self.home = home
        self.session = 'test-session'
        self.store_id = 'test-store'
        self.status = 'running'
        self.current = run_id(7)
        self.runs = {}
        self.events = []
        self.leases = {}
        self.claim(7, ago=1200)

    def event(self, kind, ago=0):
        self.events.append(dict(id=len(self.events)+1, kind=kind, created_at=stamp(time.time()-ago)))

    def claim(self, run, ago=0):
        self.current = run_id(run)
        self.status = 'running'
        self.runs[run] = dict(id=self.current, session_id=self.session, worker_id='worker',
                              started_at=stamp(time.time()-ago), ended_at=None, outcome=None, status='running')
        self.event('card.claimed', ago)

    def end(self, run, outcome):
        self.runs[run].update(ended_at=stamp(time.time()), outcome=outcome, status='ended')
        self.current = None
        self.status = 'ready'

    def unblock(self, ago=0):
        self.status = 'ready'
        self.event('card.human_unblock', ago)

    def card_snapshot(self, *, store_id, session_id, card_id):
        assert (store_id, session_id, card_id) == (self.store_id, self.session, 't_card')
        return SimpleNamespace(store_id=store_id, session_id=session_id, card_id=card_id,
            profile_name='default', revision=len(self.events), runs_complete=True, events_complete=True,
            card=dict(status=self.status, current_run_id=self.current),
            runs=deepcopy(list(self.runs.values())), events=deepcopy(self.events))

    def capabilities(self):
        return SimpleNamespace(store_id=self.store_id, coherent_card_snapshot_v1=True,
            current_run_attachment_v1=True, current_run_transfer_v1=True)

    def current_run_attachment(self, **identity):
        return self.leases.get(identity['job_id'])

    def _witness(self, credential, expected_card_version, **identity):
        if (credential.run_id != self.current or credential.worker_id != 'worker'
                or credential.token != 'fixture-lease' or expected_card_version != len(self.events)
                or not any(r['id'] == self.current and r['ended_at'] is None for r in self.runs.values())):
            raise PermissionError('fixture lease is not current and live')
        return Witness(**identity, profile_name='default', run_id=self.current,
                       worker_id='worker', card_version=expected_card_version)

    def attach_current_run(self, **kwargs):
        current = self._witness(**kwargs)
        assert current.job_id not in self.leases
        self.leases[current.job_id] = Lease(origin=current, current=current)
        return current

    def transfer_current_run(self, *, expected_attachment, **kwargs):
        current = self._witness(**kwargs)
        assert self.leases[current.job_id] == expected_attachment
        result = Lease(origin=expected_attachment.origin, current=current)
        self.leases[current.job_id] = result
        return result

    def install(self, ut, monkeypatch):
        # Core discovery is outside this transport fixture. Keep the plugin's
        # real lifecycle loader and all of card_lifecycle's checks.
        monkeypatch.setattr(ut, '_ensure_core', lambda: None)
        monkeypatch.setattr(ut, '_home', lambda: self.home)
        monkeypatch.setenv('HERMES_USER_TERMINAL_DIR', str(self.home / 'jobs'))
        module = ModuleType('persistence_assembly')
        module.profile_scope = lambda *, home: SimpleNamespace(profile_dir=home, name='default')
        module.store_location = lambda scope: None
        sessions = SimpleNamespace(get=lambda sid: SimpleNamespace(source='cli'),
                                   get_title=lambda sid: 'fixture conversation')
        module.open_persistence_reader = module.open_persistence = lambda _: nullcontext(
            SimpleNamespace(completions=self, sessions=sessions))
        monkeypatch.setitem(sys.modules, module.__name__, module)
        session = ModuleType('hermes_cli.plugin_session')
        session.in_delegated_child = lambda **_: False
        monkeypatch.setitem(sys.modules, session.__name__, session)
        completions = ModuleType('persistence.authority.completions')
        completions.CurrentRunCredential = lambda run, worker, token: SimpleNamespace(run_id=run, worker_id=worker, token=token)
        monkeypatch.setitem(sys.modules, completions.__name__, completions)

    def caller(self, monkeypatch, task='t_card', run=7):
        monkeypatch.setenv('HERMES_CONTROL_PLANE_CARD_ID', task)
        monkeypatch.setenv('HERMES_CONTROL_PLANE_RUN_ID', run_id(run))
        monkeypatch.setenv('HERMES_CONTROL_PLANE_LEASE_TOKEN', 'fixture-lease')
        monkeypatch.setenv('HERMES_SESSION_ID', self.session)

    def job(self, ut, monkeypatch, command='echo hi', confirm=None, opened=True):
        self.install(ut, monkeypatch)
        with monkeypatch.context() as env:
            self.caller(env)
            job = ut.create_job(command, 'r', str(self.home), confirm=confirm)
            assert ut.attach_job(job, self.session)['attached']
        if opened:
            import os
            (job / 'opened').write_text(f'{os.getpid()}\n')
        return job
