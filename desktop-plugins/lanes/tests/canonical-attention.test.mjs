import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin, mount, React } from './sdk-mock.mjs'

function fixture() {
  const listeners = new Set()
  const scopes = { subscribe(fn) { listeners.add(fn); fn(); return () => listeners.delete(fn) } }
  const actions = { subscribe: scopes.subscribe }
  const scope = { connectionId: 'owner-connection', profile: 'work' }
  const key = 'owner:work:bb:orphan'
  const target = { id: 'orphan', gateway: 'owner', profile: 'work', board: 'bb' }
  const card = { id: 'orphan', red: true, linked: false, section: 'needs_you',
    view: { key, title: 'Never linked', actions: [{ kind: 'open_card', target }] } }
  const inventory = { scope, object: { identity: { gateway: 'owner', profile: 'work' },
    rev: 41, coverage: 'known', cards: { 'bb/orphan': card } }, resolvingCards: [] }
  let entries = []
  const sdk = { scopes, actions, inventories: () => [inventory], entries: () => entries }
  return { sdk, inventory, card, key, target, scope, listeners,
    entries(value) { entries = value }, push() { for (const fn of listeners) fn() } }
}

test('mounted attention uses canonical push with frozen lanes metrics, action latch and disconnect', async () => {
  const f = fixture()
  const P = await loadPlugin({ sessionState: f.sdk,
    useSidebarSessions: () => [],
    SidebarSection: ({ children }) => React.createElement('section', null, children),
    SidebarSectionRow: ({ label }) => React.createElement('span', { 'data-ask': true }, label) })
  const ctx = { rest() { assert.fail('attention must never fetch lanes') } }
  P.sourceFor(ctx).subscribe = () => assert.fail('attention must never open lanes socket')
  const pane = await mount(React.createElement(P.UnlinkedAsks, { ctx }))
  const count = () => pane.container.querySelectorAll('[data-ask]').length
  try {
    assert.equal(count(), 1)
    const row = P.canonicalAttention().rows[0]
    assert.equal(row.inventory_rev, 41)
    assert.equal(row.key, f.key)
    assert.deepEqual(row.target, f.target)
    assert.equal(row.unlinked, null)
    assert.equal(row.links_coverage, 'unknown')
    await React.act(async () => { f.inventory.resolvingCards = ['bb/orphan']; f.push() })
    assert.equal(count(), 0, 'shared provisional resolution, without metrics refresh')
    await React.act(async () => { f.inventory.resolvingCards = []; f.push() })
    assert.equal(count(), 1, 'failed action restores source authority')
    await React.act(async () => { f.inventory.object = { ...f.inventory.object, rev: 42, cards: {} }; f.push() })
    assert.equal(count(), 0, 'next publication removes orphan without lanes refresh')
    await React.act(async () => { f.inventory.object = null; f.push() })
    assert.equal(count(), 0, 'disconnected inventory cannot reuse historical red')
  } finally { await pane.close() }
  assert.equal(f.listeners.size, 0)
})

test('owner-qualified card key and chat scope prevent same-id foreign suppression', async () => {
  const f = fixture()
  const P = await loadPlugin({ sessionState: f.sdk })
  const object = { identity: { gateway: 'chat-owner', profile: 'work', tip: 'chat' },
    cards: { 'foreign-local-key': { ...f.card, linked: true } } }
  f.entries([{ scope: f.scope, view: { red: true, resolvingCards: [], object } }])
  const attention = P.canonicalAttention()
  assert.equal(P.canonicalUncoveredAsks(attention, [{ id: 'chat', connection_id: 'foreign' }]).length, 1)
  assert.equal(P.canonicalUncoveredAsks(attention, [{ id: 'chat', connection_id: f.scope.connectionId, profile: 'other' }]).length, 1)
  const session = { id: 'chat', connection_id: f.scope.connectionId, profile: 'work' }
  assert.equal(P.canonicalUncoveredAsks(attention, [session]).length, 0)
  object.cards['foreign-local-key'].view = { ...f.card.view, key: 'foreign:work:bb:orphan' }
  assert.equal(P.canonicalUncoveredAsks(attention, [session]).length, 1)
  const calls = []
  const open = Object.assign((...args) => calls.push(args), { supportsQualifiedOwners: true })
  P.openCanonicalAsk(attention.rows[0], { __hermesKanbanOpenTask: open })
  assert.deepEqual(calls, [['orphan', 'bb', 'owner-connection', 'work']])
})

test('request-provider unknown never becomes known-empty attention', async () => {
  const f = fixture()
  const P = await loadPlugin({ sessionState: f.sdk })
  f.inventory.object.errors = { 'requests:inventory': 'provider unavailable' }
  const attention = P.canonicalAttention()
  assert.equal(attention.coverage, 'unknown')
  assert.deepEqual(attention.rows, [])
  f.inventory.object.errors = {}
  assert.equal(P.canonicalAttention().rows.length, 1)
})

test('legacy lane attention cannot restore authority when canonical SDK is missing', async () => {
  const P = await loadPlugin()
  const ctx = {}
  P.attentionStore(ctx).publish({ attention: { available: true, rows: [{ id: 'legacy', unlinked: true }] } })
  assert.deepEqual(P.canonicalAttention(), { available: false, coverage: 'unknown', rows: [] })
})
