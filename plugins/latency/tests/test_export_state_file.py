"""A configured host-wide DB survives ephemeral run/profile homes."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_histogram_state import exporter, store_module, histogram


class SharedState(unittest.TestCase):
    def test_shared_export_claim_retention_does_not_prune_ledger_ids(self):
        now = __import__('time').time()
        with tempfile.TemporaryDirectory() as root:
            store = store_module.Store(Path(root) / 'host.sqlite')
            with store._connection() as db:
                db.execute('INSERT INTO identities VALUES (?,?)', ('otlp.sample:expired', now - 91 * 86400))
                db.execute('INSERT INTO identities VALUES (?,?)', ('ordinary', now - 91 * 86400))
            store.claim_export_samples([])
            with store._connection() as db:
                self.assertEqual(db.execute('SELECT id FROM identities ORDER BY id').fetchall(), [('ordinary',)])

    def test_two_run_homes_share_origin_counters_and_idle_repair(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            shared = str(root / 'host' / 'export.sqlite')
            with patch.object(exporter, '_target', return_value=('http://collector/v1/traces', '')), \
                 patch.object(exporter, 'configured_state_file', return_value=shared), \
                 patch.object(exporter, '_submit', return_value=True) as submit:
                for run in range(4):
                    local = store_module.Store(root / str(run) / 'ledger.sqlite')
                    self.assertTrue(exporter.export_metrics(stage_observations=[('send_hub', 'stable', 1)], store=local))
                    self.assertIsNone(local.meta_get(histogram.METADATA_NAME))
                # A long-lived collector in a different home repairs the same stream.
                self.assertTrue(exporter.export_metrics(store=store_module.Store(root / 'idle.sqlite')))
            snapshots = [json.loads(c.args[1])['resourceMetrics'][0] for c in submit.call_args_list]
            self.assertEqual(len({json.dumps(s['resource']) for s in snapshots}), 1)
            counts = [s['scopeMetrics'][0]['metrics'][0]['exponentialHistogram']['dataPoints'][0]['count'] for s in snapshots]
            self.assertEqual(counts, ['1', '2', '3', '4', '4'])
            self.assertEqual(store_module.Store(shared).meta_get(histogram.METADATA_NAME)['physical'], histogram.ROW_COST)

    def test_invalid_state_setting_is_fail_closed(self):
        with tempfile.TemporaryDirectory() as root:
            store = store_module.Store(Path(root) / 'ledger.sqlite')
            with patch.object(exporter, '_target', return_value=('http://collector/v1/traces', '')), \
                 patch.object(exporter, 'configured_state_file', return_value=None), \
                 patch.object(exporter, '_submit') as submit:
                self.assertFalse(exporter.export_metrics(stage_observations=[('s', 'h', 1)], store=store))
                submit.assert_not_called()
            self.assertIsNone(store.meta_get(histogram.METADATA_NAME))
