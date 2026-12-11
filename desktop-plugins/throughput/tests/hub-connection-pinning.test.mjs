// Fleet HUD hub-connection pinning + fallback + cross-plugin parity tests.
import test from 'node:test'
import assert from 'node:assert/strict'
import { readModuleGraph } from './module-graph.mjs'
import { loadPlugin, mount, React } from './sdk-mock.mjs'

const P = await loadPlugin()
const END = 1_800_000_000 - (1_800_000_000 % 60)

function seriesPayload() {
  const arr = () => Array.from({ length: 72 }, () => 3000)
  const rec = () => Array.from({ length: 15 }, () => 600)
  return {
    now: END,
    since: END - 6 * 3600,
    bucket_s: 300,
    range: '6h',
    local: 'hub',
    recent_minutes: 15,
    gateways: ['hub', 'macbook'],
    series: {
      tokens_io: { hub: arr(), macbook: arr() },
      tokens_cache: { hub: arr(), macbook: arr() },
      sess_in: { hub: arr(), macbook: arr() },
      sess_out: { hub: arr(), macbook: arr() },
      cards_in: { hub: arr(), macbook: arr() },
      cards_out: { hub: arr(), macbook: arr() }
    },
    recent: {
      tokens_io: { hub: rec(), macbook: rec() },
      tokens_cache: { hub: rec(), macbook: rec() },
      sess_in: { hub: rec(), macbook: rec() },
      sess_out: { hub: rec(), macbook: rec() },
      cards_in: { hub: rec(), macbook: rec() },
      cards_out: { hub: rec(), macbook: rec() }
    }
  }
}

test('resolveFleetConnectionId finds hermes-hub via connections.list, SDK gateways, or SSH hub label', async () => {
  assert.equal(await P.resolveFleetConnectionId({ state: {} }, {}), null)
  assert.equal(
    await P.resolveFleetConnectionId(
      { state: {} },
      { hermesDesktop: { connections: { list: async () => [{ id: 'local', kind: 'local' }] } } }
    ),
    null
  )
  assert.equal(
    await P.resolveFleetConnectionId(
      { state: {} },
      { hermesDesktop: { connections: { list: async () => [{ id: 'local', kind: 'local' }, { id: 'hermes-hub', kind: 'ssh' }] } } }
    ),
    'hermes-hub'
  )
  assert.equal(
    await P.resolveFleetConnectionId(
      { state: { gateways: { get: () => [{ id: 'local', kind: 'local' }, { id: 'ssh-prod-hub', kind: 'remote', label: 'Hermes Hub' }] } } },
      {}
    ),
    'ssh-prod-hub'
  )
})

test('Throughput HUD pins fleet requests to hermes-hub and falls back unscoped if hub fails', async () => {
  const prevDesc = globalThis.window.hermesDesktop
  const calls = []
  try {
    globalThis.window.hermesDesktop = {
      connections: {
        list: async () => [
          { id: 'local', kind: 'local' },
          { id: 'hermes-hub', kind: 'ssh' }
        ]
      }
    }
    let failHub = false
    const ctx = {
      onEvent: () => () => {},
      rest: async (path, opts = {}) => {
        calls.push([path, opts.connectionId ?? null])
        if (failHub && opts.connectionId === 'hermes-hub') {
          throw new Error('SSH tunnel offline')
        }
        if (path === '/v1/watch') {
          return { feed: 'hub:1', series_keys: ['6h|gateway'], series: { '6h|gateway': seriesPayload() } }
        }
        if (path === '/v1/spend') return { source: 'cp_run_usage', total: {}, lanes: [] }
        if (path === '/v1/burn-tokens') return { source: 'pool_llm', total: 0, lanes: {} }
        if (path.startsWith('/v1/series')) return seriesPayload()
        throw new Error(`unexpected ${path}`)
      }
    }

    const ui = await mount(React.createElement(P.Throughput, { ctx, placement: 'titlebar' }))
    try {
      assert.ok(calls.length >= 1)
      assert.ok(
        calls.every(([, connId]) => connId === 'hermes-hub'),
        `expected all HUD calls pinned to hermes-hub, got ${JSON.stringify(calls)}`
      )
      assert.match(ui.container.textContent, /1\.2k tok\/m/)
    } finally {
      await ui.close()
    }

    // Now simulate hub connection failure -> automatic fallback to unscoped ctx.rest
    calls.length = 0
    failHub = true
    const res = await P.fleetRest(ctx, '/v1/series?range=6h', { timeoutMs: 5000 })
    assert.equal(res.range, '6h')
    assert.deepEqual(calls, [
      ['/v1/series?range=6h', 'hermes-hub'],
      ['/v1/series?range=6h', null]
    ])

    calls.length = 0
    await assert.rejects(P.fleetRest(ctx, '/v1/burn-tokens'), /SSH tunnel offline/)
    assert.deepEqual(calls, [['/v1/burn-tokens', 'hermes-hub']])

    // State-mutating requests (PUT/POST/DELETE other than /v1/watch) must NEVER double-post to local on transport OR 4xx errors
    calls.length = 0
    const timeoutCtx = {
      rest: async (path, opts = {}) => {
        calls.push([path, opts.connectionId ?? null])
        throw new Error('504 Gateway Timeout')
      }
    }
    await assert.rejects(
      () => P.fleetRest(timeoutCtx, '/v1/throttle/burst', { method: 'PUT', body: { factor: 2, hours: 1 } }),
      /504/
    )
    assert.deepEqual(calls, [['/v1/throttle/burst', 'hermes-hub']])
  } finally {
    globalThis.window.hermesDesktop = prevDesc
  }
})

test('Fleet desktop plugins remain self-contained (acyclic sibling modules plus SDK/React only) and share aligned hub resolution', async () => {
  const fleetNames = ['throughput', 'runners', 'merge-queues', 'hub-status', 'session-panel']

  const modules = {}

  for (const name of fleetNames) {
    const fileUrl = new URL(`../../${name}/plugin.js`, import.meta.url)
    // Inspect every reachable module, including re-exports and side-effect
    // imports; readModuleGraph rejects cycles, escapes and arbitrary packages.
    const graph = await readModuleGraph(fileUrl)
    assert.ok(graph.size > 0, `${name} must have a confined static module graph`)
    modules[name] = await loadPlugin(fileUrl)
  }

  const matrix = [
    [null, null],
    [[], null],
    [[{ id: 'local', kind: 'local', label: 'hub' }, { id: 'mac-mini', kind: 'ssh' }], null],
    [[{ id: 'local', mode: 'local', label: 'hub' }, { id: 'mac-mini', kind: 'ssh' }], null],
    [[{ id: 'local', kind: 'local' }, { id: 'mac-mini', kind: 'ssh' }, { id: 'hermes-hub', kind: 'ssh' }], 'hermes-hub'],
    [[{ id: 'x1', kind: 'ssh', label: 'Hermes Hub' }], 'x1'],
    [[{ id: 'x2', kind: 'remote', host: 'ec2-hub.internal' }], 'x2'],
    [['local', 'hermes-hub'], 'hermes-hub'],
  ]

  for (const name of ['throughput', 'runners', 'merge-queues', 'hub-status']) {
    const mod = modules[name]
    assert.equal(typeof mod.pickHubConnectionId, 'function', `${name} must export pickHubConnectionId`)
    assert.equal(typeof mod.resolveFleetConnectionId, 'function', `${name} must export resolveFleetConnectionId`)
    for (const [input, expected] of matrix) {
      assert.equal(mod.pickHubConnectionId(input), expected, `${name}.pickHubConnectionId mismatch`)
    }
    // Check resolveFleetConnectionId parity across all 3 discovery sources
    assert.equal(
      await mod.resolveFleetConnectionId({ state: { gateways: { get: () => [{ id: 'hermes-hub', kind: 'ssh' }] } } }, {}),
      'hermes-hub'
    )
    assert.equal(
      await mod.resolveFleetConnectionId({ state: {} }, { hermesDesktop: { connections: { list: async () => [{ id: 'hermes-hub', kind: 'ssh' }] } } }),
      'hermes-hub'
    )
    assert.equal(
      await mod.resolveFleetConnectionId({ state: {}, profileRoutes: async () => [{ connectionId: 'hermes-hub', mode: 'remote' }] }, {}),
      'hermes-hub'
    )
  }

  assert.equal(modules['hub-status'].hubConnection([{ id: 'hermes-hub', kind: 'ssh' }]), 'hermes-hub')
  assert.equal(modules['hub-status'].hubConnection([{ id: 'local', kind: 'local', label: 'hub' }]), null)

  // session-panel keeps uniqueGatewayId ambiguity safety while matching the same non-local hub predicate
  const sp = modules['session-panel']
  assert.equal(sp.connectionForHubGateway('hermes-hub', [{ id: 'local', kind: 'local' }, { id: 'hermes-hub', kind: 'ssh' }]), 'hermes-hub')
  assert.equal(sp.connectionForHubGateway('hub', [{ id: 'x2', kind: 'remote', host: 'ec2-hub.internal' }]), 'x2')
  assert.equal(sp.connectionForHubGateway('hub', [{ id: 'local', kind: 'local', label: 'local hub' }]), null)
})
