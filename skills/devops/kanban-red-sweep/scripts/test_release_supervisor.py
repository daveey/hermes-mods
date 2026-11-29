"""Acceptance matrix: real collector entrypoint, isolated HOME, no external mutations."""
import copy

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))
import release_supervisor as s


def facts(**kw):
    out = dict(status='triage', holds=[], complete=True, owner_decision='continue',
        dependencies_met=True, current_run=None, stop_kind='run_budget', recurring_stops_24h=1,
        same_failure=False, continuation='Correct the failing case then rerun its test',
        authority={k: True for k in ('supported', 'session_bound', 'not_revoked', 'fixed_ten',
            'third_stop_guard', 'fleet_20_usd_reserved', 'pricing_known', 'exact_hold_covered')})
    out.update(kw)
    return out


def config(sources=1, pages=8) -> dict:
    return dict(version=1, policy_revision='policy-1', pages=pages, page_size=2,
        route=dict(gateway='supervisor-home', profile='default', session_id='fixture-supervisor'),
        sources=[dict(home='home-'+str(i), profile='default', argv=['fixture-reader']) for i in range(sources)])


class Reader:
    def __init__(self, count=3, boards=2):
        self.count, self.boards = count, boards
        self.calls, self.offline, self.episode, self.revision = [], set(), 'episode-1', 'revision-1'
        self.facts = facts()
        self.receipt = 'unknown'

    def __call__(self, source, req, timeout):
        assert 0 < timeout <= 5
        self.calls.append((source['home'], copy.deepcopy(req)))
        if source['home'] in self.offline:
            raise TimeoutError('disconnected')
        out = dict(version=1, home=source['home'], profile=source['profile'])
        if req['op'] == 'catalog':
            rows = [dict(board='board-'+str(i), kind='tasks') for i in range(self.boards)]
            rows.append(dict(board='@sessions', kind='sessions'))
            at = req['cursor'] or 0
            nxt = min(at+req['limit'], len(rows))
            out.update(streams=rows[at:nxt], more=nxt < len(rows), next=nxt)
        elif req['op'] == 'page':
            at = req['cursor'] or 0
            if req['kind'] == 'sessions':
                rows = [dict(id='session-'+str(i)) for i in range(self.count)]
            else:
                rows = [dict(task='task-'+str(i), episode=self.episode, revision=self.revision) for i in range(self.count)]
            nxt = min(at+req['limit'], len(rows))
            out.update(board=req['board'], kind=req['kind'], rows=rows[at:nxt], next=nxt, more=nxt < len(rows))
        elif req['op'] == 'detail':
            out.update(board=req['board'], task=req['task'], episode=self.episode, revision=self.revision,
                       facts=copy.deepcopy(self.facts))
        elif req['op'] == 'receipt':
            out.update(operation_id=req['operation_id'], outcome=self.receipt, receipt='native-receipt')
        else:
            raise AssertionError('external write or model boundary called: '+req['op'])
        return out


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)/'private-state'
        self.cfg, self.read = config(), Reader()
        self.now = 10000

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self, **kw):
        self.now += 601
        return s.tick(self.root, self.cfg, self.read, now=self.now, **kw)

    def settle(self, passes=10):
        for _ in range(passes):
            self.tick()
        return s.load_state(self.root)

    def test_eligible_release_advisory_only(self):
        self.assertEqual(s.classify(facts()), ('release', 'dry_run_ten_runs_only'))

    def test_superseded_batch_preserves_healthy_unsent_sibling(self):
        for change in (None, 'terminal', 'revision'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                root, cfg, reader = Path(tmp)/'state', config(), Reader(count=2, boards=1)
                s.tick(root, cfg, reader, now=10000)
                state = s.load_state(root)
                victim, survivor = sorted(state['queue'])
                original = next(w for w in state['outbox'].values() if set(w['keys']) == {victim,survivor})
                original_keys = list(original['keys'])
                item = state['queue'][victim]
                if change:
                    row = dict(task=item['identity'][3], terminal=True) if change == 'terminal' else dict(
                        task=item['identity'][3], episode='new-episode', revision='new-version')
                    s.ingest(state, cfg['sources'][0], dict(kind='tasks',board=item['identity'][2]), [row],cfg['policy_revision'],10001)
                self.assertEqual(original['keys'], original_keys)  # Never rewrite immutable batch identity.
                self.assertEqual(original['state'], 'superseded' if change else 'pending')
                s.atomic_json(root/'state.json', state)
                if change == 'revision':
                    reader.episode, reader.revision = 'new-episode', 'new-version'
                for i in range(4):
                    s.tick(root,cfg,reader,now=10002+i)
                state = s.load_state(root)
                self.assertEqual(state['queue'][survivor]['phase'], 'decided')
                self.assertTrue(any(survivor in w['keys'] and w['state']=='pending' for w in state['outbox'].values()))

    def test_supersession_never_reissues_uncertain_or_delivered_batch_siblings(self):
        for delivery in ('uncertain', 'delivered'):
            with self.subTest(delivery=delivery), tempfile.TemporaryDirectory() as tmp:
                root, cfg, reader = Path(tmp)/'state', config(), Reader(count=2,boards=1)
                s.tick(root,cfg,reader,now=10000)
                state = s.load_state(root)
                victim, survivor = sorted(state['queue'])
                wake_id = next(iter(state['outbox']))
                s.acknowledge_wake(root,wake_id,uncertain=delivery=='uncertain',receipt=None if delivery=='uncertain' else 'native')
                state = s.load_state(root)
                before = copy.deepcopy(state['outbox'][wake_id])
                item = state['queue'][victim]
                s.ingest(state,cfg['sources'][0],dict(kind='tasks',board=item['identity'][2]),
                    [dict(task=item['identity'][3],terminal=True)],cfg['policy_revision'],10001)
                self.assertEqual(state['outbox'][wake_id], before)
                self.assertFalse(any(survivor in w['keys'] and w['state']=='pending' for w in state['outbox'].values()))

    def test_receipt_and_candidate_lanes_both_progress_under_mixed_backlog(self):
        self.cfg, self.read = config(pages=1), Reader(count=1,boards=1)
        self.root.mkdir(mode=0o700)
        state = s.load_state(self.root)
        for i in range(9):
            state['operations']['op-'+str(i)] = dict(state='uncertain',source=s.source_key(self.cfg['sources'][0]),verification_deadline=999999)
        s.atomic_json(self.root/'state.json',state)
        for _ in range(12):
            before = len(self.read.calls)
            self.tick()
            calls = [req for _,req in self.read.calls[before:] if req['op'] in ('receipt','detail')]
            self.assertLessEqual(len(calls),s.MAX_DECISIONS)
        self.assertTrue(any(req['op']=='detail' for _,req in self.read.calls))
        receipts = {req['operation_id'] for _,req in self.read.calls if req['op']=='receipt'}
        self.assertEqual(receipts, set(state['operations']))
        self.assertTrue(all(v['phase']=='decided' for v in s.load_state(self.root)['queue'].values()))

    def test_completed_execution_retains_receipt_without_endless_polling(self):
        self.seed_operation()
        state = s.load_state(self.root)
        state['operations']['operation-1'].update(state='receipt_verified',receipt='native-release',
            execution_state='completed',execution_receipt='native-execution')
        s.atomic_json(self.root/'state.json',state)
        self.settle(3)
        self.assertFalse(any(req['op']=='receipt' for _,req in self.read.calls))
        self.assertEqual(s.load_state(self.root)['operations']['operation-1']['receipt'],'native-release')

    def test_complete_paginated_boards_sessions_and_homes(self):
        self.cfg = config(sources=3, pages=5)
        state = self.settle(30)
        self.assertEqual(len(state['sources']), 3)
        self.assertTrue(all(v['coverage'] == 'complete' for v in state['sources'].values()))
        self.assertEqual(len(state['queue']), 18)  # 3 homes x 2 boards x 3 tasks
        for source in state['sources'].values():
            self.assertEqual(len(source['streams']), 3)
            self.assertTrue(all(v['scanned_at'] is not None for v in source['streams'].values()))

    def test_inaccessible_source_not_empty_healthy(self):
        self.cfg = config(sources=2)
        self.read.offline.add('home-1')
        state = self.settle(4)
        self.assertEqual(state['sources'][s.source_key(self.cfg['sources'][1])]['coverage'], 'unknown')
        self.assertTrue(state['queue'])

    def test_unavailable_session_stream_does_not_starve_task_boards(self):
        read = self.read
        def unavailable(source, req, timeout):
            if req.get('kind') == 'sessions':
                raise TimeoutError('session reader offline')
            return read(source, req, timeout)
        for _ in range(5):
            self.now += 1801
            s.tick(self.root, self.cfg, unavailable, now=self.now)
        self.assertTrue(s.load_state(self.root)['queue'])

    def test_catalog_gaps_accumulate_across_pages(self):
        read = self.read
        def gap(source, req, timeout):
            reply = read(source, req, timeout)
            if req['op'] == 'catalog' and req['cursor'] is None:
                reply['gaps'] = ['inaccessible-board']
            return reply
        s.tick(self.root, self.cfg, gap, now=self.now)
        state = s.load_state(self.root)
        self.assertEqual(state['sources'][s.source_key(self.cfg['sources'][0])]['gaps'], ['inaccessible-board'])
        self.assertNotEqual(next(iter(state['sources'].values()))['coverage'], 'complete')

    def test_terminal_delta_retires_candidate_and_pending_wake(self):
        state = self.settle()
        key, item = next(iter(state['queue'].items()))
        source = self.cfg['sources'][0]
        s.ingest(state, source, dict(kind='tasks', board=item['identity'][2]),
                 [dict(task=item['identity'][3], terminal=True)], self.cfg['policy_revision'], self.now)
        self.assertNotIn(key, state['queue'])
        self.assertFalse(any(key in w['keys'] and w['state']=='pending' for w in state['outbox'].values()))

    def test_disconnect_reconnect_preserves_cursor(self):
        self.settle(3)
        source = self.cfg['sources'][0]
        old = copy.deepcopy(s.load_state(self.root)['sources'][s.source_key(source)]['streams'])
        self.read.offline.add(source['home'])
        self.tick()
        new = s.load_state(self.root)['sources'][s.source_key(source)]['streams']
        self.assertEqual({k:v['cursor'] for k,v in old.items()}, {k:v['cursor'] for k,v in new.items()})
        self.read.offline.clear()
        self.now += 1800
        self.assertTrue(all(v['coverage'] == 'complete' for v in self.settle(5)['sources'].values()))

    def test_restart_and_duplicate_notifications(self):
        state = self.settle()
        wakes = len(state['outbox'])
        keys = set(state['queue'])
        for _ in range(5):
            self.tick()
        state = s.load_state(self.root)
        self.assertEqual(keys, set(state['queue']))
        self.assertEqual(wakes, len(state['outbox']))

    def test_wake_native_ack_idempotent(self):
        state = self.settle()
        wake_id = next(iter(state['outbox']))
        s.acknowledge_wake(self.root, wake_id, receipt='delivery-1')
        s.acknowledge_wake(self.root, wake_id, receipt='delivery-1')
        with self.assertRaises(ValueError):
            s.acknowledge_wake(self.root, wake_id, receipt='conflicting')
        self.assertEqual(s.load_state(self.root)['outbox'][wake_id]['state'], 'delivered')

    def test_uncertain_wake_never_requeued(self):
        state = self.settle()
        wake_id = next(iter(state['outbox']))
        s.acknowledge_wake(self.root, wake_id, uncertain=True)
        result = self.tick()
        self.assertNotIn(wake_id, [v['id'] for v in result['wakes']])
        self.assertEqual(s.load_state(self.root)['outbox'][wake_id]['state'], 'uncertain')

    def test_changed_episode_supersedes_pending_wake(self):
        self.settle()
        self.read.episode = 'episode-2'
        # Simulate next incremental event rather than pretending a completed snapshot repeats rows.
        state = s.load_state(self.root)
        for src in state['sources'].values():
            for stream in src['streams'].values():
                stream['cursor'] = 0
        s.atomic_json(self.root/'state.json', state)
        self.settle(4)
        state = s.load_state(self.root)
        self.assertTrue(all(v['summary']['episode'] == 'episode-2' for v in state['queue'].values()))
        self.assertTrue(any(v['state'] == 'superseded' for v in state['outbox'].values()))

    def test_new_owner_stop_defeats_pending_advice(self):
        self.read.count = 1
        self.tick()
        self.read.facts['owner_decision'] = 'stop'
        state = self.settle(4)
        for v in state['queue'].values():
            # First-tick advice may predate stop; changed invalidation is required by read contract.
            v['phase'] = 'pending'
        s.atomic_json(self.root/'state.json', state)
        self.tick()
        self.assertTrue(all(v['classification'] == 'human' for v in s.load_state(self.root)['queue'].values()))

    def test_revocation_before_detail(self):
        self.read.facts['authority']['not_revoked'] = False
        state = self.settle(5)
        self.assertTrue(all(v['classification'] == 'wait' for v in state['queue'].values()))
        self.assertFalse(state['outbox'])

    def test_new_owner_event_rekeys_and_supersedes_old_release_advice(self):
        self.read.count, self.read.boards = 1, 1
        state = self.settle(3)
        old_key = next(iter(state['queue']))
        self.read.facts['owner_decision'] = 'revoke'
        read = self.read
        emitted = []
        def invalidation(source, req, timeout):
            reply = read(source, req, timeout)
            if req['op'] == 'page' and req['kind'] == 'tasks' and not emitted:
                emitted.append(True)
                reply['rows'] = [dict(task='task-0',episode='unresolved',revision='event:20',invalidation=True)]
            return reply
        for _ in range(3):
            self.now += 601
            s.tick(self.root, self.cfg, invalidation, now=self.now)
        state = s.load_state(self.root)
        self.assertNotIn(old_key, state['queue'])
        self.assertTrue(all(v['classification']=='human' for v in state['queue'].values()))
        self.assertFalse(any(old_key in w['keys'] and w['state']=='pending' for w in state['outbox'].values()))

    def test_policy_revision_rejudges_without_new_event(self):
        self.settle()
        self.read.facts['owner_decision'] = 'revoke'
        self.cfg['policy_revision'] = 'policy-2'
        state = self.settle(4)
        self.assertTrue(all(v['classification'] == 'human' for v in state['queue'].values()))

    def seed_operation(self, state_name='uncertain'):
        self.settle(2)
        state = s.load_state(self.root)
        state['operations']['operation-1'] = dict(state=state_name, source=s.source_key(self.cfg['sources'][0]),
            verification_deadline=self.now-1, expected_episode='episode-1', expected_revision='revision-1')
        s.atomic_json(self.root/'state.json', state)

    def test_uncertain_action_reconciles_by_receipt_without_write(self):
        self.seed_operation()
        self.read.receipt = 'applied'
        self.tick()
        self.assertEqual(s.load_state(self.root)['operations']['operation-1']['state'], 'receipt_verified')
        self.assertIn('verify:operation-1', s.load_state(self.root)['outbox'])
        self.assertTrue(all(req['op'] in ('catalog','page','detail','receipt') for _,req in self.read.calls))

    def test_inflight_restart_notfound_stays_uncertain_overdue_wake(self):
        self.seed_operation('in_flight')
        result = self.tick()
        state = s.load_state(self.root)
        self.assertEqual(state['operations']['operation-1']['state'], 'uncertain')
        self.assertEqual(state['outbox']['verify:operation-1']['reason'], 'overdue_verification_no_renewal')
        self.assertTrue(result['wakes'])

    def test_receipt_wrong_identity_does_not_verify(self):
        self.seed_operation()
        read = self.read
        def wrong(source, req, timeout):
            reply = read(source, req, timeout)
            if req['op'] == 'receipt':
                reply.update(outcome='applied', operation_id='foreign')
            return reply
        s.tick(self.root, self.cfg, wrong, now=self.now+601)
        self.assertEqual(s.load_state(self.root)['operations']['operation-1']['state'], 'uncertain')

    def test_actual_execution_receipt_is_separate_from_release_receipt(self):
        self.seed_operation()
        self.tick()
        read = self.read
        def started(source, req, timeout):
            reply = read(source, req, timeout)
            if req['op'] == 'receipt':
                reply.update(outcome='applied', execution_state='started', execution_receipt='run-bound-receipt')
            return reply
        s.tick(self.root, self.cfg, started, now=self.now+601)
        state = s.load_state(self.root)
        self.assertEqual(state['operations']['operation-1']['execution_state'], 'started')
        self.assertEqual(state['outbox']['verify:operation-1']['state'], 'superseded')

    def test_operation_receipt_pagination_is_fair(self):
        self.seed_operation()
        state = s.load_state(self.root)
        for i in range(12):
            state['operations']['operation-'+str(i)] = copy.deepcopy(state['operations']['operation-1'])
        s.atomic_json(self.root/'state.json', state)
        before = len(self.read.calls)
        self.settle(4)
        ids = {req['operation_id'] for _,req in self.read.calls[before:] if req['op']=='receipt'}
        self.assertEqual(len(ids),12)

    def test_pagination_is_fair_with_hot_source(self):
        self.cfg = config(sources=4, pages=1)
        self.read.boards, self.read.count = 1, 100
        self.settle(24)
        pages = {(home, req.get('kind')) for home,req in self.read.calls if req['op']=='page'}
        self.assertEqual(len(pages), 8)

    def test_pressure_backoff_thirty_minutes_no_reads(self):
        result = self.tick(pressure=True)
        self.assertEqual(result['not_before'], self.now+1800)
        self.assertEqual(self.read.calls, [])
        self.assertEqual(s.tick(self.root,self.cfg,self.read,now=self.now+10)['result'],'backoff')
        self.assertEqual(self.read.calls, [])

    def test_repeated_timeout_backoff_caps_at_thirty_minutes(self):
        self.read.offline.add('home-0')
        for _ in range(5):
            self.now += 1801
            result = self.tick()
        self.assertEqual(result['not_before']-self.now, 1800)
        self.assertTrue(all(v['coverage']=='unknown' for v in s.load_state(self.root)['sources'].values()))

    def test_malformed_page_rolls_back_queue_and_cursor(self):
        read = self.read
        def malformed(source, req, timeout):
            p = read(source, req, timeout)
            if req['op']=='page' and req['kind']=='tasks':
                p['rows'] = [dict(task='valid', episode='e', revision='r'), {'task':'missing-episode'}]
            return p
        s.tick(self.root,self.cfg,malformed,now=self.now)
        self.assertFalse(s.load_state(self.root)['queue'])

    def test_foreign_source_fails_closed(self):
        read = self.read
        def foreign(source, req, timeout):
            p=read(source,req,timeout); p['home']='foreign'; return p
        result=s.tick(self.root,self.cfg,foreign,now=self.now)
        self.assertFalse(result['wakes'])
        self.assertFalse(s.load_state(self.root)['queue'])

    def test_stalled_cursor_fails_closed(self):
        read=self.read
        def stalled(source,req,timeout):
            p=read(source,req,timeout)
            if req['op']=='catalog': p.update(more=True,next=req['cursor'])
            return p
        s.tick(self.root,self.cfg,stalled,now=self.now)
        self.assertFalse(s.load_state(self.root)['queue'])

    def test_unchanged_tick_zero_external_writes_models_and_overhead(self):
        self.settle()
        for oid in s.load_state(self.root)['outbox']:
            s.acknowledge_wake(self.root,oid,receipt='ack-'+oid)
        before=len([1 for _,r in self.read.calls if r['op']=='detail'])
        result=self.tick()
        self.assertEqual(result['wakes'],[])
        self.assertEqual(result['external_writes'],0)
        self.assertEqual(result['model_calls'],0)
        self.assertEqual(before,len([1 for _,r in self.read.calls if r['op']=='detail']))
        self.assertLessEqual(result['wall_s'],30)
        self.assertLessEqual(result['cpu_s'],2)

    def test_maximum_five_decisions(self):
        self.read.count=50
        self.cfg.update(page_size=100,pages=2)
        result=self.tick()
        state=s.load_state(self.root)
        self.assertLessEqual(sum(v['phase']=='decided' for v in state['queue'].values()),5)
        self.assertEqual(s.MAX_RELEASES,2)
        self.assertEqual(result['external_writes'],0)

    def test_audit_is_bounded(self):
        state=dict(audit=[])
        for i in range(1000): s.audit(state,i,'test',str(i))
        self.assertEqual(len(state['audit']),128)

    def test_corrupt_state_never_reset(self):
        self.root.mkdir(mode=0o700)
        (self.root/'state.json').write_text('{')
        (self.root/'state.json').chmod(0o600)
        with self.assertRaises(ValueError): self.tick()
        self.assertEqual((self.root/'state.json').read_text(),'{')

    def test_symlink_state_root_refused(self):
        target=Path(self.tmp.name)/'target'; target.mkdir()
        self.root.symlink_to(target)
        with self.assertRaises(ValueError): self.tick()

    def test_private_config_permissions(self):
        p=Path(self.tmp.name)/'config.json'; p.write_text(json.dumps(self.cfg)); p.chmod(0o644)
        with self.assertRaises(ValueError): s.private_json(p)

    def test_config_cannot_raise_limits(self):
        self.cfg['pages']=10000
        with self.assertRaises(ValueError): self.tick()

    def subprocess_setup(self):
        fixture=Path(self.tmp.name)/'reader.json'; fixture.write_text(json.dumps(facts()))
        driver=Path(self.tmp.name)/'reader.py'
        driver.write_text('''import json,sys\nfrom pathlib import Path\nr=json.load(sys.stdin)\nf=json.loads(Path(sys.argv[1]).read_text())\np=dict(version=1,home='home-0',profile='default')\nif r['op']=='catalog': p.update(streams=[dict(board='board',kind='tasks')],next=1,more=False)\nelif r['op']=='page': p.update(board='board',kind='tasks',rows=[dict(task='task',episode='e',revision='r')],next=1,more=False)\nelif r['op']=='detail': p.update(board='board',task='task',episode='e',revision='r',facts=f)\nelse: raise SystemExit('forbidden external write')\nprint(json.dumps(p))\n''')
        cfg=copy.deepcopy(self.cfg); cfg['sources'][0]['argv']=[sys.executable,str(driver),str(fixture)]
        p=Path(self.tmp.name)/'config.json'; p.write_text(json.dumps(cfg)); p.chmod(0o600)
        env=dict(os.environ,HERMES_HOME=str(Path(self.tmp.name)/'isolated-home'),HOME=self.tmp.name)
        argv=[sys.executable,str(ROOT/'red_cards.py'),'supervise','--config',str(p),'--state-dir',str(self.root)]
        return argv,env,fixture

    def test_actual_subprocess_existing_monitor_and_exact_private_wake_route(self):
        argv,env,_=self.subprocess_setup()
        proc=subprocess.run(argv,env=env,capture_output=True,text=True,timeout=10)
        self.assertEqual(proc.returncode,0,proc.stderr)
        result=json.loads(proc.stdout)
        self.assertEqual(result['wakes'][0]['route'],self.cfg['route'])
        self.assertEqual(result['external_writes'],0)
        self.assertEqual(result['model_calls'],0)
        state=s.load_state(self.root)
        for oid in state['outbox']: s.acknowledge_wake(self.root,oid,receipt='native-fixture')
        p=subprocess.run(argv,env=env,capture_output=True,text=True,timeout=10)
        self.assertEqual(json.loads(p.stdout)['wakes'],[])
        self.assertFalse((Path(env['HERMES_HOME'])/'state.db').exists())

    def test_actual_subprocess_mixed_receipts_do_not_starve_new_candidate(self):
        argv,env,_ = self.subprocess_setup()
        self.root.mkdir(mode=0o700)
        state = s.load_state(self.root)
        for i in range(5):
            state['operations']['op-'+str(i)] = dict(state='uncertain',source=s.source_key(self.cfg['sources'][0]),verification_deadline=999999999999)
        s.atomic_json(self.root/'state.json',state)
        # Reader refuses receipt calls (subprocess error), which cannot consume
        # every candidate slot or authorize any resend, release or native write.
        proc = subprocess.run(argv,env=env,capture_output=True,text=True,timeout=10)
        self.assertEqual(proc.returncode,0,proc.stderr)
        state = s.load_state(self.root)
        self.assertTrue(state['queue'])
        self.assertTrue(all(v['phase']=='decided' for v in state['queue'].values()))
        self.assertTrue(all(v['state']=='uncertain' for v in state['operations'].values()))
        self.assertEqual(json.loads(proc.stdout)['external_writes'],0)

    def test_concurrent_collector_subprocess_nonblocking_lock(self):
        argv,env,_=self.subprocess_setup()
        with s.lock(self.root) as held:
            self.assertTrue(held)
            proc=subprocess.run(argv,env=env,capture_output=True,text=True,timeout=3)
            self.assertEqual(proc.returncode,0,proc.stderr)
            self.assertEqual(json.loads(proc.stdout)['result'],'locked')
        self.assertFalse((self.root/'state.json').exists())

    def test_actual_reader_timeout_is_bounded(self):
        driver=Path(self.tmp.name)/'slow.py'; driver.write_text('import time\ntime.sleep(30)\n')
        source=dict(home='h',profile='p',argv=[sys.executable,str(driver)])
        start=time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired): s.CommandReader()(source,{'version':1},0.05)
        self.assertLess(time.monotonic()-start,2)

    def test_actual_entrypoint_unavailable_does_not_succeed(self):
        argv,env,_=self.subprocess_setup()
        Path(argv[4]).chmod(0o644)
        proc=subprocess.run(argv,env=env,capture_output=True,text=True,timeout=10)
        self.assertEqual(proc.returncode,2)
        self.assertEqual(json.loads(proc.stdout)['result'],'unavailable')


# Each exclusion and required authority capability is separately collected by pytest/unittest.
def exclusion_test(hold):
    def test(self):
        self.assertEqual(s.classify(facts(holds=[hold]))[0],'human')
    return test
for _hold in sorted(s.HARD_HOLDS):
    setattr(Case,'test_exclusion_'+_hold,exclusion_test(_hold))


def authority_test(key):
    def test(self):
        f=facts(); f['authority'][key]=False
        self.assertEqual(s.classify(f)[0],'wait')
    return test
for _flag in ('supported','session_bound','not_revoked','fixed_ten','third_stop_guard','fleet_20_usd_reserved','pricing_known'):
    setattr(Case,'test_missing_authority_'+_flag,authority_test(_flag))


def classification_test(changes, expected):
    def test(self): self.assertEqual(s.classify(facts(**changes))[0],expected)
    return test
for _name,_changes,_expected in [
    ('dependency',dict(dependencies_met=False),'wait'),
    ('ci',dict(stop_kind='ci'),'wait'),
    ('scheduled',dict(status='scheduled'),'wait'),
    ('review_changes',dict(status='review',wake_met=True),'wait'),
    ('exact_wake',dict(status='scheduled',wake_met=True),'repair'),
    ('ready_unclaimed',dict(status='ready'),'repair'),
    ('stale_claim',dict(status='running',current_run='old-run'),'repair'),
    ('same_failure',dict(same_failure=True),'repair'),
    ('third_stop',dict(recurring_stops_24h=3),'human'),
    ('unknown_recurrence',dict(recurring_stops_24h=None),'wait'),
    ('owner_stop',dict(owner_decision='stop'),'human'),
    ('owner_abandon',dict(owner_decision='abandon'),'human'),
    ('owner_revoke',dict(owner_decision='revoke'),'human'),
    ('done',dict(status='done'),'wait'),
    ('archived',dict(status='archived'),'wait'),
    ('unknown_hold',dict(holds=['future_private_hold']),'wait'),
    ('incomplete',dict(complete=False),'wait'),
    ('no_continuation',dict(continuation=''),'repair'),
]: setattr(Case,'test_classification_'+_name,classification_test(_changes,_expected))


if __name__=='__main__': unittest.main()
