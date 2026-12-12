import { test } from 'node:test'
import assert from 'node:assert/strict'
import { m, render, all, text, slot, byAction, SAMPLE_VIEW } from './helpers/loops-ui.mjs'

test('summarizeLaneGuardian covers off, accelerating, retro_running, drag signals, healthy, and defaults', () => {
  const def = m.summarizeLaneGuardian(null)
  assert.equal(def.mode, 'advise')
  assert.equal(def.label, 'Healthy')
  assert.equal(def.tone, 'ok')
  assert.equal(def.retroCommitThreshold, 15)
  assert.equal(def.retroFrictionThreshold, 4)

  const off = m.summarizeLaneGuardian({ guardian_mode: 'off', guardian_state: { anomalies: [{ id: 'a1' }] } })
  assert.equal(off.mode, 'off')
  assert.equal(off.label, 'Guardian off')
  assert.equal(off.tone, 'muted')

  const accel = m.summarizeLaneGuardian({
    guardian_mode: 'auto',
    guardian_state: { status: 'accelerating', active_accelerate_card_id: 'c-acc-1' }
  })
  assert.equal(accel.mode, 'auto')
  assert.equal(accel.status, 'accelerating')
  assert.equal(accel.label, 'Accelerating')
  assert.equal(accel.tone, 'info')
  assert.equal(accel.activeAccelerateCardId, 'c-acc-1')

  const retro = m.summarizeLaneGuardian({
    guardian_mode: 'auto',
    guardian_state: { status: 'retro_running', active_retro_card_id: 'c-ret-1' }
  })
  assert.equal(retro.status, 'retro_running')
  assert.equal(retro.label, 'Retro running')
  assert.equal(retro.tone, 'info')

  const oneSignal = m.summarizeLaneGuardian({
    guardian_mode: 'advise',
    guardian_state: {
      anomalies: [{ id: 'a1', summary: 'CI bottleneck', fanout: 4 }],
      pending_suggestions: [{ id: 's1', summary: 'Apply fix', status: 'applied' }]
    }
  })
  assert.equal(oneSignal.anomalyCount, 1)
  assert.equal(oneSignal.suggestionCount, 0)
  assert.equal(oneSignal.label, '1 drag signal')
  assert.equal(oneSignal.tone, 'warn')

  const multiSignal = m.summarizeLaneGuardian({
    guardian: {
      guardian_mode: 'advise',
      guardian_state: {
        anomalies: [{ id: 'a1' }],
        pending_suggestions: [{ id: 's1' }, { id: 's2' }],
        retro_commits: 9,
        retro_commit_threshold: 15,
        retro_friction: 3,
        retro_friction_threshold: 4
      }
    }
  })
  assert.equal(multiSignal.label, '2 drag signals')
  assert.equal(multiSignal.tone, 'warn')
  assert.equal(multiSignal.retroCommits, 9)
  assert.equal(multiSignal.retroFriction, 3)
})

test('Lane Guardian renders glanceable pills on loops & lanes_without_loop and wires panel mode/trigger/suggestion REST actions', async () => {
  const restCalls = []
  const loopsPayload = {
    available: true,
    cp_available: true,
    loops: [
      {
        lane: 'babybear',
        title: 'babybear',
        repo_name: 'babybear',
        done: 10,
        total: 20,
        pct: 50,
        running: 3,
        max_concurrent_runs: 8,
        status: 'active',
        guardian_mode: 'advise',
        guardian_state: {
          status: 'healthy',
          retro_commits: 7,
          retro_commit_threshold: 15,
          retro_friction: 2,
          retro_friction_threshold: 4,
          anomalies: [{ id: 'an-1', summary: 'Root blocker stalling merge train', root_blocker: 'card-42', fanout: 6 }],
          pending_suggestions: [
            { id: 'sug-auto', summary: 'Bump concurrency to 10', action: 'set_concurrency' },
            { id: 'sug-manual', summary: 'Coordinate release cut', action: 'manual' }
          ],
          recent_actions: [
            { id: 'act-1', summary: 'Unblocked card-11', at: '2026-12-08T00:10:00Z', outcome: 'ok' },
            { id: 'act-2', summary: 'Ran retro sweep', at: '2026-12-07T22:00:00Z', outcome: 'ok' }
          ]
        }
      }
    ],
    lanes_without_loop: [
      {
        lane: 'hermes',
        name: 'hermes',
        title: 'hermes',
        running: 2,
        scheduled: 0,
        blocked: 0,
        max_concurrent_runs: 6,
        status: 'active',
        guardian_mode: 'off',
        guardian_state: {}
      }
    ],
    project_role_mixes: []
  }
  const viewPayload = {
    ...SAMPLE_VIEW,
    lane_status: 'active',
    guardian: {
      guardian_mode: 'advise',
      guardian_state: loopsPayload.loops[0].guardian_state
    },
    lane_summary: {
      guardian_mode: 'advise',
      guardian_state: loopsPayload.loops[0].guardian_state
    }
  }

  const store = m.createStore({
    rest: async (path, opts = {}) => {
      restCalls.push({ path, method: opts.method || 'GET', body: opts.body })
      if (path === '/loops' || path.startsWith('/loops?')) return loopsPayload
      if (path.startsWith('/loops/view')) return viewPayload
      if (path === '/loops/lanes/babybear/guardian') {
        const nextMode = opts.body?.guardian_mode || 'auto'
        loopsPayload.loops[0].guardian_mode = nextMode
        viewPayload.guardian.guardian_mode = nextMode
        viewPayload.lane_summary.guardian_mode = nextMode
        return { ok: true, lane: 'babybear', guardian_mode: nextMode }
      }
      if (path === '/loops/lanes/babybear/guardian/trigger') {
        const k = opts.body?.kind
        const nextState = {
          ...loopsPayload.loops[0].guardian_state,
          status: k === 'accelerate' ? 'accelerating' : 'retro_running'
        }
        loopsPayload.loops[0].guardian_state = nextState
        viewPayload.guardian.guardian_state = nextState
        viewPayload.lane_summary.guardian_state = nextState
        return { ok: true, lane: 'babybear', guardian_state: nextState }
      }
      if (path.endsWith('/apply') || path.endsWith('/dismiss')) {
        return { ok: true, lane: 'babybear' }
      }
      return { ok: true }
    }
  })

  try {
    await store.fetchLoops()
    const portfolioTree = render(m.LoopsPage({ store }))
    const pills = all(portfolioTree, n => n.props && n.props['data-testid'] === 'lane-guardian-pill')
    assert.equal(pills.length, 2)
    const pillByLane = Object.fromEntries(pills.map(p => [p.props['data-lane'], p]))
    assert.equal(text(pillByLane.babybear), '2 drag')
    assert.match(pillByLane.babybear.props.title, /2 drag signals \(Advise\)/)
    assert.equal(text(pillByLane.hermes), 'guardian off')
    assert.match(pillByLane.hermes.props.title, /Guardian off \(Off\)/)
    assert.equal(slot(portfolioTree, 'loop-guardian-pill-row').length, 0)
    assert.equal(slot(portfolioTree, 'human-concurrency-pin-row').length, 0)

    // Open detail view for babybear and inspect LaneGuardianPanel
    store.openLoopDetail('babybear', 'progress')
    await store.fetchLoopView('babybear')
    let detailTree = render(m.LoopsPage({ store }))
    const panel = all(detailTree, n => n.props && n.props['data-testid'] === 'lane-guardian-panel')[0]
    assert.ok(panel, 'expected data-testid="lane-guardian-panel" in detail view')
    assert.match(text(panel), /Retro: 7 \/ 15 settled · 2 \/ 4 friction/)
    assert.match(text(panel), /Root blocker stalling merge train/)
    assert.match(text(panel), /fanout 6/)
    assert.match(text(panel), /Unblocked card-11/)

    // Non-manual suggestion has Apply + Dismiss; manual suggestion has Dismiss only
    const applyBtns = byAction(panel, 'guardian-apply-suggestion')
    const dismissBtns = byAction(panel, 'guardian-dismiss-suggestion')
    assert.equal(applyBtns.length, 1)
    assert.equal(applyBtns[0].props['data-suggestion-id'], 'sug-auto')
    assert.equal(dismissBtns.length, 2)

    // Mode toggle -> PUT /loops/lanes/babybear/guardian + optimistic update
    const autoBtn = byAction(panel, 'guardian-mode').find(b => b.props['data-mode'] === 'auto')
    assert.ok(autoBtn)
    await store.updateLaneGuardian('babybear', { guardian_mode: 'auto' })
    const putCall = restCalls.find(c => c.method === 'PUT' && c.path === '/loops/lanes/babybear/guardian')
    assert.ok(putCall)
    assert.deepEqual(putCall.body, { guardian_mode: 'auto' })
    assert.equal(store.$loopViewByLane.get().babybear.guardian.guardian_mode, 'auto')

    // Trigger buttons -> POST /loops/lanes/babybear/guardian/trigger
    const accelBtn = all(panel, n => n.props && n.props['data-testid'] === 'guardian-trigger-accelerate')[0]
    const retroBtn = all(panel, n => n.props && n.props['data-testid'] === 'guardian-trigger-retro')[0]
    assert.ok(accelBtn && !accelBtn.props.disabled)
    assert.ok(retroBtn && !retroBtn.props.disabled)

    await store.triggerLaneGuardian('babybear', 'accelerate')
    const trigAccel = restCalls.find(c => c.method === 'POST' && c.path === '/loops/lanes/babybear/guardian/trigger' && c.body?.kind === 'accelerate')
    assert.ok(trigAccel)

    // After accelerating status patch, Accelerate button is disabled
    detailTree = render(m.LoopsPage({ store }))
    const accelBtnAfter = all(detailTree, n => n.props && n.props['data-testid'] === 'guardian-trigger-accelerate')[0]
    assert.equal(accelBtnAfter.props.disabled, true)

    await store.triggerLaneGuardian('babybear', 'retro')
    const trigRetro = restCalls.find(c => c.method === 'POST' && c.path === '/loops/lanes/babybear/guardian/trigger' && c.body?.kind === 'retro')
    assert.ok(trigRetro)

    // Apply & Dismiss suggestion REST calls
    await store.applyGuardianSuggestion('babybear', 'sug-auto')
    assert.ok(restCalls.find(c => c.method === 'POST' && c.path === '/loops/lanes/babybear/guardian/suggestions/sug-auto/apply'))

    await store.dismissGuardianSuggestion('babybear', 'sug-manual')
    assert.ok(restCalls.find(c => c.method === 'POST' && c.path === '/loops/lanes/babybear/guardian/suggestions/sug-manual/dismiss'))
  } finally {
    store.dispose()
  }
})

test('summarizeLaneGuardian and LaneGuardianPanel honor nested guardian_state.retro keys and anomaly.message', () => {
  const accelNested = m.summarizeLaneGuardian({
    guardian_mode: 'auto',
    guardian_state: {
      retro: {
        commits_since_retro: 11,
        friction_runs_24h: 3,
        active_accelerate_card_id: 'card-acc-77'
      }
    }
  })
  assert.equal(accelNested.retroCommits, 11)
  assert.equal(accelNested.retroFriction, 3)
  assert.equal(accelNested.activeAccelerateCardId, 'card-acc-77')
  assert.equal(accelNested.status, 'accelerating')
  assert.equal(accelNested.label, 'Accelerating')

  const retroNested = m.summarizeLaneGuardian({
    guardian_mode: 'advise',
    guardian_state: {
      retro: {
        commits_since_retro: 15,
        friction_runs_24h: 4,
        active_retro_card_id: 'card-ret-88'
      },
      anomalies: [
        { id: 'an-msg', kind: 'starved', message: 'Merge queue stalled for 45m', fanout: 3 }
      ]
    }
  })
  assert.equal(retroNested.activeRetroCardId, 'card-ret-88')
  assert.equal(retroNested.status, 'retro_running')
  assert.equal(retroNested.label, 'Retro running')

  const panelTree = render(m.LaneGuardianPanel({
    lane: 'babybear',
    guardian: {
      guardian_mode: 'advise',
      guardian_state: {
        retro: {
          commits_since_retro: 12,
          friction_runs_24h: 3,
          active_retro_card_id: 'card-ret-88'
        },
        anomalies: [
          { id: 'an-msg', kind: 'starved', message: 'Merge queue stalled for 45m', fanout: 3 }
        ]
      }
    }
  }))
  assert.match(text(panelTree), /Retro: 12 \/ 15 settled · 3 \/ 4 friction/)
  assert.match(text(panelTree), /Merge queue stalled for 45m/)
  const retroBtn = all(panelTree, n => n.props && n.props['data-testid'] === 'guardian-trigger-retro')[0]
  assert.equal(retroBtn.props.disabled, true)
})
