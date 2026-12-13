// Transport tests: cache hub models without interpreting raw task/card fields.
import { test, beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import { register } from 'node:module'
register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
 if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,export const COMPOSER_AREAS={top:"composer.top"};const a=v=>({get:()=>v});export const host={state:{focusedStoredSessionId:a("S1"),focusedSessionOwner:a({connectionId:"C1",profile:"default"}),connectionId:a("C1"),profile:a("default")}};export const useValue=()=>null', shortCircuit: true }
 if (spec === 'react' || spec === 'react/jsx-runtime') return { url: 'data:text/javascript,export const useEffect=fn=>globalThis.__panelEffects?.push(fn);export const useState=v=>[v,()=>{}];export const jsx=(type,props)=>({type,props});export const jsxs=jsx', shortCircuit: true }
 return next(spec, ctx)
}
export async function load(u,c,n) {
 if(u.endsWith('/view.js')) { const fs=await import('node:fs/promises');return {format:'module',source:await fs.readFile(new URL(u),'utf8'),shortCircuit:true} }
 return n(u,c)
}`))
const memoryStorage = () => {
 const data = new Map()
 return { getItem: k => data.get(k) || null, setItem: (k,v) => data.set(k,String(v)) }
}
globalThis.window = { localStorage: memoryStorage() }
const m = await import('../view.js')
const projection = await import('../aurora-projection.js')
test('mounted session-panel records RUM for a qualified hydrated model', async () => {
 const { host } = await import('@hermes/plugin-sdk')
 const samples = [], effects = []
 host.rum = { action: (...a) => samples.push(a) }
 projection.ingestBundle('C1', 'default', { session: 'S1', model: model('S1') })
 globalThis.__panelEffects = effects
 m.Panel()
 // Timing effects follow transport effects; avoid starting transport timers in this hook harness.
 effects.at(-2)(); effects.at(-1)(); effects.at(-1)()
 assert.equal(samples.length, 1)
 assert.equal(samples[0][0], 'session_panel_load')
 assert.ok(samples[0][1] >= 0)
 delete globalThis.__panelEffects; delete host.rum
})

test('covered session panel starts timing only when revealed and cancels on cover/unmount', async () => {
 const { host } = await import('@hermes/plugin-sdk')
 const samples = []
 host.rum = { action: (...a) => samples.push(a) }
 projection.ingestBundle('C1', 'default', { session: 'S1', model: model('S1') })
 const effectsFor = covered => {
   window.__hermesLaneDeckCoversSession = () => covered
   const effects = []; globalThis.__panelEffects = effects; m.Panel(); return effects
 }
 const hidden = effectsFor(true)
 hidden.at(-2)(); hidden.at(-1)()
 assert.equal(samples.length, 0)
 const visible = effectsFor(false)
 const cleanup = visible.at(-2)(); visible.at(-1)(); visible.at(-1)()
 assert.equal(samples.length, 1)
 assert.equal(samples[0][0], 'session_panel_load')
 cleanup()
 visible.at(-1)()
 assert.equal(samples.length, 1)
 delete window.__hermesLaneDeckCoversSession; delete globalThis.__panelEffects; delete host.rum
})

test('panel facade and projection module share exact transport and cache identity', () => {
 for (const name of ['cachedModel', 'ingestBundle', 'feedCatchUp', 'feedPeek', 'feedPass', 'onFeedEvent', 'requestRefresh']) {
  assert.equal(m[name], projection[name], name)
 }
 const route = { connectionId: 'shared', profile: 'default', session: 'identity' }
 const health = { asks_ok: true }
 projection.ingestBundle(route.connectionId, route.profile, { session: route.session, model: model('identity'), panel_health: health })
 assert.equal(m.cachedModel(route), projection.cachedModel(route))
 assert.equal(projection.healthCache.get(projection.routeKey(route)), health)
 m.resetFeedForTests()
 assert.equal(projection.cachedModel(route), null)
 assert.equal(projection.healthCache.size, 0)
})
const route = (session = 'S1', connectionId = 'C1', profile = 'default') => ({ connectionId, profile, session })
const model = revision => ({ version: 1, revision, header: { state: 'hub says waiting', counts: {}, pips: [] }, sections: Object.fromEntries(['needs_you', 'stuck', 'running', 'waiting', 'ready', 'done'].map(s => [s, []])) })
const bundle = (session = 'S1', revision = 'r1') => ({ session, model: model(revision), tasks: [{ status: 'running' }], cards: { arbitrary: { human_request: 'ignored' } } })
const target = (sessions = ['S1']) => ({ connectionId: 'C1', profile: 'default', sessions })
const answer = (extra = {}) => ({ feed: 'hub:1', profile: 'default', epoch: 'E1', rev: 3, bundles: {}, ...extra })
const push = extra => m.onFeedEvent({ payload: { feed: 'hub:1', profile: 'default', epoch: 'E1', bundles: {}, ...extra } })
const settle = () => new Promise(r => setTimeout(r, 0))
test('mounted panel leases only the focused chat and releases on unmount', async () => {
 const off = m.watchPanel(route('FOCUSED', 'C2', 'work'))
 await settle()
 assert.equal(calls.length, 1)
 assert.equal(calls[0].connectionId, 'C2')
 assert.equal(calls[0].profile, 'work')
 assert.deepEqual(calls[0].body.sessions, [])
 assert.equal(calls[0].body.visible_session, 'FOCUSED')
 const subscriber = calls[0].body.subscriber
 off()
 await settle()
 assert.equal(calls.length, 2)
 assert.equal(calls[1].body.subscriber, subscriber)
 assert.equal(calls[1].body.visible_session, null)
})
let calls, reply
beforeEach(() => {
 m.resetFeedForTests(); window.localStorage = memoryStorage(); calls = []; reply = () => answer()
 window.hermesDesktop = { api: async req => { calls.push(req); return reply(req) } }
})
test('canonical refresh application preserves freshness and rejects older owner-scoped models', async () => {
 await m.feedCatchUp(target())
 const freshness = { trusted: true, computed_at: 123 }
 const original = { ...bundle(), model: { ...model('new'), freshness } }
 assert.equal(projection.applyDecisionRefresh(route(), { ...answer({ rev: 9 }), bundle: original }), true)
 assert.equal(projection.applyDecisionRefresh(route(), { ...answer({ rev: 8 }), bundle: bundle('S1', 'old') }), false)
 assert.equal(m.cachedModel(route()).revision, 'new')
 assert.equal(projection.applyDecisionRefresh(route(), { ...answer({ rev: 10 }), bundle: bundle('S1', 'updated') }), true)
 assert.equal(m.cachedModel(route()).freshness, freshness)
 assert.equal(m.feedVouches(route()), false, 'HTTP application alone never establishes live trust')
 assert.equal(m.cachedModel(route('S1', 'other')), null)
})
test('canonical refresh application refuses malformed, changed-feed and unavailable responses', async () => {
 await m.feedCatchUp(target())
 const good = { ...answer(), bundle: bundle() }
 for (const bad of [
  { ...good, feed: undefined }, { ...good, feed: 'another' }, { ...good, epoch: 'other' },
  { ...good, rev: 1.5 }, { ...good, bundle: bundle('other') },
  { ...good, bundle: { ...bundle(), model: { ...model('unavailable'), diagnostics: ['aurora asks unavailable'] } } }
 ]) assert.throws(() => projection.applyDecisionRefresh(route(), bad))
 assert.equal(m.cachedModel(route()), null)
})
test('catch-up caches only the supplied model, with no claim of live transport', async () => {
 reply = () => answer({ bundles: { S1: bundle() } })
 assert.equal(await m.feedCatchUp(target()), true)
 assert.deepEqual(m.cachedModel(route()), model('r1'))
 assert.equal(m.feedIsLive(route()), false)
 assert.equal(calls.length, 1)
 assert.equal(calls[0].body.response_encoding, 'gzip', 'catch-up negotiates lossless transport through the body')
})
test('cache is qualified by connection, profile and stored session', () => {
 for (const r of [route(), route('S2'), route('S1', 'C2'), route('S1', 'C1', 'work')]) {
  m.ingestBundle(r.connectionId, r.profile, bundle(r.session, JSON.stringify(r)))
 }
 assert.equal(m.cachedModel(route('missing')), null)
 for (const r of [route(), route('S2'), route('S1', 'C2'), route('S1', 'C1', 'work')]) assert.equal(m.cachedModel(r).revision, JSON.stringify(r))
})
test('missing/unsupported models invalidate their own scope without raw fallback', () => {
 m.ingestBundle('C1', 'default', bundle()); m.ingestBundle('C1', 'default', bundle('S2'))
 for (const raw of [{ session: 'S1', tasks: [{ status: 'running' }] }, { session: 'S1', model: { version: 2 } }]) {
  m.ingestBundle('C1', 'default', raw)
  assert.equal(m.cachedModel(route()), null)
  assert.ok(m.cachedModel(route('S2')))
 }
 assert.equal(m.ingestBundle('', 'default', bundle()), false)
})
test('model cache holds a whole warm sidebar and is bounded', () => {
 assert.ok(m.MODEL_CACHE_MAX >= 2 * m.WARM_MAX)
 for (let i = 0; i <= m.MODEL_CACHE_MAX; i++) m.ingestBundle('C1', 'default', bundle(`S${i}`))
 assert.equal(m.cachedModel(route('S0')), null)
 assert.ok(m.cachedModel(route('S1'))); assert.ok(m.cachedModel(route(`S${m.MODEL_CACHE_MAX}`)))
})
test('first heartbeat makes feed live and requests a full catch-up; models never tick locally', async () => {
 reply = () => answer({ bundles: { S1: bundle() } }); await m.feedCatchUp(target())
 const before = m.cachedModel(route())
 push({ heartbeat: true, rev: 3, fresh: ['S1'] }); await settle(); await settle()
 assert.equal(m.feedIsLive(route()), true)
 assert.equal(calls.at(-1).body.since, 0)
 assert.deepEqual(m.cachedModel(route()), before)
 assert.equal(m.feedIsLive(route(), Date.now() + m.FEED_STALE_MS + 1), false)
})
for (const why of ['404', 'profile_unsupported']) test(`unsupported feed renders a route-qualified alert: ${why}`, async () => {
 reply = () => { if (why === '404') throw Error('404: Not Found'); return { profile_unsupported: true } }
 await m.feedCatchUp(target())
 const panel = m.Panel()
 // The alert sits in the panel's bounded frame body, beside the (here absent) decision companion.
 assert.equal(panel.props['data-panel-frame'], 'bare')
 const alert = panel.props.children.props.children[0]
 assert.equal(alert.props.role, 'alert')
 assert.match(alert.props.children, /isn't served for profile default on C1/)
 assert.ok(!JSON.stringify(panel).includes('taking longer'))
 assert.equal(m.covers(route()), false)
 assert.equal(m.covers(route('S1', 'C2')), false, 'no model on another gateway')
 m.ingestBundle('C1', 'default', bundle())
 assert.equal(m.covers(route()), false, 'unsupported feed overrides old cached data')
 assert.equal(m.Panel().props.children.props.children[0].props.role, 'alert')
 m.ingestBundle('C2', 'work', bundle())
 assert.equal(m.covers(route('S1', 'C2', 'work')), true, 'coverage is route-qualified')
 await m.feedCatchUp(target(), { nowMs: Date.now() + 11 * 60_000 })
 reply = () => answer({ bundles: { S1: bundle() } })
 await m.feedCatchUp(target(), { nowMs: Date.now() + 22 * 60_000 })
 assert.equal(m.covers(route()), true, 'recovered supported feed covers again')
})
test('404/unsupported profile backs off; transient failures are retried', async () => {
 reply = () => { throw Error('404: Not Found') }
 assert.equal(await m.feedCatchUp(target()), false); assert.equal(await m.feedCatchUp(target()), false)
 assert.equal(calls.length, 1)
 m.resetFeedForTests(); reply = () => ({ profile_unsupported: true })
 assert.equal(await m.feedCatchUp(target()), false); assert.equal(await m.feedCatchUp(target()), false)
 assert.equal(calls.length, 2)
 m.resetFeedForTests(); reply = () => { throw Error('timeout') }
 assert.equal(await m.feedCatchUp(target()), false); assert.equal(await m.feedCatchUp(target()), false)
 assert.equal(calls.length, 4)
})
test('ordered pushes apply; duplicates and other gateway/profile pushes are ignored', async () => {
 await m.feedCatchUp(target())
 push({ prev: 3, rev: 4, fresh: ['S1'], bundles: { S1: bundle('S1', 'r4') } }); await settle()
 assert.equal(m.cachedModel(route()).revision, 'r4')
 push({ prev: 3, rev: 4, bundles: { S1: bundle('S1', 'duplicate') } })
 push({ feed: 'other:1', prev: 4, rev: 5, bundles: { S1: bundle('S1', 'wrong') } })
 push({ profile: 'work', prev: 4, rev: 5, bundles: { S1: bundle('S1', 'wrong') } })
 assert.equal(m.cachedModel(route()).revision, 'r4')
})
test('gaps, name-only batches and new epochs catch up', async () => {
 await m.feedCatchUp(target())
 reply = () => answer({ rev: 7 }); push({ prev: 6, rev: 7 }); await settle()
 assert.equal(calls.at(-1).body.since, 3)
 reply = () => answer({ rev: 8 }); push({ prev: 7, rev: 8, sessions: ['S1'] }); await settle()
 assert.equal(calls.at(-1).body.since, 7)
 reply = () => answer({ epoch: 'E2', rev: 1 }); push({ epoch: 'E2', rev: 1 }); await settle()
 assert.equal(calls.at(-1).body.epoch, null)
})
test('a catch-up older than a meanwhile push cannot overwrite the model', async () => {
 await m.feedCatchUp(target())
 let release
 reply = () => new Promise(r => { release = () => r(answer({ bundles: { S1: bundle('S1', 'old') } })) })
 const slow = m.feedCatchUp(target(['S1', 'S2'])); await settle()
 push({ prev: 3, rev: 4, fresh: ['S1'], bundles: { S1: bundle('S1', 'new') } })
 release(); await slow
 assert.equal(m.cachedModel(route()).revision, 'new')
 await settle(); release(); await settle()
})
test('pending catch-ups merge sessions/flags and never overlap', async () => {
 let inFlight = 0, most = 0
 const releases = []
 reply = () => { inFlight++; most = Math.max(most, inFlight); return new Promise(r => releases.push(() => { inFlight--; r(answer()) })) }
 const first = m.feedCatchUp(target(['S1'])); await settle()
 const all = [first, m.feedCatchUp(target(['S2'])), m.feedCatchUp(target(['S3']), { full: true })]
 for (let i = 0; i < 3; i++) { await settle(); releases.shift()?.() }
 await Promise.all(all)
 assert.equal(calls.length, 2); assert.equal(most, 1)
 assert.deepEqual(calls[1].body.sessions, ['S2', 'S3']); assert.equal(calls[1].body.since, 0)
})
test('cold focus reads only its chat and never advances the shared connection cursor', async () => {
 reply = () => answer({ bundles: { warm: bundle('warm', 'r3') } })
 await m.feedCatchUp(target(['warm']))
 reply = req => answer({ rev: 5, bundles: Object.fromEntries(req.body.sessions.map(s => [s, bundle(s, s === 'warm' ? 'r4' : 'r5')])) })
 await m.feedFocus(route(), { wait: async () => {} })
 assert.deepEqual(calls.at(-1).body, { sessions: ['S1'], since: 0, epoch: 'E1', response_encoding: 'gzip' }, 'one chat, not the whole warm set')
 assert.equal(m.cachedModel(route())?.revision, 'r5')
 assert.equal(m.cachedModel(route('warm'))?.revision, 'r3')
 await m.feedCatchUp(target(['S1', 'warm']))
 assert.equal(calls.at(-1).body.since, 3, 'a focused read must not skip a warm change behind the shared cursor')
 assert.equal(m.cachedModel(route('warm'))?.revision, 'r4')
})
test('cold focus is not queued behind a catch-up in flight', async () => {
 await m.feedCatchUp(target(['warm']))
 let release
 reply = () => new Promise(r => { release = r })
 const slow = m.feedCatchUp(target(['warm'])); await settle()
 reply = () => answer({ bundles: { S1: bundle('S1', 'clicked') } })
 assert.equal(await m.feedFocus(route(), { wait: async () => {} }), true)
 assert.equal(m.cachedModel(route())?.revision, 'clicked')
 release(answer()); await slow
})
test('a peek answered from an older revision fills empty chats but never replaces a newer pushed model', async () => {
 await m.feedCatchUp(target(['S1', 'S2']))
 let release
 reply = () => new Promise(r => { release = () => r(answer({ rev: 3, bundles: { S1: bundle('S1', 'old'), S2: bundle('S2', 'only') } })) })
 const peek = m.feedPeek(target(['S1', 'S2'])); await settle()
 push({ prev: 3, rev: 4, fresh: ['S1'], bundles: { S1: bundle('S1', 'new') } })
 release(); assert.equal(await peek, true)
 assert.equal(m.cachedModel(route()).revision, 'new')
 assert.equal(m.cachedModel(route('S2')).revision, 'only')
})
test('a peek against an unregistered, restarted or other feed applies nothing and asks for a catch-up', async () => {
 assert.equal(await m.feedPeek(target()), null); assert.equal(calls.length, 0)
 await m.feedCatchUp(target())
 for (const other of [{ epoch: 'E2' }, { feed: 'hub:2' }, { reset: true }]) {
  reply = () => answer({ ...other, bundles: { S1: bundle('S1', 'foreign') } })
  assert.equal(await m.feedPeek(target()), null)
  assert.equal(m.cachedModel(route()), null)
 }
 reply = () => { throw Error('503: Session panel starting') }
 assert.equal(await m.feedPeek(target()), false)
})
test('a starting backend (503) is asked again shortly, a bounded number of times', async () => {
 const saved = { ...m.FEED_STARTING }
 Object.assign(m.FEED_STARTING, { retryMs: 1, tries: 3 })
 try {
  let n = 0
  reply = () => { if (++n < 3) throw Error('503: Session panel starting'); return answer({ bundles: { S1: bundle('S1', 'up') } }) }
  assert.equal(await m.feedCatchUp(target()), true)
  assert.equal(calls.length, 3); assert.equal(m.cachedModel(route()).revision, 'up')
  m.resetFeedForTests(); calls = []; reply = () => { throw Error('503: Session panel starting') }
  assert.equal(await m.feedCatchUp(target()), false)
  assert.equal(calls.length, 4, 'the first try and three more, then the periodic pass takes over')
 } finally { Object.assign(m.FEED_STARTING, saved) }
})
test('a pass reads chats that joined the watched set beside the cursor, once', async () => {
 const rows = n => Array.from({ length: n }, (_, i) => ({ id: `side-${i}`, connection_id: 'C1', profile: 'default', last_active: i }))
 let sidebar = rows(2)
 const { host } = await import('@hermes/plugin-sdk')
 host.sessions = { rows: { get: () => sidebar } }
 try {
  reply = req => answer({ bundles: Object.fromEntries(req.body.sessions.map(s => [s, bundle(s, 'first')])) })
  await m.feedPass()
  assert.equal(calls.length, 1, 'first registration is a full read: nothing to peek')
  sidebar = rows(4)
  reply = req => req.body.since ? answer() : answer({ bundles: Object.fromEntries(req.body.sessions.map(s => [s, bundle(s, 'joined')])) })
  await m.feedPass()
  assert.equal(calls.length, 3)
  assert.equal(calls[1].body.since, 3)
  assert.deepEqual(calls[2].body, { sessions: ['side-3', 'side-2'], since: 0, epoch: 'E1', response_encoding: 'gzip' })
  assert.equal(m.cachedModel(route('side-3')).revision, 'joined'); assert.equal(m.cachedModel(route('side-0')).revision, 'first')
  await m.feedPass()
  assert.equal(calls.length, 4, 'already watched: no second peek')
 } finally { delete host.sessions }
})
test('the whole sidebar is kept warm inside one registration', () => {
 const rows = Array.from({ length: 300 }, (_, i) => ({ id: `side-${i}`, connection_id: 'C1', profile: 'default', last_active: i }))
 const t = m.feedTargets(rows)
 assert.equal(t.length, 1)
 assert.ok(t[0].sessions.length >= 150 && t[0].sessions.length <= 200, 'one request carries at most 200 chats')
 assert.equal(t[0].sessions[0], 'S1'); assert.equal(t[0].sessions[1], 'side-299')
})
test('a changed sidebar set re-registers after it settles; re-ordering alone does not', async () => {
 let sidebar = [{ id: 'a', connection_id: 'C1', last_active: 1 }, { id: 'b', connection_id: 'C1', last_active: 2 }]
 const subs = new Set(), timers = []
 let passes = 0
 const off = m.watchSidebar({ get: () => sidebar, subscribe: fn => { subs.add(fn); return () => subs.delete(fn) } },
  { pass: async () => { passes++ }, setTimer: fn => timers.push(fn), clearTimer: () => {} })
 const change = next => { sidebar = next; subs.forEach(fn => fn()); subs.forEach(fn => fn()); const run = timers.splice(0); assert.equal(run.length, 1, 'one settle timer per burst'); run[0]() }
 change([{ id: 'a', connection_id: 'C1', last_active: 9 }, { id: 'b', connection_id: 'C1', last_active: 2 }])
 assert.equal(passes, 0)
 change([...sidebar, { id: 'c', connection_id: 'C1', last_active: 3 }])
 assert.equal(passes, 1)
 off(); assert.equal(subs.size, 0)
 assert.equal(typeof m.watchSidebar(undefined), 'function')
})
test('a cached focus paints without the network and reconciles only while unvouched', async () => {
 reply = () => answer({ bundles: { S1: bundle('S1', 'cached') } }); await m.feedCatchUp(target())
 const before = calls.length
 assert.equal(await m.feedFocus(route()), true); assert.equal(calls.length, before, 'cached: zero requests on the paint path')
 reply = () => answer({ rev: 4, bundles: { S1: bundle('S1', 'current') } })
 assert.equal(await m.feedReconcile(route()), true)
 assert.equal(m.cachedModel(route()).revision, 'current')
 push({ heartbeat: true, rev: 3, fresh: ['S1'] }); await settle(); await settle()
 const vouched = calls.length
 assert.equal(m.feedReconcile(route()), null); assert.equal(calls.length, vouched, 'a vouched model needs no read')
 assert.equal(m.feedReconcile(route('never-cached')), null)
})
test('queued cold focus retains coverage registered by the preceding flight', async () => {
 let release
 reply = () => new Promise(r => { release = r })
 const first = m.feedCatchUp(target(['new-warm'])); await settle()
 const focus = m.feedFocus(route(), { wait: async () => {} })
 reply = req => answer({ rev: 6, bundles: Object.fromEntries(req.body.sessions.map(s => [s, bundle(s, 'r6')])) })
 release(answer({ bundles: { 'new-warm': bundle('new-warm', 'r3') } }))
 await first; await focus
 assert.deepEqual(calls[1].body.sessions, ['S1', 'new-warm'])
 assert.equal(m.cachedModel(route('new-warm')).revision, 'r6')
})
test('cold focus retries an empty registered session beside the cursor', async () => {
 await m.feedCatchUp(target(['S1', 'warm']))
 const waits = []
 reply = req => calls.length < 3 ? answer() : answer({ bundles: { S1: bundle() } })
 const ready = await m.feedFocus(route(), { wait: async ms => waits.push(ms) })
 assert.equal(m.cachedModel(route())?.revision, 'r1', 'empty registration must not suppress model hydration')
 assert.equal(ready, true)
 assert.deepEqual(calls.slice(1).map(c => c.body.sessions), [['S1'], ['S1']])
 assert.ok(calls.slice(1).every(c => c.body.since === 0 && c.body.epoch === 'E1'))
 assert.ok(calls.slice(1).every(c => c.body.response_encoding === 'gzip'), 'focus peeks negotiate too')
 assert.deepEqual(waits, [250])
 await m.feedCatchUp(target(['S1', 'warm']))
 assert.equal(calls.at(-1).body.since, 3, 'the cursor stayed where the last catch-up left it')
})
test('cold focus bounds failed reads, stops on unmount and does not reread a cached model', async () => {
 reply = () => { throw Error('timeout') }
 assert.equal(await m.feedFocus(route(), { wait: async () => {} }), false)
 assert.equal(calls.length, 3, 'not an unbounded polling loop')
 let active = true
 assert.equal(await m.feedFocus(route('S2'), { active: () => active, wait: async () => { active = false } }), false)
 assert.equal(calls.length, 4, 'no retry after focus changes')
 m.ingestBundle('C1', 'default', bundle())
 assert.equal(await m.feedFocus(route()), true)
 assert.equal(calls.length, 4)
})
test('a peek timeout falls through to a full catch-up the same way a missing feed does', async () => {
 await m.feedCatchUp(target(['S1', 'warm']))
 reply = req => {
  if (req.timeoutMs === 5_000) throw Error('timeout')
  return answer({ bundles: { S1: bundle() } })
 }
 assert.equal(await m.feedFocus(route(), { wait: async () => {} }), true)
 assert.equal(m.cachedModel(route())?.revision, 'r1')
 assert.ok(calls.some(c => c.timeoutMs === 15_000 && c.body.since === 0), 'timeout must not skip catch-up')
})
test('cold focus does not retry unsupported feeds', async () => {
 reply = () => { throw Error('404: plugin missing') }
 assert.equal(await m.feedFocus(route(), { wait: async () => {} }), false)
 assert.equal(calls.length, 1)
})

test('warm targets retain recent priority, sidebar recency, dedupe and bounds', () => {
 for (let i = 0; i < 10; i++) m.noteRecent(route(`recent-${i}`))
 const recent = m.readRecent()
 assert.equal(recent.length, m.WARM_RECENT)
 assert.equal(recent[0].session, 'recent-9')
 const rows = Array.from({ length: 30 }, (_, i) => ({ id: `side-${i}`, connection_id: 'C1', profile: 'default', last_active: i }))
 rows.push({ id: 'hidden', connection_id: 'C1', archived: true, last_active: 999 })
 rows.push({ id: 'recent-9', connection_id: 'C1', profile: 'default', last_active: 99 })
 const targets = m.warmTargets(rows)
 assert.deepEqual(targets.slice(0, recent.length), recent)
 assert.equal(targets.filter(r => r.session === 'recent-9').length, 1)
 assert.equal(targets[recent.length].session, 'side-29')
 assert.ok(!targets.some(r => r.session === 'hidden'))
 assert.ok(targets.length <= m.WARM_MAX)
})
test('feed targets group focused, recent and sidebar scopes by connection/profile', () => {
 m.noteRecent(route('S9', 'C2', 'work'))
 const t = m.feedTargets([{ id: 'S7', connection_id: 'C2', profile: 'work', last_active: 5 }, { id: 'S8', connection_id: 'C1', last_active: 4 }, { id: 'hidden', connection_id: 'C1', archived: true }])
 assert.deepEqual(t.find(x => x.connectionId === 'C1').sessions, ['S1', 'S8'])
 assert.deepEqual(t.find(x => x.connectionId === 'C2'), { connectionId: 'C2', profile: 'work', sessions: ['S9', 'S7'] })
})
test('heartbeat freshness is exact-session qualified and matches gateway profile aliases', async () => {
 reply = () => answer({ profile: 'custom' }); await m.feedCatchUp(target(['S1', 'S2']))
 push({ profile: 'custom', heartbeat: true, rev: 3, fresh: ['S1'] }); await settle(); await settle()
 assert.equal(m.feedVouches(route()), true); assert.equal(m.feedVouches(route('S2')), false)
})
test('restored backend revision jumps catch up without resetting its epoch', async () => {
 await m.feedCatchUp(target())
 push({ prev: 3, rev: 4, fresh: ['S1'], bundles: { S1: bundle() } }); await settle()
 const restored = 1000004
 reply = () => answer({ rev: restored + 1, bundles: { S1: bundle('S1', 'restored') } })
 push({ prev: restored, rev: restored + 1, fresh: ['S1'] }); await settle(); await settle()
 assert.equal(calls.at(-1).body.epoch, 'E1'); assert.equal(calls.at(-1).body.since, 4)
 assert.equal(m.cachedModel(route()).revision, 'restored')
 push({ prev: 4, rev: 5, bundles: { S1: bundle('S1', 'retired-process') } })
 assert.equal(m.cachedModel(route()).revision, 'restored')
})
test('older snapshot is ignored while live, reset to after transport expires', async () => {
 reply = () => answer({ rev: 9 }); await m.feedCatchUp(target())
 push({ heartbeat: true, rev: 9, fresh: ['S1'] }); await settle(); await settle()
 reply = () => answer({ rev: 5, bundles: { S1: bundle('S1', 'older') } })
 await m.feedCatchUp(target()); assert.equal(m.cachedModel(route()), null)
 const later = Date.now() + m.FEED_STALE_MS + 1
 await m.feedCatchUp(target(), { nowMs: later })
 assert.equal(calls.at(-1).body.epoch, null)
 assert.equal(m.cachedModel(route()).revision, 'older')
})
test('feedPeek immediately vouches a trusted bundle on a live feed without waiting for a heartbeat', async () => {
 const nowSec = Date.now() / 1000
 const freshBundle = (session, revision, trusted = true, age = 14) => ({
  session,
  model: { ...model(revision), freshness: { trusted, computed_at: nowSec - age, ttl_s: 60 } },
  tasks: []
 })
 await m.feedCatchUp(target(['S1']))
 push({ heartbeat: true, rev: 3, fresh: [] }); await settle(); await settle()
 assert.equal(m.feedIsLive(route()), true)
 assert.equal(m.feedVouches(route()), false)
 // Trusted bundle at rev >= cur.rev immediately adds S1 to cur.fresh.
 reply = () => answer({ rev: 3, bundles: { S1: freshBundle('S1', 'r-fresh', true, 14) } })
 assert.equal(await m.feedPeek(target(['S1'])), true)
 assert.equal(m.cachedModel(route()).revision, 'r-fresh')
 assert.equal(m.feedVouches(route()), true)
 // Untrusted bundle does NOT add a session to cur.fresh.
 reply = () => answer({ rev: 4, bundles: { S2: freshBundle('S2', 'r-stale', false, 90) } })
 assert.equal(await m.feedPeek(target(['S2'])), true)
 assert.equal(m.feedVouches(route('S2')), false)
 // Older rev (< cur.rev) does NOT vouch a session either.
 push({ prev: 3, rev: 5, fresh: ['S1'], bundles: {} })
 reply = () => answer({ rev: 4, bundles: { S3: freshBundle('S3', 'r-older', true, 5) } })
 assert.equal(await m.feedPeek(target(['S3'])), true)
 assert.equal(m.feedVouches(route('S3')), false)
 // Non-integer / NaN rev does NOT vouch a session.
 reply = () => answer({ rev: 'not-a-number', bundles: { S4: freshBundle('S4', 'r-nan', true, 5) } })
 assert.equal(await m.feedPeek(target(['S4'])), true)
 assert.equal(m.feedVouches(route('S4')), false)
 // Invalid model does NOT vouch a session.
 reply = () => answer({ rev: 6, bundles: { S5: { session: 'S5', model: { version: 2, freshness: { trusted: true, computed_at: nowSec, ttl_s: 60 } }, tasks: [] } } })
 assert.equal(await m.feedPeek(target(['S5'])), true)
 assert.equal(m.feedVouches(route('S5')), false)
})
test('feedPeek on an offline feed never marks the feed live or vouched', async () => {
 const nowSec = Date.now() / 1000
 await m.feedCatchUp(target(['S1']))
 assert.equal(m.feedIsLive(route()), false)
 reply = () => answer({ rev: 3, bundles: { S1: { session: 'S1', model: { ...model('r-off'), freshness: { trusted: true, computed_at: nowSec - 5, ttl_s: 60 } }, tasks: [] } } })
 assert.equal(await m.feedPeek(target(['S1'])), true)
 assert.equal(m.feedIsLive(route()), false)
 assert.equal(m.feedVouches(route()), false)
})
test('feedReconcile on a vouched expired model runs feedPeek only and never calls decision-refresh', async () => {
 const nowSec = Date.now() / 1000
 const staleBundle = { session: 'S1', model: { ...model('r-stale'), freshness: { trusted: false, computed_at: nowSec - 90, ttl_s: 60 } }, tasks: [] }
 reply = () => answer({ rev: 3, bundles: { S1: staleBundle } })
 await m.feedCatchUp(target(['S1']))
 push({ heartbeat: true, rev: 3, fresh: ['S1'] }); await settle(); await settle()
 calls.length = 0
 // Even though S1 was in cur.fresh, its model is expired (age 90s > 60s), so feedReconcile peeks via /changes only.
 assert.equal(await m.feedReconcile(route()), true)
 assert.deepEqual(calls.map(c => c.path), ['/api/plugins/session-panel/changes'])
})
test('requestRefresh preserves prior board freshness when response omits freshness, validates feed/epoch/rev/diagnostics, and debounces errors', async () => {
 const nowSec = Date.now() / 1000
 const staleFreshness = { trusted: false, computed_at: nowSec - 90, ttl_s: 60 }
 const staleBundle = { session: 'S1', model: { ...model('r-stale'), freshness: staleFreshness }, tasks: [] }
 reply = () => answer({ rev: 5, bundles: { S1: staleBundle } })
 await m.feedCatchUp(target(['S1']))
 push({ heartbeat: true, rev: 5, fresh: ['S1'] }); await settle(); await settle()
 calls.length = 0
 let t = 100_000
 // 1) decision_projection without model.freshness MUST preserve prior stale board freshness (never launder into fresh!).
 reply = () => ({ feed: 'hub:1', profile: 'default', epoch: 'E1', rev: 6, bundle: { session: 'S1', model: model('r-decision-only'), tasks: [] } })
 assert.equal(await m.requestRefresh(route(), { nowMs: t }), true)
 assert.equal(calls.at(-1).path, '/api/plugins/session-panel/decision-refresh')
 assert.equal(m.cachedModel(route()).revision, 'r-decision-only')
 assert.deepEqual(m.cachedModel(route()).freshness, staleFreshness, 'prior board freshness preserved')
 assert.equal(m.modelFreshness(m.cachedModel(route()), { now: nowSec, vouched: m.feedVouches(route()) }).stale, true)
 // 2) Cooldown blocks immediate retry.
 assert.equal(await m.requestRefresh(route(), { nowMs: t + 1000 }), false)
 assert.equal(calls.length, 1)
 // 3) Backwards clock jump does not permanently wedge cooldown.
 t -= 5000
 reply = () => { throw Error('503: busy') }
 assert.equal(await m.requestRefresh(route(), { nowMs: t }), false)
 assert.equal(calls.length, 2)
 // 4) Cooldown applies after errors too (never spams on error).
 assert.equal(await m.requestRefresh(route(), { nowMs: t + 500 }), false)
 assert.equal(calls.length, 2)
 // 5) Fencing: missing/wrong feed, wrong epoch, older rev, or unavailable diagnostics are rejected (or do not vouch).
 t += m.REFRESH_COOLDOWN_MS + 1
 reply = () => ({ epoch: 'E1', rev: 7, bundle: { session: 'S1', model: model('r-no-feed'), tasks: [] } })
 assert.equal(await m.requestRefresh(route(), { nowMs: t }), false)
 t += m.REFRESH_COOLDOWN_MS + 1
 reply = () => ({ feed: 'other:1', epoch: 'E1', rev: 7, bundle: { session: 'S1', model: model('r-other-feed'), tasks: [] } })
 assert.equal(await m.requestRefresh(route(), { nowMs: t }), false)
 t += m.REFRESH_COOLDOWN_MS + 1
 reply = () => ({ feed: 'hub:1', epoch: 'E2', rev: 7, bundle: { session: 'S1', model: model('r-other-epoch'), tasks: [] } })
 assert.equal(await m.requestRefresh(route(), { nowMs: t }), false)
 t += m.REFRESH_COOLDOWN_MS + 1
 reply = () => ({ feed: 'hub:1', epoch: 'E1', rev: 7, bundle: { session: 'S1', model: { ...model('r-unavail'), diagnostics: ['aurora asks unavailable'] }, tasks: [] } })
 assert.equal(await m.requestRefresh(route(), { nowMs: t }), false)
 assert.equal(m.cachedModel(route()).revision, 'r-decision-only')
 // 6) Fresh trusted response with rev >= cur.rev vouches an unvouched session on a live feed; older rev (< cur.rev) does not.
 push({ heartbeat: true, rev: 5, fresh: [] }); await settle(); await settle()
 assert.equal(m.feedVouches(route('S2')), false)
 t += m.REFRESH_COOLDOWN_MS + 1
 reply = () => ({ feed: 'hub:1', profile: 'default', epoch: 'E1', rev: 4, bundle: { session: 'S2', model: { ...model('r-old-rev'), freshness: { trusted: true, computed_at: nowSec, ttl_s: 60 } }, tasks: [] } })
 assert.equal(await m.requestRefresh(route('S2'), { nowMs: t }), true)
 assert.equal(m.feedVouches(route('S2')), false, 'older rev than cur.rev must not vouch')
 t += m.REFRESH_COOLDOWN_MS + 1
 reply = () => ({ feed: 'hub:1', profile: 'default', epoch: 'E1', rev: 6, bundle: { session: 'S2', model: { ...model('r-fresh'), freshness: { trusted: true, computed_at: nowSec, ttl_s: 60 } }, tasks: [] } })
 assert.equal(await m.requestRefresh(route('S2'), { nowMs: t }), true)
 assert.equal(m.feedVouches(route('S2')), true)
})
test('gap/invalidation pushes mark feed live once, deduplicate multi-socket deliveries, and do not vouch ahead of catch-up', async () => {
 const logs = []
 window.hermesDesktop.logLine = line => logs.push(line)
 await m.feedCatchUp(target())
 calls.length = 0
 logs.length = 0
 // Duplicate old push before live does not log live or trigger catch-up.
 push({ prev: 2, rev: 3, fresh: ['S1'] })
 assert.equal(logs.filter(l => l.includes('live rev=')).length, 0)
 assert.equal(calls.length, 0)
 // Multi-socket fanout delivering the same gap push 5 times logs live once, triggers one catch-up,
 // marks transport live, and does not prematurely vouch for S1 before bundles land.
 let release
 reply = () => new Promise(r => { release = () => r(answer({ rev: 7 })) })
 for (let i = 0; i < 5; i++) push({ prev: 6, rev: 7, fresh: ['S1'] })
 assert.equal(m.feedIsLive(route()), true)
 assert.equal(m.feedVouches(route('S1')), false, 'gap push must not vouch before catch-up delivers bundles')
 assert.equal(logs.filter(l => l.includes('live rev=7')).length, 1)
 await settle()
 assert.equal(calls.length, 1)
 release()
 await settle()
 // Failed gap catch-up clears catchUpRev on settlement so a subsequent push/heartbeat retries instead of wedging.
 reply = () => { throw Error('timeout') }
 push({ prev: 8, rev: 9, fresh: ['S1'] })
 await settle(); await settle()
 assert.equal(calls.length, 2)
 reply = () => answer({ rev: 9 })
 push({ heartbeat: true, rev: 9, fresh: ['S1'] })
 await settle(); await settle()
 assert.equal(calls.length, 3)
 // Reconnecting after stale via gap push clears old st.fresh instead of resurrecting stale vouches.
 push({ heartbeat: true, rev: 9, fresh: ['S1'] }); await settle(); await settle()
 assert.equal(m.feedVouches(route('S1')), true)
 const realNow = Date.now
 try {
  const future = realNow() + m.FEED_STALE_MS + 5_000
  Date.now = () => future
  assert.equal(m.feedIsLive(route()), false)
  reply = () => answer({ rev: 11 })
  push({ prev: 10, rev: 11, fresh: [] })
  assert.equal(m.feedIsLive(route()), true)
  assert.equal(m.feedVouches(route('S1')), false, 'stale st.fresh must not be resurrected by a gap push')
  await settle(); await settle()
  assert.equal(m.feedVouches(route('S1')), false)
 } finally { Date.now = realNow }
})
