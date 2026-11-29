// Core-free controls also run in public CI without Desktop dependencies.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { registerHooks } from 'node:module'
const source = readFileSync(new URL('../plugin.js', import.meta.url), 'utf8')
test('production has no status polling, cache, raw API, RPC or execution projector', () => {
  assert.doesNotMatch(source, /host\.request|hermesDesktop|fetch\(|localStorage|new Map|LINEAGE_TTL|POLL_MS|execution_observations|projectExecution|setTimeout/)
  assert.equal((source.match(/setInterval\(/g) || []).length, 1)
  assert.match(source, /setInterval\(\(\) => \{ if \(!document.hidden\) setNow\(Date.now\(\)\) \}, 1000\)/)
  assert.match(source, /SDK\.sessionState\.useView\(scope, stored\)/)
})
registerHooks({ resolve(spec, ctx, next) {
  const stubs = {
    '@hermes/plugin-sdk': 'export const COMPOSER_AREAS={top:"top"};export const host={state:{focusedStoredSessionId:{get:()=>"tip"},focusedSessionOwner:{get:()=>({connectionId:"A",profile:"p"})},connectionId:{get:()=>"ambient"},profile:{get:()=>"ambient"}}};export const useValue=a=>a.get()',
    react: 'export const useState=v=>[v,()=>{}],useEffect=()=>{}',
    'react/jsx-runtime': 'export const jsx=(type,props)=>({type,props}),jsxs=jsx'
  }
  return spec in stubs ? { url: 'data:text/javascript,' + encodeURIComponent(stubs[spec]), shortCircuit: true } : next(spec, ctx)
} })
const plugin = await import('../plugin.js')
test('unsupported SDK renders explicit unknown and has no raw transport fallback', async () => {
  globalThis.window = { hermesDesktop: { api: () => assert.fail('raw fallback') } }
  const rendered = plugin.Strip()
  assert.equal(rendered.props['data-status'], 'unknown')
  assert.equal(rendered.props.children[0].props.children, 'Session state unknown')
  assert.equal((await plugin.archiveGuard({ sessionId: 'tip', connectionId: 'A', profile: 'p' }))[0].label, 'Unverified rented machines')
  for (const method of ['refresh', 'ingestFeed', 'cachedSnapshot', 'lineageIds', 'chipObservation']) assert.equal(plugin[method], undefined)
})
