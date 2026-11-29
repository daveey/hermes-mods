import { canonicalTest, assert, publication, card } from './canonical-support.mjs'
canonicalTest('card clicks retain captured owner through ambient focus changes', async ({ cache, scope, host, mount, change }) => {
  cache.begin(scope).receive({ type: 'snapshot', rev: 1, objects: [publication(1, { cards: { a: card() } })] })
  const calls = []; const open = (...args) => calls.push(args); open.supportsQualifiedOwners = true; window.__hermesKanbanOpenTask = open
  const el = await mount(); const button = el.querySelector('[data-session-task="card"]')
  await change(() => host.state.connectionId.set('wrong'))
  button.click()
  assert.deepEqual(calls, [['t_same', 'board', 'owner-a', 'research']])
})
canonicalTest('remote and unresolved owners cannot borrow ambient coordinates', async ({ plugin, scope }) => {
  assert.equal(plugin.cardOwner(card({ gateway: 'remote' }), publication(), scope), null)
  assert.equal(plugin.openTaskChip({ id: 't_same', board: 'board' }), false)
  assert.equal(plugin.cardOwner(card({ view: { profile: 'other' } }), publication(), scope), null)
  assert.equal(plugin.cardOwner(card({ view: { profile: null } }), publication(), scope), null)
  assert.equal(plugin.cardOwner(card({ view: { gateway: 'remote', profile: 'research' } }), publication(), scope), null)
  const remote = plugin.cardOwner(card({ gateway: 'remote', view: { gateway: 'remote', connectionId: 'owner-b', profile: 'work' } }), publication(), scope)
  assert.deepEqual(remote, { connectionId: 'owner-b', profile: 'work' })
})
