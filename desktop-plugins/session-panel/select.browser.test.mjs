// Real Chromium: panel text stays drag-selectable while the panel sits inside the composer form.
// Desktop mounts composer.top contributions inside assistant-ui's ComposerPrimitive.Root, whose onMouseDown
// cancels every left press on non-interactive content and focuses the editor. That made panel text impossible
// to select or copy. The form below copies that handler (assistant-ui ComposerRoot, as shipped in Desktop).
// HERMES_DESKTOP_DIR=<isolated npm deps: react, react-dom, esbuild, playwright> node --test this-file
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { resolve, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
const here = dirname(fileURLToPath(import.meta.url))
const deps = process.env.HERMES_DESKTOP_DIR
assert.ok(deps, 'provide isolated HERMES_DESKTOP_DIR dependencies')
const require = createRequire(resolve(deps, 'package.json'))
const { build } = require('esbuild'), { chromium } = require('playwright')

const harness = `
import React from 'react'; import {createRoot} from 'react-dom/client'
import panel from './plugin.js'
const SECTIONS = ['needs_you','stuck','running','waiting','ready','done']
const lines = Array.from({length: 3}, (_, i) => ({ key: 'c' + i, kind: 'card', id: 't_' + i, title: 'Selectable waiting card number ' + i, detail: 'waiting on CI run ' + i, details: [], actions: [], options: [] }))
const sections = Object.fromEntries(SECTIONS.map(s => [s, []])); sections.waiting = lines
const counts = Object.fromEntries(SECTIONS.map(s => [s, sections[s].length]))
const model = { version: 1, revision: 'r1', header: { state: 'waiting', label: 'Waiting', source: 'derived', status: null, counts,
  pips: SECTIONS.filter(s => counts[s]).map(s => ({ section: s, label: s, count: counts[s] })) }, sections }
window.hermesDesktop = { api: async ({ path, body }) => path.startsWith('/api/plugins/session-panel/')
  ? { feed: 'hub:1', profile: 'default', epoch: 'E1', rev: 1, bundles: (body?.sessions || []).includes('S1') ? { S1: { session: 'S1', model } } : {} } : {} }
const contributions = [], ctx = { register: a => contributions.push(a), onEvent: () => () => {} }
panel.register(ctx)
// assistant-ui ComposerPrimitive.Root focus-on-press, verbatim semantics.
const INTERACTIVE = ['a','audio[controls]','button','details','embed','iframe','input','label','select','summary','textarea','video[controls]','[contenteditable]:not([contenteditable="false"])','[tabindex]'].join(', ')
function composerMouseDown(e) {
  if (e.button !== 0) return
  const t = e.target
  if (!(t instanceof Element) || !e.currentTarget.contains(t)) return
  const n = t.closest(INTERACTIVE)
  if (n && e.currentTarget.contains(n)) return
  const r = e.currentTarget.querySelector('textarea:not(:disabled)')
  if (r) { e.preventDefault(); r.focus() }
}
function Column() {
  const top = contributions.filter(a => a.area === 'composer.top')
  return React.createElement('form', { id: 'composer-root', onMouseDown: composerMouseDown, style: { userSelect: 'none' } },
    React.createElement('div', { id: 'composer-top' }, ...top.map(a => React.createElement(React.Fragment, { key: a.id }, a.render()))),
    React.createElement('textarea', { id: 'composer', rows: 2 }))
}
createRoot(document.getElementById('root')).render(React.createElement(Column))
`
const sdk = `const atom = v => ({ get: () => v })
export const host = { state: { focusedStoredSessionId: atom('S1'), connectionId: atom('C1'), profile: atom('default'), focusedSessionOwner: atom({ connectionId: 'C1', profile: 'default' }) } }
export const COMPOSER_AREAS = { top: 'composer.top' }, TRANSCRIPT_DIRECTIVE_AREA = 'transcript.directives'
export const useValue = a => a?.get?.(), MessageTextContent = ({ text }) => text, Codicon = () => null, DisclosureCaret = () => null`

test('panel row text is drag-selectable inside the composer form; the editor keeps its own press-to-focus', async () => {
  const bundle = await build({ stdin: { contents: harness, resolveDir: here, sourcefile: 'select-fixture.mjs' }, bundle: true, format: 'esm', write: false,
    nodePaths: [resolve(deps, 'node_modules')], define: { 'process.env.NODE_ENV': '"production"' },
    plugins: [{ name: 'sdk', setup(b) {
      b.onResolve({ filter: /^@hermes\/plugin-sdk$/ }, () => ({ path: 'sdk', namespace: 'fixture' }))
      b.onLoad({ filter: /.*/, namespace: 'fixture' }, () => ({ contents: sdk }))
    } }] })
  const browser = await chromium.launch({ headless: true, args: ['--no-sandbox'], ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {}) })
  try {
    const page = await browser.newPage({ viewport: { width: 900, height: 700 } })
    const errors = []; page.on('pageerror', e => errors.push(e.message))
    await page.route('http://localhost/**', r => r.fulfill({ body: '<!doctype html><html><body style="margin:0"><main id="root"></main></body></html>', contentType: 'text/html' }))
    await page.goto('http://localhost/select-fixture')
    await page.addScriptTag({ type: 'module', content: bundle.outputFiles[0].text })
    await page.waitForFunction(() => document.querySelectorAll('[data-panel-row]').length === 3, null, { timeout: 15000 })
    const title = await page.evaluate(() => { const r = document.querySelector('[data-panel-row] [data-ask-title]').getBoundingClientRect(); return { x: r.x, y: r.y, w: r.width, h: r.height } })
    // A real drag across the first row title.
    await page.mouse.move(title.x + 2, title.y + title.h / 2)
    await page.mouse.down()
    await page.mouse.move(title.x + title.w * 0.4, title.y + title.h / 2, { steps: 8 })
    await page.mouse.move(title.x + title.w - 2, title.y + title.h / 2, { steps: 8 })
    await page.mouse.up()
    const sel = await page.evaluate(() => ({ text: String(getSelection()), active: document.activeElement?.id || document.activeElement?.tagName }))
    assert.match(sel.text, /Selectable waiting card/, `drag selected panel text (got ${JSON.stringify(sel)})`)
    assert.notEqual(sel.active, 'composer', 'pressing panel text does not yank focus into the editor')
    // The composer's own press-to-focus still works outside the panel.
    const ta = await page.evaluate(() => { const r = document.getElementById('composer').getBoundingClientRect(); return { x: r.x + 5, y: r.y + 5 } })
    await page.mouse.click(ta.x, ta.y)
    assert.equal(await page.evaluate(() => document.activeElement?.id), 'composer')
    assert.deepEqual(errors, [])
  } finally { await browser.close() }
})
