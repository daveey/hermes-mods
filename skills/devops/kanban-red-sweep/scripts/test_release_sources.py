"""Native read-contract adapter tests; all external read/write boundaries mocked."""
import copy
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).parent))
import release_sources as src
import release_supervisor as supervisor


class Hub:
    def __init__(self):
        self.ident=SimpleNamespace(gateway='canonical')
        self.calls=[]
        self.rows=[dict(id='task-'+str(i),created_on='canonical',status='triage',version=i+1,
                        containment_episode=None,deleted_at=None) for i in range(5)]
        self.feed=[]
        self.detail=dict(version=1,board='board',task_id='task-0',events_complete=True,runs_complete=True,
                         task=self.rows[0],events=[],runs=[],head=9)
    def snapshot_page(self,board,table,after='',limit=100):
        self.calls.append(('snapshot',board,table,after,limit))
        rows=[r for r in self.rows if r['id']>after]
        page=rows[:limit]
        return dict(table=table,head=9,rows=page,next=page[-1]['id'] if page else after,more=len(rows)>limit)
    def changes(self,board,since,limit=100):
        self.calls.append(('changes',board,since,limit))
        return dict(changes=self.feed,head=10,next=10,more=False)
    def _call(self,method,path,**kw):
        assert method=='GET', 'production mutation boundary forbidden'
        self.calls.append((method,path))
        return copy.deepcopy(self.detail)


class NativeCase(unittest.TestCase):
    def setUp(self):
        self.hub=Hub()
        self.session_calls=[]
        self.reader=src.NativeReader('canonical','default',self.hub,['board','other'],self.sessions)
    def sessions(self,params):
        self.session_calls.append(params)
        rows=[{'id':'session-'+str(i)} for i in range(3)]
        return rows[params['offset']:params['offset']+params['limit']]
    def request(self,op,**kw):
        return self.reader(dict(version=1,op=op,**kw))

    def test_catalog_is_paged_and_unsynced_coverage_unknown(self):
        first=self.request('catalog',limit=2)
        second=self.request('catalog',limit=2,cursor=first['next'])
        self.assertTrue(first['more'])
        self.assertFalse(second['more'])
        self.assertEqual(len(first['streams'])+len(second['streams']),3)
        self.assertIn('unsynced',first['gaps'][0])

    def test_task_snapshot_pages_then_incremental_feed(self):
        cursor=None; tasks=[]
        for _ in range(4):
            p=self.request('page',kind='tasks',board='board',cursor=cursor,limit=2)
            tasks.extend(r['task'] for r in p['rows']); cursor=p['next']
        self.assertEqual(tasks,['task-'+str(i) for i in range(5)])
        self.assertEqual(cursor,dict(mode='changes',since=10))
        self.assertFalse(p['more'])
        self.assertEqual(self.hub.calls[-1][0],'changes')

    def test_native_feed_fields_contract_not_snapshot_row(self):
        self.hub.feed=[dict(table='tasks',op='upsert',uid='task-0',seq=10,
                            fields=dict(self.hub.rows[0],version=2))]
        p=self.request('page',kind='tasks',board='board',cursor=dict(mode='changes',since=9))
        self.assertEqual(p['rows'][0]['revision'],'2')

    def test_comments_events_links_invalidate_even_when_task_unchanged(self):
        for table in ('task_comments','task_events','task_links'):
            self.hub.feed=[dict(table=table,op='upsert',uid='event',seq=10,
                               fields=dict(task_id='task-0',child_id='task-0'))]
            p=self.request('page',kind='tasks',board='board',cursor=dict(mode='changes',since=9))
            self.assertTrue(p['rows'][0]['invalidation'])
            self.assertEqual(p['rows'][0]['revision'],'event:10')

    def test_native_session_supported_readonly_offset_api_no_resume_or_transcript(self):
        a=self.request('page',kind='sessions',board='@sessions',cursor=None,limit=2)
        b=self.request('page',kind='sessions',board='@sessions',cursor=a['next'],limit=2)
        self.assertTrue(a['more']); self.assertFalse(b['more'])
        self.assertEqual(self.session_calls[1]['offset'],2)
        self.assertEqual(self.session_calls[0]['limit'],3)
        self.assertTrue(self.session_calls[0]['include_subagents'])
        self.assertEqual(set(b['rows'][0]),{'id'})
        self.assertFalse(self.hub.calls)

    def test_native_detail_unsupported_private_authority_fails_closed(self):
        p=self.request('detail',board='board',task='task-0')
        self.assertEqual(supervisor.classify(p['facts'])[0],'wait')
        self.assertFalse(p['facts']['complete'])
        self.assertIn('standing_authority',p['facts']['missing'])
        self.assertEqual(self.hub.calls[-1][0],'GET')

    def test_terminal_and_delete_feed_preserves_retirement_invalidations(self):
        for op,fields in [('delete',{}),('upsert',dict(status='done')),('upsert',dict(status='archived')),('upsert',dict(deleted_at=1))]:
            self.hub.feed=[dict(table='tasks',op=op,uid='task-0',seq=10,fields=fields)]
            p=self.request('page',kind='tasks',board='board',cursor=dict(mode='changes',since=9))
            self.assertEqual(p['rows'],[dict(task='task-0',terminal=True)])

    def test_native_containment_never_releasable(self):
        self.hub.detail['task']['containment_episode']='contained-1'
        p=self.request('detail',board='board',task='task-0')
        self.assertEqual(supervisor.classify(p['facts'])[0],'human')

    def test_native_detail_incomplete_history_refused(self):
        self.hub.detail['events_complete']=False
        with self.assertRaises(ValueError): self.request('detail',board='board',task='task-0')

    def test_foreign_detail_refused(self):
        self.hub.detail['task']['created_on']='foreign'
        with self.assertRaises(ValueError): self.request('detail',board='board',task='task-0')

    def test_foreign_and_terminal_rows_excluded(self):
        self.hub.rows[0]['created_on']='foreign'
        self.hub.rows[1]['status']='done'
        self.hub.rows[2]['status']='archived'
        self.hub.rows[3]['deleted_at']=1
        p=self.request('page',kind='tasks',board='board',cursor=None,limit=100)
        self.assertEqual([r['task'] for r in p['rows']],['task-4'])

    def test_unknown_operation_cannot_reach_writer(self):
        for op in ('release','grant','revoke','comment','send','create'):
            with self.assertRaises(ValueError): self.request(op)
        self.assertFalse(self.hub.calls)

    def test_receipt_unsupported_never_uses_guessed_api(self):
        p=self.request('receipt',operation_id='operation-1')
        self.assertEqual(p['outcome'],'unknown')
        self.assertFalse(self.hub.calls)

    def test_foreign_native_identity_refused(self):
        with self.assertRaises(ValueError): src.NativeReader('foreign','default',self.hub,[],self.sessions)

    def test_future_protocol_refused(self):
        with self.assertRaises(ValueError): self.reader(dict(version=2,op='catalog'))

    def test_page_limit_is_bounded(self):
        for limit in (0,201,-1,True,'100'):
            with self.assertRaises(ValueError): self.request('catalog',limit=limit)

    def test_stalled_snapshot_cursor_refused(self):
        self.hub.snapshot_page=lambda *a,**kw:dict(table='tasks',head=9,rows=[],more=True,next='')
        with self.assertRaises(ValueError): self.request('page',kind='tasks',board='board',cursor=None)

    def test_snapshot_head_pinned_for_replay_across_churn(self):
        p=self.request('page',kind='tasks',board='board',cursor=dict(mode='snapshot',after='task-3',head=3))
        self.assertEqual(p['next'],dict(mode='changes',since=3))

    def test_backwards_feed_cursor_refused(self):
        with self.assertRaises(ValueError): self.request('page',kind='tasks',board='board',cursor=dict(mode='changes',since=100))


if __name__=='__main__': unittest.main()
