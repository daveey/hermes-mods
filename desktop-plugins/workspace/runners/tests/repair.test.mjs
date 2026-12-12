// CI slot popover: create a repair, reopen the same session, and stay disabled without an incident.
import test from 'node:test'
import assert from 'node:assert/strict'
import { React, loadPlugin, mount, route } from './sdk-mock.mjs'

const P = await loadPlugin()
// These tests look at individual CI machines: start with every CI group expanded.
localStorage.setItem('hermes-runners-ci-open', JSON.stringify(P.CI_GROUPS))
const NOW = Date.parse('2026-10-28T23:00:00Z')
const ENTITY = 'runner_' + 'ab'.repeat(16)
const INCIDENT = 'incident_' + 'cd'.repeat(8)
const REPAIR = 'repair_' + 'ef'.repeat(8)
const START = 'start_' + '12'.repeat(8)
const OWNER = {
  gateway_id: '00000000-0000-4000-8000-000000000001',
  profile: 'example',
  owner_epoch: 1,
  config_revision: 1
}

function enrollment(repairSessions = true) {
  return {
    contract_version: 1, profile: 'example', enrolled: true,
    capabilities: ['inventory', 'inspect', 'refresh', 'repair'],
    features: { repair_sessions: repairSessions }
  }
}

function detail({ incident = true, repair = null } = {}) {
  return {
    meta: { contract_version: 1, owner: { ...OWNER } },
    data: {
      runner: { id: ENTITY, host_id: null, display_name: 'example-ci-1' },
      incidents: incident ? [{ id: INCIDENT, entity_id: ENTITY, resolved_at: null }] : [],
      repairs: repair ? [repair] : [],
      hosts: []
    }
  }
}

function repairRecord(session = {}) {
  return {
    id: REPAIR, entity_id: ENTITY, owner: { ...OWNER }, incident_id: INCIDENT,
    session: { start_request_id: START, stored_session_id: 'same_session', lineage_tip_id: 'same_session', state: 'running', ...session }
  }
}

function fleetBody() {
  return {
    contract_version: 1, profile: 'example',
    gateways: { state: 'ready', machines: [] },
    ci: {
      state: 'ready', hidden_deregistered: 0, machines: [{
        name: 'example-ci', ephemeral: false, labels: [], warnings: [],
        slots: [{ id: ENTITY, runner: 'example-ci-1', state: 'offline', labels: [] }]
      }]
    }
  }
}

function harness({ incident = true, repair = null, repairSessions = true } = {}) {
  const calls = [], opens = [], rpc = []
  const ctx = {
    rest: async (path, options) => {
      calls.push({ path, options })
      if (path.includes('/enrollment')) return enrollment(repairSessions)
      if (path.includes('/runners/')) return detail({ incident, repair })
      if (path.includes('/repairs/') && options?.method !== 'POST')
        return { meta: { contract_version: 1, owner: { ...OWNER } }, data: { repair: repair || repairRecord() } }
      if (path.includes('/repairs'))
        return { meta: { contract_version: 1, owner: { ...OWNER } }, data: { repair: repairRecord(), owner_route: null, route_status: 'unresolved' } }
      throw Error(`unexpected ${path}`)
    }
  }
  const ownerHost = {
    profileRoutes: async () => [{ ...route }],
    requestProfile: async (...args) => {
      rpc.push(args)
      return {
        gateway_id: 'install:core-authority', profile: route.targetProfile,
        stored_session_id: 'same_session', resolved_session_id: 'same_session',
        exists: true, reconciliation: 'running'
      }
    },
    openSession: async (...args) => { opens.push(args) }
  }
  const view = P.merge([{ route, body: fleetBody(), at: NOW }], NOW)
  const repairClient = P.createRepairClient(ctx, ownerHost)
  return { calls, opens, rpc, view, repairClient }
}

async function openAction(ui, id) {
  await ui.click(ui.container.querySelector(`[data-runner-slot="${id}"]`))
  for (let i = 0; i < 6; i++) {
    const button = ui.container.querySelector('[data-repair-action]')
    if (button?.getAttribute('data-repair-ready') === '1') return button
    await ui.flush()
  }
  throw Error('repair action did not resolve')
}

for (const state of ['reserved', 'queued', 'running', 'unknown', 'completed']) {
  test(`retired repair action: ${state} never reserves, replays or opens`, async () => {
    const f = harness({ repair: repairRecord({ state }) })
    const ui = await mount(React.createElement(P.CiPanel, { view: f.view, now: NOW, repairClient: f.repairClient }))
    try {
      const action = await openAction(ui, ENTITY)
      assert.equal(action.textContent, 'Repair sessions unavailable')
      assert.equal(action.disabled, true)
      assert.match(action.title, /retired.*safe session-start API unavailable/)
      await ui.click(action)
      await assert.rejects(f.repairClient.repair({}), /retired/)
      await assert.rejects(f.repairClient.openRepair(route, OWNER, repairRecord({ state })), /retired/)
      assert.deepEqual(f.calls, [])
      assert.deepEqual(f.rpc, [])
      assert.deepEqual(f.opens, [])
    } finally { await ui.close() }
  })
}

test('retirement ignores old enrollment flags, missing incident and disconnected owner', async () => {
  for (const repairSessions of [true, false]) {
    const f = harness({ incident: false, repairSessions })
    for (const sourceError of [undefined, 'offline']) {
      const prep = await f.repairClient.prepare(route, { id: ENTITY }, sourceError)
      assert.equal(prep.enabled, false)
      assert.equal(prep.row, null)
    }
    assert.deepEqual(f.calls, [])
  }
})

test('hover then click retains a disabled popover', async () => {
  const f = harness()
  const ui = await mount(React.createElement(P.CiPanel, { view: f.view, now: NOW, repairClient: f.repairClient }))
  try {
    const slot = ui.container.querySelector(`[data-runner-slot="${ENTITY}"]`)
    const { MouseEvent } = ui.container.ownerDocument.defaultView
    await React.act(async () => slot.dispatchEvent(new MouseEvent('mouseover', {
      bubbles: true, relatedTarget: ui.container.ownerDocument.body
    })))
    await ui.flush()
    assert.ok(ui.container.querySelector('[data-repair-action]'))
    const action = await openAction(ui, ENTITY)
    assert.equal(action.disabled, true)
    await ui.click(action)
    assert.deepEqual(f.opens, [])
  } finally { await ui.close() }
})
