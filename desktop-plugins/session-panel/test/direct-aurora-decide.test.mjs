import { test } from 'node:test'
import assert from 'node:assert/strict'
import { register } from 'node:module'

// Lightweight stub DOM/window (no jsdom or desktop checkout required).
const storage = new Map()
globalThis.window = {
  localStorage: {
    getItem: k => (storage.has(k) ? storage.get(k) : null),
    setItem: (k, v) => { storage.set(k, String(v)) },
    removeItem: k => { storage.delete(k) },
    clear: () => { storage.clear() },
  },
  addEventListener: () => {},
  removeEventListener: () => {},
  dispatchEvent: () => true,
  Event: class FakeEvent { constructor(type) { this.type = type } },
}
globalThis.document = { hidden: false, addEventListener: () => {}, removeEventListener: () => {} }

globalThis.__testHost = {}
register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(s, c, n) {
  const m = {
    'react': 'export const useState=(v)=>[v,()=>{}],useEffect=()=>{},useRef=(v)=>({current:v})',
    'react/jsx-runtime': 'export const jsx=(t,p)=>({type:t,props:p}),jsxs=(t,p)=>({type:t,props:p})',
    '@hermes/plugin-sdk': 'export const host=globalThis.__testHost,Codicon=()=>null,DisclosureCaret=()=>null,COMPOSER_AREAS={top:"composer.top"},useValue=a=>a?.get?.()',
  }
  return m[s] ? { url: 'data:text/javascript,' + encodeURIComponent(m[s]), shortCircuit: true } : n(s, c)
}
export async function load(u, c, n) {
  if (u.endsWith('/plugin.js')) {
    const fs = await import('node:fs/promises')
    return { format: 'module', source: await fs.readFile(new URL(u), 'utf8'), shortCircuit: true }
  }
  return n(u, c)
}
`))

const panel = await import('../plugin.js')

const emptyModel = session => ({
  version: 1,
  header: { state: 'idle', label: 'Idle', counts: { needs_you: 0, stuck: 0, running: 0, waiting: 0, ready: 0, done: 0 }, pips: [] },
  sections: { needs_you: [], stuck: [], running: [], waiting: [], ready: [], done: [] },
  diagnostics: [],
  freshness: { trusted: true, computed_at: Date.now() / 1000, ttl_s: 60 },
  session,
})

test('chooseModelOption routes target=aurora directly to /session-panel/decide + decision-refresh with zero user-steps calls', async () => {
  storage.clear()
  const calls = []
  const row = {
    key: 'question:aurora:default:sess-1:ask_1',
    source: 'question',
    id: 'ask_1',
    title: 'Deploy v2?',
    request_id: 'ask_1',
    request_revision: 1,
    ask_id: 'ask_1',
    card_id: null,
    session_id: 'sess-1',
    options: [
      { letter: 'A', name: 'Deploy now', choice_id: 'opt_a', choice_action: 'release' },
      { letter: 'B', name: 'Hold', choice_id: 'opt_b' },
    ],
    actions: [
      {
        kind: 'decide',
        target: 'aurora',
        ask_id: 'ask_1',
        card_id: null,
        session_id: 'sess-1',
        request_id: 'ask_1',
        revision: 1,
        owner: { gatewayId: 'aurora', profile: 'default', storedSessionId: 'sess-1' },
        choices: [
          { id: 'opt_a', label: 'Deploy now', effect: 'approve', action: 'release' },
          { id: 'opt_b', label: 'Hold', effect: 'decline' },
        ],
      },
    ],
  }
  let invalidations = 0, reconciliations = 0
  const inbox = { refreshCommitted: async () => { reconciliations++ } }
  window.__sessionPanel = { projection: {
    get: id => id === 'inbox' ? inbox : null,
    invalidate: async id => {
      assert.equal(id, 'inbox'); invalidations++
      delete window.__sessionPanel
      return false // Provider retired before its queued committed read ran.
    }
  } }
  const sourceRoute = { connectionId: 'hub-1', profile: 'default', session: 'sess-1' }
  const call = async (path, opts) => {
    calls.push({ path, opts })
    if (path === '/api/plugins/session-panel/decide') {
      return { ok: true, state: 'delivered', ask_id: 'ask_1', card_id: null, session: 'sess-1', idempotency_key: opts.body.idempotencyKey }
    }
    if (path === '/api/plugins/session-panel/decision-refresh') {
      return {
        feed: 'session-panel',
        epoch: 'ep-1',
        rev: 2,
        bundle: { session: 'sess-1', computed_at: Date.now() / 1000, model: emptyModel('sess-1') },
      }
    }
    throw Error(`Unexpected path: ${path}`)
  }

  await panel.chooseModelOption(row, row.options[0], sourceRoute, { call })
  await new Promise(r => setTimeout(r, 20))

  assert.equal(calls.filter(c => c.path.includes('user-steps')).length, 0, 'must make zero user-steps calls')
  assert.equal(reconciliations, 1, 'retired provider forwards reconciliation to surviving Inbox store')
  const decideCall = calls.find(c => c.path === '/api/plugins/session-panel/decide')
  assert.ok(decideCall, 'must POST /api/plugins/session-panel/decide')
  assert.equal(decideCall.opts.method, 'POST')
  assert.equal(decideCall.opts.body.session, 'sess-1')
  assert.equal(decideCall.opts.body.askId, 'ask_1')
  assert.equal(decideCall.opts.body.choiceId, 'opt_a')
  assert.equal(decideCall.opts.body.choiceAction, 'release')
  assert.equal(decideCall.opts.body.answerText, 'Deploy now')

  const refreshCall = calls.find(c => c.path === '/api/plugins/session-panel/decision-refresh')
  assert.ok(refreshCall, 'must follow up with POST /api/plugins/session-panel/decision-refresh')
  assert.equal(refreshCall.opts.body.session, 'sess-1')

  assert.equal(panel.modelDecisionStatus(row)?.text, 'Decision delivered.')
  storage.clear()
  const secondRow = { ...row, request_revision: 2, actions: row.actions.map(a => ({ ...a, revision: 2 })) }
  invalidations = 0
  window.__sessionPanel = { projection: { invalidate: async () => { invalidations++ } } }
  await panel.chooseModelOption(secondRow, row.options[0], sourceRoute, { call: async (path, opts) => {
    if (path.endsWith('/decision-refresh')) throw Error('scoped refresh unavailable')
    return call(path, opts)
  } })
  await new Promise(r => setTimeout(r, 20))
  assert.equal(invalidations, 1, 'acknowledged mutation reconciles Inbox even when scoped refresh fails')
  delete window.__sessionPanel
})

test('chooseModelOption routes card_id action without explicit target directly to Aurora decide and checkModelDecision polls /asks', async () => {
  storage.clear()
  const calls = []
  const row = {
    key: 'card:aurora:default:babybear:t_card_9',
    source: 'card',
    id: 't_card_9',
    title: 'Unblock build?',
    card_id: 't_card_9',
    session_id: 'sess-2',
    options: [{ letter: 'A', name: 'Release', choice_id: 'rel', choice_action: 'release' }],
    actions: [
      {
        kind: 'decide',
        card_id: 't_card_9',
        session_id: 'sess-2',
        choices: [{ id: 'rel', label: 'Release', effect: 'approve', action: 'release' }],
      },
    ],
  }
  const sourceRoute = { connectionId: 'hub-1', profile: 'default', session: 'sess-2' }
  let failOnce = true
  const call = async (path, opts) => {
    calls.push({ path, opts })
    if (path === '/api/plugins/session-panel/decide' && failOnce) {
      failOnce = false
      throw Error('network timeout')
    }
    if (path === '/api/plugins/session-panel/asks?session=sess-2') {
      return { ok: true, session_id: 'sess-2', asks: [], counts: { needs_you: 0 } }
    }
    if (path === '/api/plugins/session-panel/decision-refresh') {
      return {
        feed: 'session-panel',
        epoch: 'ep-1',
        rev: 3,
        bundle: { session: 'sess-2', computed_at: Date.now() / 1000, model: emptyModel('sess-2') },
      }
    }
    throw Error(`Unexpected path: ${path}`)
  }

  await panel.chooseModelOption(row, row.options[0], sourceRoute, { call })
  assert.match(panel.modelDecisionStatus(row)?.text || '', /Outcome unknown/)

  await panel.checkModelDecision(row, { call })
  assert.equal(calls.filter(c => c.path.includes('user-steps')).length, 0, 'checkModelDecision must never hit user-steps')
  assert.ok(calls.some(c => c.path === '/api/plugins/session-panel/asks?session=sess-2'))
  assert.equal(panel.modelDecisionStatus(row)?.text, 'Decision delivered.')
})

test('companionFor returns null safely', () => {
  assert.equal(panel.companionFor({ state: 'empty', collapsed: false, drawn: {}, counted: {} }), null)
})

test('chooseModelOption fails cleanly when an ask lacks Aurora/card metadata', async () => {
  storage.clear()
  const badRow = {
    key: 'question:missing',
    source: 'question',
    title: 'Missing metadata',
    options: [{ letter: 'A', name: 'Yes', choice_id: 'yes' }],
    actions: [{ kind: 'decide', owner: { gatewayId: 'g', profile: 'default', storedSessionId: 's1' } }],
  }
  await assert.rejects(
    panel.chooseModelOption(badRow, badRow.options[0], { connectionId: 'hub-1', profile: 'default', session: 's1' }, { call: async () => { throw Error('must not post') } }),
    /No canonical decision binding/,
  )
})

test('checkModelDecision fails closed when /asks returns ok=false or missing asks array', async () => {
  storage.clear()
  const row = {
    key: 'question:aurora:default:sess-err:ask_err',
    source: 'question',
    id: 'ask_err',
    title: 'Confirm?',
    request_id: 'ask_err',
    request_revision: 1,
    ask_id: 'ask_err',
    card_id: null,
    session_id: 'sess-err',
    options: [{ letter: 'A', name: 'Yes', choice_id: 'yes' }],
    actions: [
      {
        kind: 'decide',
        target: 'aurora',
        ask_id: 'ask_err',
        session_id: 'sess-err',
        choices: [{ id: 'yes', label: 'Yes', effect: 'approve' }],
      },
    ],
  }
  const sourceRoute = { connectionId: 'hub-1', profile: 'default', session: 'sess-err' }
  const callFailPost = async () => { throw Error('timeout') }
  await panel.chooseModelOption(row, row.options[0], sourceRoute, { call: callFailPost })
  assert.match(panel.modelDecisionStatus(row)?.text || '', /Outcome unknown/)

  // Non-ok response with missing asks must NOT be mistaken for delivered!
  const callBadStatus = async () => ({ ok: false, detail: 'Aurora CP unavailable' })
  await panel.checkModelDecision(row, { call: callBadStatus })
  assert.match(panel.modelDecisionStatus(row)?.text || '', /Outcome unknown.*Aurora CP unavailable/)
  assert.notEqual(panel.modelDecisionStatus(row)?.text, 'Decision delivered.')
  assert.equal(panel.modelDecisionStatus(row)?.locked, true)
})

test('decision-refresh and requestRefresh reject bundles carrying aurora asks unavailable diagnostic', async () => {
  storage.clear()
  const row = {
    key: 'question:aurora:default:sess-diag:ask_diag',
    source: 'question',
    id: 'ask_diag',
    title: 'Deploy?',
    request_id: 'ask_diag',
    request_revision: 1,
    ask_id: 'ask_diag',
    card_id: null,
    session_id: 'sess-diag',
    options: [{ letter: 'A', name: 'Go', choice_id: 'go' }],
    actions: [
      {
        kind: 'decide',
        target: 'aurora',
        ask_id: 'ask_diag',
        session_id: 'sess-diag',
        choices: [{ id: 'go', label: 'Go', effect: 'approve' }],
      },
    ],
  }
  const sourceRoute = { connectionId: 'hub-1', profile: 'default', session: 'sess-diag' }
  const diagModel = { ...emptyModel('sess-diag'), diagnostics: ['aurora asks unavailable'] }
  const call = async (path, opts) => {
    if (path === '/api/plugins/session-panel/decide') {
      return { ok: true, state: 'delivered', ask_id: 'ask_diag', card_id: null, session: 'sess-diag', idempotency_key: opts.body.idempotencyKey }
    }
    if (path === '/api/plugins/session-panel/decision-refresh') {
      return {
        feed: 'session-panel',
        epoch: 'ep-1',
        rev: 9,
        bundle: { session: 'sess-diag', computed_at: Date.now() / 1000, model: diagModel },
      }
    }
    throw Error(`Unexpected path: ${path}`)
  }

  await panel.chooseModelOption(row, row.options[0], sourceRoute, { call })
  await new Promise(r => setTimeout(r, 20))
  // refreshDecisionPanel must reject the partial model with 'Canonical decision status unavailable'
  assert.match(panel.modelDecisionStatus(row)?.text || '', /Canonical decision status unavailable/)

  // requestRefresh must also refuse to ingest a model carrying 'aurora asks unavailable'
  globalThis.window.hermesDesktop = {
    api: async () => ({
      feed: 'session-panel',
      epoch: 'ep-1',
      rev: 10,
      bundle: { session: 'sess-diag', computed_at: Date.now() / 1000, model: diagModel },
    }),
  }
  const applied = await panel.requestRefresh(sourceRoute)
  assert.equal(applied, false)
})

test('Aurora definitive 403/400/422 admission refusal unlocks buttons instead of locking in Outcome unknown', async () => {
  storage.clear()
  const row = {
    key: 'card:aurora:default:babybear:t_cb_403',
    source: 'card',
    id: 't_cb_403',
    title: 'Circuit breaker tripped',
    card_id: 't_cb_403',
    session_id: 'sess-cb',
    options: [{ letter: 'A', name: 'Approve & extend caps (retry)', choice_id: 'retry' }],
    actions: [
      {
        kind: 'decide',
        target: 'aurora',
        ask_id: 'ask_cb_403',
        card_id: 't_cb_403',
        session_id: 'sess-cb',
        choices: [{ id: 'retry', label: 'Approve & extend caps (retry)', effect: 'answer' }],
      },
    ],
  }
  const sourceRoute = { connectionId: 'hub-1', profile: 'default', session: 'sess-cb' }
  const call403 = async () => {
    throw Error("Error invoking remote method 'hermes:api': Error: 403: {\"detail\":\"circuit_breaker_human_approval_required\"}")
  }
  await panel.chooseModelOption(row, row.options[0], sourceRoute, { call: call403 })
  const st = panel.modelDecisionStatus(row)
  assert.equal(st?.locked, false, 'definitive 403 refusal must not lock buttons')
  assert.match(st?.text || '', /^Decision rejected: 403\b/)
  assert.doesNotMatch(st?.text || '', /Outcome unknown/)
  assert.equal(storage.size, 0, 'retained localStorage intent must be cleared on definitive 403 rollback')
})

test('replyToAuroraAsk posts free-text answer with choiceAction=release and retryAuroraDecision reuses idempotencyKey', async () => {
  storage.clear()
  const calls = []
  const row = {
    key: 'card:aurora:default:babybear:t_reply_1',
    source: 'card',
    id: 't_reply_1',
    title: 'Need signing confirmation',
    card_id: 't_reply_1',
    ask_id: 'ask_reply_1',
    session_id: 'sess-reply',
    options: [],
    actions: [
      {
        kind: 'decide',
        target: 'aurora',
        ask_id: 'ask_reply_1',
        card_id: 't_reply_1',
        session_id: 'sess-reply',
        choices: [],
      },
    ],
  }
  const sourceRoute = { connectionId: 'hub-1', profile: 'default', session: 'sess-reply' }
  let failOnce = true
  const call = async (path, opts) => {
    calls.push({ path, opts })
    if (path === '/api/plugins/session-panel/decide' && failOnce) {
      failOnce = false
      throw Error('network timeout')
    }
    if (path === '/api/plugins/session-panel/decide') {
      return { ok: true, state: 'delivered', ask_id: 'ask_reply_1', card_id: 't_reply_1', session: 'sess-reply', idempotency_key: opts.body.idempotencyKey }
    }
    if (path === '/api/plugins/session-panel/decision-refresh') {
      return {
        feed: 'session-panel',
        epoch: 'ep-1',
        rev: 4,
        bundle: { session: 'sess-reply', computed_at: Date.now() / 1000, model: emptyModel('sess-reply') },
      }
    }
    throw Error(`Unexpected path: ${path}`)
  }

  await panel.replyToAuroraAsk(row, '  Signed and verified  ', sourceRoute, { call })
  const stAfterFail = panel.modelDecisionStatus(row)
  assert.equal(stAfterFail?.locked, true)
  assert.equal(stAfterFail?.auroraRetry, true, 'transient Aurora admission failure exposes safe same-key retry')

  await panel.retryAuroraDecision(row, { call })
  const decideCalls = calls.filter(c => c.path === '/api/plugins/session-panel/decide')
  assert.equal(decideCalls.length, 2)
  assert.equal(decideCalls[0].opts.body.answerText, 'Signed and verified')
  assert.equal(decideCalls[0].opts.body.choiceAction, 'release')
  assert.equal(decideCalls[0].opts.body.idempotencyKey, decideCalls[1].opts.body.idempotencyKey, 'retry must reuse exact idempotencyKey')
  assert.equal(panel.modelDecisionStatus(row)?.text, 'Decision delivered.')
})

test('AskReplyDisclosure renders Reply with note toggle only on Aurora asks, without nested <form>, and InlineReplyBox stops Enter propagation', () => {
  const auroraRow = {
    key: 'aurora:default:babybear:t_r1',
    source: 'card',
    kind: 'card',
    ask_kind: 'physical_step',
    id: 't_r1',
    title: 'Need confirmation',
    situation: '12/13 checks passed',
    only_you: 'Only you can: unlock MacBook',
    card_id: 't_r1',
    ask_id: 'ask_r1',
    session_id: 's1',
    options: [
      { letter: 'A', name: 'Done · Continue card', detail: 'Releases card', choice_id: '__aurora_release__', choice_action: 'release', recommended: true, cost_estimate: '$0' },
      { letter: 'B', name: 'Skip · Archive card', detail: 'Archives card', choice_id: '__aurora_archive__', choice_action: 'archive' },
    ],
    details: [],
    actions: [{ kind: 'decide', target: 'aurora', ask_id: 'ask_r1', card_id: 't_r1', session_id: 's1', choices: [] }],
  }
  const legacyRow = {
    key: 'local:default:default:t_leg1',
    source: 'card',
    kind: 'card',
    id: 't_leg1',
    title: 'Legacy card',
    options: [],
    details: [],
    actions: [],
  }
  const model = {
    ...emptyModel('s1'),
    header: { ...emptyModel('s1').header, state: 'needs_you', label: 'Needs you', counts: { needs_you: 2, stuck: 0, running: 0, waiting: 0, ready: 0, done: 0 } },
    sections: { ...emptyModel('s1').sections, needs_you: [auroraRow, legacyRow] },
  }
  const tree = panel.renderModel(model, { onChoose: () => {}, onReply: () => {}, onResolve: () => {}, onAction: () => {} })
  const allNodes = []
  const walk = node => {
    if (!node || typeof node !== 'object') return
    if (Array.isArray(node)) { node.forEach(walk); return }
    if (typeof node.type === 'function') {
      allNodes.push(node)
      walk(node.type(node.props || {}))
      return
    }
    allNodes.push(node)
    if (node.props?.children !== undefined) walk(node.props.children)
  }
  walk(tree)
  assert.equal(allNodes.some(n => n.type === 'form'), false, 'must never render a nested <form> inside the outer composer form')
  const toggles = allNodes.filter(n => n.props && 'data-toggle-reply-note' in n.props)
  assert.equal(toggles.length, 1, 'Reply with note toggle must render only on the Aurora ask, never on legacy non-Aurora cards')
  assert.equal(allNodes.some(n => n.props && 'data-ask-reply-input' in n.props), false, 'InlineReplyBox stays collapsed behind Reply with note… by default')
  const diamonds = allNodes.filter(n => n.props && 'data-resolve-in-session' in n.props)
  assert.equal(diamonds.length, 2, 'Every needs_you card exposes top-right ✦ Resolve in session')
  const costBadges = allNodes.filter(n => n.props && 'data-option-cost' in n.props)
  assert.equal(costBadges.length, 1)
  assert.equal(costBadges[0].props.children, '$0')

  const resolvePrompt = panel.buildResolvePrompt(auroraRow, { section: 'needs_you', note: 'try headless first' })
  assert.match(resolvePrompt, /^Look at human-ask card t_r1 \("Need confirmation"\) — 12\/13 checks passed · Only you can: unlock MacBook\./)
  assert.match(resolvePrompt, /kanban_ask_human/)
  assert.match(resolvePrompt, /Guidance: try headless first/)
})

test('structural choice_action=release sends choice_action and suppresses redundant operator Release/Archive buttons', async () => {
  storage.clear()
  const calls = []
  const row = {
    key: 'card:aurora:default:default:t_ship_1',
    source: 'card',
    kind: 'card',
    status: 'blocked',
    id: 't_ship_1',
    title: 'Ship structural fix?',
    card_id: 't_ship_1',
    ask_id: 'ask_ship_1',
    session_id: 'sess-ship',
    options: [
      { letter: 'A', name: 'Ship fix', detail: 'Merges PR (~$2)', choice_id: 'ship', choice_action: 'release', recommended: true },
      { letter: 'B', name: 'Drop', detail: 'Archives card', choice_id: 'drop', choice_action: 'archive' },
    ],
    details: [],
    actions: [
      {
        kind: 'decide',
        target: 'aurora',
        ask_id: 'ask_ship_1',
        card_id: 't_ship_1',
        session_id: 'sess-ship',
        choices: [
          { id: 'ship', label: 'Ship fix', choice_action: 'release' },
          { id: 'drop', label: 'Drop', choice_action: 'archive' },
        ],
      },
    ],
  }
  const model = {
    ...emptyModel('sess-ship'),
    header: { ...emptyModel('sess-ship').header, state: 'needs_you', label: 'Needs you', counts: { needs_you: 1, stuck: 0, running: 0, waiting: 0, ready: 0, done: 0 } },
    sections: { ...emptyModel('sess-ship').sections, needs_you: [row] },
  }
  const tree = panel.renderModel(model, { onChoose: () => {}, onAction: () => {} })
  const nodes = []
  const walk = n => {
    if (!n || typeof n !== 'object') return
    if (Array.isArray(n)) { n.forEach(walk); return }
    if (typeof n.type === 'function') { walk(n.type(n.props || {})); return }
    nodes.push(n)
    if (n.props?.children !== undefined) walk(n.props.children)
  }
  walk(tree)
  assert.equal(nodes.some(n => n.props && 'data-operator-release' in n.props), false, 'choice_action=release satisfies release choice without regex matching "release" in label')

  // Verify choice_action=retry also suppresses redundant operator Release/Archive fallback buttons.
  const retryRow = {
    ...row,
    key: 'card:aurora:default:default:t_retry_1',
    options: [
      { letter: 'A', name: 'Approve & extend caps', choice_id: 'extend', choice_action: 'retry', recommended: true },
      { letter: 'B', name: 'Park card', choice_id: 'park', choice_action: 'archive' },
    ],
  }
  const retryNodes = []
  const walkRetry = n => {
    if (!n || typeof n !== 'object') return
    if (Array.isArray(n)) { n.forEach(walkRetry); return }
    if (typeof n.type === 'function') { walkRetry(n.type(n.props || {})); return }
    retryNodes.push(n)
    if (n.props?.children !== undefined) walkRetry(n.props.children)
  }
  walkRetry(panel.renderModel({ ...model, sections: { ...model.sections, needs_you: [retryRow] } }, { onChoose: () => {}, onAction: () => {} }))
  assert.equal(retryNodes.some(n => n.props && 'data-operator-release' in n.props), false, 'choice_action=retry satisfies release choice without regex matching "release" in label')

  const call = async (path, opts) => {
    calls.push({ path, opts })
    if (path === '/api/plugins/session-panel/decide') {
      return { ok: true, state: 'delivered', ask_id: 'ask_ship_1', card_id: 't_ship_1', session: 'sess-ship', idempotency_key: opts.body.idempotencyKey }
    }
    return { feed: 'session-panel', epoch: 'ep-1', rev: 2, bundle: { session: 'sess-ship', computed_at: Date.now() / 1000, model: emptyModel('sess-ship') } }
  }
  await panel.chooseModelOption(row, row.options[1], { connectionId: 'hub-1', profile: 'default', session: 'sess-ship' }, { call })
  const decideCall = calls.find(c => c.path === '/api/plugins/session-panel/decide')
  assert.equal(decideCall.opts.body.choiceAction, 'archive')
  assert.equal(decideCall.opts.body.choice_action, 'archive')
})

test('Open working session button renders on Aurora card asks, materializes takeover, warns on cwd_bound=false, and opens card_sess', async () => {
  storage.clear()
  const model = emptyModel('project_inbox_babybear')
  const askRow = {
    key: 'card:aurora:default:default:t_bb_ws_1',
    id: 't_bb_ws_1',
    card_id: 't_bb_ws_1',
    source: 'card',
    kind: 'card',
    status: 'blocked',
    gateway: 'aurora',
    profile: 'default',
    board: 'default',
    title: 'Wake-word threshold trade-off',
    situation: 'Evaluated 140 clips on wip/t_bb_ws_1.',
    only_you: 'Recall vs false wake.',
    details: [],
    request_id: 'ask_ws_1',
    request_revision: 1,
    worker_session_id: 'card_sess_t_bb_ws_1',
    wip_branch: 'wip/t_bb_ws_1',
    options: [
      { letter: 'A', name: 'Use 0.62', choice_id: 'c1', recommended: true },
    ],
    actions: [
      { kind: 'open_card', label: 'Open card', target: { id: 't_bb_ws_1', gateway: 'aurora', profile: 'default', board: 'default' } },
      { kind: 'open_working_session', label: 'Open working session', target: { id: 't_bb_ws_1', session: 'card_sess_t_bb_ws_1', gateway: 'aurora', profile: 'default', wip_branch: 'wip/t_bb_ws_1' } },
      { kind: 'decide', label: 'Answer', target: 'aurora', ask_id: 'ask_ws_1', card_id: 't_bb_ws_1', session_id: 'project_inbox_babybear', request_id: 'ask_ws_1', revision: 1, owner: { gatewayId: 'aurora', profile: 'default', storedSessionId: 'project_inbox_babybear' } },
    ],
  }
  model.sections.needs_you = [askRow]
  model.header.counts.needs_you = 1

  const dispatchedActions = []
  const nodes = []
  const walk = n => {
    if (!n || typeof n !== 'object') return
    if (Array.isArray(n)) { n.forEach(walk); return }
    if (typeof n.type === 'function') { walk(n.type(n.props || {})); return }
    nodes.push(n)
    if (n.props?.children !== undefined) walk(n.props.children)
  }
  walk(panel.renderModel(model, { onChoose: () => {}, onAction: (r, a) => dispatchedActions.push([r.id, a]) }))

  const wsBtn = nodes.find(n => n.props && n.props['data-open-working-session'] !== undefined)
  assert.ok(wsBtn, 'ask row renders 1-click [data-open-working-session] button')
  assert.equal(wsBtn.props.children, 'Open working session')
  wsBtn.props.onClick()
  assert.equal(dispatchedActions.length, 1)
  assert.equal(dispatchedActions[0][1].kind, 'open_working_session')

  // Verify openWorkingSessionAction calls /open-working-session and host.openSession
  const apiCalls = []
  const opened = []
  const notices = []
  const prevApi = globalThis.window.hermesDesktop
  globalThis.window.hermesDesktop = {
    api: async req => {
      apiCalls.push(req)
      return { ok: true, worker_session_id: 'card_sess_t_bb_ws_1', cwd: '/home/ubuntu/code/_card_wt/t_bb_ws_1', cwd_bound: true }
    },
  }
  globalThis.__testHost.openSession = async (sid, opts) => { opened.push([sid, opts]) }
  globalThis.__testHost.notify = n => { notices.push(n) }
  try {
    const ok = await panel.openWorkingSessionAction(dispatchedActions[0][1], { connectionId: 'hub-1', profile: 'default', session: 'project_inbox_babybear' })
    assert.equal(ok, true)
    assert.equal(apiCalls.length, 1)
    assert.equal(apiCalls[0].path, '/api/plugins/session-panel/open-working-session')
    assert.equal(apiCalls[0].body.cardId, 't_bb_ws_1')
    assert.equal(apiCalls[0].body.wipBranch, 'wip/t_bb_ws_1')
    assert.equal(opened.length, 1)
    assert.equal(opened[0][0], 'card_sess_t_bb_ws_1')
    assert.equal(opened[0][1].route.connectionId, 'hub-1')
    assert.equal(notices.length, 0)

    // Verify explicit cwd_bound: false emits a warning notice while still opening the session
    globalThis.window.hermesDesktop = {
      api: async () => ({ ok: true, worker_session_id: 'card_sess_t_bb_ws_1', cwd: null, cwd_bound: false, takeover_worktree_path: '/tmp/wt_unbound' }),
    }
    const okWarn = await panel.openWorkingSessionAction(dispatchedActions[0][1], { connectionId: 'hub-1', profile: 'default', session: 'project_inbox_babybear' })
    assert.equal(okWarn, true)
    assert.equal(notices.length, 1)
    assert.equal(notices[0].kind, 'warning')
    assert.match(notices[0].message, /did not confirm takeover directory binding/)

    // Verify skipped/missing local checkout reports transcript-only warning notice
    globalThis.window.hermesDesktop = {
      api: async () => ({
        ok: true,
        worker_session_id: 'card_sess_t_bb_ws_1',
        cwd: null,
        cwd_bound: false,
        takeover_worktree_path: null,
        takeover_error: 'no local checkout at /Users/test/code/babybear matching git@github.com:softmax-universe/babybear.git; opened transcript only',
      }),
    }
    const okSkip = await panel.openWorkingSessionAction(dispatchedActions[0][1], { connectionId: 'hub-1', profile: 'default', session: 'project_inbox_babybear' })
    assert.equal(okSkip, true)
    assert.equal(notices.length, 2)
    assert.equal(notices[1].kind, 'warning')
    assert.match(notices[1].message, /Opened transcript only for card_sess_t_bb_ws_1/)
  } finally {
    globalThis.window.hermesDesktop = prevApi
    delete globalThis.__testHost.openSession
    delete globalThis.__testHost.notify
  }
})
