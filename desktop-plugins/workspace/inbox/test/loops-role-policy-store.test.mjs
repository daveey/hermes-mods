import { test } from 'node:test'
import assert from 'node:assert/strict'
import { m, host, render, all, text, slot, byAction, SAMPLE_LOOPS, SAMPLE_VIEW } from './helpers/loops-ui.mjs'

test('roleColor maps accelerate/retro colors and fetchLoops preserves aurora_lanes object dict', async () => {
  assert.equal(m.ROLE_COLOR_MAP.accelerate, '#f97316')
  assert.equal(m.ROLE_COLOR_MAP.retro, '#10b981')
  assert.equal(m.roleColor('accelerate'), '#f97316')
  assert.equal(m.roleColor('RETRO'), '#10b981')

  const store = m.createStore({
    rest: async () => ({
      ...SAMPLE_LOOPS,
      aurora_lanes: { babybear: { lane: 'babybear', running: 12 }, hermes: { lane: 'hermes', running: 2 } }
    })
  })
  try {
    const data = await store.fetchLoops()
    assert.equal(data.aurora_lanes.babybear.running, 12)
    assert.equal(data.aurora_lanes.hermes.running, 2)
  } finally {
    store.dispose()
  }
})

test('fetchLoops does not short-circuit on non-repopt gateway that only has project_role_mixes when hub gateway has loops', async () => {
  const prevState = host.state
  const prevActive = host.activeConnectionId
  host.activeConnectionId = () => 'local-mac'
  host.state = {
    gateways: { get: () => [{ id: 'local-mac' }, { id: 'hermes-hub' }] }
  }
  const store = m.createStore({
    rest: async (_path, opts = {}) => {
      const gw = opts.connectionId || 'local-mac'
      if (gw === 'local-mac') {
        return {
          available: false,
          cp_available: true,
          loops: [],
          project_role_mixes: [{ lane: 'babybear', has_loop: false, totals: { runs: 10, active_minutes: 30, tokens: 1000, cost_usd: 1 }, by_role: [{ role: 'builder', runs: 10 }] }]
        }
      }
      return SAMPLE_LOOPS
    }
  })
  try {
    const data = await store.fetchLoops()
    assert.equal(data.available, true)
    assert.equal(data.loops.length, SAMPLE_LOOPS.loops.length)
    assert.equal(data.project_role_mixes[0].has_loop, true)
    assert.equal(store.$loopsGateway.get(), 'hermes-hub')
  } finally {
    store.dispose()
    host.state = prevState
    host.activeConnectionId = prevActive
  }
})

test('fetchLoops surfaces the primary hub timeout/5xx error and never probes peer gateways', async () => {
  const prevState = host.state
  const prevActive = host.activeConnectionId
  host.activeConnectionId = () => 'hermes-hub'
  host.state = {
    gateways: { get: () => [{ id: 'hermes-hub' }, { id: 'local-mac' }] }
  }
  const timeoutsSeen = []
  const store = m.createStore({
    rest: async (_path, opts = {}) => {
      timeoutsSeen.push(opts.timeoutMs)
      const gw = opts.connectionId || 'hermes-hub'
      if (gw === 'hermes-hub') throw new Error('Request timed out')
      throw new Error('404: {"detail":"Not Found"}')
    }
  })
  try {
    await store.fetchLoops()
    assert.equal(store.$loopsError.get(), 'Request timed out')
    assert.equal(timeoutsSeen.length, 1, 'primary hub only; no peer fallback')
    assert.ok(timeoutsSeen.every(t => t >= 20_000))
  } finally {
    store.dispose()
    host.state = prevState
    host.activeConnectionId = prevActive
  }
})

const dialKeys = ['build', 'accelerate', 'retro_hygiene', 'judge', 'discover']
const policySchema = presets => ({ switches: [
  { key: 'roles.preset', values: presets, ttl_values: [600, 21600, 86400] },
  ...dialKeys.map(key => ({ key: `roles.dials.${key}`, values: ['off', 'low', 'med', 'high', 'future-level'], ttl_values: [600, 21600, 86400] }))
] })
const policySnapshot = (policy, revision = 4) => ({ revision, switches: {
  'roles.preset': { effective: policy.preset },
  ...Object.fromEntries(Object.entries(policy.dials).map(([key, effective]) => [`roles.dials.${key}`, { effective }]))
} })
const editorStore = (schema, policy, updateLaneRolePolicy) => ({
  $loopsGateway: { get: () => '' },
  $lanePolicies: { get: () => ({ '["","babybear"]': { schema, policy } }) },
  updateLaneRolePolicy
})

test('RolePolicyControlBar renders presets, TTL, Custom badge, 5 dials, and store.updateLaneRolePolicy saves via PUT', async () => {
  assert.equal(m.ROLE_COLOR_MAP.manager, '#6366f1')
  assert.equal(m.roleColor('manager'), '#6366f1')

  // Exact parity with Aurora CP & repoptimizer preset dial tables
  const presetMap = Object.fromEntries(m.ROLE_POLICY_PRESETS.map(p => [p.id, p.dials]))
  assert.deepEqual(presetMap, {
    blitz_build: { build: 'high', accelerate: 'high', retro_hygiene: 'med', judge: 'low', discover: 'off' },
    balanced: { build: 'med', accelerate: 'med', retro_hygiene: 'med', judge: 'med', discover: 'low' },
    harden_simplify: { build: 'med', accelerate: 'med', retro_hygiene: 'high', judge: 'high', discover: 'off' },
    explore_ideate: { build: 'med', accelerate: 'med', retro_hygiene: 'med', judge: 'med', discover: 'high' }
  })

  // Aurora CP default balanced policy (discover: 'low') must resolve as Balanced, NOT Custom
  const cpDefault = { preset: 'balanced', dials: { build: 'med', accelerate: 'med', retro_hygiene: 'med', judge: 'med', discover: 'low' } }
  const defaultResolved = m.resolveRolePolicyState(null, cpDefault)
  assert.equal(defaultResolved.activePreset, 'balanced')
  assert.equal(defaultResolved.isCustom, false)
  const defaultBarTree = render(m.RolePolicyControlBar({ lane: 'babybear', store: editorStore(policySchema(Object.keys(presetMap)), policySnapshot(cpDefault)) }))
  assert.equal(slot(defaultBarTree, 'role-policy-custom-badge').length, 0)
  const defaultBalancedBtn = byAction(defaultBarTree, 'role-policy-preset').find(b => b.props['data-preset'] === 'balanced')
  assert.equal(defaultBalancedBtn.props['aria-pressed'], 'true')

  const savedCalls = []
  const onSave = async (lane, payload) => {
    savedCalls.push({ lane, payload })
    return { ok: true, lane, role_policy: payload }
  }

  // Custom dials trigger Custom badge and render all 5 dials when expanded
  const customPolicy = {
    preset: 'custom',
    dials: { build: 'high', accelerate: 'med', retro_hygiene: 'high', judge: 'low', discover: 'future-level' }
  }
  const barTree = render(m.RolePolicyControlBar({
    lane: 'babybear',
    store: editorStore(policySchema(Object.keys(presetMap)), policySnapshot(customPolicy), onSave),
    defaultExpanded: true
  }))

  const presetBtns = byAction(barTree, 'role-policy-preset')
  assert.deepEqual(presetBtns.map(b => b.props['data-preset']), ['blitz_build', 'balanced', 'harden_simplify', 'explore_ideate'])
  assert.deepEqual(presetBtns.map(b => text(b)), ['Blitz', 'Balanced', 'Harden', 'Explore'])
  assert.equal(slot(barTree, 'role-policy-custom-badge').length, 1)

  const ttlSel = slot(barTree, 'role-policy-ttl')[0]
  assert.deepEqual(ttlSel.props.children.map(o => text(o)), ['Always', '600s', '21600s', '86400s'])

  const dials = slot(barTree, 'role-policy-dial')
  assert.deepEqual(dials.map(d => d.props['data-dial']), ['build', 'accelerate', 'retro_hygiene', 'judge', 'discover'])
  assert.match(text(dials[2]), /Retro & Hygiene.*Commit cadence \(Off\/15\/10\/5\)/)
  assert.match(text(dials[4]), /Discover.*proposals cap \(0\/10\/20\/30%\)/)

  // Clicking Blitz preset sends only preset (omits dials so Aurora CP is canonical expander)
  presetBtns[0].props.onClick()
  assert.equal(savedCalls[0].lane, 'babybear')
  assert.deepEqual(savedCalls[0].payload, { preset: 'blitz_build', expected_revision: 4 })

  assert.equal(byAction(barTree, 'role-policy-dial-level').find(b => b.props['data-dial'] === 'discover' && b.props['data-level'] === 'future-level').props['aria-pressed'], 'true')

  // Clicking a dial level saves only that dial and the displayed revision
  const discoverHigh = all(barTree, n => n.props && n.props['data-action'] === 'role-policy-dial-level' && n.props['data-dial'] === 'discover' && n.props['data-level'] === 'high')[0]
  discoverHigh.props.onClick()
  assert.equal(savedCalls[1].lane, 'babybear')
  assert.deepEqual(savedCalls[1].payload, { dials: { discover: 'high' }, expected_revision: 4 })

  assert.equal(text(byAction(barTree, 'role-policy-reset')[0]), 'Apply defaults as lane override')
  // Applying defaults is an explicit override, not removal of attribution.
  byAction(barTree, 'role-policy-reset')[0].props.onClick()
  assert.deepEqual(savedCalls[2], { lane: 'babybear', payload: { clear: true, expected_revision: 4 } })

  // Store updateLaneRolePolicy calls PUT /loops/lanes/{lane}/role-policy and patches state
  const restCalls = []
  const updatedPolicy = {
    preset: 'harden_simplify',
    dials: { ...presetMap.harden_simplify }
  }
  const store = m.createStore({
    rest: async (path, opts = {}) => {
      restCalls.push({ path, method: opts.method || 'GET', body: opts.body })
      if (path === '/loops/lanes/babybear/role-policy') {
        return {
          ok: true,
          lane: 'babybear',
          role_policy: updatedPolicy,
          effective_role_policy: updatedPolicy,
          role_policy_set_by: 'david:inbox-ui',
          role_policy_set_at: '2026-12-05T05:00:00Z',
          role_policy_expires_at: null
        }
      }
      if (path === '/loops') {
        return {
          ...SAMPLE_LOOPS,
          project_role_mixes: SAMPLE_LOOPS.project_role_mixes.map(p =>
            p.lane === 'babybear' ? { ...p, role_policy: updatedPolicy, effective_role_policy: updatedPolicy } : p
          )
        }
      }
      return SAMPLE_VIEW
    }
  })
  try {
    store.$loopsData.set({ ...SAMPLE_LOOPS })
    store.$loopViewByLane.set({ babybear: structuredClone(SAMPLE_VIEW) })
    await store.updateLaneRolePolicy('babybear', { preset: 'harden_simplify' })
    const putCall = restCalls.find(c => c.path === '/loops/lanes/babybear/role-policy' && c.method === 'PUT')
    assert.ok(putCall, 'expected PUT /loops/lanes/babybear/role-policy')
    assert.deepEqual(putCall.body, { preset: 'harden_simplify' })
    const patchedProj = store.$loopsData.get().project_role_mixes.find(p => p.lane === 'babybear')
    assert.equal(patchedProj.effective_role_policy.preset, 'harden_simplify')
    const patchedViewRr = store.$loopViewByLane.get().babybear.telemetry.rolesAndRoi
    assert.equal(patchedViewRr.effective_role_policy.preset, 'harden_simplify')
  } finally {
    store.dispose()
  }
})

test('RoleRoiStrip renders judge catch rate, signed retro LOC, proposals/friction deltas, integrates into ProjectWorkMixPanel, and hides when empty', () => {
  // Empty / absent / all-zero role_roi renders nothing
  assert.equal(render(m.RoleRoiStrip({ roleRoi: null })), null)
  assert.equal(render(m.RoleRoiStrip({ roleRoi: {} })), null)
  assert.equal(
    render(m.RoleRoiStrip({
      roleRoi: {
        judge: { reviews_total: 0, revisions_requested: 0, catch_rate_pct: null },
        retro: { cards_done: 0, net_loc_delta: null },
        scout: { proposals_total: 0, proposals_shipped: 0, ship_rate_pct: null, friction_runs_24h: 0, friction_delta_pct: null }
      }
    })),
    null
  )

  // Full Aurora CP role_roi payload: Judge catch, Retro negative LOC (emerald), Scout proposals + negative friction delta (green)
  const fullRoi = {
    judge: { reviews_total: 8, revisions_requested: 3, catch_rate_pct: 37.5 },
    retro: { cards_done: 4, net_loc_delta: -42 },
    scout: {
      proposals_total: 5,
      proposals_shipped: 3,
      ship_rate_pct: 60.0,
      friction_runs_24h: 4,
      friction_runs_prev_24h: 8,
      friction_delta_pct: -50.0
    }
  }
  const fullTree = render(m.RoleRoiStrip({ roleRoi: fullRoi, compact: true }))
  const pills = slot(fullTree, 'role-roi-pill')
  assert.equal(pills.length, 3)
  assert.equal(text(pills[0]), 'Judge catch: 37.5% (3/8)')
  assert.equal(text(pills[1]), 'Retro: -42 LOC · 4 done')
  assert.equal(pills[1].props.style.color, '#10b981')
  assert.match(text(pills[2]), /Proposals: 3\/5 \(60%\)/)
  assert.match(text(pills[2]), /24h friction: 4 \(-50%\)/)
  const frictionSpan = all(pills[2], n => n.props && n.props['data-roi-part'] === 'friction')[0]
  assert.equal(frictionSpan.props.style.color, '#10b981')

  // Positive LOC (amber), null net_loc_delta fallback, and positive friction delta (amber/red)
  const posTree = render(m.RoleRoiStrip({
    roleRoi: {
      retro: { cards_done: 2, net_loc_delta: 18 },
      scout: { friction_runs_24h: 9, friction_delta_pct: 50.0 }
    }
  }))
  const posPills = slot(posTree, 'role-roi-pill')
  assert.equal(posPills.length, 2)
  assert.equal(text(posPills[0]), 'Retro: +18 LOC · 2 done')
  assert.equal(posPills[0].props.style.color, '#f59e0b')
  assert.equal(text(posPills[1]), '24h friction: 9 (+50%)')
  assert.equal(posPills[1].props.style.color, '#ef4444')

  const nullLocTree = render(m.RoleRoiStrip({
    roleRoi: { retro: { cards_done: 3, net_loc_delta: null } }
  }))
  assert.equal(text(slot(nullLocTree, 'role-roi-pill')[0]), 'Retro: 3 done')
})

test('policy editor uses CP schema and sends the displayed revision even after a newer read', async () => {
  const cpPresets = {
    blitz_build: { build: 'high', accelerate: 'high', retro_hygiene: 'off', judge: 'low', discover: 'off' },
    balanced: { build: 'med', accelerate: 'med', retro_hygiene: 'med', judge: 'med', discover: 'low' },
    turbo_ship: { build: 'high', accelerate: 'high', retro_hygiene: 'off', judge: 'off', discover: 'off' }
  }
  const savedCalls = []
  let revision = 4
  const store = m.createStore({
    rest: async (path, opts) => {
      if (path === '/loops') {
        return {
          ...SAMPLE_LOOPS,
          role_policy_presets: cpPresets
        }
      }
      if (path === '/lanes/policy/schema') return policySchema(Object.keys(cpPresets))
      if (path.endsWith('/role-policy') && !opts?.method) return policySnapshot({ preset: 'turbo_ship', dials: cpPresets.turbo_ship }, revision)
      if (path.startsWith('/loops/lanes/') && opts?.method === 'PUT') {
        savedCalls.push({ path, body: opts.body })
        if (opts.body.expected_revision !== revision) throw new Error('409 stale revision')
        return { ok: true, lane: 'babybear', role_policy: opts.body }
      }
      return {}
    },
    getConnectionId: () => 'gw-hub'
  })

  try {
    const data = await store.fetchLoops()
    assert.deepEqual(data.role_policy_presets, cpPresets)
    assert.deepEqual(data.rolePolicyPresets, cpPresets)

    await store.fetchLanePolicy('babybear')
    const bar = render(m.RolePolicyControlBar({ lane: 'babybear', store, defaultExpanded: true }))
    const presetBtns = byAction(bar, 'role-policy-preset')
    assert.deepEqual(presetBtns.map(b => b.props['data-preset']), ['blitz_build', 'balanced', 'turbo_ship'])
    assert.equal(text(presetBtns[2]), 'Turbo Ship')
    assert.equal(presetBtns[2].props['aria-pressed'], 'true')
    // Not marked Custom because turbo_ship matches a live CP preset
    assert.equal(slot(bar, 'role-policy-custom-badge').length, 0)

    // An earlier render must keep its revision after another read sees a newer policy.
    revision = 9
    await store.fetchLanePolicy('babybear')
    const futureDial = byAction(bar, 'role-policy-dial-level').find(b =>
      b.props['data-dial'] === 'build' && b.props['data-level'] === 'future-level')
    futureDial.props.onClick()
    await new Promise(r => setTimeout(r, 0))
    assert.equal(savedCalls.length, 1)
    assert.deepEqual(savedCalls[0].body, { dials: { build: 'future-level' }, expected_revision: 4 })
    revision = 4
    store.$loopsGateway.set('other-gateway')
    await store.fetchLanePolicy('babybear')
    futureDial.props.onClick()
    await new Promise(r => setTimeout(r, 0))
    assert.equal(savedCalls.length, 1, 'matching revision on a different gateway cannot accept an old click')
    assert.equal(render(m.RolePolicyControlBar({ lane: 'unread', store })), null)
  } finally {
    store.dispose()
  }
})

test('fetchLoops passes refresh=1 when force is true', async () => {
  const seen = []
  const store = m.createStore({
    rest: async path => {
      seen.push(path)
      return { available: true, cp_available: true, window: '7d', loops: [] }
    }
  })
  try {
    await store.fetchLoops({ force: true })
    await store.fetchLoops({ window: '1d', force: true })
    assert.deepEqual(seen, ['/loops?refresh=1', '/loops?window=1d&refresh=1'])
  } finally {
    store.dispose()
  }
})

test('detail coalescing stays on the selected gateway while another gateway is pending', async () => {
  const pending = new Map()
  const store = m.createStore({
    rest: (_path, { connectionId }) => new Promise(resolve => pending.set(connectionId, resolve))
  })
  try {
    store.$loopsGateway.set('A')
    const a = store.fetchLoopView('babybear', { coalesce: true })
    store.$loopsGateway.set('B')
    const b = store.fetchLoopView('babybear', { coalesce: true })
    assert.deepEqual([...pending.keys()], ['A', 'B'])
    pending.get('A')({ lane_summary: { paused: true, pause_epoch: 7 } })
    assert.equal(await a, null)
    assert.equal(store.$loopViewByLane.get().babybear, undefined)
    pending.get('B')({ lane_summary: { paused: true, pause_epoch: 9 } })
    await b
    assert.equal(store.$loopViewByLane.get().babybear.gateway, 'B')
    assert.equal(store.$loopViewByLane.get().babybear.lane_summary.pause_epoch, 9)

    const stale = store.fetchLoopView('babybear')
    store.$loopsGateway.set('C')
    pending.get('B')({ lane_summary: { paused: true, pause_epoch: 10 } })
    assert.equal(await stale, null, 'deselection alone invalidates the response')
    assert.equal(store.$loopViewByLane.get().babybear.lane_summary.pause_epoch, 9)
  } finally {
    store.dispose()
  }
})

for (const surface of ['detail', 'list', 'same-epoch-detail', 'same-epoch-list']) {
  test(`${surface} preserves the highest lifecycle epoch through 7 → 8 → 7`, async () => {
    const sameEpoch = surface.startsWith('same-epoch-')
    let epoch = 7
    const store = m.createStore({ rest: async (path, opts = {}) => {
      if (opts.method === 'POST') return { ok: true, lane: { paused: false, pause_epoch: 7 } }
      const state = { paused: epoch === 8, pause_epoch: sameEpoch ? 7 : epoch }
      return path.startsWith('/loops/view')
        ? { lane_summary: state, governor: state }
        : { available: true, loops: [{ lane: 'babybear', ...state }],
            project_role_mixes: [{ lane: 'babybear', ...state }],
            lanes_without_loop: [{ lane: 'babybear', ...state }], aurora_lanes: { babybear: state } }
    } })
    try {
      store.$loopsGateway.set('')
      await store.setLaneThrottle('babybear', { mode: 'resume', expectedEpoch: 7, renderedGateway: '' })
      const refresh = () => surface.endsWith('detail') ? store.fetchLoopView('babybear') : store.fetchLoops({ force: true })
      await refresh()
      epoch = 8
      await refresh()
      if (sameEpoch) {
        const observed = surface.endsWith('detail') ? store.$loopViewByLane.get().babybear.lane_summary : store.$loopsData.get().loops[0]
        assert.equal(observed.paused, false)
      }
      epoch = 7
      await refresh()
      const rows = surface.endsWith('detail')
        ? [store.$loopViewByLane.get().babybear.lane_summary, store.$loopViewByLane.get().babybear.governor]
        : [store.$loopsData.get().loops[0], store.$loopsData.get().project_role_mixes[0],
            store.$loopsData.get().lanes_without_loop[0], store.$loopsData.get().aurora_lanes.babybear]
      for (const row of rows) {
        assert.equal(row.pause_epoch, sameEpoch ? 7 : 8)
        assert.equal(row.paused, !sameEpoch)
      }
    } finally { store.dispose() }
  })
}

test('role policy bar offers independent preset and dial TTLs', () => {
  const schema = { switches: [
    { key: 'roles.preset', values: ['balanced'], ttl_values: [600] },
    { key: 'roles.dials.build', values: ['high'], ttl_range: [1200, 1800] }
  ] }
  const policy = policySnapshot({ preset: 'balanced', dials: { build: 'high' } })
  const bar = render(m.RolePolicyControlBar({
    lane: 'babybear', store: editorStore(schema, policy), defaultExpanded: true
  }))
  assert.deepEqual(slot(bar, 'role-policy-ttl')[0].props.children.map(text), ['Always', '600s'])
  const [dialTtl] = all(slot(bar, 'role-policy-dial')[0], n => n.type === 'input')
  assert.equal(dialTtl?.props.min, 1200)
  assert.equal(dialTtl.props.max, 1800)
})

test('an acknowledged policy save with unconfirmed refresh reports success and writes once', async () => {
  const writes = []
  const notifications = []
  const previousNotify = host.notify
  host.notify = message => notifications.push(message)
  const acknowledgement = { ok: true, refresh_confirmed: false, policy: { revision: 5 }, revision: 5 }
  const store = m.createStore({
    rest: async (path, opts = {}) => {
      if (opts.method === 'PUT') {
        writes.push(path)
        return acknowledgement
      }
      throw new Error('read unavailable')
    }
  })
  try {
    assert.deepEqual(await store.updateLaneRolePolicy('babybear', { preset: 'balanced' }), acknowledgement)
    assert.deepEqual(writes, ['/loops/lanes/babybear/role-policy'])
    assert.match(notifications[0]?.message, /accepted.*refresh could not be confirmed/i)
  } finally {
    store.dispose()
    host.notify = previousNotify
  }
})

test('visible policy refreshes without overlap and cancels on unmount', async () => {
  const { useLanePolicy } = await import('../deck-role-policy.js')
  const previous = { effect: globalThis.__onUseEffect, interval: globalThis.setInterval, clear: globalThis.clearInterval }
  let tick, cleanup, cleared, finish, calls = 0
  globalThis.__onUseEffect = fn => { cleanup = fn() }
  globalThis.setInterval = (fn, ms) => { assert.equal(ms, 15_000); tick = fn; return 42 }
  globalThis.clearInterval = id => { cleared = id }
  const store = { $loopsGateway: { get: () => 'test' }, $lanePolicies: { get: () => ({}) },
    fetchLanePolicy: async lane => { assert.equal(lane, 'example'); calls++; await new Promise(resolve => { finish = resolve }) }
  }
  try {
    useLanePolicy(store, 'example')
    assert.equal(calls, 1)
    await tick()
    assert.equal(calls, 1)
    finish()
    await new Promise(resolve => setImmediate(resolve))
    const next = tick()
    assert.equal(calls, 2)
    finish()
    await next
    cleanup()
    assert.equal(cleared, 42)
    tick = null
    useLanePolicy(store, '')
    assert.equal(tick, null)
  } finally {
    globalThis.__onUseEffect = previous.effect
    globalThis.setInterval = previous.interval
    globalThis.clearInterval = previous.clear
  }
})
