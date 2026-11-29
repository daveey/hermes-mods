import { canonicalTest, assert, publication } from './canonical-support.mjs'
canonicalTest('mounted switches select cached exact lineage immediately; unseen chat is unknown', async ({ cache, scope, host, mount, change }) => {
  cache.begin(scope).receive({ type: 'snapshot', rev: 2, objects: [publication(), publication(2, { identity: { gateway: 'gateway-a', profile: 'research', lineage: 'other', tip: 'other-tip' }, header: { ...publication().header, status: 'waiting' } })] })
  const el = await mount()
  assert.equal(el.querySelector('details').dataset.rev, '1')
  await change(() => host.state.focusedStoredSessionId.set('other-tip'))
  assert.equal(el.querySelector('details').dataset.rev, '2')
  assert.equal(el.querySelector('details').dataset.status, 'waiting')
  await change(() => host.state.focusedStoredSessionId.set('unpublished'))
  assert.match(el.textContent, /Session state unknown/)
  assert.equal(el.querySelector('[data-session-task="process"]'), null)
})
