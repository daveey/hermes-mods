// Fast extraction contracts; the existing action/race suites retain behavioral depth.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import { m, render, slot, text } from '../test-support/attention-inbox.mjs'
// Load after the harness has registered its SDK/React resolver.
const client = await import('../aurora-client.js')
const asks = await import('../asks-list.js')
const sidebar = await import('../lanes-sidebar.js')
const deck = await import('../lane-deck.js')

const owners = { 'aurora-client': client, 'asks-list': asks, 'lanes-sidebar': sidebar, 'lane-deck': deck }

test('entry is a thin facade over four public entries and bounded static acyclic implementation modules', () => {
  const seen = new Set(), visiting = new Set()
  const files = readdirSync(new URL('../', import.meta.url)).filter(name => name.endsWith('.js'))
  const visit = name => {
    if (visiting.has(name)) assert.fail(`cycle at ${name}`)
    if (seen.has(name)) return
    visiting.add(name)
    const source = readFileSync(new URL(`../${name}.js`, import.meta.url), 'utf8')
    assert.ok(source.split('\n').length <= 1001, `${name} stays within the 1000-line policy`)
    assert.doesNotMatch(source, /\bimport\s*\(/, 'no dynamic module loading')
    if (name === 'aurora-client' || name.startsWith('client-')) {
      assert.doesNotMatch(source, /\b(?:jsx|jsxs|useEffect|useState)\(/, 'data modules never render views')
    }
    for (const match of source.matchAll(/\bfrom\s+['"]([^'"]+)['"]/g)) {
      const spec = match[1]
      if (spec.startsWith('.')) {
        const next = /^\.\/([a-z-]+)\.js$/.exec(spec)?.[1]
        assert.ok(files.includes(`${next}.js`), `confined existing sibling: ${spec}`)
        if (name === 'plugin') assert.ok(Object.hasOwn(owners, next), `public entry: ${spec}`)
        if (name === 'aurora-client' || name.startsWith('client-')) {
          assert.ok(next.startsWith('client-'), `data never imports a view: ${spec}`)
        }
        visit(next)
      } else assert.ok(['@hermes/plugin-sdk', 'react', 'react/jsx-runtime'].includes(spec), spec)
    }
    visiting.delete(name); seen.add(name)
  }
  visit('plugin')
  assert.deepEqual([...seen].map(name => `${name}.js`).sort(), files.sort(), 'no unreachable implementation files')
  for (const name of Object.keys(owners)) assert.ok(seen.has(name), name)
  const entry = readFileSync(new URL('../plugin.js', import.meta.url), 'utf8')
  assert.ok(entry.split('\n').length < 600, 'entry stays thin (registration + compatibility exports)')
  assert.doesNotMatch(entry, /export function|function createStore|const \$[a-zA-Z]/)
})

test('removed saturation APIs stay absent from the facade and composed store', async () => {
  assert.equal(Object.hasOwn(m, 'summarizeSaturateResult'), false)
  assert.equal(Object.hasOwn(m, 'saturationTierMeta'), false)
  assert.equal(Object.hasOwn(client, 'summarizeSaturateResult'), false)
  assert.equal(Object.hasOwn(deck, 'saturationTierMeta'), false)
  const requests = []
  const store = client.createStore({ rest: async path => { requests.push(path); return {} } })
  try {
    assert.equal(Object.hasOwn(store, 'saturateLoops'), false)
    assert.equal(Object.hasOwn(store.$loopsData.get(), 'fleet_saturation'), false)
    assert.equal(await store.triggerLaneRole('sample', 'builder'), null)
    assert.deepEqual(requests, [], 'unsupported roles never fall back to the removed saturation endpoint')
    assert.equal(store.$loopActionBusy.get(), '')
  } finally { store.dispose() }
})

test('legacy saturation snapshots cannot override canonical lane controls or CI health', () => {
  const saturation = { cap: 99, running: 90, ready: 80, main_state: 'red', tier: 'fix_main',
    starved: true, min_active_runs: 100, research_cap: 4, burst_active: true, restore_cap: 2 }
  const lane = { lane: 'sample', title: 'Sample lane', running: 1, ready: 0,
    max_concurrent_runs: 4, saturation }
  const [row] = client.buildSidebarLaneRows({ loopsData: { loops: [lane] } })
  assert.equal(row.running, 1)
  assert.equal(row.ready, 0)
  assert.equal(row.maxSlots, 4)
  assert.equal(row.isCiRed, false)
  for (const key of ['saturation', 'isStarved', 'isBurstActive', 'floorVal', 'tier', 'researchCap', 'backlog']) {
    assert.equal(Object.hasOwn(row, key), false, key)
  }
  assert.equal(client.isLaneMainCiRed({ saturation }), false)
  assert.equal(client.isLaneMainCiRed({ watchMain: { main_state: 'red' } }), true)
  const attr = client.describeConcurrencyAttribution(lane, saturation)
  assert.equal(attr.cap, 4)
  assert.equal(attr.restoreCap, null)
  assert.equal(attr.burstActive, false)
  assert.equal(attr.kind, 'default')
  assert.equal(client.describeConcurrencyAttribution({}).tooltip, 'Uncapped concurrency')
})

test('historical exports keep exact function and constant identity, not copied stores', () => {
  for (const [name, owner] of Object.entries({ createStore: client, buildAttentionItems: client,
    AttentionInboxPage: asks, AttentionCardDetail: asks, HorizontalMailDrawer: asks,
    LanesSidebarSection: sidebar, TitlebarNavTabs: sidebar,
    LaneDeckRightPane: deck, LoopsPage: deck, RoleLogWidePage: deck })) {
    assert.equal(m[name], owner[name], name)
  }
  assert.equal(m.LANE_DECK_PANE_ID, 'inbox:lane-deck')
  assert.equal(m.NEEDS_YOU_DRAWER_PANE_ID, 'inbox:needs-you-drawer')
  assert.equal(m.ATTENTION_PATH, '/attention')
  assert.equal(m.LOOPS_PATH, '/loops')
})

test('all views consume the same canonical store and stale asks stay actionable', () => {
  const store = client.createStore({ rest: async () => ({}) })
  try {
    const entry = client.buildAttentionItems({ asks: [{ id: 'ask-test', card_id: 'card-test',
      title: 'Choose the next step', ask_kind: 'decision', situation: 'Needs a decision',
      choices: [{ id: 'go', label: 'Proceed', consequence: 'Continue', recommended: true, choice_action: 'release' }] }] })[0]
    assert.ok(entry)
    store.$attention.set([entry])
    const attention = render(asks.AttentionInboxPage({ store }))
    assert.equal(slot(attention, 'attention-inbox-page').length, 1)
    assert.match(text(attention), /Choose the next step/)
    let retries = 0
    const banner = render(asks.AsksStaleBanner({ onRetry() { retries++ }, asksMeta: { stale: true, lastSyncedAt: 0 } }))
    assert.match(text(banner), /Retry/)
    slot(banner, 'inbox-asks-stale-banner')[0].props.children[1].props.onClick()
    assert.equal(retries, 1)
    store.$loopsData.set({ available: true, loops: [{ lane: 'sample', title: 'Sample lane' }] })
    store.$selectedLoopLane.set('sample')
    store.$laneDeckOpen.set(true)
    store.$laneDeckAutoHidden.set(false)
    assert.match(text(render(sidebar.LanesSidebarSection({ store }))), /Sample lane/)
    assert.ok(slot(render(deck.LaneDeckRightPane({ store })), 'lane-deck-pane').length)
  } finally { store.dispose() }
})
