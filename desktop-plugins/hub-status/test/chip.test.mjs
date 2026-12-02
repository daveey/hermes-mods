// node --test: hub-status chip — routing, state/counter, unreachable spans, strip slots, timeline segments,
// and the register() wiring (polls the hub connection, goes red after two misses, recovers).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { register } from 'node:module'

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,' + encodeURIComponent(
    'export const host = globalThis.__host = { state: {} };' +
    'export const atom = v => { let x = v; return { get: () => x, set: n => { x = n } } };' +
    'export const cn = (...a) => a.filter(Boolean).join(" ");' +
    'export const Popover = "Popover", PopoverTrigger = "PopoverTrigger", PopoverContent = "PopoverContent";' +
    'export const STATUSBAR_AREAS = { right: "statusbar.right" }; export const useValue = a => a.get();'), shortCircuit: true }
  if (spec === 'react') return { url: 'data:text/javascript,export const createElement=(type,props,...children)=>({type,props:{...props,children}});export const useState=v=>[v,()=>{}];export const useEffect=()=>{};', shortCircuit: true }
  if (spec === 'react/jsx-runtime') return { url: 'data:text/javascript,export const jsx=(type,props,key)=>({type,props,key});export const jsxs=(type,props,key)=>({type,props,key})', shortCircuit: true }
  return next(spec, ctx)
}`))
const m = await import('../plugin.js')
const host = globalThis.__host
const tick = () => new Promise(r => setTimeout(r, 5))
const H = 3_600_000
const NOW = Date.UTC(2026, 10, 26, 20, 0, 0)

test('Hub arrow follows pending build commits, not stale or current records', () => {
  for (const state of ['ready', 'building']) {
    assert.equal(m.updatePending({ state, commits: 4 }), true)
    assert.equal(m.updateTooltip({ state, commits: 4 }), 'Update ready · 4 changes')
    assert.equal(m.updateTooltip({ state, commits: 1 }), 'Update ready · 1 change')
    assert.equal(m.updatePending({ state, commits: 0 }), false)
  }
  assert.equal(m.updatePending({ state: 'idle', commits: 4 }), false)
  assert.equal(m.updatePending(null), false)
})

test('Update now uses local API, confirms busy or unknown turns, cancel never writes', async () => {
  for (const running_turns of [3, null, 0]) {
    const calls = []
    const store = m.createVersionStore(async o => {
      calls.push(o)
      if (o.path.endsWith('/ping')) return { api: 2 }
      if (o.path.endsWith('/update')) return { ok: true }
      return { running_turns, running: 'abc1234567', force_request: { by: 'hub panel' } }
    })
    await store.updateNow()
    assert.ok(calls.every(c => c.connectionId === 'local'))
    if (running_turns !== 0) {
      assert.equal(calls.filter(c => c.method === 'POST').length, 0)
      assert.ok(store.$confirm.get() !== null)
      store.cancel()
      assert.equal(store.$confirm.get(), null)
      await store.updateNow()
      await store.apply()
    }
    assert.equal(calls.filter(c => c.method === 'POST').length, 1)
    assert.equal(store.$message.get(), 'Waiting for turns')
  }
})

test('progress preserves real deferrals and reports applying then completed without hashes', async () => {
  let v = { running_turns: 0, running: 'abc1234567', force_request: {} }
  const store = m.createVersionStore(async o => o.path.endsWith('/ping') ? { api: 2 } : o.method === 'POST' ? { ok: true } : v)
  await store.updateNow()
  v = { ...v, progress: { state: 'applying' } }
  await store.refresh()
  assert.equal(store.$message.get(), 'Updating')
  v = { ...v, deferral_reason: 'drain cooldown' }
  await store.refresh()
  assert.equal(store.$message.get(), 'drain cooldown')
  v = { running: 'def1234567', running_turns: 0, operation: { phase: 'updated', sha: 'def1234567' } }
  await store.refresh()
  assert.equal(store.$message.get(), 'Updated')
})

test('current operation failure beats live force marker, older failure does not', async () => {
  let v = { running: 'abc1234567', force_request: { requested_at: 200 }, operation: { phase: 'failed', requested_at: 100, reason: 'old failure' } }
  const store = m.createVersionStore(async o => o.path.endsWith('/ping') ? { api: 2 } : v)
  await store.refresh()
  assert.equal(store.$message.get(), 'Waiting for turns')
  v.operation = { ...v.operation, requested_at: 200, reason: 'attested updater refused' }
  await store.refresh()
  assert.equal(store.$message.get(), 'attested updater refused')
})

test('terminal records always release Update now and passive polls stay passive', async () => {
  for (const operation of [{ phase: 'updated', sha: null }, { phase: 'failed', reason: 'failure' }, { phase: 'deferred', reason: 'cooldown' }]) {
    let posts = 0
    let v = { running_turns: 0, force_request: { requested_at: 1 } }
    const store = m.createVersionStore(async o => {
      if (o.method === 'POST') { posts++; return { ok: true } }
      assert.equal(o.passive, true)
      return o.path.endsWith('/ping') ? { api: 2 } : v
    })
    await store.updateNow()
    v = { running_turns: 0, operation }
    await store.refresh()
    assert.equal(store.$message.get(), operation.phase === 'updated' ? 'Updated' : m.stripHashes(operation.reason))
    await store.updateNow()
    assert.equal(posts, 2)
  }
})

test('activation clears obsolete status messages', async () => {
  let ready = false
  const store = m.createVersionStore(async o => o.path.endsWith('/ping') ? { api: ready ? 2 : 1 } : {})
  await store.refresh()
  assert.match(store.$message.get(), /activation/)
  ready = true
  await store.refresh()
  assert.equal(store.$message.get(), '')
})

test('old backend cannot receive the new update mutation', async () => {
  const calls = []
  const store = m.createVersionStore(async o => { calls.push(o); return { api: 1 } })
  await store.updateNow()
  assert.equal(calls.length, 1)
  assert.match(store.$message.get(), /activation/)
})

test('hubConnection: hermes-hub, else a remote whose name says hub, else none', () => {
  assert.equal(m.hubConnection([{ id: 'local', kind: 'local' }, { id: 'mac-mini', kind: 'ssh' }, { id: 'hermes-hub', kind: 'ssh' }]), 'hermes-hub')
  assert.equal(m.hubConnection([{ id: 'x1', kind: 'ssh', label: 'hub (EC2)' }]), 'x1')
  assert.equal(m.hubConnection([{ id: 'local', kind: 'local', label: 'hub' }, { id: 'mac-mini', kind: 'ssh' }]), null)
  assert.equal(m.hubConnection(null), null)
})

test('counters: span for up/down, running clock for restarting', () => {
  assert.equal(m.fmtSpan(45_000), '45s')
  assert.equal(m.fmtSpan(12 * 60_000), '12m')
  assert.equal(m.fmtSpan(6 * H + 36 * 60_000), '6h 36m')
  assert.equal(m.fmtSpan(76 * H), '3d 4h')
  assert.equal(m.chipCounter('restarting', 42_000), '0:42')
  assert.equal(m.chipCounter('restarting', 12 * 60_000 + 5_000), '12:05')
  assert.equal(m.chipCounter('up', 42_000), '42s')
})

test('deriveState: hub answer wins; two misses → unreachable since the last good poll', () => {
  const status = { state: 'up', since: (NOW - 2 * H) / 1000, reason: 'running' }
  assert.deepEqual(m.deriveState({ status, fails: 0, lastOkAt: NOW }, NOW), { state: 'up', since: NOW - 2 * H, reason: 'running', unreachable: false })
  // one miss after a good answer: keep showing the last answer
  assert.equal(m.deriveState({ status, fails: 1, lastOkAt: NOW - 10_000 }, NOW).state, 'up')
  const d = m.deriveState({ status, fails: 2, lastOkAt: NOW - 20_000, firstFailAt: NOW - 10_000 }, NOW)
  assert.deepEqual([d.state, d.since, d.unreachable], ['down', NOW - 20_000, true])
  // never reached: one miss is not an outage, two are (red since the first miss)
  assert.equal(m.deriveState({ status: null, fails: 1, lastOkAt: 0, firstFailAt: NOW - 5000 }, NOW), null)
  assert.equal(m.deriveState({ status: null, fails: 2, lastOkAt: 0, firstFailAt: NOW - 5000 }, NOW).since, NOW - 5000)
  assert.equal(m.deriveState({ status: null, fails: 0 }, NOW), null)
  assert.equal(m.deriveState({ status: { state: 'restarting', since: (NOW - 42_000) / 1000 }, fails: 0 }, NOW).state, 'restarting')
  assert.equal(m.deriveState({ status: { state: 'weird' }, fails: 0 }, NOW).state, 'down')
})

test('updateSpans opens once, closes on recovery, drops spans older than 30 days', () => {
  let s = m.updateSpans([], true, NOW - 20_000, NOW)
  s = m.updateSpans(s, true, NOW - 20_000, NOW + 10_000)
  assert.deepEqual(s, [{ start: NOW - 20_000, end: null }])
  s = m.updateSpans(s, false, 0, NOW + 30_000)
  assert.deepEqual(s, [{ start: NOW - 20_000, end: NOW + 30_000 }])
  const old = [{ start: NOW - 40 * 24 * H, end: NOW - 39 * 24 * H }, ...s]
  assert.equal(m.updateSpans(old, false, 0, NOW + 40_000).length, 1)
})

test('buildSegments merges hub events with local unreachable spans; stripSlots takes the worst per slot', () => {
  const start = NOW - 24 * H
  const ev = [
    { ts: (start - H) / 1000, state: 'up', clipped: true },
    { ts: (NOW - 10 * H) / 1000, state: 'restarting', reason: 'draining' },
    { ts: (NOW - 10 * H + 20_000) / 1000, state: 'up', reason: 'running' }
  ]
  const spans = [{ start: NOW - 3 * H, end: NOW - 2.5 * H }]
  const segs = m.buildSegments(ev, spans, start, NOW)
  assert.deepEqual(segs.map(s => s.state), ['up', 'restarting', 'up', 'down', 'up'])
  assert.equal(segs[0].start, start)
  assert.equal(segs.at(-1).end, NOW)
  assert.equal(segs[3].reason, 'unreachable from this Mac')
  const slots = m.stripSlots(segs, start, NOW)
  assert.equal(slots.length, 12)
  assert.equal(slots[7], 'restarting') // NOW-10h falls in slot 7 (14h..16h after start)
  assert.equal(slots[10], 'down') // NOW-3h..NOW-2.5h
  assert.equal(slots.filter(x => x === 'up').length, 10)
  const sum = m.summarize(segs, start, NOW)
  assert.equal(sum.restarts, 1)
  assert.equal(sum.outages, 1)
  assert.ok(sum.pct > 97 && sum.pct < 98)
  // no history at all: blank slots, no uptime figure
  assert.deepEqual(m.stripSlots([], start, NOW), Array(12).fill('none'))
  assert.equal(m.fmtPct(m.summarize([], start, NOW).pct), '—')
})

test('chipModel: newest slot always shows the live state; label and tooltip', () => {
  const poll = { status: { state: 'restarting', since: (NOW - 42_000) / 1000, reason: 'draining' }, fails: 0, lastOkAt: NOW }
  const cm = m.chipModel(poll, { events: [] }, [], NOW)
  assert.equal(cm.slots[11], 'restarting')
  assert.equal(cm.counter, '0:42')
  assert.match(cm.title, /^Hub restarting 0:42\ndraining · since /)
  const up = m.chipModel({ status: { state: 'up', since: (NOW - 6.6 * H) / 1000 }, fails: 0, lastOkAt: NOW }, null, [], NOW)
  assert.equal(up.label, 'Hub up 6h 36m')
})

test('register: polls the hub connection, red after two misses, green again on recovery', async () => {
  const calls = []
  let fail = false
  const timers = []
  const store = {}
  const regs = []
  host.state.gateways = { get: () => [{ id: 'local', kind: 'local' }, { id: 'hermes-hub', kind: 'ssh' }] }
  const ctx = {
    rest: async (path, opts) => {
      calls.push([path, opts.connectionId, opts.passive])
      if (fail) throw new Error('ECONNREFUSED')
      if (path === '/status') return { state: 'up', since: Date.now() / 1000 - 60, reason: 'running' }
      return { events: [] }
    },
    setInterval: (fn, ms) => { timers.push([fn, ms]); return () => {} },
    storage: { get: (k, f) => (k in store ? store[k] : f), set: (k, v) => { store[k] = v } },
    register: c => regs.push(c),
    onDispose: () => {}
  }
  m.default.register(ctx)
  await tick()
  assert.equal(regs.length, 1)
  assert.equal(regs[0].id, 'chip')
  // titlebar, right of llm-split (order 50): just left of the settings gear
  assert.equal(regs[0].area, 'titleBar.tools.right')
  assert.equal(regs[0].order, 60)
  assert.ok(regs[0].order > 50)
  assert.equal(regs[0].data.span, m.TITLEBAR_SPAN)
  assert.deepEqual(calls[0], ['/status', 'hermes-hub', true])
  assert.ok(calls.some(c => c[0] === '/events?range=24h'))
  const poll = timers.find(t => t[1] === m.POLL_MS)[0]
  const chip = () => regs[0].data.icon.type ? regs[0].data.icon : null
  assert.ok(chip())
  const el = () => {
    const tree = regs[0].data.icon
    const out = tree.type({ ...tree.props })
    return out.props.children[0].props.children // trigger button
  }
  assert.equal(el().props['data-state'], 'up')
  fail = true
  poll(); await tick()
  assert.equal(el().props['data-state'], 'up') // one miss: not yet
  poll(); await tick()
  assert.equal(el().props['data-state'], 'down')
  assert.equal(store.spans.length, 1)
  assert.equal(store.spans[0].end, null)
  fail = false
  poll(); await tick()
  assert.equal(el().props['data-state'], 'up')
  assert.ok(store.spans[0].end > 0)
})

test('the strip keeps 24 h hub history while the popover shows 7 d', () => {
  const day = { events: [
    { ts: (NOW - 25 * H) / 1000, state: 'up' },
    { ts: (NOW - 3 * H) / 1000, state: 'down', reason: 'x' },
    { ts: (NOW - 2.5 * H) / 1000, state: 'up' }] }
  const cm = m.chipModel({ status: { state: 'up', since: (NOW - 2.5 * H) / 1000 }, fails: 0, lastOkAt: NOW }, day, [], NOW)
  assert.equal(cm.slots[10], 'down')
})

test('one down spell whose reason changes is one outage', () => {
  const start = NOW - 24 * H
  const ev = [
    { ts: (start - H) / 1000, state: 'up' },
    { ts: (NOW - 4 * H) / 1000, state: 'down', reason: 'restart did not finish' },
    { ts: (NOW - 3.5 * H) / 1000, state: 'down', reason: 'startup_failed' },
    { ts: (NOW - 3 * H) / 1000, state: 'up' }]
  const segs = m.buildSegments(ev, [{ start: NOW - 3.2 * H, end: NOW - 3 * H }], start, NOW)
  assert.deepEqual(segs.map(s => s.state), ['up', 'down', 'up'])
  assert.equal(segs[1].reason, 'restart did not finish → startup_failed → unreachable from this Mac')
  assert.equal(m.summarize(segs, start, NOW).outages, 1)
})

test("today's 7 d row keeps the rest of the day as empty future space", () => {
  const dayStart = NOW - 20 * H, dayEnd = NOW + 4 * H
  const parts = m.bandParts([{ start: dayStart, end: NOW, state: 'up' }], dayStart, dayEnd, NOW)
  assert.deepEqual(parts.map(p => [p.state, (p.end - p.start) / H]), [['up', 20], ['future', 4]])
  assert.deepEqual(m.bandParts([{ start: dayStart, end: dayEnd, state: 'up' }], dayStart, dayEnd, dayEnd).map(p => p.state), ['up'])
})

test('minute refresh keeps both the popover range and the strip current', async () => {
  host.state.gateways = { get: () => [{ id: 'hermes-hub', kind: 'ssh' }] }
  const calls = []
  const store = m.createStore({ rest: async p => { calls.push(p); return { events: [] } }, storage: { get: (k, f) => f, set: () => {} } })
  await store.loadEvents('7d'); calls.length = 0
  await m.refreshHistory(store); await tick()
  assert.deepEqual(calls.sort(), ['/events?range=24h', '/events?range=7d'])
  await store.loadEvents('24h'); calls.length = 0
  await m.refreshHistory(store); await tick()
  assert.deepEqual(calls, ['/events?range=24h'])
  assert.ok(store.$day.get())
})

test('no hub connection: no requests, no chip', async () => {
  host.state.gateways = { get: () => [{ id: 'local', kind: 'local' }] }
  const calls = []
  const regs = []
  m.default.register({
    rest: async p => { calls.push(p); return {} },
    setInterval: () => () => {},
    storage: { get: (k, f) => f, set: () => {} },
    register: c => regs.push(c)
  })
  await tick()
  assert.equal(calls.length, 0)
  const tree = regs[0].data.icon
  assert.equal(tree.type({ ...tree.props }), null)
})

test('titlebar: keyboard select toggles the popover, an outside click closes it, inside clicks do not', () => {
  const loads = []
  const tool = m.titlebarTool({ loadEvents: () => loads.push(1) })
  const open = () => m.isOpenForTest()
  tool.onSelect({ detail: 0 })
  assert.equal(open(), true)
  assert.equal(loads.length, 1)
  const at = sel => ({ closest: s => (s === sel ? {} : null) })
  m.closeOnOutsideClick(at('[data-slot="hub-status-chip"]'))
  assert.equal(open(), true)
  m.closeOnOutsideClick(at('.hs-panel'))
  assert.equal(open(), true)
  m.closeOnOutsideClick(at('.elsewhere'))
  assert.equal(open(), false)
  // a mouse click on the chip itself (detail 1, target inside) is left to the Radix trigger
  tool.onSelect({ detail: 1, target: {}, currentTarget: {} })
  assert.equal(open(), false)
})

test('titlebar keyboard: capture runs before onSelect on the tool button, and Enter closes an open popover', () => {
  const tool = m.titlebarTool({ loadEvents: () => {} })
  const button = { closest: s => (s === '.hs-tool' ? button : null) }
  const press = () => { m.closeOnOutsideClick(button); tool.onSelect({ detail: 0, target: button, currentTarget: button }) }
  press()
  assert.equal(m.isOpenForTest(), true)
  press()
  assert.equal(m.isOpenForTest(), false)
})

const findAll = (node, pred, out = []) => {
  if (!node || typeof node !== 'object') return out
  if (Array.isArray(node)) { node.forEach(n => findAll(n, pred, out)); return out }
  if (pred(node)) out.push(node)
  findAll(node.props?.children, pred, out)
  return out
}

test('updateProgress maps updater stages onto a monotonic bar', () => {
  assert.deepEqual(m.updateProgress(null), { phase: 'idle', pct: 0, label: 'Update now', indeterminate: false })
  assert.equal(m.updateProgress({}, true).label, 'Starting…')
  const waitNoCap = m.updateProgress({ force_request: { requested_at: 1 } })
  assert.equal(waitNoCap.phase, 'active'); assert.equal(waitNoCap.indeterminate, true)
  const half = m.updateProgress({ progress: { state: 'draining', state_elapsed_s: 50, cap_s: 100 } })
  const full = m.updateProgress({ progress: { state: 'draining', state_elapsed_s: 500, cap_s: 100 } })
  assert.equal(half.indeterminate, false); assert.ok(half.pct > 8 && half.pct < full.pct && full.pct === 45)
  const installing = m.updateProgress({ progress: { state: 'applying' } })
  const restarting = m.updateProgress({ operation: { phase: 'restarting', requested_at: 1 } })
  assert.equal(installing.label, 'Installing…'); assert.equal(restarting.label, 'Restarting…')
  assert.ok(full.pct < installing.pct && installing.pct < restarting.pct && restarting.pct < 100)
  assert.deepEqual(m.updateProgress({ operation: { phase: 'updated', sha: 'def1234567abc' } }),
    { phase: 'done', pct: 100, label: 'Updated', indeterminate: false })
  // A newer batch arriving after the update: offer it again rather than showing done.
  assert.equal(m.updateProgress({ operation: { phase: 'updated', sha: 'x' }, changes: [{}] }).phase, 'idle')
  assert.equal(m.updateProgress({ operation: { phase: 'failed', reason: 'r' } }).label, 'Retry update')
  // An older failure does not hide a live force request.
  assert.equal(m.updateProgress({ force_request: { requested_at: 2 }, operation: { phase: 'failed', requested_at: 1 } }).phase, 'active')
})

const collectText = (node, out = []) => {
  if (node == null || typeof node === 'boolean') return out
  if (typeof node === 'string' || typeof node === 'number') { out.push(String(node)); return out }
  if (Array.isArray(node)) { node.forEach(n => collectText(n, out)); return out }
  if (typeof node === 'object') collectText(node.props?.children, out)
  return out
}

test('What is in the update renders human summary bullets with zero git hashes and actionable blockers', async () => {
  const changes = [
    { sha: 'a61d6a3958aa', subject: 'test(kanban): make launcher parity clock-independent', at: '2026-11-28T09:32:00Z' },
    { sha: '61a9fa1b22bb', subject: 'fix(kanban): avoid activating sync telemetry on idle passes', at: '2026-11-28T09:32:00Z' },
    { sha: '355ef7a427cc', subject: 'fix(session-state): wake unknown dependencies on local arrival [author]', at: '2026-11-28T09:09:00Z' },
    { sha: '081099bba0dd', subject: 'fix(kanban): retain release offers in requesting chats', at: '2026-11-28T08:49:00Z' }
  ]
  let v = {
    running: '1af856a521ff',
    applied: '1af856a521ff',
    desktop_build: ['3c6dfbd8e0aa'],
    target: 'a61d6a3958aa',
    running_turns: 0,
    changes,
    summary: {
      bullets: [
        'Resumes “Switch model sessions” automatically once the update finishes',
        'Unblocks “Resolve outside chat asks” — keeps release offers visible in requesting chats',
        'Wakes sessions waiting on cross-gateway tasks as soon as dependencies arrive'
      ],
      source: 'pool-llm'
    }
  }
  const calls = []
  let apiLevel = 3
  const store = m.createVersionStore(async o => {
    calls.push(o)
    if (o.path.endsWith('/ping')) return { api: apiLevel }
    if (o.method === 'POST') return { ok: true, stopped: 1 }
    return v
  })
  await store.refresh()
  let tree = m.VersionSection({ store })
  const textContent = collectText(tree).join(' ')
  for (const sha of ['1af856a5', '3c6dfbd8', 'a61d6a39', '61a9fa1b', '355ef7a4', '081099bb']) {
    assert.ok(!textContent.includes(sha), `unexpected git hash ${sha} in rendered text: ${textContent}`)
  }
  assert.equal(findAll(tree, n => n.type === 'code').length, 0)
  assert.equal(findAll(tree, n => n.type === 'dl').length, 0)
  const bullets = findAll(tree, n => n.props?.className === 'hs-bullet')
  assert.equal(bullets.length, 3)
  assert.equal(bullets[0].props['data-impact'], 'unblock')
  assert.equal(bullets[1].props['data-impact'], 'unblock')
  assert.equal(bullets[2].props['data-impact'], 'change')

  // Waiting on 3 cron blockers: names shown, Stop and Stop all wired.
  v = {
    ...v,
    progress: { state: 'draining', state_elapsed_s: 30, cap_s: 120 },
    force_request: { requested_at: 1 },
    blockers: [
      { key: 'cron:default:c55cc0975f38', kind: 'cron', id: 'c55cc0975f38', execution_id: 'ex1', profile: 'default', label: 'Stale ask watcher', detail: 'Scheduled job · running 4m', action: 'stop', action_label: 'Stop' },
      { key: 'cron:default:f58038cae3fb', kind: 'cron', id: 'f58038cae3fb', execution_id: 'ex2', profile: 'default', label: 'Benchmark email sync', detail: 'Scheduled job · running 2m', action: 'stop', action_label: 'Stop' },
      { key: 'cron:default:d527f9d70dd8', kind: 'cron', id: 'd527f9d70dd8', execution_id: 'ex3', profile: 'default', label: 'Channel request pull', detail: 'Scheduled job · running 1m', action: 'stop', action_label: 'Stop' }
    ]
  }
  await store.refresh()
  tree = m.VersionSection({ store })
  const btn = findAll(tree, n => n.props?.className === 'hs-upd')[0]
  assert.equal(btn.props.disabled, true)
  assert.equal(findAll(btn, n => n.props?.className === 'hs-upd-label')[0].props.children, 'Waiting on 3 background jobs…')
  const stopBtns = findAll(tree, n => n.props?.className === 'hs-blk-btn')
  assert.equal(stopBtns.length, 3)
  const stopAllBtn = findAll(tree, n => n.props?.className === 'hs-blk-all')[0]
  assert.equal(stopAllBtn.props.children, 'Stop all (3)')

  // Click single Stop on api:3 -> hits /api/plugins/core-update/blocker
  await stopBtns[0].props.onClick()
  assert.ok(calls.some(c => c.path === '/api/plugins/core-update/blocker' && c.body?.action === 'stop' && c.body?.id === 'c55cc0975f38'))

  // Click Stop all on api:2 (unrestarted backend) -> falls back to core /api/cron/jobs/<id>/cancel
  apiLevel = 2
  calls.length = 0
  await store.refresh()
  await stopAllBtn.props.onClick()
  const cronCancels = calls.filter(c => c.path.startsWith('/api/cron/jobs/') && c.method === 'POST')
  assert.equal(cronCancels.length, 3)

  // Error banner still renders when operation fails
  v = { running_turns: 0, operation: { phase: 'failed', reason: 'attested updater refused' } }
  await store.refresh()
  tree = m.VersionSection({ store })
  assert.equal(findAll(tree, n => n.props?.role === 'status')[0].props.children, 'attested updater refused')
  assert.equal(store.active(), false)
})

test('idle app-only updates show all Waiting on rows and Stop all instead of a terse status line', async () => {
  const v = {
    version_status: 'App update ready · restarts Desktop to finish',
    commits: 0,
    changes: [],
    desktop_swap_pending: true,
    summary: { bullets: ['Finishes updating the Hermes Desktop app when it restarts'] },
    human_deferral: 'Building Desktop app update +2 more',
    blockers: [
      { key: 'build:desktop', kind: 'build', id: 'desktop', profile: 'default', label: 'Building Desktop app update', detail: 'Preparing the new app bundle', action: null, action_label: null },
      { key: 'cron:default:job-one', kind: 'cron', id: 'job-one', execution_id: 'run-one', profile: 'default', label: 'Scheduled inbox check', detail: 'Scheduled job · running 2m', action: 'stop', action_label: 'Stop' },
      { key: 'cron:default:job-two', kind: 'cron', id: 'job-two', execution_id: 'run-two', profile: 'default', label: 'Scheduled task digest', detail: 'Scheduled job · running 1m', action: 'stop', action_label: 'Stop' }
    ]
  }
  const calls = []
  const store = m.createVersionStore(async o => {
    calls.push(o)
    if (o.path.endsWith('/ping')) return { api: 3 }
    if (o.method === 'POST') return { ok: true, stopped: 2 }
    return v
  })
  await store.refresh()
  assert.equal(m.updateProgress(v).phase, 'idle')
  const tree = m.VersionSection({ store })
  const regions = findAll(tree, n => n.props?.role === 'region' && n.props?.['aria-label'] === 'Waiting on')
  assert.equal(regions.length, 1)
  const rows = findAll(regions[0], n => n.props?.className === 'hs-blk-row')
  assert.equal(rows.length, 3)
  assert.deepEqual(rows.map(row => findAll(row, n => n.props?.className === 'hs-blk-name')[0].props.children),
    ['Building Desktop app update', 'Scheduled inbox check', 'Scheduled task digest'])
  const stopButtons = findAll(regions[0], n => n.type === 'button' && n.props?.className === 'hs-blk-btn')
  assert.equal(stopButtons.length, 2)
  assert.ok(stopButtons.every(b => b.props.children === 'Stop' && b.props.disabled === false))
  const stopAll = findAll(regions[0], n => n.type === 'button' && n.props?.className === 'hs-blk-all')[0]
  assert.equal(stopAll.props.children, 'Stop all (2)')
  assert.equal(stopAll.props.disabled, false)
  assert.equal(findAll(tree, n => n.props?.role === 'status').length, 0)
  assert.ok(!collectText(tree).join(' ').includes(v.human_deferral))
  await stopButtons[0].props.onClick()
  await stopAll.props.onClick()
  assert.ok(calls.some(c => c.path.endsWith('/blocker') && c.method === 'POST' && c.body?.action === 'stop' && c.body?.id === 'job-one'))
  assert.ok(calls.some(c => c.path.endsWith('/blocker') && c.method === 'POST' && c.body?.action === 'stop_all'))
})

test('app-only changes use the legacy human summary path without hashes or raw subjects', () => {
  const subject = 'fix(desktop): a subscription-quota wall is exhaustion, not first-run setup'
  const app_changes = [{ sha: '0123456789abcdef0123456789abcdef01234567', subject, at: '2026-11-28T10:00:00Z' }]
  const bullets = m.summaryBullets({ changes: [], app_changes, desktop_swap_pending: true })
  assert.ok(bullets.length > 0)
  assert.notDeepEqual(bullets, ['Finishes updating the Hermes Desktop app when it restarts'])
  assert.deepEqual(bullets, m.summaryBullets({ changes: app_changes }))
  const text = bullets.join(' ')
  assert.match(text, /subscription-quota/)
  assert.match(text, /exhaustion/)
  assert.doesNotMatch(text, /[0-9a-f]{7,}/i)
  assert.ok(!text.includes(subject))
  assert.deepEqual(m.summaryBullets({ changes: [], app_changes: [], desktop_swap_pending: true }),
    ['Finishes updating the Hermes Desktop app when it restarts'])
})

test('an up-to-date idle payload never shows Waiting on even when blockers are present', async () => {
  const v = {
    commits: 0, changes: [], desktop_swap_pending: false,
    blockers: [{ key: 'cron:default:job-one', kind: 'cron', id: 'job-one', label: 'Unrelated background job', action: 'stop', action_label: 'Stop' }]
  }
  const store = m.createVersionStore(async o => o.path.endsWith('/ping') ? { api: 3 } : v)
  await store.refresh()
  assert.equal(m.updateProgress(v).phase, 'idle')
  const tree = m.VersionSection({ store })
  assert.equal(findAll(tree, n => n.props?.['aria-label'] === 'Waiting on').length, 0)
  assert.equal(findAll(tree, n => n.props?.className === 'hs-blk-row').length, 0)
  assert.equal(findAll(tree, n => n.props?.className === 'hs-blk-all').length, 0)
})

test('idle pending backend or app-change counts also expose Waiting on', async () => {
  for (const pending of [{ commits: 1 }, { commits: 0, app_changes: [{ subject: 'fix(desktop): restore sign in' }] }]) {
    const v = {
      ...pending, changes: [], desktop_swap_pending: false,
      blockers: [{ key: 'build:desktop', kind: 'build', id: 'desktop', label: 'Building Desktop app update', action: null }]
    }
    const store = m.createVersionStore(async o => o.path.endsWith('/ping') ? { api: 3 } : v)
    await store.refresh()
    assert.equal(m.updateProgress(v).phase, 'idle')
    assert.equal(findAll(m.VersionSection({ store }), n => n.props?.['aria-label'] === 'Waiting on').length, 1)
  }
})

test('legacy deferral_reason strings drop gateway daemon noise and keep English words like defaced', () => {
  const v = {
    progress: { state: 'draining', state_elapsed_s: 15, cap_s: 60 },
    deferral_reason: 'cron:c55cc0975f38; cron:f58038cae3fb; gateway .hermes pid=23468: active=4 units=4 (cron,managed)'
  }
  const blockers = m.deriveBlockers(v)
  assert.equal(blockers.length, 2)
  assert.ok(blockers.every(b => b.kind === 'cron' && b.action === 'stop'))
  assert.equal(m.stripHashes('Fix defaced layout at a61d6a3958 [author] (t_01a20505d1103ebf) PR #42'), 'Fix defaced layout at')
})

test('Waiting on rows never show git hashes from chat or card titles, even when a title is cut mid-hash', async () => {
  // Label shapes from a recorded Mac payload: agent-written card titles embed a short hash, and the
  // stored chat title derived from one is cut mid-hash ("57…") before its " #3" suffix.
  const turnTitle = 'Watch: check the real update panel on the MacBook at the next Desktop app update (hub-status 57… #3'
  const cardTitle = 'Watch: check the real update panel on the MacBook at the next Desktop app update (hub-status 57ec7724)'
  const v = {
    state: 'building', commits: 0, changes: [], desktop_swap_pending: true,
    app_changes: [{ subject: 'fix(desktop): pinned sessions resolve in the project tree' }],
    human_deferral: `${cardTitle} +3 more`,
    blockers: [
      { key: 'build:desktop', kind: 'build', id: 'desktop', profile: 'default', label: 'Building Desktop app update', detail: 'Compiling and signing in the background', action: null, action_label: null },
      { key: 'turn:default:20261129_120000_ab12cd', kind: 'turn', id: '20261129_120000_ab12cd', profile: 'default', holder: 'proc:turn:platform=desktop', label: turnTitle, detail: 'Active chat · running', action: 'force', action_label: 'Pause & update' },
      { key: 'kanban:default:t_01a224a3eccbc50f', kind: 'kanban', id: 't_01a224a3eccbc50f', profile: 'default', label: cardTitle, detail: 'Card worker · running 69356409f915', action: 'force', action_label: 'Skip wait' },
      { key: 'turn:default:s_hash_only', kind: 'turn', id: 's_hash_only', profile: 'default', label: 'a61d6a3958 (t_01a20505d1103ebf)', detail: 'Active chat · running', action: 'force', action_label: 'Pause & update' }
    ]
  }
  const blockers = m.deriveBlockers(v)
  // Actions still target the real ids; only the display text is cleaned.
  assert.deepEqual(blockers.map(b => [b.key, b.id, b.kind, b.action, b.action_label]),
    v.blockers.map(b => [b.key, b.id, b.kind, b.action, b.action_label]))
  assert.equal(blockers[1].holder, 'proc:turn:platform=desktop')
  assert.deepEqual(blockers.map(b => b.label), [
    'Building Desktop app update',
    'Watch: check the real update panel on the MacBook at the next Desktop app update (hub-status… #3',
    'Watch: check the real update panel on the MacBook at the next Desktop app update (hub-status)',
    'Active chat'
  ])
  assert.equal(blockers[2].detail, 'Card worker · running')
  assert.equal(blockers[0].detail, 'Compiling and signing in the background')

  const store = m.createVersionStore(async o => o.path.endsWith('/ping') ? { api: 3 } : v)
  await store.refresh()
  assert.equal(store.$message.get(), 'Watch: check the real update panel on the MacBook at the next Desktop app update (hub-status) +3 more')
  const tree = m.VersionSection({ store })
  const region = findAll(tree, n => n.props?.role === 'region' && n.props?.['aria-label'] === 'Waiting on')[0]
  assert.ok(region, 'Waiting on region renders')
  assert.equal(findAll(region, n => n.props?.className === 'hs-blk-row').length, 4)
  const shown = [
    ...collectText(region),
    ...findAll(region, n => typeof n.props?.title === 'string').map(n => n.props.title)
  ].join(' | ')
  assert.doesNotMatch(shown, /\b(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b/i)
  assert.doesNotMatch(shown, /\b(?=[0-9a-f]*\d)[0-9a-f]+…/i)
  assert.doesNotMatch(shown, /\bt_[0-9a-z]{8,}/i)
  assert.match(shown, /Pause & update/)
  assert.match(shown, /Skip wait/)
})

test('statusNotes: missing sampler is a loud warning; last exit reason is surfaced', () => {
  const off = m.statusNotes({ sampler: false, sampler_heartbeat_age_s: 7200, last_exit: { text: 'restart requested (exit 75)', ts: NOW / 1000 - 600 } }, NOW)
  assert.equal(off.samplerDown, true)
  assert.match(off.samplerText, /NOT running.*2h 0m ago/)
  assert.match(off.lastExit, /Last gateway exit: restart requested \(exit 75\)/)
  const noHb = m.statusNotes({ sampler: false, sampler_heartbeat_age_s: null }, NOW)
  assert.equal(noHb.samplerDown, true)
  assert.doesNotMatch(noHb.samplerText, /heartbeat/)
  const on = m.statusNotes({ sampler: true, last_exit: null }, NOW)
  assert.deepEqual(on, { samplerDown: false, samplerText: null, lastExit: null })
  assert.equal(m.statusNotes(null, NOW).samplerDown, false)
})
