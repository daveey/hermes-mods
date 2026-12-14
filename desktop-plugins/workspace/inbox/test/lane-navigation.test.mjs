import assert from 'node:assert/strict'
import { register } from 'node:module'
import { test } from 'node:test'

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,' + encodeURIComponent(
    'export const SIDEBAR_SECTIONS_AREA = "sidebar.sections"; export const host = { state: {} }; export const atom = v => { let x = v; return { get: () => x, set: n => { x=n } } };'), shortCircuit: true }
  return next(spec, ctx)
}`))
const { host, atom } = await import('@hermes/plugin-sdk')
const { createLaneNavigation } = await import('../client-lane-navigation.js')
const { createLaneSessions } = await import('../client-lane-sessions.js')
const deferred = () => {
  let resolve, reject
  const promise = new Promise((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}
const flush = () => new Promise(resolve => setImmediate(resolve))

function fixture({ cached = 'standing' } = {}) {
  const opened = [], errors = [], ensures = []
  host.openSession = sid => {
    const pending = deferred()
    opened.push({ sid, ...pending })
    return pending.promise
  }
  host.notifyError = (error, title) => errors.push({ error, title })
  const state = {
    $loopsGateway: atom('local'), $loopsData: atom({ loops: [{ lane: 'alpha', session_id: cached }] }),
    $laneSessionsByLane: atom({}), $selectedLoopLane: atom(''), $lastSessionRoute: atom('/old'),
    $laneDeckOpen: atom(false), $laneDeckAutoHidden: atom(false), $laneDeckMode: atom('detail'),
    $loopsMode: atom('detail'),
    ctx: { storage: { set() {} }, rest: () => { const pending = deferred(); ensures.push(pending); return pending.promise } },
    fetchLoopView() {}, loopsRestOpts: opts => opts, emitLaneDeckChanged() {}
  }
  const sessions = createLaneSessions(state)
  const navigation = createLaneNavigation({ ...state, ...sessions })
  return { ...state, ...navigation, opened, errors, ensures }
}

for (const cpFirst of [false, true]) test(`cached host rejection is reported when CP confirms same SID (CP first=${cpFirst})`, async () => {
  const f = fixture()
  f.selectSidebarLane('alpha')
  assert.equal(f.opened.length, 1, 'cached chat opens before CP returns')
  if (cpFirst) { f.ensures[0].resolve({ session_id: 'standing' }); await flush() }
  f.opened[0].reject(new Error('host unavailable'))
  await flush()
  if (!cpFirst) { f.ensures[0].resolve({ session_id: 'standing' }); await flush() }
  assert.equal(f.errors.length, 1)
  assert.equal(f.errors[0].title, 'Could not open lane chat')
  assert.equal(f.opened.length, 1, 'no redundant reopen after confirmation')
})

for (const cached of ['standing', '']) test(`confirmed changed/uncached SID open failure is reported (cached=${cached})`, async () => {
  const f = fixture({ cached })
  f.selectSidebarLane('alpha')
  if (cached) f.opened[0].resolve()
  f.ensures[0].resolve({ session_id: 'rebound' })
  await flush()
  assert.equal(f.opened.at(-1).sid, 'rebound')
  f.opened.at(-1).reject(new Error('host unavailable'))
  await flush()
  assert.equal(f.errors.length, 1)
})

test('successful cached confirmation and rebind open without errors', async () => {
  for (const sid of ['standing', 'rebound']) {
    const f = fixture()
    f.selectSidebarLane('alpha')
    f.opened[0].resolve()
    f.ensures[0].resolve({ session_id: sid })
    await flush()
    assert.deepEqual(f.opened.map(o => o.sid), sid === 'standing' ? ['standing'] : ['standing', 'rebound'])
    if (sid === 'rebound') f.opened[1].resolve()
    await flush()
    assert.deepEqual(f.errors, [])
  }
})

for (const phase of ['cached', 'rebound']) for (const newerLane of ['alpha', 'beta']) {
  test(`superseded ${phase} rejection cannot notify or reopen over newer ${newerLane} click`, async () => {
    const f = fixture()
    f.selectSidebarLane('alpha')
    if (phase === 'rebound') {
      f.opened[0].resolve()
      f.ensures[0].resolve({ session_id: 'rebound' })
      await flush()
    }
    const oldOpen = f.opened.at(-1)
    f.selectSidebarLane(newerLane, { openChat: false })
    oldOpen.reject(new Error('late failure'))
    if (phase === 'cached') f.ensures[0].resolve({ session_id: 'rebound' })
    await flush()
    assert.equal(f.$selectedLoopLane.get(), newerLane)
    assert.deepEqual(f.errors, [])
    assert.equal(f.opened.length, phase === 'cached' ? 1 : 2)
  })
}
