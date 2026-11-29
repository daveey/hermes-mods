import { canonicalTest, assert, publication, card } from './canonical-support.mjs'
canonicalTest('registration keeps cleanup custody through hot reload and diagnostic rejection', async ({ plugin }) => {
  let contribution, guard, cleanup
  const first = plugin.default.register({ register: c => { contribution = c }, registerArchiveGuard: fn => { guard = fn } })
  assert.equal(contribution.area, 'composer.top')
  assert.equal(guard, plugin.archiveGuard)
  const old = window.__sessionTasks
  assert.throws(() => plugin.default.register({ register() {}, onDispose: fn => { cleanup = fn }, bindSessionTasksDiagnostic() { throw new Error('diagnostic refused') } }), /diagnostic refused/)
  assert.notEqual(window.__sessionTasks, old)
  first()
  assert.ok(window.__sessionTasks, 'old incarnation cannot dispose the replacement')
  cleanup()
  assert.equal(window.__sessionTasks, undefined)
  assert.equal(document.getElementById('session-tasks-style'), null)
})
canonicalTest('mounted provisional resolving is exact-card scoped and refusal restores canonical red', async ({ cache, scope, sdk, mount, change }) => {
  const object = publication(1, {
    header: { ...publication().header, status: 'needs_you', colour: 'red', stripe: 'stuck' },
    cards: { c: card({ red: true, section: 'needs_you' }) },
    asks: [{ id: 'request', card: 'board/t_same', state: 'open', question: 'Backend question', choices: [] }]
  })
  cache.begin(scope).receive({ type: 'snapshot', rev: 1, objects: [object] })
  const el = await mount(); let reject, pending
  globalThis.__canonicalApi = () => new Promise((_, no) => { reject = no })
  await change(() => {
    pending = sdk.act(scope, { action: 'answer', session_id: 'tip', card: 'board/t_same', episode: 'episode', request_id: 'request', choice_id: 'yes' })
    pending.catch(() => {})
  })
  assert.equal(el.querySelector('details').dataset.resolving, 'true')
  assert.equal(el.querySelector('details').dataset.colour, 'light_blue')
  assert.equal(el.querySelector('[data-session-task="card"]').dataset.state, 'resolving')
  assert.equal(el.querySelector('details').dataset.rev, '1')
  await change(async () => { reject(new Error('source refused')); await assert.rejects(pending, /source refused/) })
  assert.equal(el.querySelector('details').dataset.colour, 'red')
  assert.equal(el.querySelector('details').dataset.resolving, undefined)
})
canonicalTest('canonical rental rows retain machine chips and archive warnings without certifying coverage', async ({ cache, scope, plugin, mount }) => {
  const object = publication(1, { sections: { running: [{ key: 'machine:rent-1', kind: 'machine', id: 'rent-1', title: 'Rental one', detail: 'rented machine', evidence_state: 'running' }] } })
  cache.begin(scope).receive({ type: 'snapshot', rev: 1, objects: [object] })
  const calls = []; window.__computeRentalsShow = id => calls.push(id)
  const el = await mount(); el.querySelector('[data-session-task="machine"]').click()
  assert.deepEqual(calls, ['rent-1'])
  const lines = await plugin.archiveGuard({ sessionId: 'tip', ...scope })
  assert.equal(lines[0].value, 'Rental one (running)')
  assert.match(lines[1].value, /does not publish complete rental coverage/)
  delete window.__computeRentalsShow
})
