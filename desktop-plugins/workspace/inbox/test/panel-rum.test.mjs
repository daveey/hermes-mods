import { test } from 'node:test'
import assert from 'node:assert/strict'
import { register } from 'node:module'
register('data:text/javascript,' + encodeURIComponent(`export async function resolve(s,c,n){if(s==='@hermes/plugin-sdk')return {url:'data:text/javascript,export const host=globalThis.rumHost',shortCircuit:true};return n(s,c)}`))
globalThis.rumHost = {}
const m = await import('../client-panel-rum.js')
test('lane hydration excludes partial, stale, wrong-owner and abandoned views, and completes once', () => {
  const events = []; globalThis.rumHost.rum = { action: (...a) => events.push(a) }
  const store = {}, complete = { lane: 'a', gateway: 'g', active: [], telemetry: { groups: [], dagNodes: [] } }
  const pending = m.beginLaneTiming(store, 'a', 'g')
  for (const view of [null, {}, {...complete, gateway: 'other'}, {...complete, lane: 'b'}, {...complete, view_stale: true}, {...complete, telemetry: { dagNodes: [] }}]) m.finishLaneTiming(store, pending, view)
  assert.equal(events.length, 0)
  m.finishLaneTiming(store, pending, complete); m.finishLaneTiming(store, pending, complete)
  assert.equal(events.length, 1); assert.equal(events[0][0], 'lane_deck_load'); assert.ok(events[0][1] >= 0)
  const abandoned = m.beginLaneTiming(store, 'a', 'g', true)
  m.beginLaneTiming(store, 'b', 'g', true); m.finishLaneTiming(store, abandoned, complete)
  assert.equal(events.length, 1)
  const cancelled = m.beginLaneTiming(store, 'a', 'g', true); m.cancelLaneTiming(store, cancelled); m.finishLaneTiming(store, cancelled, complete)
  assert.equal(events.length, 1)
})
test('initial lane clock includes delayed lane ownership resolution', () => {
  const original = globalThis.performance
  let clock = 100
  globalThis.performance = { now: () => clock }
  try {
    const events = []; globalThis.rumHost.rum = { action: (...a) => events.push(a) }
    const mount = m.startPanelTiming('lane_deck_load')
    clock = 1600 // portfolio data and target lane arrive after mount
    const store = {}, pending = m.beginLaneTiming(store, 'a', 'g', false, mount)
    clock = 2100
    m.finishLaneTiming(store, pending, { lane: 'a', gateway: 'g', active: [], telemetry: { groups: [], dagNodes: [] } })
    assert.deepEqual(events, [['lane_deck_load', 2]])
  } finally { globalThis.performance = original }
})
test('session timing is seconds, once-only and optional on older Desktop', () => {
  const events = []; globalThis.rumHost.rum = { action: (...a) => events.push(a) }
  const finish = m.startPanelTiming('session_panel_load'); finish(); finish()
  assert.equal(events.length, 1); assert.equal(events[0][0], 'session_panel_load'); assert.ok(events[0][1] < 1)
  delete globalThis.rumHost.rum; assert.doesNotThrow(m.startPanelTiming('session_panel_load'))
})
