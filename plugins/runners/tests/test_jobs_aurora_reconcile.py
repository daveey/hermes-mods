"""Aurora-mode reconcile loses a race like sqlite does: the pass is discarded, never raised.

Fake control plane backed by the domain's own sqlite file; the real server answers a stale
`expect_updated_at` with HTTP 200 {"updated": 0}, and a 409 must be tolerated the same way.
"""
import json
import urllib.parse

import pytest

pytestmark = pytest.mark.usefixtures("runners_cp")

from plugins.runners import jobs as J
from plugins.runners.pg_client import CPHTTPError
from plugins.runners.tests.test_jobs import Env, PRINCIPAL  # noqa: F401


class FakeJobsCP:
    namespace = 'fake'

    def __init__(self, domain, *, stale='zero', racer=None):
        self.domain, self.stale, self.racer, self.puts = domain, stale, racer, []
        self.backend = domain._cp

    def request(self, method, endpoint, *, payload=None, params=None, timeout=None):
        job_id = urllib.parse.unquote(endpoint.rsplit('/', 1)[1])
        from contextlib import contextmanager
        @contextmanager
        def sqlite_db():
            with self.backend.adapter.database(self.backend.namespace) as (_, db):
                yield db
        if method == 'GET':
            with sqlite_db() as db:
                row = db.execute('SELECT payload, state, updated_at FROM jobs_domain_requests WHERE id=?',
                                 (job_id,)).fetchone()
            return {'row': dict(payload=row[0], state=row[1], updated_at=row[2]) if row else None}
        assert method == 'PUT'
        self.puts.append(payload)
        if self.racer is not None:  # another process writes between our read and our write
            racer, self.racer = self.racer, None
            racer(sqlite_db, job_id)
        with sqlite_db() as db:
            current = db.execute('SELECT updated_at FROM jobs_domain_requests WHERE id=?', (job_id,)).fetchone()[0]
            if current != payload['expect_updated_at']:
                if self.stale == '409':
                    raise CPHTTPError(409, 'job_state_changed')
                return {'updated': 0}
            db.execute('UPDATE jobs_domain_requests SET payload=?, state=?, updated_at=? WHERE id=?',
                       (payload['payload'], payload['state'], payload['updated_at'], job_id))
        return {'updated': 1}


def cancel_behind_our_back(sqlite_db, job_id):
    with sqlite_db() as db:
        payload, = db.execute('SELECT payload FROM jobs_domain_requests WHERE id=?', (job_id,)).fetchone()
        record = json.loads(payload)
        record['job']['status'] = 'cancelled'
        db.execute('UPDATE jobs_domain_requests SET payload=?, updated_at=updated_at+1 WHERE id=?',
                   (json.dumps(record), job_id))


def running_job(tmp_path, **cp_options):
    e = Env(tmp_path)
    job_id = e.domain.submit(e.request(), principal=PRINCIPAL)['data']['id']
    e.github.runs['9001'].update(status='in_progress', run_attempt=1)
    e.domain._cp = FakeJobsCP(e.domain, **cp_options)
    return e, job_id


def test_uncontended_reconcile_writes_with_expected_updated_at(tmp_path):
    e, job_id = running_job(tmp_path)
    assert e.domain.reconcile(job_id)['data']['status'] == 'running'
    (put,) = e.domain._cp.puts
    assert put['expect_updated_at'] is not None and json.loads(put['payload'])['job']['status'] == 'running'
    assert e.domain.details(job_id)['job']['status'] == 'running'


@pytest.mark.parametrize('stale', ['409', 'zero'])
def test_lost_race_discards_the_pass_and_reports_the_stored_record(tmp_path, stale):
    e, job_id = running_job(tmp_path, stale=stale, racer=cancel_behind_our_back)
    result = e.domain.reconcile(job_id)  # must not raise CPHTTPError
    assert result['data']['status'] == 'cancelled'  # the winner's record, not our discarded 'running'
    assert e.domain.details(job_id)['job']['status'] == 'cancelled'
    assert len(e.domain._cp.puts) == 1  # no blind retry/overwrite


def test_other_control_plane_errors_still_surface(tmp_path):
    e, job_id = running_job(tmp_path)
    e.domain._cp.request = lambda *a, **k: (_ for _ in ()).throw(CPHTTPError(500, 'boom')) if k.get('payload') else \
        FakeJobsCP.request(e.domain._cp, *a, **k)
    with pytest.raises(CPHTTPError):
        e.domain.reconcile(job_id)
