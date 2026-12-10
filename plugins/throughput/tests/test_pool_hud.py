"""HUD spend is canonical pool telemetry; session/worker rows only carry activity."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from throughput_under_test import series

END = 1_800_000_000


class ActivityStore:
    """Poison legacy spend while retaining independent session occupancy/activity."""
    def __init__(self, rows=None, error=None):
        self.rows = rows or {}
        self.error = error
        self.calls = []

    def pool_minutes(self, since, until):
        self.calls.append((since, until))
        if self.error:
            raise self.error
        return self.rows

    def model_minutes(self, *args):
        pytest.fail('legacy session model reader is not a spend source')

    def reporters(self, now):
        return {('hub', 'sess_in'), ('hub', 'tokens_io'), ('scraper', 'tokens_io')}

    def bucketed_sampled(self, since, until, bucket_s):
        n = (until - since) // bucket_s
        return ({('hub', 'sess_in'): [2] * n, ('hub', 'tokens_io'): [999999] * n},
                {('hub', 'sess_in'): [1] * n, ('hub', 'tokens_io'): [1] * n})

    def bucketed(self, since, until, bucket_s):
        return self.bucketed_sampled(since, until, bucket_s)[0]


def build(st, by='gateway', range_key='1h'):
    return series.build(st, {'done': [(END - 30, 'worker-1')]}, ['hub', 'worker-1'],
                        'hub', range_key, now=END + 30, by=by)


def test_fleet_pool_only_no_scraper_gateway_mapping():
    st = ActivityStore({('provider-a', 'resolved-model', 'io'): {END - 120: 600, END - 60: 0},
                        ('provider-b', 'resolved-model', 'io'): {END - 120: 1200},
                        ('provider-a', 'resolved-model', 'cache'): {END - 120: 9000}})
    p = build(st)
    assert st.calls == [(END - 3600, END)]
    assert p['token_source'] == 'hermes_llm_pool_tokens_total'
    assert p['token_scope'] == 'fleet'
    assert p['token_groups'] == ['pool']
    assert 'pool' not in p['gateways'] and 'scraper' not in p['gateways']
    assert p['series']['tokens_io'] == {'pool': [None] * 58 + [1800, 0]}
    assert p['sampled']['tokens_io']['pool'][-2:] == [1, 1]
    assert p['recent']['tokens_io']['pool'][-2:] == [1800, 0]
    assert p['series']['tokens_cache']['pool'][-2:] == [9000, None]
    assert p['series']['sess_in']['hub'] == [2] * 60
    assert p['recent']['cards_out']['worker-1'][-1] == 1


@pytest.mark.parametrize('error', [None, OSError('offline'), ValueError('bad response')])
def test_missing_pool_is_unknown_without_legacy_fallback(error):
    p = build(ActivityStore(error=error))
    assert p['token_groups'] == []
    assert p['series']['tokens_io'] == p['recent']['tokens_io'] == {}
    assert p['series']['sess_in']['hub'][-1] == 2
    assert build(ActivityStore(error=error), by='model')['models'] == []


def test_observed_zero_is_not_missing_and_no_invented_unreported():
    p = build(ActivityStore({('provider-a', 'zero-model', 'io'): {END - 60: 0}}), by='model')
    assert p['models'] == ['zero-model']
    assert p['series']['tokens_io']['zero-model'][-2:] == [None, 0]
    assert p['sampled']['tokens_io']['zero-model'][-2:] == [0, 1]
    assert p['series']['tokens_cache']['zero-model'] == [None] * 60


def test_model_top_other_wire_unknown_and_union_coverage():
    rows = {(f'provider-{i % 2}', f'm{i}', 'io'): {END - 60: i + 1} for i in range(10)}
    rows[('provider-c', 'm9', 'io')] = {END - 60: 5}
    rows[('provider-a', 'other', 'io')] = {END - 60: 50}
    rows[('provider-a', 'unknown', 'cache')] = {END - 60: 100}
    p = build(ActivityStore(rows), by='model')
    assert p['models'] == ['unknown', 'm9', 'm8', 'm7', 'm6', 'm5', 'm4', 'm3', 'other']
    assert p['series']['tokens_io']['other'][-1] == 56
    assert p['series']['tokens_cache']['unknown'][-1] == 100
    assert p['series']['tokens_io']['unknown'][-1] is None
    assert p['sampled']['tokens_io']['unknown'][-1] == 0
    assert all(p['sampled']['tokens_io'][m][-1] == 1 for m in p['models'] if m != 'unknown')
    assert sum(p['series']['tokens_io'][m][-1] or 0 for m in p['models']) == 110


def test_disjoint_model_samples_do_not_invent_zero_coverage():
    rows = {('provider-a', 'a', 'io'): {END - 120: 120},
            ('provider-b', 'b', 'io'): {END - 60: 600}}
    p = build(ActivityStore(rows), by='model')
    assert p['series']['tokens_io']['a'][-2:] == [120, None]
    assert p['series']['tokens_io']['b'][-2:] == [None, 600]
    assert p['sampled']['tokens_io']['a'][-2:] == [1, 0]
    assert p['sampled']['tokens']['b'][-2:] == [0, 1]
    assert p['recent']['tokens_io']['a'][-2:] == [120, None]
    fleet = build(ActivityStore(rows))
    assert fleet['series']['tokens_io']['pool'][-2:] == [120, 600]
    assert fleet['sampled']['tokens_io']['pool'][-2:] == [1, 1]


def test_hourly_pool_coverage_is_union_not_provider_minutes():
    st = ActivityStore({('provider-a', 'm', 'io'): {END - 120: 600, END - 60: 0},
                        ('provider-b', 'm', 'io'): {END - 120: 1200}})
    p = build(st, range_key='7d')
    assert p['series']['tokens_io']['pool'][-1] == 1800
    assert p['sampled']['tokens_io']['pool'][-1] == 2
    assert p['series']['tokens_io']['pool'][-2] is None


def test_cache_coverage_is_union_of_disjoint_io_and_cache_minutes():
    p = build(ActivityStore({('provider-a', 'm', 'io'): {END - 120: 600},
                             ('provider-b', 'm', 'cache'): {END - 60: 900}}), range_key='7d')
    assert p['sampled']['tokens_io']['pool'][-1] == 1
    assert p['sampled']['tokens_cache']['pool'][-1] == 1
    assert p['sampled']['tokens']['pool'][-1] == 2


def test_model_recent_is_canonical_and_reserved_rows_are_not_ranked():
    p = build(ActivityStore({('provider-a', 'unreported', 'io'): {END - 60: 6000},
                             ('provider-b', 'actual-model', 'io'): {END - 60: 10}}), by='model')
    assert p['models'] == ['actual-model', 'unreported']
    assert p['recent']['tokens_io']['actual-model'][-1] == 10
    assert p['recent']['tokens_io']['unreported'][-1] == 6000


def test_desktop_consumes_pool_without_gateway_attribution():
    """Execute real Desktop pure readers against a real backend payload (no React dependencies needed)."""
    node = shutil.which('node')
    if not node:
        pytest.skip('node unavailable')
    desktop = Path(__file__).resolve().parents[3] / 'desktop-plugins/throughput'
    # Follow the same real sibling-module graph and specifier rewrites as sdk-mock.mjs,
    # starting at the pure readers so this backend suite does not require React/npm.
    graph_reader = desktop / 'tests/module-graph.mjs'
    reader_entry = desktop / 'efficiency.js'
    series_entry = desktop / 'series.js'
    payload = build(ActivityStore({('provider-a', 'm', 'io'): {END - 60: 600},
                                   ('provider-a', 'm', 'cache'): {END - 60: 900}}))
    hourly = build(ActivityStore({('provider-a', 'm', 'io'): {END - 120: 600},
                                  ('provider-b', 'm', 'cache'): {END - 60: 900}}), range_key='7d')
    cache_only = build(ActivityStore({('provider-a', 'cache-only', 'cache'): {END - 60: 900}}), by='model')
    disjoint_rows = {('provider-a', 'a', 'io'): {END - 120: 120},
                     ('provider-b', 'b', 'io'): {END - 60: 600},
                     ('provider-b', 'b', 'cache'): {END - 180: 180}}
    disjoint = build(ActivityStore(disjoint_rows), by='model', range_key='7d')
    disjoint_fleet = build(ActivityStore(disjoint_rows), range_key='7d')
    script = f"""
import assert from 'node:assert/strict';
import {{ fileURLToPath }} from 'node:url';
import {{ readModuleGraph }} from {json.dumps(graph_reader.as_uri())};
const urls = new Map();
for (const module of (await readModuleGraph(new URL({json.dumps(reader_entry.as_uri())}))).values()) {{
  let source = module.source;
  for (const dependency of [...module.imports].sort((a, b) => b.start - a.start)) {{
    assert.ok(dependency.file, 'pure readers must not depend on React or the SDK');
    const url = urls.get(dependency.file);
    assert.ok(url, `missing dependency ${{dependency.specifier}}`);
    source = source.slice(0, dependency.start) + JSON.stringify(url) + source.slice(dependency.end);
  }}
  urls.set(module.file, `data:text/javascript;base64,${{Buffer.from(source).toString('base64')}}`);
}}
const P = {{
  ...await import(urls.get(fileURLToPath({json.dumps(series_entry.as_uri())}))),
  ...await import(urls.get(fileURLToPath({json.dumps(reader_entry.as_uri())})))
}};
const p = {json.dumps(payload)};
const v = {{ unit: 'm', range: '1h', cache: false }};
assert.equal(P.chipNumbers(p, v).tok, 600);
assert.deepEqual(P.chipNumbers(p, v).tokUnknown, []);
assert.equal(P.chipNumbers(p, {{...v, cache: true}}).tok, 1500);
assert.equal(P.layers(p, 'tokens', p.gateways, v).total.at(-1), 600);
assert.equal(P.rateNow(p, 'tokens', ['hub'], v), null);
assert.equal(P.rateNow(p, 'tokens', [], v), null);
assert.equal(P.rateNow(p, 'tokens', ['pool'], v), 600);
assert.equal(P.computeHistoricEfficiency(p, null, p.gateways, v).tokIo.at(-1), 600);
assert.equal(P.computeHistoricEfficiency(p, null, ['hub'], v).tokIo.at(-1), null);
assert.ok(P.computeGatewayBreakdown(p, null, v).every(r => r.tokens == null));
const hourly = {json.dumps(hourly)};
assert.equal(P.layers(hourly, 'tokens', hourly.gateways, {{...v, cache: true}}).total.at(-1), 750);
const model = {json.dumps(cache_only)};
assert.equal(P.computeModelBreakdown(model, v)[0].tokens, null);
assert.equal(P.computeModelBreakdown(model, v)[0].avgRate, null);
assert.equal(P.computeModelBreakdown(model, {{...v, cache: true}})[0].tokens, 900);
assert.equal(P.layers(model, 'tokens', model.models, {{...v, cache: true}}).total.at(-1), 900);
const disjoint = {json.dumps(disjoint)};
const disjointFleet = {json.dumps(disjoint_fleet)};
for (const cache of [false, true]) {{
  const view = {{...v, range: '7d', cache}};
  const stack = P.layers(disjoint, 'tokens', disjoint.models, view);
  const fleetStack = P.layers(disjointFleet, 'tokens', disjointFleet.gateways, view);
  assert.equal(stack.total.at(-1), cache ? 300 : 360);
  assert.deepEqual(stack.total, fleetStack.total);
  assert.equal(stack.total.at(-1), P.rateNow(disjoint, 'tokens', disjoint.models, view));
  assert.equal(P.computeWindowScorecard(disjoint, null, disjoint.models, view).peakTokRate, stack.total.at(-1));
  assert.equal(stack.layers.find(l => l.g === 'a').v.at(-1), cache ? 40 : 60);
  assert.equal(stack.layers.find(l => l.g === 'a').v.at(-2), null);
}}
assert.equal(disjoint.sampled.tokens_io.a.at(-1), 1);
assert.equal(disjoint.sampled.tokens_io.b.at(-1), 1);
p.recent.tokens_io.pool = p.recent.tokens_io.pool.map(x => x == null ? null : 0);
assert.equal(P.chipNumbers(p, v).tok, 0);
assert.equal(P.fmtTok(P.chipNumbers(p, v)), '0');
p.token_groups = []; p.series.tokens_io = {{}}; p.series.tokens_cache = {{}};
p.recent.tokens_io = {{}}; p.recent.tokens_cache = {{}};
assert.equal(P.chipNumbers(p, v).tok, null);
"""
    result = subprocess.run([node, '--input-type=module', '-e', script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
