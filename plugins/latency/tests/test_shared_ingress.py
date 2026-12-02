"""Shared counter-domain replay claims across HTTP/journal and copied run homes."""
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from test_otlp_export import ExporterBase
from test_otlp_claims import rows


class SharedIngress(ExporterBase):
    def test_http_journal_overlap_and_copied_crosshome_journals(self):
        pkg = self.exporter.__package__
        store_mod = importlib.import_module(pkg + '.store')
        spans = importlib.import_module(pkg + '.spans')
        collectors = importlib.import_module(pkg + '.collectors')
        registry = importlib.import_module(pkg + '.registry')
        shared = self.root / 'host-counter.sqlite'
        wire = self.span()
        row = spans.validate_span(wire)
        journal = self.root / 'copy.jsonl'
        journal.write_text(json.dumps(row) + '\n')
        definitions = registry.registry(self.root)
        with patch.object(self.exporter, 'configured_state_file', return_value=str(shared)):
            primary = store_mod.open_store(self.root)
            with ThreadPoolExecutor(max_workers=2) as pool:
                http = pool.submit(self.client.post, '/v1/spans', json={'spans': [wire]})
                scan = pool.submit(collectors.collect_journals, [journal], primary, definitions, time.time())
                self.assertEqual(http.result().status_code, 200)
                scan.result()
            # A copied seed/journal in each run is reachable input, not a new event.
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda i: collectors.collect_journals([journal],
                    store_mod.Store(self.root / f'run{i}' / 'ledger.sqlite'), definitions, time.time()), range(4)))
        state = store_mod.Store(shared).meta_get('otlp.histogram.v3')
        self.assertEqual(sum(r['count'] for r in state['rows'].values()), 1)

    def test_concurrent_processes_share_sample_and_turn_replay_identity(self):
        shared = self.root / 'process-counter.sqlite'
        batch = rows()
        span = dict(id='same-sample', metric='ui.session_switch', start=time.time()-2,
                    dur_ms=100, host='fixture', gateway='fixture')
        fixture = self.root / 'input.json'
        fixture.write_text(json.dumps([span, batch]))
        source = Path(self.exporter.__file__).parent
        script = '''import importlib.util, importlib, json, pathlib, sys, time
from unittest.mock import patch
spec=importlib.util.spec_from_file_location('fixture_latency', pathlib.Path(sys.argv[1])/'__init__.py',submodule_search_locations=[sys.argv[1]])
pkg=importlib.util.module_from_spec(spec); sys.modules[spec.name]=pkg; spec.loader.exec_module(pkg)
e=importlib.import_module(spec.name+'.exporter'); s=importlib.import_module(spec.name+'.store')
span,batch=json.loads(pathlib.Path(sys.argv[4]).read_text()); local=s.Store(sys.argv[3])
with patch.object(e,'_target',return_value=('http://collector/v1/traces','')), patch.object(e,'configured_state_file',return_value=sys.argv[2]), patch.object(e,'_submit',return_value=True):
 e.ingest(local,[span]); e.ingest_turns(local,batch,time.time())
'''
        procs = [subprocess.Popen([sys.executable, '-c', script, str(source), str(shared),
                   str(self.root / f'p{i}' / 'ledger.sqlite'), str(fixture)], stdout=subprocess.PIPE, stderr=subprocess.PIPE) for i in range(4)]
        for proc in procs:
            stdout, stderr = proc.communicate(timeout=20)
            self.assertEqual(proc.returncode, 0, stderr.decode())
        store_mod = importlib.import_module(self.exporter.__package__ + '.store')
        state = store_mod.Store(shared).meta_get('otlp.histogram.v3')
        self.assertEqual(sum(r['count'] for r in state['rows'].values()), 5)
        self.assertEqual(len(state['rows']), 5)
