// Shared real producers -> canonical core collector/reducer -> shared cache/SDK -> mounted surfaces.
import { test, assert, canonicalTest, available } from '../../session-tasks/test/canonical-support.mjs'
import { resolve } from 'node:path'
import { readFileSync, existsSync, mkdtempSync, rmSync } from 'node:fs'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
const mods = fileURLToPath(new URL('../../../', import.meta.url))
const core = process.env.HERMES_CORE_SOURCE || resolve(mods, '../core')
const sharedAvailable = existsSync(resolve(core, 'tests/fixtures/session-state-v2/scenarios.json'))
if (process.env.HERMES_CORE_SOURCE && !sharedAvailable) throw new Error('Explicit core lacks shared scenarios')
const baseline = JSON.parse(readFileSync(resolve(mods, 'plugins/session-panel/tests/session_state_v2_goldens.json'), 'utf8'))
const actual = sharedAvailable && available ? (() => {
  const home = mkdtempSync(resolve(process.env.TMPDIR || '/home/ubuntu/.hermes/cache/scratch', 'panel-session-v2-node-'))
  try {
    return JSON.parse(execFileSync(process.env.HERMES_MODS_PYTHON || 'python3',
      [fileURLToPath(new URL('./fixtures/session-state-v2-canonical.py', import.meta.url))],
      { encoding: 'utf8', env: { ...process.env, HERMES_CORE_SOURCE: core, PYTHONPATH: core, HOME: home, HERMES_HOME: resolve(home, '.hermes') } }))
  } finally { rmSync(home, { recursive: true, force: true }) }
})() : null
const panel = available ? await import('../plugin.js') : null
const tasks = available ? await import('../../session-tasks/plugin.js') : null
const flatten = sections => Object.entries(sections).flatMap(([section, rows]) => rows.map(row => ({ section, row })))
const css = (property, value) => { const node = document.createElement('span'); node.style[property] = value; return node.style[property] }

test('shared manifest exactly covers every golden scenario', { skip: !actual }, () => {
  const shared = JSON.parse(readFileSync(resolve(core, 'tests/fixtures/session-state-v2/scenarios.json')))
  assert.equal(shared.scenarios.length, 17)
  assert.deepEqual(actual.coverage, shared.scenarios.map(c => c.id))
  assert.deepEqual(actual.coverage, baseline.coverage)
  assert.deepEqual(Object.keys(actual.cases).sort(), Object.keys(baseline.cases).sort())
  assert.equal(actual.now, baseline.now)
})

for (const id of actual?.coverage || []) canonicalTest(`shared ${id}: mounted Panel + Strip + exact choice binding`, async ({ cache, sdk, scope, host, atom, mount, change }) => {
  panel.resetDecisionForTests(); window.localStorage.clear()
  const sourceCase = actual.cases[id], object = sourceCase.object
  scope = { ...scope, profile: 'default' }
  host.state.focusedStoredSessionId = atom('fixture-chat')
  host.state.focusedSessionOwner = atom(scope)
  const wire = cache.begin(scope)
  wire.receive({ type: 'snapshot', rev: object.rev, objects: [object] })
  const pristine = JSON.stringify(cache.select(scope, 'fixture-chat'))
  assert.deepEqual(cache.select(scope, 'fixture-chat'), object)
  assert.equal(cache.select({ ...scope, profile: 'foreign' }, 'fixture-chat'), null)
  assert.equal(cache.select({ ...scope, connectionId: 'foreign' }, 'fixture-chat'), null)
  const failures = []
  const check = fn => { try { fn() } catch (error) { failures.push(error) } }
  const realNow = Date.now
  Date.now = () => actual.now * 1000
  try {
    const el = await mount(panel.Panel)
    const expected = structuredClone(baseline.cases[id].model)
    // Explicit source-adapter deltas, not golden regeneration: the real collector
    // publishes [] (known empty observations) and hydrated blocking reasons. The
    // old Feed fixture omitted both. Preserve every other golden field below.
    const expectedRow = Object.values(expected.sections).flat()[0]
    if (id === 'running_card') expectedRow.detail = 'status unknown (no observation for card) · last known: running'
    const reasons = {waiting_ci:'CI completes',waiting_clock:'Fixture cooldown finishes',waiting_deploy:'Deployment completes'}
    if (reasons[id]) expectedRow.details.unshift(`Blocking reason: ${reasons[id]}`)
    if (id === 'waiting_clock') {
      // The hydrated reason is the canonical primary text; structured wait facts
      // still carry the original wait clock and are asserted/rendered below.
      expectedRow.detail = 'Fixture cooldown finishes on fixture-gateway'
      delete expectedRow.clock_text
    }
    // P3 preserves the separately landed historical running-color correction.
    if (id === 'stale_replica') expectedRow.last_wait_kind = 'agent'
    const expectedRows = flatten(expected.sections)
    const rows = flatten(object.sections)
    assert.deepEqual(rows.map(({section,row}) => [section,row.key,row.title]), expectedRows.map(({section,row}) => [section,row.key,row.title]), `${id}: golden membership, order and titles`)
    assert.deepEqual(object.groups, expected.groups, `${id}: golden hierarchy groups`)
    if (expectedRows.length) {
    assert.ok(el.querySelector('[data-session-panel]'))
    const model = panel.cachedModel({ ...scope, session: 'fixture-chat' })
    assert.equal(el.querySelector('[data-session-status]').textContent, model.header.label || model.header.state)
    assert.equal(el.querySelectorAll('[data-panel-row]').length, expectedRows.length)
    assert.equal(el.querySelector('[data-session-state-rev]').dataset.sessionStateRev, String(object.rev))
    for (const { section, row } of rows) {
      const golden = expectedRows.find(e => e.row.key === row.key).row
      // Preserve the retired suite's golden semantics, not its duplicate producer.
      // Request IDs are checked against the actual mirror below: the canonical
      // fixture uses real SQLite event IDs rather than the old synthesized events.
      for (const field of ['kind','id','title','detail','details','clock_text','blocker','waiting_since',
        'wait_kind','last_wait_kind','attention','parent','depth','options','situation','only_you']) {
        check(() => assert.deepEqual(row[field], golden[field], `${id}: golden ${field}`))
      }
      const node = [...el.querySelectorAll('[data-panel-row]')].find(n => n.dataset.panelRow === row.key)
      assert.ok(node, `${id} ${row.key}`)
      assert.ok(node.textContent.includes(golden.title))
      const painted = panel.clockRow(row, actual.now)
      const goldenPaint = panel.clockRow(golden, actual.now)
      check(() => assert.equal(painted.detail, goldenPaint.detail, `${id}: rendered golden detail`))
      if (golden.blocker && section === 'waiting') check(() => assert.ok(node.hasAttribute('data-waiting-row'), `${id}: structured blocker hierarchy remains mounted`))
      if (painted.detail) assert.ok((node.hasAttribute('data-waiting-row') ? node.title : node.textContent).includes(painted.detail), `${id}: ${painted.detail}`)
      if (node.hasAttribute('data-waiting-row')) {
        assert.equal(node.querySelector('[data-blocker-kind]').textContent, row.blocker.kind)
        assert.equal(node.querySelector('[data-blocker-target]').textContent, row.blocker.target.label)
        assert.doesNotMatch(node.querySelector('[data-blocker-line]').textContent, /last known:|panel data|asks origin:/)
      }
      const detailText = node.querySelector('[data-ask-title]')?.title || node.textContent
      for (const detail of painted.details || []) if (typeof detail === 'string') assert.ok(detailText.includes(detail) || node.textContent.includes(detail), detail)
      const tree = node.closest('[data-tree-node]')
      assert.equal(tree.dataset.treeParent || '', row.parent || '')
      assert.equal(Number(tree.dataset.treeDepth || 0), row.depth || 0)
      const pip = node.querySelector('[data-row-pip]')
      if (pip) {
        const kind = row.wait_kind || row.last_wait_kind
        const color = row.attention === 'triage_overdue' ? '#f85149' : section === 'waiting'
          ? ({ agent: '#3b82f6', deploy: '#a371f7', ci: '#38bdf8', clock: '#38bdf8', card: '#38bdf8' }[kind] || '#d29922')
          : ({ stuck: '#f0883e', running: '#3b82f6', ready: '#3fb950', done: '#8b949e' }[section])
        assert.equal(section === 'waiting' && row.attention !== 'triage_overdue' ? pip.style.borderColor : pip.style.backgroundColor, css('color',color))
      }
      if (section === 'needs_you') {
        assert.equal(node.style.borderLeftColor, 'rgb(248, 81, 73)')
        if (golden.situation) assert.equal(node.querySelector('[data-ask-situation]').textContent, golden.situation)
        if (golden.only_you) assert.equal(node.querySelector('[data-ask-only-you]').textContent, golden.only_you)
        const request = sourceCase.requests.find(r => r.requestId === row.request_id)
        const action = row.actions.find(a => a.kind === 'decide')
        assert.deepEqual(action.owner, request.owner)
        assert.equal(action.revision, request.revision)
        assert.deepEqual(row.options, golden.options)
        assert.equal(node.dataset.askBinding, JSON.stringify([request.owner.gatewayId, request.owner.profile, request.requestId]))
        const buttons = [...node.querySelectorAll('[data-choice-letter]')]
        assert.deepEqual(buttons.map(b => b.dataset.choiceLetter), golden.options.map(o => o.letter))
        for (let i=0; i<buttons.length; i++) {
          assert.equal(buttons[i].disabled, false)
          assert.equal(buttons[i].querySelector('[data-option-label]').textContent, golden.options[i].name)
          assert.equal(buttons[i].querySelector('[data-option-detail]').textContent, golden.options[i].detail)
        }
      }
    }
    } else {
      assert.equal(el.querySelector('[data-session-panel]'), null, 'rowless failed-turn golden has no fabricated tile')
    }
    // Mount the real Strip, never a hand-built chip list or retired task adapter.
    await mount(tasks.Strip)
    const strip = el.querySelector('[data-slot="session-tasks"]')
    if (!strip) {
      assert.equal(rows.length, 0)
      assert.ok(['idle', 'done'].includes(sdk.view(scope, 'fixture-chat').status))
    } else {
    assert.equal(strip.dataset.rev, String(object.rev))
    assert.equal(strip.dataset.status, sdk.view(scope, 'fixture-chat').status)
    const chips = tasks.canonicalChips(sdk.view(scope, 'fixture-chat'), scope)
    const nodes = [...el.querySelectorAll('[data-session-task]')]
    assert.equal(nodes.length, chips.length)
    check(() => assert.equal(chips.length, rows.filter(e => e.section !== 'done').length, 'terminal history is not active work'))
    for (let i=0; i<chips.length; i++) {
      const chip = chips[i], node = nodes[i]
      const row = rows.find(e => e.row.id === chip.id || `${e.row.kind}:${e.row.id}` === chip.id)?.row
      assert.ok(row, `${id}: chip source must identify a canonical row`)
      check(() => assert.equal(chip.label, row.title, `${id}: Strip uses the same source title`))
      check(() => assert.equal(chip.detail, panel.clockRow(row, actual.now).detail, `${id}: Strip retains golden Panel wording and display clocks`))
      assert.equal(node.title, [chip.label, chip.detail].filter(Boolean).join('\n'))
      assert.equal(node.querySelector('[data-chip-pip]').style.background, css('background', tasks.chipColor(chip.colour)))
      const section = rows.find(e => e.row === row).section
      const kind = row.wait_kind || row.last_wait_kind
      const expectedColour = row.attention === 'triage_overdue' ? 'red' : kind === 'deploy' ? 'purple'
        : ['ci','clock','card'].includes(kind) ? 'light_blue' : kind === 'agent' ? 'blue'
        : ({needs_you:'red',stuck:'amber',running:'blue',waiting:'amber',ready:'green',done:'grey'}[section])
      check(() => assert.equal(chip.colour, expectedColour, `${id}: producer category palette`))
      const hierarchy = [...el.querySelectorAll('[data-row-key]')].find(n => n.dataset.rowKey === row.key)
      assert.ok(hierarchy)
      assert.equal(hierarchy.dataset.parent || '', row.parent || '')
      assert.equal(Number(hierarchy.dataset.depth || 0), row.depth || 0)
      if (['process','subagent'].includes(row.kind)) check(() => assert.equal(chip.state, row.evidence_state || 'unknown', 'source evidence, not scenario name, decides running'))
    }
    }
    const ask = rows.find(e => e.section === 'needs_you')?.row
    if (ask) {
      await mount(panel.Panel)
      const posts = []
      let reject
      globalThis.__canonicalApi = req => { posts.push(req); return new Promise((_, no) => { reject = no }) }
      await change(() => el.querySelector('[data-choice-letter]').click())
      const request = sourceCase.requests.find(r => r.requestId === ask.request_id)
      const card = Object.values(object.cards).find(c => c.view.key === ask.key)
      assert.equal(posts.length, 1)
      assert.equal(posts[0].connectionId, scope.connectionId)
      assert.equal(posts[0].profile, request.owner.profile)
      assert.deepEqual(posts[0].body.request_owner, request.owner)
      assert.equal(posts[0].body.request_id, request.requestId)
      assert.equal(posts[0].body.request_revision, request.revision)
      assert.equal(posts[0].body.choice_id, ask.options[0].choice_id)
      assert.equal(posts[0].body.session_id, request.owner.storedSessionId)
      assert.equal(posts[0].body.card, card.key)
      assert.equal(posts[0].body.episode, card.block_episode)
      assert.ok(posts[0].body.idempotency_key)
      assert.match(el.textContent, /Resolving/)
      await mount(tasks.Strip)
      assert.equal(el.querySelector('[data-slot="session-tasks"]').dataset.resolving, 'true')
      await change(async () => { reject(new Error('fixture refusal')); await new Promise(resolve => setImmediate(resolve)) })
    }
    assert.equal(JSON.stringify(cache.select(scope,'fixture-chat')), pristine, 'mounted surfaces/actions never mutate canonical custody')
    if (failures.length) throw new AggregateError(failures, `${id}: canonical surface parity gaps`)
  } finally { Date.now = realNow; panel.resetDecisionForTests() }
})
