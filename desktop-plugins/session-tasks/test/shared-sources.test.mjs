import { canonicalTest, assert, publication } from './canonical-support.mjs'
canonicalTest('mounted consumer and SDK share the exact cache revision without a second source reader', async ({ cache, scope, sdk, mount, change }) => {
  const wire = cache.begin(scope); const first = publication()
  wire.receive({ type: 'snapshot', rev: 1, objects: [first] })
  const el = await mount()
  assert.equal(sdk.read(scope, 'tip'), first)
  await change(() => wire.receive({ type: 'state', object: publication(2) }))
  assert.equal(el.querySelector('details').dataset.rev, String(sdk.view(scope, 'middle').rev))
})
canonicalTest('archive guard warns about missing canonical rental coverage without fetching inventory or ancestry', async ({ cache, scope, plugin, host }) => {
  cache.begin(scope).receive({ type: 'snapshot', rev: 1, objects: [publication()] })
  assert.match((await plugin.archiveGuard({ sessionId: 'middle', ...scope }))[0].value, /does not publish complete rental coverage/)
  host.connections = async () => [{ id: 'primary', primary: true }]
  assert.match((await plugin.archiveGuard({ sessionId: 'middle', profile: 'research' }))[0].value, /unavailable for this owner/)
})
