// node --test: hub-status collector health — alert rule, popover section, minute poll and the amber chip tint.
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
  if (spec === 'react/jsx-runtime') return { url: 'data:text/javascript,export const jsx=(type,props,key)=>({type,props,key});export const jsxs=(type,props,key)=>({type,props,key})', shortCircuit: true }
  return next(spec, ctx)
}`))
const m = await import('../plugin.js')
const host = globalThis.__host
const tick = () => new Promise(r => setTimeout(r, 5))

test('collector health: alerts only on critical errors or stale > 10 min, never-reported counts', () => {
  const h = { collectors: [
    { name: 'aurora', status: 'ok', age_s: 0, critical: true },
    { name: 'workers', status: 'stale', age_s: 300, critical: true }, // stale but under 10 min
    { name: 'token_ingest', status: 'stale', age_s: 101_000, critical: true, label: 'Token usage ingest' },
    { name: 'ci_collector', status: 'error', age_s: 25, critical: true, label: 'CI runner collector' },
    { name: 'hub_sync', status: 'stale', age_s: null, critical: true },
    { name: 'oauth_usage', status: 'stale', age_s: 99_999, critical: false }
  ] }
  assert.deepEqual(m.collectorAlerts(h).map(c => c.name), ['token_ingest', 'ci_collector', 'hub_sync'])
  const s = m.collectorSummary(h)
  assert.equal(s.warn, true)
  assert.equal(s.text, '1 of 6 ok')
  assert.equal(s.tooltip, '3 collectors stalled: Token usage ingest, CI runner collector, hub_sync')
  assert.equal(m.collectorSummary({ collectors: [{ name: 'a', status: 'ok', critical: true }] }).warn, false)
  assert.equal(m.collectorSummary(null).warn, false)
  assert.equal(m.collectorAge({ age_s: 45497 * 60 }), '31d 14h ago')
  assert.equal(m.collectorAge({ age_s: null }), 'never')
})

test('collector section renders one row per collector with status, detail and age; local fallback says so', () => {
  const h = { source: 'local', collectors: [
    { name: 'aurora', label: 'Aurora control plane', status: 'error', age_s: null, detail: 'control plane unreachable', critical: true },
    { name: 'hub_sync', label: 'hub-sync replica', status: 'ok', age_s: 57, detail: 'lag 57s', critical: true }
  ] }
  const tree = m.CollectorSection({ health: h })
  assert.equal(tree.props['data-slot'], 'hub-collectors')
  const [head, ...rows] = tree.props.children
  assert.match(head.props.children[1].props.children, /^1 of 2 ok · control plane unreachable/)
  assert.deepEqual(rows.map(r => [r.props['data-collector'], r.props['data-status']]), [['aurora', 'error'], ['hub_sync', 'ok']])
  assert.equal(rows[0].props.children[2].props.children, 'error · never')
  assert.equal(rows[1].props.children[2].props.children, '57s ago')
  assert.equal(m.CollectorSection({ health: null }), null)
})

test('register: collector health is polled each minute and a stall tints the chip amber, not red', async () => {
  const timers = []
  const regs = []
  let health = { collectors: [{ name: 'aurora', status: 'ok', age_s: 0, critical: true }] }
  let fail = false
  host.state.gateways = { get: () => [{ id: 'hermes-hub', kind: 'ssh' }] }
  const calls = []
  m.default.register({
    rest: async (path, opts) => {
      calls.push([path, opts.connectionId, opts.passive])
      if (path === '/status') return { state: 'up', since: Date.now() / 1000 - 60, reason: 'running' }
      if (path === '/collector-health') { if (fail) throw new Error('404: Not Found'); return health }
      return { events: [] }
    },
    setInterval: (fn, ms) => { timers.push([fn, ms]); return () => {} },
    storage: { get: (k, f) => f, set: () => {} },
    register: c => regs.push(c),
    onDispose: () => {}
  })
  await tick()
  assert.ok(calls.some(c => c[0] === '/collector-health' && c[1] === 'hermes-hub' && c[2] === true))
  const el = () => { const t = regs[0].data.icon; return t.type({ ...t.props }).props.children[0].props.children }
  assert.equal(el().props['data-collectors'], 'ok')
  health = { collectors: [{ name: 'token_ingest', label: 'Token usage ingest', status: 'stale', age_s: 3600, critical: true }] }
  const poll = timers.find(t => t[1] === m.HEALTH_POLL_MS)[0]
  poll(); await tick()
  const chip = el()
  assert.equal(chip.props['data-collectors'], 'warn')
  assert.equal(chip.props['data-state'], 'up') // the hub itself is still up: amber, never red
  assert.match(chip.props.title, /1 collector stalled: Token usage ingest/)
  fail = true // an old hub backend (404) keeps the last answer instead of clearing the tint
  poll(); await tick()
  assert.equal(el().props['data-collectors'], 'warn')
})
