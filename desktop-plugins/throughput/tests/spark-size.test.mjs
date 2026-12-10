import test from 'node:test'
import assert from 'node:assert/strict'
import { pluginSource } from './module-graph.mjs'

const source = await pluginSource()

test('titlebar spark keeps its chart dimensions against shell icon sizing', () => {
  // The titlebar button's descendant-svg utility overrides SVG width/height attributes.
  // Important dimensions are scoped to the chart, not every titlebar icon.
  const rule = source.match(/\.hermes-tp-tool \.hermes-tp-spark\{([^}]+)\}/)?.[1] || ''
  assert.match(rule, /width:34px!important/)
  assert.match(rule, /height:14px!important/)
})
