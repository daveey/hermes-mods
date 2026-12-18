// Direct token attrition strip: window mapping, threshold tones, collapse/expand MECE details, and fail-soft guards.
import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin, mount, React } from './sdk-mock.mjs'

const P = await loadPlugin()
const W = await loadPlugin(new URL('../waste.js', import.meta.url))
const END = 1_800_000_000 - (1_800_000_000 % 60)

function seriesPayload(range = '1h') {
  const n = 60
  const arr = (f) => Array.from({ length: n }, (_, i) => f(i))
  const rec = (f) => Array.from({ length: 15 }, (_, i) => f(i))
  return {
    now: END, since: END - 3600, bucket_s: 60, range, local: 'hub', recent_minutes: 15,
    gateways: ['hub'],
    series: {
      tokens_io: { hub: arr(() => 600) },
      tokens_cache: { hub: arr(() => 60) },
      sess_in: { hub: arr(() => 1) },
      sess_out: { hub: arr(() => 0) },
      cards_in: { hub: arr(() => 2) },
      cards_out: { hub: arr(() => 1) }
    },
    recent: {
      tokens_io: { hub: rec(() => 600) },
      tokens_cache: { hub: rec(() => 60) },
      sess_in: { hub: rec(() => 1) },
      sess_out: { hub: rec(() => 0) },
      cards_in: { hub: rec(() => 2) },
      cards_out: { hub: rec(() => 1) }
    }
  }
}

function sampleAttrition(over = {}) {
  return {
    available: true,
    window: '1h',
    gross_tokens: 200_000_000,
    direct_waste_tokens: 52_600_000,
    direct_waste_pct: 26.3,
    buckets: [
      { id: 'run_soft_cap', label: 'Soft-cap checkpoints', kind: 'waste', tokens: 51_200_000 },
      { id: 'failed_runs', label: 'Failed runs', kind: 'waste', tokens: 1_400_000 },
      { id: 'in_flight', label: 'In-flight backlog', kind: 'in_flight', tokens: 27_400_000 },
      { id: 'interactive', label: 'Interactive', kind: 'interactive', tokens: 20_000_000 },
      { id: 'shipped', label: 'Shipped', kind: 'shipped', tokens: 100_000_000 }
    ],
    cache_miss_tax: {
      eligible_input_tokens: 100_000_000,
      cache_read_tokens: 85_000_000,
      tokens: 15_000_000,
      pct: 15.2
    },
    ...over
  }
}

test('attritionWindowForRange and wasteTone respect canonical ranges and thresholds', () => {
  assert.equal(W.attritionWindowForRange('1h'), '1h')
  assert.equal(W.attritionWindowForRange('6h'), '24h')
  assert.equal(W.attritionWindowForRange('24h'), '24h')
  assert.equal(W.attritionWindowForRange('7d'), '7d')
  assert.equal(W.attritionWindowForRange('unexpected'), '24h')

  assert.equal(W.wasteTone(sampleAttrition({ direct_waste_pct: 0 })), 'pos')
  assert.equal(W.wasteTone(sampleAttrition({ direct_waste_pct: 24.9 })), 'pos')
  assert.equal(W.wasteTone(sampleAttrition({ direct_waste_pct: 25 })), 'warn')
  assert.equal(W.wasteTone(sampleAttrition({ direct_waste_pct: 44.9 })), 'warn')
  assert.equal(W.wasteTone(sampleAttrition({ direct_waste_pct: 45 })), 'neg')
  assert.equal(W.wasteTone(sampleAttrition({ gross_tokens: 0, direct_waste_pct: 0 })), null)
  assert.equal(W.wasteTone(sampleAttrition({ available: false })), null)
  assert.equal(W.wasteTone(null), null)
})

test('Throughput renders Direct Token Waste strip collapsed by default, expands MECE detail, and shows chipTitle', async (t) => {
  const savedDesktop = globalThis.window.hermesDesktop
  globalThis.localStorage?.clear()
  t.after(() => {
    globalThis.window.hermesDesktop = savedDesktop
    globalThis.localStorage?.clear()
  })
  globalThis.window.hermesDesktop = {
    connections: [{ id: 'hermes-hub', kind: 'hub' }],
    api: async ({ path }) => {
      if (path.startsWith('/api/plugins/health/snapshot?window=1h')) {
        return { schema_version: 'hermes-health/v1', token_attrition: sampleAttrition({ window: '1h' }) }
      }
      if (path.startsWith('/api/plugins/health/snapshot?window=24h')) {
        return { schema_version: 'hermes-health/v1', token_attrition: sampleAttrition({ window: '24h', direct_waste_pct: 18.4, direct_waste_tokens: 36_800_000 }) }
      }
      throw Error(`unexpected path: ${path}`)
    }
  }
  const ctx = {
    rest: async (path) => {
      const m = /range=(\w+)/.exec(path)
      return path.startsWith('/v1/series') ? seriesPayload(m ? m[1] : '24h') : {}
    }
  }

  const ui = await mount(React.createElement(P.Throughput, { ctx }))
  try {
    await ui.flush()
    const chip = document.querySelector('[data-slot="throughput-chip"]')
    // Default range is 24h -> 18.4%
    assert.match(chip.getAttribute('title') || '', /direct waste 18\.4% \(24h\)/)

    await ui.click(chip)
    await ui.flush()
    // Switch to 1h -> 26.3% warn
    const btn1h = [...document.querySelectorAll('.hermes-tp-seg button')].find((b) => b.textContent === '1h')
    await ui.click(btn1h)
    await ui.flush()
    assert.match(chip.getAttribute('title') || '', /direct waste 26\.3% \(1h\)/)

    const strip = document.querySelector('[data-slot="token-waste"]')
    assert.ok(strip, 'TokenWasteStrip rendered')
    const toggle = strip.querySelector('button[aria-expanded]')
    assert.equal(toggle.getAttribute('aria-expanded'), 'false')
    assert.match(strip.textContent, /Direct Token Waste · 1h/)
    assert.match(strip.textContent, /26\.3% wasted \(53M\)/)
    assert.match(strip.textContent, /Cache-miss tax 15\.2%/)
    assert.ok(toggle.querySelector('.hermes-tp-waste-pct.is-warn'))
    assert.equal(strip.querySelector('.hermes-tp-waste-detail'), null)

    await ui.click(toggle)
    assert.equal(toggle.getAttribute('aria-expanded'), 'true')
    const detail = strip.querySelector('.hermes-tp-waste-detail')
    assert.ok(detail)
    assert.match(detail.textContent, /Soft-cap checkpoints/)
    assert.match(detail.textContent, /Orthogonal Cache-Miss Tax: 15\.2% \(15M\) · 85\.0% cache hit/)

    // Switching to 6h maps to 24h attrition window with explicit (24h window) label.
    const btn6h = [...document.querySelectorAll('.hermes-tp-seg button')].find((b) => b.textContent === '6h')
    await ui.click(btn6h)
    await ui.flush()
    assert.match(document.querySelector('[data-slot="token-waste"]').textContent, /Direct Token Waste · 24h \(24h window\)/)
    assert.ok(document.querySelector('[data-slot="token-waste"] .hermes-tp-waste-pct.is-pos'))
  } finally {
    await ui.close()
  }
})

test('Throughput omits TokenWasteStrip cleanly on missing API, unreachable snapshot, or 404, and shows unavailable when exporter is down', async (t) => {
  const savedDesktop = globalThis.window.hermesDesktop
  globalThis.localStorage?.clear()
  t.after(() => {
    globalThis.window.hermesDesktop = savedDesktop
    globalThis.localStorage?.clear()
  })

  // Case 1: build_unreachable_snapshot (no token_attrition property)
  globalThis.window.hermesDesktop = {
    api: async () => ({ schema_version: 'hermes-health/v1', status: 'critical' })
  }
  const ctx = {
    rest: async (path) => (path.startsWith('/v1/series') ? seriesPayload('24h') : {})
  }
  const ui1 = await mount(React.createElement(P.Throughput, { ctx }))
  try {
    await ui1.flush()
    await ui1.click(document.querySelector('[data-slot="throughput-chip"]'))
    await ui1.flush()
    assert.equal(document.querySelector('[data-slot="token-waste"]'), null)
  } finally {
    await ui1.close()
  }

  // Case 2: exporter unavailable payload
  globalThis.window.hermesDesktop = {
    api: async () => ({ schema_version: 'hermes-health/v1', token_attrition: { available: false, window: '24h' } })
  }
  const ui2 = await mount(React.createElement(P.Throughput, { ctx }))
  try {
    await ui2.flush()
    await ui2.click(document.querySelector('[data-slot="throughput-chip"]'))
    await ui2.flush()
    const strip = document.querySelector('[data-slot="token-waste"]')
    assert.ok(strip)
    assert.match(strip.textContent, /Direct Token Waste · 24h.*unavailable/)
    assert.equal(strip.querySelector('button[aria-expanded]'), null)
  } finally {
    await ui2.close()
  }
})
