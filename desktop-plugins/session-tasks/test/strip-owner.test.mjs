import { canonicalTest, assert, publication } from './canonical-support.mjs'
canonicalTest('same stored ID on another connection/profile cannot display old owner work', async ({ cache, scope, host, mount, change }) => {
  cache.begin(scope).receive({ type: 'snapshot', rev: 1, objects: [publication()] })
  const el = await mount(); assert.ok(el.querySelector('[data-session-task="process"]'))
  await change(() => host.state.focusedSessionOwner.set({ connectionId: 'owner-b', profile: 'research' }))
  assert.match(el.textContent, /unknown/); assert.equal(el.querySelector('[data-session-task="process"]'), null)
  await change(() => host.state.focusedSessionOwner.set({ connectionId: 'owner-a', profile: 'other' }))
  assert.equal(el.querySelector('[data-session-task="process"]'), null)
  await change(() => host.state.focusedSessionOwner.set({ profile: 'research' }))
  assert.match(el.textContent, /unknown/)
})
canonicalTest('exact panel progress ownership suppresses strip and hosting events repaint', async ({ cache, scope, mount, change }) => {
  cache.begin(scope).receive({ type: 'snapshot', rev: 1, objects: [publication()] })
  const el = await mount(); let owns = false
  window.__sessionPanel = { ownsProgress: target => owns && target.connectionId === scope.connectionId && target.profile === scope.profile && target.session === 'tip' }
  await change(() => { owns = true; window.dispatchEvent(new Event('hermes:session-panel-hosting')) })
  assert.equal(el.textContent, '')
  await change(() => { owns = false; window.dispatchEvent(new Event('hermes:session-panel-hosting')) })
  assert.ok(el.querySelector('details'))
})
