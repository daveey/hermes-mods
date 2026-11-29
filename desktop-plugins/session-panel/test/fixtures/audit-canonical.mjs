// Private integration fixture: no structural SDK doubles or retired feed helpers.
import { canonicalTest, assert, publication, card, available } from '../../../session-tasks/test/canonical-support.mjs'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
const panel = available ? await import('../../plugin.js') : null
const row = (key, extra = {}) => ({ key, kind: 'card', source: 'card', id: key, title: `Card ${key}`, detail: '', details: [], actions: [], request_id: null, ...extra })
const published = (rev, sections) => publication(rev, {
  header: { ...publication().header, status: 'waiting', stripe: 'waiting', counts: Object.fromEntries(Object.entries(sections).map(([k, rows]) => [k, rows.length])) }, sections
})
canonicalTest('showsDecision reads actual shared cache and isolates owner, profile, session and unknown requests', async ({ cache, sdk, scope, host, mount, change }) => {
  const decision = { request_id: 'req-cached', text: 'Decision recorded' }
  const object = published(1, { waiting: [row('answered', { decision })] })
  const wire = cache.begin(scope)
  wire.receive({ type: 'snapshot', rev: 1, objects: [object] })
  const route = { ...scope, session: 'tip' }
  assert.equal(sdk.view(scope, 'tip').object, cache.select(scope, 'tip'))
  assert.equal(panel.cachedModel(route).sections.waiting[0].decision.request_id, decision.request_id)
  const el = await mount(panel.Panel)
  assert.equal(el.querySelector('[data-decision-status]').textContent, decision.text)
  assert.equal(panel.showsDecision(decision.request_id), true)
  assert.equal(panel.showsDecision('unknown-request'), false)
  assert.equal(panel.showsDecision(''), false)
  for (const different of [{ connectionId: 'other-owner' }, { profile: 'other-profile' }, { session: 'other-chat' }]) {
    const other = { ...route, ...different }
    assert.equal(panel.showsDecision(decision.request_id, other), false, JSON.stringify(different))
    await change(() => {
      host.state.focusedSessionOwner.set({ connectionId: other.connectionId, profile: other.profile })
      host.state.focusedStoredSessionId.set(other.session)
    })
    assert.equal(panel.showsDecision(decision.request_id), false, 'default route follows exact focused identity')
    assert.equal(el.querySelector('[data-decision-status]'), null)
  }
  await change(() => { host.state.focusedSessionOwner.set(scope); host.state.focusedStoredSessionId.set('tip') })
  assert.equal(panel.showsDecision(decision.request_id), true)
  await change(() => cache.retire(scope))
  assert.equal(panel.showsDecision(decision.request_id), false)
})
canonicalTest('real registered Panel open_url uses OS handler, browser fallback and rejects non-http URLs', async ({ cache, scope, mount, change }) => {
  const osCalls = [], browserCalls = [], areas = []
  let osResult = true, rev = 0
  const oldOpen = window.open
  window.open = (...args) => { browserCalls.push(args); return {} }
  const dispose = panel.default.register({ register: area => areas.push(area), os: { openExternal: async url => { osCalls.push(url); return osResult } } })
  const wire = cache.begin(scope)
  const seed = async url => change(() => wire.receive({ type: 'state', object: published(++rev, {
    waiting: [row('ci', { actions: [{ kind: 'open_url', label: 'Open CI', url }] })]
  }) }))
  const el = await mount(() => areas.find(a => a.id === 'panel').render())
  const clickOpen = async () => change(async () => {
    const button = el.querySelector('[data-open-url]')
    assert.ok(button, 'registered mounted Panel exposes the actual Open action')
    button.click(); await new Promise(resolve => setImmediate(resolve))
  })
  try {
    const https = 'https://example.test/ci/run/1', http = 'http://example.test/ci/run/2'
    await seed(https); await clickOpen()
    assert.deepEqual(osCalls, [https]); assert.deepEqual(browserCalls, [])
    osResult = false
    await seed(http); await clickOpen()
    assert.deepEqual(osCalls, [https, http])
    assert.deepEqual(browserCalls, [[http, '_blank', 'noopener']])
    for (const url of ['javascript:alert(1)', 'file:///private/example.txt']) {
      await seed(url)
      assert.equal(el.querySelector('[data-open-url]'), null)
      assert.equal(await panel.openUrl(url), false)
    }
    assert.equal(osCalls.length, 2); assert.equal(browserCalls.length, 1)
  } finally { dispose(); window.open = oldOpen }
})
canonicalTest('real reducer live ask preserves older recorded decision in pure and canonical mounted renderers', async ({ React, cache, scope, mount, change }) => {
  const script = `import importlib.util, json
from pathlib import Path
p = Path('plugins/session-panel/model.py')
s = importlib.util.spec_from_file_location('panel_fixture', p)
f = importlib.util.module_from_spec(s); s.loader.exec_module(f)
ref = {'type':'kanban','gatewayId':'remote','profile':'default','board':'default','id':'t_abc123'}
old = {'requestId':'req-old','revision':1,'state':'open','title':'Older ask','owner':{'gatewayId':'remote','profile':'default','storedSessionId':'chat'},'scope':{'sourceRefs':[ref]},'choices':[{'id':'yes','label':'Done'}],'resolution':{'choiceId':'yes','operationId':'op-1','revision':1}}
live = {**old, 'requestId':'req-live','resolution':None,'title':'New ask'}
card = {'id':'t_abc123','gateway':'remote','profile':'default','board':'default','status':'blocked','human_request':{'action':'Pick','interaction':'approval'},'wait':{'wait_state':'human'}}
print(json.dumps(f.reduce_panel({'tasks':[card],'requests':[old,live]}, now=1795281000)))`
  const real = JSON.parse(execFileSync(process.env.HERMES_MODS_PYTHON || process.env.PYTHON || 'python3', ['-c', script], {
    cwd: fileURLToPath(new URL('../../../../', import.meta.url)), encoding: 'utf8'
  }))
  const ask = real.sections.needs_you[0]
  assert.equal(ask.request_id, 'req-live'); assert.equal(ask.decision.request_id, 'req-old')
  let el = await mount(() => panel.renderModel(real))
  assert.ok(el.querySelector('[data-ask-row]'), 'live ask remains visible in pure renderer')
  assert.equal(el.querySelector('[data-decision-status="req-old"]')?.textContent, ask.decision.text)
  const object = published(1, real.sections)
  object.cards = { c: card({ id: 't_abc123', section: 'needs_you', red: true, view: { key: ask.key } }) }
  object.asks = [{ id: 'req-live', card: 'board/t_same', state: 'open', question: 'New ask', choices: [] }]
  object.resolutions = [{ request_id: 'req-old', card: 'board/t_same', delivery: 'pending', label: 'Done' }]
  cache.begin(scope).receive({ type: 'snapshot', rev: 1, objects: [object] })
  el = await mount(panel.Panel)
  assert.equal(panel.showsDecision('req-old'), true)
  assert.equal(panel.showsDecision('req-live'), false)
  assert.ok(el.querySelector('[data-ask-row]'), 'canonical consumer must not locally expire the published live ask')
  assert.equal(el.querySelector('[data-decision-status="req-old"]')?.textContent, ask.decision.text)
  // Producer retirement removes the ask, not its independently recorded receipt.
  const retired = published(2, { waiting: [row(ask.key, { decision: ask.decision })] })
  retired.resolutions = object.resolutions
  await change(() => cache.begin(scope).receive({ type: 'snapshot', rev: 2, objects: [retired] }))
  assert.equal(el.querySelector('[data-ask-row]'), null)
  assert.equal(panel.showsDecision('req-old'), true)
  assert.equal(el.querySelector('[data-decision-status="req-old"]')?.textContent, ask.decision.text)
})
