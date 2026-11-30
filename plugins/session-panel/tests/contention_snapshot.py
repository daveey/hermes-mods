"""Same disposable SQL fixture extended through scheduler/writer/authenticated ASGI.

Private raw receipts stay in the caller's evidence directory. No live services,
extra projection slots, lowered budgets or synthetic successful receipts.
"""
from contextlib import closing
from collections import Counter
import copy
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time


# Per-chat allowances for caller-declared analysis bounds (SOURCE_RECEIPTS.md
# "Declared analysis bounds"). Measured at 78 chats (40 shared cards), counted
# the way the analyzer counts (a dict item is a node with key and value
# children): 19.3M bounded nodes (2.1M in the largest single catch-up payload),
# 10.2M canonical audit nodes, 489 MB of receipt text and 26.8 MB catch-up
# lines. Allowances keep roughly 1.5x headroom; a population needing more is
# refused, never silently admitted.
PER_CHAT_NODES = 400_000
PER_CHAT_EVIDENCE_NODES = 200_000
PER_CHAT_INPUT_BYTES = 12 * 1024 * 1024


PRESENTATION_BASE = 1800000000.


def harness_clock(base=PRESENTATION_BASE, monotonic=time.monotonic):
    """Feed clock for the contention harness: a pinned epoch that advances in real time.

    Feed has ONE clock for presentation reads and for every scheduler deadline
    (source, role and projection retry_at/backoff). A constant clock keeps a
    pinned presentation epoch but silently disables every finite retry, so a
    capture interrupted at its deadline under contention was never retried and
    the window ended with the scope missing. Production uses time.time, which
    advances. Starting at a fixed base keeps the presentation epoch independent
    of the host's wall clock; advancing with monotonic time keeps retries real.
    """
    start = monotonic()
    return lambda: base + (monotonic() - start)


def analysis_bounds(chats):
    """Bounds for the measured population: the larger of default and per-chat need."""
    from test_source_analysis import A
    evidence = A.load_sibling('source_evidence.py')
    return dict(max_nodes=max(A.MAX_NODES, chats * PER_CHAT_NODES),
                max_input_bytes=max(A.MAX_INPUT_BYTES, chats * PER_CHAT_INPUT_BYTES),
                evidence_max_nodes=max(evidence.MAX_NODES, chats * PER_CHAT_EVIDENCE_NODES))


def run_contention(fixture, monkeypatch, root, *, chats, shared_cards=40, rounds=2):
    from hermes_cli import kanban_db, kanban_chat_links as links, plugin_events
    from hermes_state import SessionDB
    from fastapi import FastAPI
    from starlette.testclient import TestClient
    from hermes_cli.plugin_host_http_auth import with_hosted_admission
    from test_source_receipts import receipts, read_log
    from hermes_cli.kanban_db_connect import connect
    import subprocess
    import hashlib
    from test_source_analysis import A
    from test_source_coordinator_core import drain
    r, first_local, first_remote, ksa = fixture
    api = sys.modules[type(r).__module__]
    fm = r.snapshot_feed_helpers()
    path = r.boards()[0][1]
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv('HERMES_HUB_STATE', str(root / 'hub-state'))
    sessions = [f'S{i}' for i in range(chats)]
    # Replace the graph fixture's deliberately minimal session table with the
    # actual core schema. Every board/canonical reader stays production-shaped.
    r.release()
    state_path = r.state_db()
    with closing(sqlite3.connect(state_path)) as state, state:
        state.execute('DROP TABLE sessions')
    db = SessionDB(db_path=state_path)
    for sid in sessions:
        db.create_session(sid, source='desktop')
    db.close()
    local = connect(path)
    remote = connect(r.ksc.shadow_path('default'))
    local_ids, remote_ids = [first_local], [first_remote]
    for conn, ids, label, sid in ((local, local_ids, 'Local', 'S0'), (remote, remote_ids, 'Remote', 'elsewhere')):
        for n in range(1, shared_cards):
            ids.append(kanban_db.create_task(conn, title=f'{label} shared {n}', session_id=sid))
        conn.executemany("UPDATE tasks SET status='ready' WHERE id=?", [(tid,) for tid in ids])
    # Use actual memberships, not a reader-return stub.
    local.executemany('DELETE FROM kanban_notify_subs WHERE task_id=?', [(tid,) for tid in local_ids])
    local.executemany("INSERT INTO kanban_notify_subs(task_id,platform,chat_id,created_at) VALUES (?,'tui',?,1)",
        [(tid, sid) for tid in local_ids for sid in sessions[1:]])
    remote.executemany('UPDATE tasks SET created_on=? WHERE id=?', [('remote-test', tid) for tid in remote_ids])
    remote.executemany('INSERT OR IGNORE INTO task_chat_links(uid,task_id,chat_gateway,chat_profile,chat_session,kind,released,created_at) VALUES (?,?,?,?,?,?,0,1)',
        [(links.link_uid(tid,'local-test','default',sid,'shepherd'),tid,'local-test','default',sid,'shepherd') for tid in remote_ids for sid in sessions])
    local.commit(); remote.commit()
    # A full independent canonical reader/reducer control per chat. The Feed
    # clock starts at a pinned presentation epoch and advances in real time, so
    # Feed's scheduler retries (which read the same clock) stay real; the
    # admission/receipt clocks are monotonic and real independently.
    clock = harness_clock()
    control = fm.Feed(r, emit=lambda _: None, clock=clock)
    bases = {sid: dict(session=sid, lineage=[sid], requests=[], outcome_json=None,
        rentals=[], processes=[], subagents=[], input_errors=[], gateway='local-test', profile='default') for sid in sessions}
    def controls():
        # Held as one JSON text, not a live object graph: harness-owned state
        # must not inflate the cyclic collector's heap under measurement.
        with r.batch(sessions):
            result = {sid: control.compute(sid, base=bases[sid])['model'] for sid in sessions}
        r.release()
        return json.dumps(result)
    initial_controls = controls()
    emitted = Counter()
    # Production broadcast fans out and retains nothing; count, never retain.
    monkeypatch.setattr(plugin_events, 'broadcast_plugin_event', lambda *args: emitted.update(['events']))
    f = fm.Feed(r, emit=api._emit, clock=clock)
    mods = Path(__file__).resolve().parents[3]
    import hermes_state
    core = Path(hermes_state.__file__).resolve().parent
    def sha(directory):
        return subprocess.check_output(['git','-C',str(directory),'rev-parse','HEAD'],text=True).strip()
    provenance = dict(boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),pid=os.getpid(),
        process_birth_ticks=int(Path('/proc/self/stat').read_text().rsplit(')',1)[1].split()[19]),
        runtime_sha=sha(core),core_sha=sha(core),mods_sha=sha(mods),
        api_generation=type(r).__module__,serving_gateway='local-test',profile='default',
        source_diff_sha256=hashlib.sha256(subprocess.check_output(['git','-C',str(mods),'diff','HEAD'])).hexdigest())
    log = receipts().ReceiptLog(root / 'receipts.jsonl', identity=provenance,
        queue_bytes=256*1024*1024, max_record_bytes=32*1024*1024, segment_bytes=256*1024*1024)
    f.install_receipts(log)  # BEFORE even the first cold admission
    f.watch(sessions)
    lane = f.compose_board_sources(lambda: r, gateway='local-test', profile='default')
    phases, expectations_by_endpoint, errors, contender_calls = [], {}, [], Counter()
    monkeypatch.setattr(sys.modules[api._FEED_KEY], 'PROCESS_FEED', f)
    monkeypatch.setattr(api, '_request_profile', lambda: api.LAUNCH_PROFILE)
    app = FastAPI(); app.state.auth_required = True; app.include_router(api.router)
    def model_stored_since(start):
        # Stream only model_stored lines (compact, key-sorted JSONL) instead
        # of decoding the whole multi-hundred-MB log into the measured heap.
        paths = [log.path] + sorted(log.path.parent.glob(log.path.name + '.*'))
        for p in paths:
            if not p.is_file():
                continue
            with p.open(encoding='utf-8') as stream:
                for line in stream:
                    if '"event":"model_stored"' not in line:
                        continue
                    event = json.loads(line)
                    if event['event'] == 'model_stored' and event['monotonic_ns'] >= start:
                        yield event
    def versions():
        # Exact store version per producer, read under the store's own lock.
        out = {}
        for source in list(lane.store._versions):
            v = lane.store.version(source)
            out[source.producer] = (v.source_generation, v.source_revision)
        return out
    def idle(role, timeout=10):
        worker = lane.acquiring.get(role)
        if worker is not None:
            worker.join(timeout)
            assert not worker.is_alive(), f'{role} acquisition still in flight before a write cut'
    def record_expectations(models_text, start, *, before=None, cuts=None):
        # Expectations are per admitted endpoint, not per phase: an admission
        # served mid-phase (for example new local plus old remote) is checked
        # against the control at exactly the versions it covers. A source
        # version above that source's write cut was captured after the write
        # (the lane is idle at the cut), so it reflects the post-write control.
        assert log.flush()
        after = json.loads(models_text)
        prior = json.loads(before) if before is not None else None
        def model_for(adm, producer):
            if prior is None or cuts is None or producer not in cuts:
                return after
            for key, version in adm['required_versions']['entries']:
                if key['producer'] == producer:
                    return after if (version['source_generation'], version['source_revision']) > cuts[producer] else prior
            return after  # missing scope: the post-write control is still owed
        for event in model_stored_since(start):
            for pub in [event['publication']]:
                adm = pub['admission']; sid = pub['session']
                key = json.dumps([event['window_id'],adm['id'],adm['chat']],sort_keys=True)
                expected = []
                for ids, producer in ((local_ids, 'local'), (remote_ids, 'hub-links')):
                    for section, model_rows in model_for(adm, producer)[sid]['sections'].items():
                        for row in model_rows:
                            if row['id'] not in ids:
                                continue
                            expected.append(dict(owner={k:row[k] for k in ('id','key','gateway','profile','board')},
                                section=section,title=row['title'],status={'detail':row['detail']},actions=copy.deepcopy(row['actions'])))
                assert expected
                expectations_by_endpoint[key] = json.dumps(dict(window_id=event['window_id'],admission=adm,rows=expected))
    release, entered, finished = threading.Event(), threading.Event(), threading.Event()
    original_external = r.external_capture
    held = [False]
    def capture(*a, **kw):
        if held[0]:
            entered.set()
            if not release.wait(90):
                raise TimeoutError('bounded held external fixture')
        return original_external(*a, **kw)
    monkeypatch.setattr(r, 'external_capture', capture)
    started_cpu, started_wall = time.process_time_ns(), time.monotonic_ns()
    try:
        with TestClient(with_hosted_admission(app, True)) as client:
            def catchup():
                response = client.post('/changes', json={'sessions':sessions})
                assert response.status_code == 200
                assert set(response.json()['bundles']) == set(sessions)
            # Cold snapshot and materialization cost retained in this same trace.
            began = time.monotonic_ns()
            f.changes(sessions); drain(lane); catchup()
            phases.append(dict(name='cold',start_ns=began,end_ns=time.monotonic_ns()))
            record_expectations(initial_controls, began)
            phase_controls = initial_controls
            for n in range(rounds):
                # Deterministic simultaneous writer contenders: no sleep-based
                # timing claim. Canonical, age, heartbeat and full all execute.
                ready, go = threading.Event(), threading.Event()
                def contend():
                    try:
                        ready.set(); assert go.wait(30)
                        for name, operation in (
                            ('canonical', f.refresh_decisions), ('age', lambda: f._publish({}, age_only=True)),
                            ('heartbeat', f.beat), ('full', lambda: f._publish(f._compute_all(sessions)))):
                            operation(); contender_calls[name] += 1
                    except BaseException as e:
                        errors.append(repr(e))
                    finally:
                        r.release(); finished.set()
                thread = threading.Thread(target=contend, name='fixture-writer-contenders')
                thread.start(); assert ready.wait(5)
                began = time.monotonic_ns()
                idle('local'); idle('external')
                cuts = versions()
                local.execute('UPDATE tasks SET title=? WHERE id=?',(f'Local burst {n}',first_local)); local.commit()
                remote.execute('UPDATE tasks SET title=? WHERE id=?',(f'Remote burst {n}',first_remote)); remote.commit()
                go.set(); drain(lane); catchup(); thread.join(90)
                assert not thread.is_alive() and not errors, errors
                phases.append(dict(name=f'burst-{n}',start_ns=began,end_ns=time.monotonic_ns()))
                final = controls()
                record_expectations(final, began, before=phase_controls, cuts=cuts)
                phase_controls = final
            # Start actual strict external capture first, THEN commit NEW local
            # writes. The external role must not own writer/projection capacity.
            held[0] = True
            idle('local'); idle('external')
            cuts = {'hub-links': versions()['hub-links']}
            remote.execute('UPDATE tasks SET title=? WHERE id=?',('Remote held final',first_remote)); remote.commit()
            lane.step(); assert entered.wait(10)
            began = time.monotonic_ns()
            idle('local')
            cuts['local'] = versions()['local']
            local.execute('UPDATE tasks SET title=? WHERE id=?',('Local during held external',first_local)); local.commit()
            lane.step()
            deadline = time.monotonic()+30
            while time.monotonic()<deadline:
                lane.step()
                if all(any(row['id']==first_local and row['title']=='Local during held external'
                    for row in f.bundles[sid]['bundle']['tasks']) for sid in sessions):
                    break
                lane.service_wake.wait(.01); lane.service_wake.clear()
            assert not release.is_set()
            assert all(any(row['id']==first_local and row['title']=='Local during held external'
                for row in f.bundles[sid]['bundle']['tasks']) for sid in sessions), 'local publication stalled behind strict capture'
            phases.append(dict(name='new-local-while-external-held',start_ns=began,end_ns=time.monotonic_ns()))
            # Inspect independent local+last-known remote semantics at this cut.
            # Release/drain before final canonical controls to avoid claiming
            # absence while a source is deliberately unobserved.
            release.set(); held[0]=False; drain(lane); catchup()
            record_expectations(controls(), began, before=phase_controls, cuts=cuts)
    finally:
        release.set(); held[0]=False
        f.stopped.set(); lane.close(); r.release()
        local.close(); remote.close(); control.stopped.set()
        assert log.close()
    rows=read_log(log.path)
    manifest=dict(schema='panel-semantic-expectations/1',cases=[json.loads(case) for case in expectations_by_endpoint.values()])
    # Independent expectations are retained even when the analysis refuses input.
    (root/'expectations.json').write_text(json.dumps(manifest,indent=2))
    report=A.analyze_records(rows,receipts=receipts(),expectations=manifest,**analysis_bounds(chats))
    result=dict(schema='board-snapshot-contention/1',chats=chats,shared_cards=shared_cards,
        phases=phases,contender_calls=dict(contender_calls),broadcast_events=emitted['events'],analysis=report,
        process_cpu_ns=time.process_time_ns()-started_cpu,wall_ns=time.monotonic_ns()-started_wall,
        errors=errors,unactivated=True)
    (root/'report.json').write_text(json.dumps(result,indent=2))
    return result
