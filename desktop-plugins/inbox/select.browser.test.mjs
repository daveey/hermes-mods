// Real Chromium: Attention Inbox card text is drag-selectable and Select-All (⌘A / execCommand('selectAll'))
// works cleanly under Hermes Desktop's app-wide `body { -webkit-user-select: none; user-select: none }` shell CSS.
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
const { build } = require('esbuild')
const { chromium } = require('playwright')

// Exact selection rules from Hermes Desktop `apps/desktop/src/styles.css`
const DESKTOP_SHELL_CSS = `
  * { box-sizing: border-box; }
  body {
    margin: 0;
    font-family: -apple-system, BlinkMacSystemFont, sans-serif;
    font-size: 13px;
    line-height: 1.5;
    -webkit-user-select: none;
    user-select: none;
  }
  input,
  textarea,
  [contenteditable]:not([contenteditable='false']),
  [data-selectable-text='true'],
  [data-selectable-text='true'] * {
    -webkit-user-select: text;
    user-select: text;
  }
  button,
  [role='button'] {
    -webkit-user-select: none;
    user-select: none;
  }
`

const harness = `
import React from 'react'
import { createRoot } from 'react-dom/client'
import inboxPlugin from './plugin.js'

const asks = [{
  ask_id: 'ask-acme',
  card_id: 'c_101',
  session_id: 'sess-acme',
  lane: 'default',
  ask_kind: 'decision',
  title: 'acme-sdk baseline: supported Python env — test passes in cargo test --workspace',
  situation: 'Acme PR #3 (head 1111111111111111111111111111111111111111) adds the pinned env setup and full-workspace CI.',
  tried: 'Worker rechecked repo and org secrets, reran CI and read the logs.',
  if_skipped: 'Card remains parked waiting on your input.',
  unblocks_count: 1,
  recommended_choice_id: 'release',
  user_steps: [
    'In a browser signed in as an org admin, open https://example.com/settings/tokens/new.',
    'Resource owner = acme-org; Only select repositories -> acme-org/acme-sdk; Permissions -> Contents: Read-only only. Generate the token.',
    'Open https://example.com/acme-org/acme-app/settings/secrets/actions -> New repository secret, Name ACME_READ_TOKEN, paste the token, save.'
  ],
  context: {
    vetting_passes: 1,
    vetted_by: 'vetter:00000000-0000-4000-8000-000000000001',
    escalation_category: 'physical_step',
    why_agent_could_not_decide: 'Creating org token and Actions secret requires org admin session.'
  },
  choices: [
    {
      id: 'release',
      label: 'I added ACME_READ_TOKEN — Single-transaction trigger install + UUID-only census (accept brief writer lock, init-time only) - Release',
      consequence: 'Agent re-runs PR #3 CI, rebases onto merged PR #2, re-runs gates, merges if green.',
      recommended: true
    },
    {
      id: 'drop',
      label: 'BEFORE UPDATE/DELETE preimage-capture triggers on all tables holding nested JSON, then batched census — Drop this card',
      consequence: 'PR #3 stays unmerged; the test env is documented in the PR.'
    }
  ],
  created_at: Math.floor(Date.now() / 1000) - 600
}]

const contributions = []
const ctx = {
  register: c => contributions.push(c),
  onDispose: () => {},
  setInterval: () => 0,
  rest: async path => {
    if (path === '/items') return { ok: true, items: [], asks, asks_ok: true, social_sessions: [] }
    return { ok: true, items: [] }
  }
}
inboxPlugin.register(ctx)

function Shell() {
  const [showAttention, setShowAttention] = React.useState(true)
  React.useEffect(() => {
    window.__setShowAttention = setShowAttention
  }, [])
  const section = contributions.find(c => c.id === 'section')
  const route = contributions.find(c => c.id === 'attention-page')
  return React.createElement('div', { style: { display: 'grid', gridTemplateColumns: '220px 1fr', height: '100vh' } },
    React.createElement('aside', { id: 'sidebar-chrome' },
      'SIDEBAR CHROME NON-SELECTABLE',
      section ? section.render() : null
    ),
    React.createElement('main', { id: 'stage-pane', style: { minWidth: 0, height: '100%' } },
      showAttention && route ? route.render() : React.createElement('div', { id: 'chat-stage' }, 'Session Chat')
    )
  )
}
createRoot(document.getElementById('root')).render(React.createElement(Shell))
`

const sdk = `
import React, { useState, useEffect } from 'react'
export function atom(initial) {
  let val = initial
  const subs = new Set()
  return {
    get: () => val,
    set: next => { val = next; subs.forEach(fn => fn(val)) },
    listen: fn => { subs.add(fn); return () => subs.delete(fn) }
  }
}
export function useValue(a) {
  const [, setTick] = useState(0)
  useEffect(() => a?.listen ? a.listen(() => setTick(t => t + 1)) : undefined, [a])
  return a?.get?.()
}
export const host = {
  activeConnectionId: () => 'local',
  state: {
    gateways: atom([{ id: 'local', kind: 'local' }]),
    focusedStoredSessionId: atom('sess-acme')
  }
}
export const COMPOSER_AREAS = { top: 'composer.top' }
export const SIDEBAR_SECTIONS_AREA = 'sidebar.sections'
export const ROUTES_AREA = 'routes'
export const SIDEBAR_NAV_AREA = 'sidebar.nav'
export const PALETTE_AREA = 'palette'
export const KEYBINDS_AREA = 'keybinds'
export const TRANSCRIPT_DIRECTIVE_AREA = 'transcript.directives'
export const SidebarSection = ({ children }) => React.createElement('div', { 'data-slot': 'sidebar-section' }, children)
export const SidebarSectionRow = ({ label, active }) => React.createElement('div', { 'data-slot': 'sidebar-row', 'data-active': active ? 'true' : 'false' }, label)
export const Popover = ({ children }) => children
export const PopoverTrigger = ({ children }) => children
export const PopoverContent = ({ children }) => children
export const Streamdown = ({ children }) => children
`

test('Attention Inbox card text is mouse-drag selectable and Select-All (⌘A / execCommand) grabs all card text without chrome', async () => {
  const bundle = await build({
    stdin: { contents: harness, resolveDir: here, sourcefile: 'inbox-select-fixture.mjs' },
    bundle: true,
    format: 'esm',
    write: false,
    nodePaths: [resolve(deps, 'node_modules')],
    define: { 'process.env.NODE_ENV': '"production"' },
    plugins: [{
      name: 'sdk',
      setup(b) {
        b.onResolve({ filter: /^@hermes\/plugin-sdk$/ }, () => ({ path: 'sdk', namespace: 'fixture' }))
        b.onLoad({ filter: /.*/, namespace: 'fixture' }, () => ({ contents: sdk, resolveDir: resolve(deps, 'node_modules') }))
      }
    }]
  })

  const browser = await chromium.launch({
    headless: true,
    args: ['--no-sandbox'],
    ...(process.env.CHROME_PATH ? { executablePath: process.env.CHROME_PATH } : {})
  })
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 860 } })
    const errors = []
    page.on('pageerror', e => errors.push(e.message))
    await page.route('http://localhost/**', r =>
      r.fulfill({
        body: `<!doctype html><html><head><style>${DESKTOP_SHELL_CSS}</style></head><body><div id="root"></div></body></html>`,
        contentType: 'text/html'
      })
    )
    await page.goto('http://localhost/attention')
    await page.addScriptTag({ type: 'module', content: bundle.outputFiles[0].text })
    await page.waitForSelector('[data-slot="attention-card-detail"]', { timeout: 15000 })

    // 1. Long 40-char commit SHA wraps inside Situation column without bleeding into Tried column
    const colsOverlap = await page.evaluate(() => {
      const cols = [...document.querySelectorAll('[data-slot="attention-brief"] > div')]
      const r0 = cols[0].getBoundingClientRect()
      const r1 = cols[1].getBoundingClientRect()
      return { r0Right: r0.right, r1Left: r1.left, overlap: r0.right > r1.left + 1 }
    })
    assert.equal(colsOverlap.overlap, false, `brief columns must not overlap (${JSON.stringify(colsOverlap)})`)

    // 1b. Long 120+ char choice labels keep generous readable width (>=68% of card), compact Choose CTAs, and unbroken Recommended pill
    const choiceMetrics = await page.evaluate(() => {
      const card = document.querySelector('[data-slot="attention-card-detail"]').getBoundingClientRect()
      return [...document.querySelectorAll('[data-slot="attention-ask-choice"]')].map(row => {
        const r = row.getBoundingClientRect()
        const label = row.querySelector('[data-slot="attention-choice-label"]').getBoundingClientRect()
        const cta = row.querySelector('[data-slot="attention-choice-cta"]').getBoundingClientRect()
        const recPill = row.querySelector('[data-ui-chrome="true"]:not([data-slot="attention-choice-index"])')
        const recRect = recPill ? recPill.getBoundingClientRect() : null
        return {
          cardWidth: card.width,
          rowRight: r.right,
          labelWidth: label.width,
          ctaWidth: cta.width,
          ctaRight: cta.right,
          recHeight: recRect ? recRect.height : null
        }
      })
    })
    assert.equal(choiceMetrics.length, 2)
    for (const m of choiceMetrics) {
      assert.ok(m.ctaWidth <= 130, `CTA button stays compact instead of duplicating long label (${JSON.stringify(m)})`)
      assert.ok(m.ctaRight <= m.rowRight + 1, `CTA button stays within choice row bounds (${JSON.stringify(m)})`)
      assert.ok(m.labelWidth >= m.cardWidth * 0.68, `choice text column retains >=68% card width (${JSON.stringify(m)})`)
      if (m.recHeight != null) {
        assert.ok(m.recHeight <= 28, `Recommended pill stays on a single unbroken line (${JSON.stringify(m)})`)
      }
    }

    // 2. Real mouse drag across WHAT YOU NEED TO DO -> SITUATION selects instructions, URLs, token name, and SHA
    const dragCoords = await page.evaluate(() => {
      const steps = document.querySelector('[data-slot="attention-user-steps"]').getBoundingClientRect()
      const brief = document.querySelector('[data-slot="attention-brief"]').getBoundingClientRect()
      return { x1: steps.left + 4, y1: steps.top + 4, x2: brief.right - 8, y2: brief.bottom - 4 }
    })
    await page.mouse.move(dragCoords.x1, dragCoords.y1)
    await page.mouse.down()
    await page.mouse.move((dragCoords.x1 + dragCoords.x2) / 2, (dragCoords.y1 + dragCoords.y2) / 2, { steps: 10 })
    await page.mouse.move(dragCoords.x2, dragCoords.y2, { steps: 10 })
    await page.mouse.up()

    const draggedText = await page.evaluate(() => String(window.getSelection()))
    assert.match(draggedText, /example\.com\/settings\/tokens\/new/, 'drag selected token URL')
    assert.match(draggedText, /ACME_READ_TOKEN/, 'drag selected secret name')
    assert.match(draggedText, /1111111111111111111111111111111111111111/, 'drag selected commit SHA in Situation')

    // 3. Native Electron Edit -> Select All (`document.execCommand('selectAll')`) selects all card text, skipping sidebar & buttons
    await page.evaluate(() => window.getSelection().removeAllRanges())
    await page.evaluate(() => document.execCommand('selectAll'))
    const nativeAllText = await page.evaluate(() => String(window.getSelection()))
    assert.match(nativeAllText, /acme-sdk baseline: supported Python env/)
    assert.match(nativeAllText, /I added ACME_READ_TOKEN — Single-transaction trigger install/)
    assert.match(nativeAllText, /Agent re-runs PR #3 CI/)
    assert.match(nativeAllText, /BEFORE UPDATE\/DELETE preimage-capture triggers/)
    assert.match(nativeAllText, /ACME_READ_TOKEN/)
    assert.match(nativeAllText, /Worker rechecked repo and org secrets/)
    assert.doesNotMatch(nativeAllText, /Card remains parked waiting on your input/, 'boilerplate If skipped is suppressed')
    assert.doesNotMatch(nativeAllText, /SIDEBAR CHROME NON-SELECTABLE/, 'sidebar chrome stays excluded')
    assert.equal(await page.locator('[data-action="peek-session"]').count(), 0, 'legacy Peek Session button removed')
    assert.equal(await page.locator('[data-slot="attention-layout-toggle"]').count(), 0, 'Split/Stream layout toggle removed')
    assert.equal(await page.locator('[data-slot="calm-sidebar-toggle"]').count(), 0, 'Calm Sidebar toggle button removed')
    assert.equal(await page.locator('style[data-hermes-calm-sidebar="true"]').count(), 1, 'Calm Sidebar stylesheet mounted unconditionally')
    assert.equal(await page.locator('a[data-slot="attention-origin"][data-action="open-working-session"]').count(), 1, 'origin renders as clickable working-session link')
    assert.match(nativeAllText, /c_101/, 'origin card id remains selectable')
    assert.doesNotMatch(nativeAllText, /↗/, 'origin link arrow glyph stays excluded from selection')
    assert.equal(await page.locator('[data-action="reply-nuance"]').count(), 0, 'legacy Reply with Nuance button removed')
    assert.doesNotMatch(nativeAllText, /Discuss with Hermes/, 'discuss header chrome stays excluded from selection')
    assert.doesNotMatch(nativeAllText, /Send/, 'discuss Send button stays excluded from selection')
    assert.doesNotMatch(nativeAllText, /Options \(2\)/i, 'options chrome header stays excluded from selection')
    assert.doesNotMatch(nativeAllText, /Choose/, 'compact Choose CTA button stays excluded from selection')

    // 4. Pressing Mod+A inside AttentionInboxPage selects the active card cleanly
    await page.evaluate(() => window.getSelection().removeAllRanges())
    await page.click('[data-slot="attention-card-detail"] h2')
    await page.keyboard.press(process.platform === 'darwin' ? 'Meta+a' : 'Control+a')
    const modAText = await page.evaluate(() => String(window.getSelection()))
    assert.match(modAText, /acme-sdk baseline: supported Python env/)
    assert.match(modAText, /ACME_READ_TOKEN/)
    assert.doesNotMatch(modAText, /SIDEBAR CHROME NON-SELECTABLE/)

    // 5. Real React useEffect mount/unmount lifecycle: mounting AttentionInboxPage hides duplicate sidebar item rows; unmounting restores them
    const onRouteRows = await page.locator('[data-slot="sidebar-row"]').allTextContents()
    assert.deepEqual(onRouteRows, ['Open Attention Inbox'], 'sidebar preview rows hidden while AttentionInboxPage is mounted')
    assert.equal(await page.locator('[data-slot="sidebar-row"][data-active="true"]').count(), 1)

    await page.evaluate(() => window.__setShowAttention(false))
    await page.waitForFunction(() => document.querySelectorAll('[data-slot="sidebar-row"]').length === 2)
    const offRouteRows = await page.locator('[data-slot="sidebar-row"]').allTextContents()
    assert.equal(offRouteRows.length, 2, 'unmounting AttentionInboxPage restores sidebar preview rows via useEffect cleanup')
    assert.equal(offRouteRows[0], 'Open Attention Inbox')
    assert.match(offRouteRows[1], /acme-sdk baseline/)
    assert.equal(await page.locator('[data-slot="sidebar-row"]').first().getAttribute('data-active'), 'false')

    await page.evaluate(() => window.__setShowAttention(true))
    await page.waitForFunction(() => document.querySelectorAll('[data-slot="sidebar-row"]').length === 1)

    assert.deepEqual(errors, [])
  } finally {
    await browser.close()
  }
})
