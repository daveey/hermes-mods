import { canonicalTest, assert, publication } from './canonical-support.mjs'
canonicalTest('retired socket publications cannot revive removed work', async ({ cache, scope, mount, change }) => {
  const old = cache.begin(scope)
  old.receive({ type: 'snapshot', rev: 1, objects: [publication()] })
  const el = await mount(); let current
  await change(() => { current = cache.begin(scope) })
  await change(() => current.receive({ type: 'snapshot', rev: 2, objects: [] }))
  assert.match(el.textContent, /unknown/)
  await change(() => old.receive({ type: 'state', object: publication(99) }))
  assert.match(el.textContent, /unknown/)
  assert.equal(el.querySelector('[data-session-task="process"]'), null)
})
canonicalTest('failed delivery cannot fabricate a successful canonical revision', async ({ cache, scope, sdk, mount, change }) => {
  cache.begin(scope).receive({ type: 'snapshot', rev: 1, objects: [publication()] })
  const el = await mount()
  await change(() => assert.rejects(sdk.act(scope, { action: 'release', session_id: 'tip', card: 'board/t_same', episode: null, request_id: 'r' })))
  assert.equal(el.querySelector('details').dataset.rev, '1')
})
