"""Optional real CP integration. Only a disposable loopback CP is accepted.
Run HERMES_TEST_SLACK_CP_URL=http://127.0.0.1:<test-port> python tests_pg_wire.py.
"""
import importlib.util
import os
from pathlib import Path
import sqlite3
import sys
import time
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlparse

def load(name, path):
    spec = importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec)
    sys.modules[spec.name]=module
    spec.loader.exec_module(module)
    return module

class WireTests(unittest.TestCase):
    def test_backfill_and_store_over_real_cp(self):
        url=os.environ.get('HERMES_TEST_SLACK_CP_URL')
        if not url:
            self.skipTest('set HERMES_TEST_SLACK_CP_URL for disposable local CP integration')
        parsed=urlparse(url)
        self.assertIn(parsed.hostname, ('127.0.0.1','localhost','::1'))
        self.assertNotIn(parsed.port, (None,8780))
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {'HERMES_TEST_ISOLATION': '1'}, clear=True):
            base=Path(__file__).resolve().parent
            core=load('wire_slack_core',base/'core.py')
            eng=load('wire_slack_eng',base/'engage.py')
            migration=load('wire_slack_migration',base/'migrate_to_pg.py')
            home=Path(tmp)/'home'
            os.environ['HERMES_HOME']=str(home)
            os.environ['HERMES_AURORA_CP_URL']=url
            os.environ['HERMES_AURORA_CP_TOKEN']='fixture-token'
            os.environ['HERMES_AURORA_PRIMARY']='0'
            # Seed a real SQLite source while explicitly non-primary.
            s=core.Store(home/'slack-workspace')
            e=eng.Engagements(s)
            s.record_event({'type':'message','channel':'C1','ts':'1796289000.000001','user':'U1','text':'user AS REAL inbox.literal'})
            s.record_event({'type':'member_joined_channel','channel':'C1','user':'U1'})
            s.cache_name('C1','fixture','channel')
            s.set_watermark('fixture','1796289000.000001')
            s.kv_set('fixture',{'keep':True})
            item=e.create('C1','fixture',last_handled_ts='0')
            e.record_turn_failure(item['id'],'fingerprint',1)
            e.claim_reply('C1','1796289000.000001')
            e.bump_bot_turns('C1','thread')
            queue=e.queue_mbp(item['id'],'elsewhere','fixture','C1','thread')
            path=s.db_path
            before=path.stat().st_mtime_ns
            os.environ['HERMES_AURORA_PRIMARY']='1'
            report=migration.backfill(home)
            assert not report['committed']
            assert all(t['readback']==0 for t in report['tables'].values()),report
            report=migration.backfill(home,apply=True)
            assert report['committed']
            assert all(t['missing_keys']==0 for t in report['tables'].values()),report
            assert sum(t['inserted'] for t in migration.backfill(home,apply=True)['tables'].values())==0
            assert path.stat().st_mtime_ns==before
            # A later SQLite-only key is collected online without replaying or
            # overwriting the already imported mutable keys.
            with sqlite3.connect(path) as local:
                local.execute("INSERT INTO kv VALUES ('online-only','true')")
            before = path.stat().st_mtime_ns
            dry = migration.backfill(home, online=True, quiet_seconds=0)
            assert dry['tables']['kv']['inserted'] == 1 and not dry['committed']
            applied = migration.backfill(home, apply=True, online=True, quiet_seconds=0)
            assert applied['tables']['kv']['inserted'] == 1
            assert migration.backfill(home, apply=True, online=True, quiet_seconds=0)['tables']['kv']['inserted'] == 0
            s=core.Store(home/'slack-workspace');e=eng.Engagements(s)
            rows=s.recent('C1',1796289000.0)
            assert len(rows)==1 and rows[0]['user']=='U1' and rows[0]['text']=='user AS REAL inbox.literal',rows
            assert 'store_namespace' not in rows[0]
            assert len(s.recent('C1',1796289000.000002))==0
            assert s.activity_summary(1796289000.0)[0]['people']==1
            assert s.kv_get('fixture')=={'keep':True}
            assert s.cached('C1')['name']=='fixture'
            assert s.watermark('fixture')=='1796289000.000001'
            assert e.get(item['id'])['channel']=='C1'
            assert e.record_turn_failure(item['id'],'fingerprint',2)['consecutive']==2
            assert not e.claim_reply('C1','1796289000.000001')
            assert e.claim_reply('C1','new-reply')
            assert e.mbp_claim_one(queue['id'],now=time.time()+1)
            assert not e.mbp_claim_one(queue['id'],now=time.time()+1)
            # New generated IDs do not collide with imported positive IDs.
            s.record_event({'type':'member_left_channel','channel':'C1','user':'U2'})
            assert any(r['id']<0 for r in s.events_since(0))
            # Both operations roll back when the second fails.
            try:
                with s._conn() as conn:
                    conn.execute("INSERT INTO kv VALUES ('rollback','true')")
                    conn.execute('INSERT INTO missing_table VALUES (1)')
            except sqlite3.OperationalError:
                pass
            else:
                raise AssertionError('expected missing-table failure')
            assert s.kv_get('rollback') is None
            # A distinct profile sees no parent messages/engagements.
            other=core.Store(home/'profiles/fixture/slack-workspace')
            assert other.recent()==[] and eng.Engagements(other).list()==[]
            assert path.stat().st_mtime_ns==before

if __name__ == '__main__':
    unittest.main()
