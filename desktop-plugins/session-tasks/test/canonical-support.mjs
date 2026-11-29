// Mounted tests use the actual shared core cache, selector and public SDK, not a status mock.
import { test, beforeEach, afterEach, after } from 'node:test'
import assert from 'node:assert/strict'
import { registerHooks, createRequire } from 'node:module'
import { existsSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
export { test, assert }
const core = process.env.HERMES_CORE_SOURCE || fileURLToPath(new URL('../../../../core', import.meta.url))
const desktop = resolve(core, 'apps/desktop')
export const available = existsSync(resolve(desktop, 'node_modules/react'))
if (process.env.HERMES_CORE_SOURCE && !available) throw new Error('Explicit HERMES_CORE_SOURCE lacks Desktop dependencies')
let loaded
export async function setup() {
  if (loaded) return loaded
  const require = createRequire(resolve(desktop, 'package.json'))
  const { JSDOM } = require('jsdom')
  const dom = new JSDOM('<html><body></body></html>', { url: 'http://localhost' })
  for (const key of ['window', 'document', 'HTMLElement', 'Event', 'MouseEvent']) globalThis[key] = dom.window[key]
  globalThis.IS_REACT_ACT_ENVIRONMENT = true
  globalThis.__canonicalHost = { state: {} }
  globalThis.__canonicalApi = () => { throw new Error('unexpected API call') }
  registerHooks({ resolve(spec, context, next) {
    if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,' + encodeURIComponent(`
      export {sessionState} from ${JSON.stringify(pathToFileURL(resolve(desktop, 'src/sdk/session-state.ts')).href)};
      export const host=globalThis.__canonicalHost, COMPOSER_AREAS={top:'composer.top'};
      import {useStore} from '@nanostores/react'; export const useValue=useStore;
    `), shortCircuit: true }
    if (spec === '@/hermes') return { url: 'data:text/javascript,export const hermesApi=(...args)=>globalThis.__canonicalApi(...args)', shortCircuit: true }
    if (spec.startsWith('@/')) return { url: pathToFileURL(resolve(desktop, 'src', spec.slice(2) + '.ts')).href, shortCircuit: true }
    if (!spec.startsWith('.') && !spec.startsWith('/') && !spec.startsWith('node:') && !spec.startsWith('file:') && !spec.startsWith('data:')) {
      try { return { url: pathToFileURL(require.resolve(spec)).href, shortCircuit: true } } catch {}
    }
    if (spec.startsWith('.') && context.parentURL?.startsWith(pathToFileURL(resolve(desktop, 'src')).href)) {
      const url = new URL(spec + '.ts', context.parentURL)
      if (existsSync(fileURLToPath(url))) return { url: url.href, shortCircuit: true }
    }
    return next(spec, context)
  } })
  // React's CJS act falls back to MessageChannel under Node's synchronous loader hooks.
  // Own those channels explicitly so mounted tests exit naturally (no forced test-runner exit).
  const NativeMessageChannel = globalThis.MessageChannel
  const channels = []
  globalThis.MessageChannel = class extends NativeMessageChannel {
    constructor() { super(); channels.push(this) }
  }
  after(() => {
    dom.window.close()
    for (const channel of channels) { channel.port1.close(); channel.port2.close() }
    globalThis.MessageChannel = NativeMessageChannel
  })
  const React = await import('react')
  const { createRoot } = await import('react-dom/client')
  const { atom } = await import('nanostores')
  const { sessionStateV2: cache } = await import(pathToFileURL(resolve(desktop, 'src/store/session-state-v2.ts')).href)
  const { sessionState: sdk } = await import(pathToFileURL(resolve(desktop, 'src/sdk/session-state.ts')).href)
  const plugin = await import('../plugin.js')
  const host = globalThis.__canonicalHost
  const scope = { connectionId: 'owner-a', profile: 'research' }
  let root, element
  beforeEach(() => {
    for (const key of Object.keys(cache.$scopes.get())) { const [connectionId, profile] = JSON.parse(key); cache.retire({ connectionId, profile }) }
    host.state = { focusedStoredSessionId: atom('tip'), focusedSessionOwner: atom({ ...scope }), connectionId: atom('ambient'), profile: atom('ambient') }
    host.request = () => assert.fail('legacy RPC read')
    host.sessions = {}
    window.hermesDesktop = { api: () => assert.fail('legacy raw fetch') }
    window.__sessionPanel = undefined
    window.__hermesKanbanOpenTask = undefined
    globalThis.__canonicalApi = () => { throw new Error('unexpected API call') }
    element = document.createElement('div'); document.body.append(element); root = createRoot(element)
  })
  afterEach(async () => { await React.act(async () => root.unmount()); element.remove() })
  const mount = async (Component = plugin.Strip) => { await React.act(async () => root.render(React.createElement(Component))); return element }
  const change = async fn => React.act(async () => fn())
  loaded = { React, atom, cache, sdk, plugin, host, scope, mount, change, get element() { return element } }
  return loaded
}
export function publication(rev = 1, overrides = {}) {
  return { version: 2, identity: { gateway: 'gateway-a', profile: 'research', lineage: 'root', tip: 'tip', aliases: ['middle'] },
    rev, computed_at: 1000, next_change_at: null, session: { mode: 'running', turn: {}, processes: [{ id: 'p1', state: 'running' }], subagents: [] },
    header: { status: 'running', colour: 'blue', stripe: 'working', reason_codes: [], counts: {}, pips: [] },
    cards: {}, asks: [], resolutions: [], sources: {}, legacy: {}, sections: {}, groups: [], settlement: {}, ...overrides }
}
export function card(overrides = {}) {
  return { key: 'board/t_same', id: 't_same', board: 'board', gateway: 'gateway-a', title: 'Backend title', lifecycle: 'running',
    blocked_on: null, detail: 'Backend detail', parents: [], linked: true, via: 'created', run: null,
    source: { freshness: 'live', synced_at: null }, block_episode: 'episode', resolution: null, red: false, eta: null,
    section: 'running', wait_kind: null, last_wait_kind: null, view: {}, ...overrides }
}
const env = available ? await setup() : null
export function canonicalTest(name, fn) {
  test(name, { skip: available ? false : 'shared core Desktop dependencies unavailable; set HERMES_CORE_SOURCE' }, async () => fn(env))
}
