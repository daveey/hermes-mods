import test from 'node:test'
import assert from 'node:assert/strict'
import { React, loadPlugin, mount } from './sdk-mock.mjs'
const P = await loadPlugin()

test('cold-open Runners starts controls independently of a hung fleet request', async () => {
  const calls = []
  const ctx = { rest: async path => {
    calls.push(path)
    if (path.startsWith('/v1/fleet')) return new Promise(() => {})
    await new Promise(r => setTimeout(r, 800))
    if (path.startsWith('/v1/scaler/caps')) return { contract_version: 1, ok: true, default: 4, overrides: {}, slots: [] }
    return { contract_version: 1, ok: true, min: 1, max: 3, active: 1, asg_max: 10 }
  } }
  const began = performance.now()
  const ui = await mount(React.createElement(P.Runners, { ctx }))
  try {
    await React.act(async () => window.dispatchEvent(new window.Event('hermes-show-runners')))
    await React.act(async () => { await new Promise(r => setTimeout(r, 1100)) })
    assert.ok(document.querySelector('input[aria-label="Slots per worker"]'), `caps missing; calls=${calls}`)
    assert.ok(document.querySelector('input[aria-label="Min workers"]'), 'scaler missing')
    assert.ok(performance.now() - began < 3000)
  } finally { await ui.close() }
})

test('hung legacy connection listing cannot block named-hub fallback', async () => {
  const h = { state: { gateways: { get: () => [] } }, profileRoutes: async () => [{ connectionId: 'hermes-hub' }] }
  const win = { hermesDesktop: { connections: { list: () => new Promise(() => {}) } } }
  let timer
  try {
    const id = await Promise.race([
      P.resolveFleetConnectionId(h, win),
      new Promise((_, reject) => { timer = setTimeout(() => reject(Error('discovery blocked')), 900) })
    ])
    assert.equal(id, 'hermes-hub')
  } finally { clearTimeout(timer) }
})
