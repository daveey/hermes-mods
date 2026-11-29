import { canonicalTest, assert, publication, card } from './canonical-support.mjs'
canonicalTest('mounted revisions replace hierarchy text and remove absent cards', async ({ cache, scope, mount, change }) => {
  const wire = cache.begin(scope)
  wire.receive({ type: 'snapshot', rev: 1, objects: [publication(1, { cards: { a: card() }, sections: { waiting: [{ key: 'r', title: 'Backend hierarchy', detail: 'exact parent wording' }] }, groups: [{ key: 'g', title: 'Backend group' }] })] })
  const el = await mount()
  assert.match(el.textContent, /Backend hierarchyexact parent wording/)
  assert.match(el.textContent, /Backend group/)
  await change(() => wire.receive({ type: 'state', object: publication(2) }))
  assert.equal(el.querySelector('details').dataset.rev, '2')
  assert.doesNotMatch(el.textContent, /Backend hierarchy|Backend group|Backend title/)
})
