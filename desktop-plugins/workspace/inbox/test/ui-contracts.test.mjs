import test from 'node:test'
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { createInterface } from 'node:readline'
import { createRequire, register } from 'node:module'
import { pathToFileURL } from 'node:url'
import { React, atom, mount } from '../../runners/tests/sdk-mock.mjs'

const require = createRequire(process.env.HERMES_DESKTOP_PACKAGE || new URL('../../runners/tests/package.json', import.meta.url))
const sdk = { SIDEBAR_SECTIONS_AREA: 'sidebar.sections', SidebarSection: ({ children }) => React.createElement('section', null, children), SidebarSectionRow: ({ children }) => React.createElement('div', null, children), atom: value => { const a = atom(value); a.listen = a.subscribe; return a },
  useValue: a => React.useSyncExternalStore(a.subscribe, a.get, a.get),
  host: { state: { gateways: atom([{ id: 'secondary', kind: 'local' }, { id: 'hermes-hub', primary: true }]) },
    activeConnectionId: () => 'secondary', profile: () => 'default' } }
globalThis.__inboxContractSdk = sdk
register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return { url: ${JSON.stringify('data:text/javascript,' + encodeURIComponent(
    Object.keys(sdk).map(k => `export const ${k}=globalThis.__inboxContractSdk.${k}`).join(';')))}, shortCircuit: true }
  const deps = ${JSON.stringify(Object.fromEntries(['react', 'react/jsx-runtime'].map(s => [s, pathToFileURL(require.resolve(s)).href])))}
  if (deps[spec]) return { url: deps[spec], shortCircuit: true }
  return next(spec, ctx)
}
export async function load(url, ctx, next) {
  if (url.includes('/desktop-plugins/workspace/inbox/') && url.endsWith('.js')) return next(url, { ...ctx, format: 'module' })
  return next(url, ctx)
}`))
const { createStore } = await import('../aurora-client.js')
const { LanesSidebarSection } = await import('../lanes-sidebar.js')
const { LaneDeckRightPane } = await import('../lane-deck.js')

test('real FastAPI -> jsdom: primary loops, cached items and expanded controls despite hung peer <3s', { timeout: 6000 }, async t => {
  const began = performance.now()
  const server = spawn(process.env.PYTHON || 'python3', [new URL('../../../../plugins/inbox/tests/desktop_contract_server.py', import.meta.url).pathname])
  let stderr = ''
  server.stderr.on('data', b => { stderr += b })
  t.after(() => server.kill())
  const lines = createInterface({ input: server.stdout })
  let timer
  const [line] = await Promise.race([once(lines, 'line'), new Promise((_, reject) => {
    timer = setTimeout(() => reject(Error(stderr || 'FastAPI boot timeout')), 3000)
  })]).finally(() => clearTimeout(timer))
  const { url } = JSON.parse(line)
  const calls = []
  const store = createStore({ rest: async (path, opts = {}) => {
    calls.push({ path, ...opts })
    if (opts.connectionId !== 'hermes-hub') return new Promise(() => {}) // a truly hung peer
    if (!path.startsWith('/loops') && !path.startsWith('/items')) return {}
    const response = await fetch(`${url}/api/plugins/inbox${path}`)
    assert.equal(response.status, 200, stderr)
    return response.json()
  } })
  t.after(() => store.dispose())
  await store.fetchLoops()
  assert.equal(store.$loopsData.get().loops[0].lane, 'sample')
  // Exercise the actual asks-free handler twice and prove the second is cached.
  for (let n = 0; n < 2; n++) {
    const payload = await (await fetch(`${url}/api/plugins/inbox/items?include_asks=0`)).json()
    assert.equal(payload.asks_skipped, true)
  }
  assert.equal((await (await fetch(`${url}/fixture`)).json()).items_reads, 1)
  store.$lanesOpen.set(true)
  store.$selectedLoopLane.set('sample')
  store.$laneDeckOpen.set(true)
  const ui = await mount(React.createElement(React.Fragment, null,
    React.createElement(LanesSidebarSection, { store }), React.createElement(LaneDeckRightPane, { store })))
  try {
    assert.ok(ui.container.querySelector('[data-slot="lane-col-total"]'))
    assert.ok(ui.container.querySelector('[data-slot="lane-deck-inflight"]'), 'expanded on first mount')
    assert.ok(calls.every(c => c.connectionId === 'hermes-hub'))
    assert.ok(performance.now() - began < 3000, `contract ${performance.now() - began}ms`)
  } finally { await ui.close() }
})
