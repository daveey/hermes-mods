import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin, mount, React } from './sdk-mock.mjs'

const outcome = { status: { status_version: 1, kind: 'decision', revision: 1, generation: 0,
  identity: { gateway: 'example', profile: 'work', session_id: 'chat', owner_epoch: 'epoch' },
  coverage: { state: 'complete', reasons: [] }, presentation: { stripe: 'stuck', reason_codes: [] } } }
const session = { id: 'chat', profile: 'work', connection_id: 'alias', outcome,
  needs_you: [{ kind: 'card', ref: 'default/ask' }] }
const row = { id: 'ask', key: 'example/work/default/ask', title: 'Choose route',
  target: { gateway: 'example', profile: 'work', board: 'default' },
  links: [{ chat_gateway: 'example', chat_profile: 'work', chat_session: 'chat' }], unlinked: false }
const snapshot = { attention: { available: true, rows: [row] }, status: { you: 1 } }
const ui = {
  SidebarSection: ({ children }) => React.createElement('section', null, children),
  SidebarSectionRow: ({ label }) => React.createElement('span', null, label)
}

test('coverage follows committed rows, not recent candidates: project-only, collapse and overrides', async () => {
  let candidates = [], rendered = [{ session, stripe: 'stuck' }]
  const P = await loadPlugin({ ...ui, useSidebarSessions: () => candidates,
    useRenderedSidebarSessions: () => rendered })
  const ctx = {}
  P.sourceFor(ctx).subscribe = () => Object.assign(() => {}, { update() {}, refresh() {} })
  const store = P.attentionStore(ctx)
  store.publish(snapshot)
  const view = await mount(React.createElement(P.UnlinkedAsks, { ctx }))
  const missing = () => view.container.querySelectorAll('[data-uncovered-ask]').length
  const push = async () => React.act(async () => store.publish({ ...snapshot }))
  try {
    assert.equal(missing(), 0, 'a painted project row is coverage even outside recent candidates')
    candidates = [session]; rendered = []
    await push()
    assert.equal(missing(), 1, 'collapsed Background/candidate owner must not suppress an ask')
    rendered = [{ session, stripe: 'waiting' }]
    await push()
    assert.equal(missing(), 1, 'a canonical-red envelope is not an actually red row')
    for (const extra of [{ archived: true }, { offline_cached: true }, { muted: true },
      { outcome: { status: { ...outcome.status, identity: { ...outcome.status.identity, gateway: 'foreign' } } } },
      { outcome: { status: { ...outcome.status, identity: { ...outcome.status.identity, profile: 'foreign' } } } }]) {
      rendered = [{ session: { ...session, ...extra }, stripe: 'stuck' }]
      await push()
      assert.equal(missing(), 1, JSON.stringify(extra))
    }
    rendered = [{ session: { ...session, id: 'tip', _lineage_root_id: 'chat' }, stripe: 'stuck' }]
    await push()
    assert.equal(missing(), 0, 'qualified lineage remains coverage')
  } finally { await view.close() }
})

test('synthetic owners count only when actually mounted with eligible red card evidence', async () => {
  let rendered = []
  const synthetic = { ...session, id: 'kanban_owner_needs_you', outcome: { status: {
    ...outcome.status, identity: { ...outcome.status.identity, session_id: 'kanban_owner_needs_you' }
  } } }
  const P = await loadPlugin({ ...ui, useSidebarSessions: () => [synthetic],
    useRenderedSidebarSessions: () => rendered })
  const ctx = {}, store = P.attentionStore(ctx)
  const snap = { ...snapshot, attention: { available: true, rows: [{ ...row, links: [], unlinked: true }] } }
  P.sourceFor(ctx).subscribe = () => Object.assign(() => {}, { update() {}, refresh() {} })
  store.publish(snap)
  const view = await mount(React.createElement(P.UnlinkedAsks, { ctx }))
  const missing = () => view.container.querySelectorAll('[data-uncovered-ask]').length
  try {
    assert.equal(missing(), 1, 'an unpainted synthetic candidate cannot count')
    rendered = [{ session: synthetic, stripe: 'stuck' }]
    await React.act(async () => store.publish({ ...snap }))
    assert.equal(missing(), 0, 'a mounted qualified canonical owner is a legitimate home')
    rendered = []
    await React.act(async () => store.publish({ ...snap }))
    assert.equal(missing(), 1, 'collapse restores explicit fallback')
    rendered = [{ session: { ...synthetic, needs_you: [] }, stripe: 'stuck' }]
    await React.act(async () => store.publish({ ...snap }))
    assert.equal(missing(), 1, 'red unrelated synthetic work is not this ask')
  } finally { await view.close() }
})

test('older SDK cannot silently cover a linked ask without rendered evidence', async () => {
  const P = await loadPlugin({ ...ui, useSidebarSessions: () => [session] })
  const ctx = {}
  P.sourceFor(ctx).subscribe = () => Object.assign(() => {}, { update() {}, refresh() {} })
  P.attentionStore(ctx).publish(snapshot)
  const view = await mount(React.createElement(P.UnlinkedAsks, { ctx }))
  try {
    assert.equal(view.container.querySelectorAll('[data-uncovered-ask]').length, 1)
    assert.equal(view.container.querySelector('[data-ask-coverage-reason]').getAttribute('data-ask-coverage-reason'),
      'Chat visibility unavailable')
  } finally { await view.close() }
})
