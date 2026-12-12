import { test } from 'node:test'
import assert from 'node:assert/strict'
import { pluginSource } from '../../throughput/tests/module-graph.mjs'
import { resolve, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
import { register } from 'node:module'

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return {
    url: 'data:text/javascript,' + encodeURIComponent('export const COMPOSER_AREAS={top:"composer.top"};export const host={state:{}};export const useValue=a=>a?.get?.()'),
    shortCircuit: true
  }
  if (spec === 'react') return {
    url: 'data:text/javascript,' + encodeURIComponent('export const useState=v=>[typeof v==="function"?v():v,()=>{}];export const useEffect=()=>{}'),
    shortCircuit: true
  }
  if (spec === 'react/jsx-runtime') return {
    url: 'data:text/javascript,' + encodeURIComponent('export const jsx=(type,props)=>({type,props});export const jsxs=jsx'),
    shortCircuit: true
  }
  return next(spec, ctx)
}`))

const { bodyFrame, renderModel } = await import('../view.js')
const DESKTOP_PLUGINS = resolve(dirname(fileURLToPath(import.meta.url)), '../../..')

test('session-panel bodyFrame and renderModel opt into selectable text', () => {
  const bare = bodyFrame('loading')
  assert.equal(bare.props['data-selectable-text'], 'true')
  assert.equal(bare.props.style.userSelect, 'text')
  assert.equal(bare.props.style.WebkitUserSelect, 'text')

  const model = {
    version: 1,
    revision: 1,
    header: { state: 'running', source: 'derived', counts: { running: 1 }, pips: [] },
    sections: {
      needs_you: [], stuck: [],
      running: [{ key: 'card:t_1', id: 't_1', kind: 'card', title: 'Working', detail: 'running 1m', actions: [] }],
      waiting: [], ready: [], done: []
    }
  }
  const full = renderModel(model, { vouched: true, collapsed: false })
  assert.equal(full.props['data-selectable-text'], 'true')
  assert.equal(full.props.style.userSelect, 'text')
  assert.equal(full.props.style.WebkitUserSelect, 'text')
})

test('desktop telemetry and inventory panels opt into data-selectable-text and userSelect text', async () => {
  for (const name of ['throughput', 'runners', 'compute-rentals', 'merge-queues', 'account-usage', 'hub-status']) {
    const entry = ['compute-rentals', 'account-usage'].includes(name) ? [name, 'plugin.js'] : ['workspace', name, 'view.js']
    const src = await pluginSource(resolve(DESKTOP_PLUGINS, ...entry))
    assert.match(src, /['"]data-selectable-text['"]\s*:\s*['"]true['"]/, `${name}/view.js missing data-selectable-text`)
    assert.match(src, /userSelect:\s*['"]text['"]/, `${name}/view.js missing userSelect: 'text'`)
    assert.match(src, /WebkitUserSelect:\s*['"]text['"]/, `${name}/view.js missing WebkitUserSelect: 'text'`)
  }
})
