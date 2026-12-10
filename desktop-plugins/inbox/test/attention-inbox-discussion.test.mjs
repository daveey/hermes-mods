// Attention Inbox: discussion.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { m, host, sleep, render, all, text, slot } from '../test-support/attention-inbox.mjs'

test('Inline Discussion Session: lazy hidden session creation, live streaming + tool status, Stop interrupt, and resolved-in-place hold', async () => {
  const rpcCalls = []
  const restCalls = []
  let asksState = [
    {
      ask_id: 'ask-mbp-44',
      card_id: 't_7df9443f66f94ab9',
      session_id: 'sess-owner-mbp',
      worker_session_id: 'worker-mbp-44',
      gateway: 'local',
      lane: 'default',
      ask_kind: 'decision',
      title: 'MBP enrollment-only recording rollout after daemon PR44',
      situation: 'Pass 4 of MBP rollout; PR #56 has no natural-idle retirement proof.',
      tried: 'Inspected live rollout and prior vetter runs.',
      if_skipped: 'Card remains parked waiting on your input.',
      unblocks_count: 1,
      recommended_choice_id: 'park',
      choices: [
        { id: 'park', label: 'Park rollout; require executable safe route', consequence: 'Keep deployment NO-GO', action: 'defer', recommended: true },
        { id: 'archive', label: 'Archive this rollout', consequence: 'Stop rollout', action: 'archive' }
      ],
      created_at: 200
    },
    {
      ask_id: 'ask-next-2',
      card_id: 't_next_card',
      session_id: 'sess-next',
      gateway: 'local',
      lane: 'babybear',
      ask_kind: 'decision',
      title: 'BB-212 drop-in part 4: hub audio call bridge',
      situation: 'Ready for merge decision.',
      created_at: 190
    }
  ]
  let persistedDiscussMsgs = []

  const prevReq = host.request
  host.activeConnectionId = () => 'local'
  host.state.gateways = { get: () => [{ id: 'local', kind: 'local' }] }
  host.state.profile = { get: () => 'default' }
  host.request = async (method, params) => {
    rpcCalls.push({ method, params })
    if (method === 'session.resume') return { session_id: 'rt-disc-99' }
    if (method === 'prompt.submit') return { status: 'queued' }
    if (method === 'session.interrupt') return { ok: true }
    return {}
  }

  const store = m.createStore({
    storage: { get: (_k, f) => f, set() {} },
    discussPollMs: 5000,
    rest: async (path, opts = {}) => {
      restCalls.push({ path, method: opts.method || 'GET', body: opts.body })
      if (path === '/items') {
        return {
          items: [],
          asks: asksState,
          asks_ok: true,
          social_sessions: [],
          discussions: persistedDiscussMsgs.length ? { 'card:t_7df9443f66f94ab9': 'disc-sess-99' } : {},
          profile: 'default',
          feed: 'feed-local'
        }
      }
      if (path.startsWith('/discuss') && opts.method === 'POST') {
        return {
          ok: true,
          created: true,
          target_key: opts.body.target_key,
          session_id: 'disc-sess-99',
          running: false,
          messages: []
        }
      }
      if (path.startsWith('/discuss?')) {
        return {
          ok: true,
          found: true,
          target_key: 'card:t_7df9443f66f94ab9',
          session_id: 'disc-sess-99',
          running: false,
          messages: persistedDiscussMsgs
        }
      }
      return { ok: true }
    }
  })

  try {
    await store.refresh()
    const active = store.$attention.get()[0]
    assert.equal(active.card_id, 't_7df9443f66f94ab9')
    assert.equal(m.discussTargetKey(active), 'card:t_7df9443f66f94ab9')

    // 1. Inline discuss section renders by default with zero backend /discuss calls before user sends a message
    let pageTree = render(m.AttentionInboxPage({ store }))
    assert.equal(slot(pageTree, 'attention-discuss').length, 1)
    assert.equal(slot(pageTree, 'attention-discuss-input').length, 1)
    assert.equal(restCalls.filter(c => c.path.startsWith('/discuss')).length, 0)

    // 2. User types a question and sends: lazily creates hidden session + resumes + submits prompt
    store.setDiscussDraft(active.uid, 'Did PR #56 add a natural retirement test?')
    const ok = await store.sendDiscussMessage(active)
    assert.equal(ok, true)
    assert.equal(store.$discussDrafts.get()[active.uid], '')

    const postCall = restCalls.find(c => c.path === '/discuss' && c.method === 'POST')
    assert.ok(postCall, 'POST /discuss called on first message')
    assert.equal(postCall.body.target_key, 'card:t_7df9443f66f94ab9')
    assert.equal(postCall.body.context.card_id, 't_7df9443f66f94ab9')
    assert.equal(postCall.body.context.choices.length, 2)

    assert.deepEqual(
      rpcCalls.map(c => ({ method: c.method, sid: c.params.session_id })),
      [
        { method: 'session.resume', sid: 'disc-sess-99' },
        { method: 'prompt.submit', sid: 'rt-disc-99' }
      ]
    )

    // 3. Live tool.start + message.delta stream into inline card UI & queue pill
    store.onGatewayEvent({ type: 'tool.start', session_id: 'rt-disc-99', payload: { name: 'terminal' } })
    pageTree = render(m.AttentionInboxPage({ store }))
    assert.match(text(slot(pageTree, 'attention-discuss-status')[0]), /Running terminal/)
    assert.match(text(slot(pageTree, 'attention-queue-discuss-pill')[0]), /Thinking/)

    store.onGatewayEvent({ type: 'tool.complete', session_id: 'rt-disc-99', payload: { name: 'terminal' } })
    store.onGatewayEvent({ type: 'message.delta', session_id: 'rt-disc-99', payload: { text: 'PR #56 only covers ' } })
    store.onGatewayEvent({ type: 'message.delta', session_id: 'rt-disc-99', payload: { text: 'enrollment; no retirement test.' } })
    pageTree = render(m.AttentionInboxPage({ store }))
    assert.match(text(slot(pageTree, 'attention-discuss-stream')[0]), /PR #56 only covers enrollment; no retirement test\./)

    // 3b. Stale post-message.complete GET /discuss (missing the just-streamed reply) must not clobber streamed reply
    persistedDiscussMsgs = [
      { role: 'user', content: 'Did PR #56 add a natural retirement test?', created_at: 201 }
    ]
    store.onGatewayEvent({ type: 'message.complete', session_id: 'rt-disc-99', payload: { text: 'PR #56 only covers enrollment; no retirement test.' } })
    await sleep(20)
    pageTree = render(m.AttentionInboxPage({ store }))
    assert.equal(slot(pageTree, 'attention-discuss-message').length, 2)
    assert.match(text(slot(pageTree, 'attention-discuss')[0]), /no retirement test/)

    // Once server persistence catches up, refresh hydrates normally
    persistedDiscussMsgs = [
      { role: 'user', content: 'Did PR #56 add a natural retirement test?', created_at: 201 },
      { role: 'assistant', content: 'PR #56 only covers enrollment; no retirement test.', created_at: 202 }
    ]
    await store.fetchDiscuss(active, { silent: true })
    pageTree = render(m.AttentionInboxPage({ store }))
    assert.equal(slot(pageTree, 'attention-discuss-message').length, 2)
    assert.match(text(slot(pageTree, 'attention-queue-discuss-pill')[0]), /Discussed/)

    // 4. User tells Hermes to resolve ("Go with Park rollout"), Hermes runs CLI so ask disappears on refresh;
    //    card stays pinned with ✓ Resolved banner so user can read confirmation until pressing Enter!
    await store.sendDiscussMessage(active, 'Okay, park the rollout.')
    // Test Stop interrupt mid-turn first, then complete a resolving turn
    await store.stopDiscussTurn(active)
    assert.equal(rpcCalls.at(-1).method, 'session.interrupt')
    assert.equal(rpcCalls.at(-1).params.session_id, 'rt-disc-99')

    await store.sendDiscussMessage(active, 'Park it now.')
    asksState = asksState.filter(a => a.card_id !== 't_7df9443f66f94ab9')
    persistedDiscussMsgs = [
      ...persistedDiscussMsgs,
      { role: 'user', content: 'Park it now.', created_at: 203 },
      { role: 'assistant', content: 'Done — parked rollout (`t_7df9443f66f94ab9`).', created_at: 204 }
    ]
    store.onGatewayEvent({ type: 'message.complete', session_id: 'rt-disc-99', payload: { text: 'Done — parked rollout (`t_7df9443f66f94ab9`).' } })
    await sleep(30)

    // Still selected and readable with ✓ Resolved banner!
    assert.equal(store.$selectedUid.get(), active.uid)
    pageTree = render(m.AttentionInboxPage({ store }))
    assert.equal(slot(pageTree, 'attention-resolved-banner').length, 1)
    assert.match(text(slot(pageTree, 'attention-discuss')[0]), /Done — parked rollout/)

    // Pressing Enter advances to next item and clears the resolved pin
    pageTree.props.onKeyDown({
      key: 'Enter',
      metaKey: false,
      ctrlKey: false,
      altKey: false,
      shiftKey: false,
      defaultPrevented: false,
      target: { tagName: 'DIV' },
      currentTarget: { querySelector: () => null },
      preventDefault: () => {}
    })
    assert.equal(store.$attention.get().length, 1)
    assert.equal(store.$attention.get()[0].card_id, 't_next_card')
  } finally {
    host.request = prevReq
    store.dispose()
  }
})

test('Inline Discussion vet guards: pre-submit Stop cancellation, failed interrupt retryability, hydrated running poll, >40-msg watermark, and discuss-dispatch', async () => {
  const prevReq = host.request
  const prevErr = host.notifyError
  const errors = []
  const rpcCalls = []
  const ackedNonces = []
  const actedItems = []
  let resumeGate = null
  let interruptShouldFail = false
  let serverRunning = true
  let serverAssistantCount = 25
  let serverLastAssistantId = 'msg-50'
  let pendingAction = null

  host.activeConnectionId = () => 'local'
  host.state.gateways = { get: () => [{ id: 'local', kind: 'local' }] }
  host.state.profile = { get: () => 'default' }
  host.notifyError = (_e, msg) => errors.push(msg)
  host.request = async (method, params) => {
    rpcCalls.push({ method, params })
    if (method === 'session.resume') {
      if (resumeGate) await resumeGate
      return { session_id: 'rt-vet-1' }
    }
    if (method === 'prompt.submit') return { status: 'queued' }
    if (method === 'session.interrupt') {
      if (interruptShouldFail) throw new Error('gateway timeout')
      return { ok: true }
    }
    return {}
  }

  const store = m.createStore({
    storage: { get: (_k, f) => f, set() {} },
    discussPollMs: 25,
    rest: async (path, opts = {}) => {
      if (path === '/items') {
        return {
          items: [
            {
              session_id: 'prop-vet',
              gateway: 'local',
              title: 'Run cleanup job',
              accept_prompt: 'cleanup --all',
              actions: [{ id: 'do_it', label: 'Do it', kind: 'prompt', style: 'primary', prompt: 'cleanup --all' }],
              updated_at: 300
            }
          ],
          asks: [],
          asks_ok: true,
          social_sessions: [],
          discussions: { 'inbox:prop-vet': 'disc-vet-1' },
          profile: 'default',
          feed: 'feed-local'
        }
      }
      if (path.startsWith('/discuss?')) {
        return {
          ok: true,
          found: true,
          target_key: 'inbox:prop-vet',
          session_id: 'disc-vet-1',
          running: serverRunning,
          assistant_count: serverAssistantCount,
          last_assistant_id: serverLastAssistantId,
          pending_action: pendingAction,
          messages: Array.from({ length: 40 }, (_, i) => ({
            id: `m-${i + 11}`,
            role: i % 2 === 0 ? 'user' : 'assistant',
            content: `Turn ${i + 11}`
          }))
        }
      }
      if (path.startsWith('/discuss/ack-action')) {
        ackedNonces.push(opts.body.nonce)
        pendingAction = null
        return { ok: true, cleared: true }
      }
      if (path.includes('/items/prop-vet/act')) {
        actedItems.push(opts.body)
        return { session_id: 'prop-vet', kind: 'prompt', prompt: 'cleanup --all' }
      }
      return { ok: true }
    }
  })

  try {
    await store.refresh()
    const entry = store.$attention.get()[0]

    // 1. Hydrating a running discussion attaches runtime session & completes via >40-msg watermark
    await store.fetchDiscuss(entry)
    await sleep(15)
    const sk = m.discussScopeKey(entry)
    assert.equal(store.$discussThreads.get()[sk].running, true)
    assert.equal(store.$discussThreads.get()[sk].runtimeId, 'rt-vet-1')

    serverRunning = false
    serverAssistantCount = 26
    serverLastAssistantId = 'msg-52'
    pendingAction = { nonce: 'n-1', action: 'do_it', input: null }
    await sleep(60)
    assert.equal(store.$discussThreads.get()[sk].running, false)
    assert.deepEqual(ackedNonces, ['n-1'])
    assert.equal(actedItems[0].action, 'do_it')

    // 2. Pressing Stop while session.resume is in flight cancels before prompt.submit and restores draft
    await store.refresh()
    const entry2 = store.$attention.get()[0] || entry
    rpcCalls.length = 0
    let releaseResume
    resumeGate = new Promise(r => { releaseResume = r })
    const sendPromise = store.sendDiscussMessage(entry2, 'Wait before sending')
    await sleep(5)
    const stoppedEarly = await store.stopDiscussTurn(entry2)
    assert.equal(stoppedEarly, true)
    assert.equal(store.$discussDrafts.get()[entry2.uid], 'Wait before sending')
    releaseResume()
    const sendResult = await sendPromise
    assert.equal(sendResult, false)
    assert.equal(rpcCalls.some(c => c.method === 'prompt.submit'), false, 'prompt.submit must not fire after pre-submit Stop')

    // 3. Failed session.interrupt surfaces error and keeps running=true so Stop stays retryable
    resumeGate = null
    await store.sendDiscussMessage(entry2, 'Now run turn')
    interruptShouldFail = true
    const failedStop = await store.stopDiscussTurn(entry2)
    assert.equal(failedStop, false)
    assert.equal(store.$discussThreads.get()[sk].running, true)
    assert.match(store.$discussThreads.get()[sk].error, /gateway timeout/)
    assert.ok(errors.includes('Could not stop discussion turn'))

    interruptShouldFail = false
    const retriedStop = await store.stopDiscussTurn(entry2)
    assert.equal(retriedStop, true)
    assert.equal(store.$discussThreads.get()[sk].running, false)
  } finally {
    host.request = prevReq
    host.notifyError = prevErr
    store.dispose()
  }
})

test('sendDiscussMessage and submitPrompt retry transient gateway disconnects with stable submission_id and support Stop during reconnect', async () => {
  // 1. Transient error classification
  assert.equal(m.isTransientGatewayError(new Error('Hermes gateway connection closed')), true)
  assert.equal(m.isTransientGatewayError(new Error('Hermes gateway connection closed before protocol readiness')), true)
  assert.equal(m.isTransientGatewayError(new Error('Gateway not connected')), true)
  assert.equal(m.isTransientGatewayError(Object.assign(new Error('Service Unavailable'), { status: 503 })), true)
  assert.equal(m.isTransientGatewayError(new Error('HTTP 502 Bad Gateway')), true)
  assert.equal(m.isTransientGatewayError(new Error('ECONNRESET')), true)
  assert.equal(m.isTransientGatewayError(new Error('permission_denied')), false)
  assert.equal(m.isTransientGatewayError(Object.assign(new Error('Bad Request'), { status: 400 })), false)
  assert.equal(m.isTransientGatewayError(new Error('Active gateway or profile changed before discussion prompt submission')), false)

  const prevRequest = host.request
  const prevNotifyError = host.notifyError
  const prevGatewayAtom = host.state.gateway
  const prevComposer = host.composer

  let gatewayListeners = new Set()
  let gatewayState = 'reconnecting'
  const gatewayAtom = {
    get: () => gatewayState,
    set: next => {
      gatewayState = next
      for (const fn of [...gatewayListeners]) fn(next)
    },
    listen: fn => {
      gatewayListeners.add(fn)
      return () => gatewayListeners.delete(fn)
    }
  }

  const notifiedErrors = []
  const rpcCalls = []
  let restAttempts = 0
  let resumeAttempts = 0
  let submitAttempts = 0
  let mode = 'recover'

  host.state.gateway = gatewayAtom
  host.composer = null
  host.notifyError = (err, title) => notifiedErrors.push({ err: String(err?.message || err), title })
  host.request = async (method, params) => {
    rpcCalls.push({ method, params })
    if (method === 'session.resume') {
      resumeAttempts++
      if (mode === 'recover' && resumeAttempts === 1) {
        throw new Error('Hermes gateway connection closed')
      }
      if (mode === 'cancel') {
        throw new Error('Hermes gateway connection closed')
      }
      if (mode === 'fatal') {
        throw new Error('permission_denied')
      }
      return { session_id: `rt-${params.session_id}` }
    }
    if (method === 'prompt.submit') {
      submitAttempts++
      if (mode === 'recover' && submitAttempts === 1) {
        throw new Error('Hermes gateway connection closed')
      }
      if (mode === 'proposal-recover' && submitAttempts === 1) {
        throw new Error('Hermes gateway connection closed')
      }
      return { ok: true }
    }
    return { ok: true }
  }

  const rest = async (path, opts = {}) => {
    if (path === '/discuss' && opts.method === 'POST') {
      restAttempts++
      if (restAttempts === 1) {
        throw Object.assign(new Error('HTTP 503 Service Unavailable'), { status: 503 })
      }
      return { session_id: 'disc-retry-1', messages: [], assistant_count: 0 }
    }
    if (path.startsWith('/discuss?')) {
      return { found: true, session_id: 'disc-retry-1', running: false, messages: [] }
    }
    if (path === '/items/sess-prop-1/act') {
      return { session_id: 'sess-prop-1', state: 'open', kind: 'prompt', keep_in_inbox: true, prompt: 'Ship it' }
    }
    return { items: [], asks: [] }
  }

  const store = m.createStore({
    rest,
    gatewayRetryBudgetMs: 1500,
    gatewayRetryDelaysMs: [40, 40, 40]
  })

  try {
    const entry = {
      kind: 'ask',
      uid: 'ask:t_retry_1',
      id: 'ask-retry-1',
      card_id: 't_retry_1',
      category: 'decisions',
      title: 'Retry test card',
      gateway: 'local',
      profile: 'default',
      raw: { ask_id: 'ask-retry-1', card_id: 't_retry_1' }
    }

    // 2. Recover across POST /discuss 503, session.resume closed, and prompt.submit closed
    gatewayState = 'reconnecting'
    const sendPromise = store.sendDiscussMessage(entry, 'Retry across hub restart')
    await sleep(20)
    const sk = m.discussScopeKey(entry)
    assert.equal(store.$discussThreads.get()[sk]?.reconnecting, true, 'marks thread reconnecting while retrying')
    const tree = render(m.AttentionDiscussSection({ store, entry }))
    assert.match(text(slot(tree, 'attention-discuss-status')[0]), /Reconnecting to gateway/)

    // Transition gateway to open -> wakes retry loop immediately
    gatewayAtom.set('open')
    const ok = await sendPromise
    assert.equal(ok, true, 'succeeds once gateway reconnects')
    assert.equal(notifiedErrors.length, 0, 'no error toast on transient reconnect recovery')
    assert.equal(restAttempts, 2, 'retried POST /discuss after 503')
    assert.equal(store.$discussThreads.get()[sk]?.reconnecting, false, 'clears reconnecting flag after submit')

    const submitCalls = rpcCalls.filter(c => c.method === 'prompt.submit')
    assert.equal(submitCalls.length, 2, 'retried prompt.submit once after gateway close')
    assert.ok(submitCalls[0].params.submission_id, 'passes submission_id on prompt.submit')
    assert.equal(
      submitCalls[0].params.submission_id,
      submitCalls[1].params.submission_id,
      'reuses exact same submission_id across reconnect retries for idempotency'
    )

    // 3. Stop during reconnect cancels cleanly and restores draft without firing prompt.submit
    mode = 'cancel'
    gatewayState = 'reconnecting'
    rpcCalls.length = 0
    const entry2 = { ...entry, uid: 'ask:t_retry_2', id: 'ask-retry-2', card_id: 't_retry_2', raw: { ask_id: 'ask-retry-2', card_id: 't_retry_2' } }
    store.$discussionsByGw.set({ local: { 'card:t_retry_2': 'disc-retry-2' } })
    const cancelPromise = store.sendDiscussMessage(entry2, 'Cancel me while reconnecting')
    await sleep(15)
    await store.stopDiscussTurn(entry2)
    const cancelledOk = await cancelPromise
    assert.equal(cancelledOk, false)
    assert.equal(store.$discussDrafts.get()[entry2.uid], 'Cancel me while reconnecting', 'restores draft when cancelled during reconnect')
    assert.equal(rpcCalls.filter(c => c.method === 'prompt.submit').length, 0, 'never fires prompt.submit after Stop during reconnect')

    // 4. Non-transient error fails immediately without retry
    mode = 'fatal'
    rpcCalls.length = 0
    notifiedErrors.length = 0
    const fatalOk = await store.sendDiscussMessage(entry2, 'Should fail immediately')
    assert.equal(fatalOk, false)
    assert.equal(rpcCalls.filter(c => c.method === 'session.resume').length, 1, 'does not retry non-transient error')
    assert.equal(notifiedErrors.length, 1)
    assert.equal(notifiedErrors[0].title, 'Could not send discussion message')

    // 5. submitPrompt (proposal/revision path) also retries transient gateway close with stable submission_id
    mode = 'proposal-recover'
    submitAttempts = 0
    rpcCalls.length = 0
    gatewayState = 'open'
    await store.act({ session_id: 'sess-prop-1', gateway: 'local', profile: 'default' }, { id: 'run', kind: 'prompt' })
    const propSubmits = rpcCalls.filter(c => c.method === 'prompt.submit')
    assert.equal(propSubmits.length, 2, 'submitPrompt retries transient disconnect')
    assert.ok(propSubmits[0].params.submission_id)
    assert.equal(propSubmits[0].params.submission_id, propSubmits[1].params.submission_id)
  } finally {
    store.dispose()
    host.request = prevRequest
    host.notifyError = prevNotifyError
    host.state.gateway = prevGatewayAtom
    host.composer = prevComposer
  }
})

test('AttentionDiscussSection: registers hosted session when open and disposes on unmount/collapse', () => {
  const prevReg = host.registerHostedSession
  const prevOnUseEffect = globalThis.__onUseEffect
  const registered = []
  let disposedCount = 0
  host.registerHostedSession = payload => {
    registered.push(payload)
    return () => { disposedCount++ }
  }
  const store = m.createStore({ rest: async () => ({ items: [] }) })
  const entry = {
    uid: 'ask:t_hosted_1',
    id: 'ask-hosted-1',
    kind: 'ask',
    card_id: 't_hosted_1',
    category: 'decisions',
    title: 'Hosted session test card',
    gateway: 'hub',
    profile: 'work',
    raw: { ask_id: 'ask-hosted-1', card_id: 't_hosted_1' }
  }
  const sk = m.discussScopeKey(entry)
  const cleanups = []
  const runEffects = () => {
    const fns = []
    globalThis.__onUseEffect = fn => fns.push(fn)
    render(m.AttentionDiscussSection({ store, entry }))
    globalThis.__onUseEffect = null
    for (const fn of fns) {
      const cleanup = fn()
      if (typeof cleanup === 'function') cleanups.push(cleanup)
    }
  }
  const unmountEffects = () => {
    while (cleanups.length) cleanups.pop()()
  }
  try {
    // 0. Null entry still runs the same number of useEffect hooks (Rules of Hooks) and returns null
    const nullEffects = []
    globalThis.__onUseEffect = fn => nullEffects.push(fn)
    const nullTree = render(m.AttentionDiscussSection({ store, entry: null }))
    globalThis.__onUseEffect = null
    assert.equal(nullTree, null)
    assert.equal(nullEffects.length, 2, 'runs both useEffect hooks even when entry is null')
    for (const fn of nullEffects) fn()
    assert.equal(registered.length, 0)

    // 1. Open with no known session or runtimeId -> does not register
    runEffects()
    assert.equal(registered.length, 0)

    // 2. Open with known sessionId and runtimeId -> registers with storedSessionId, runtimeId, profile
    store.$discussThreads.set({
      [sk]: { sessionId: 'disc-hosted-1', runtimeId: 'rt-hosted-1', loaded: true, loading: false, messages: [] }
    })
    runEffects()
    assert.equal(registered.length, 1)
    assert.deepEqual(registered[0], {
      runtimeId: 'rt-hosted-1',
      storedSessionId: 'disc-hosted-1',
      profile: 'work'
    })

    // 3. Unmount / collapse runs disposer and collapsed state does not re-register
    unmountEffects()
    assert.equal(disposedCount, 1)
    store.$discussOpen.set({ [entry.uid]: false })
    runEffects()
    assert.equal(registered.length, 1, 'does not register when collapsed')

    // 4. Re-open with sessionId only from $discussionsByGw and missing profile -> defaults profile to "default"
    const entryDefaultProfile = { ...entry, profile: '' }
    store.$discussOpen.set({ [entry.uid]: true })
    store.$discussThreads.set({})
    store.$discussionsByGw.set({ hub: { 'card:t_hosted_1': 'disc-known-only' } })
    const fns2 = []
    globalThis.__onUseEffect = fn => fns2.push(fn)
    render(m.AttentionDiscussSection({ store, entry: entryDefaultProfile }))
    globalThis.__onUseEffect = null
    for (const fn of fns2) {
      const cleanup = fn()
      if (typeof cleanup === 'function') cleanups.push(cleanup)
    }
    assert.equal(registered.length, 2)
    assert.deepEqual(registered[1], {
      runtimeId: null,
      storedSessionId: 'disc-known-only',
      profile: 'default'
    })
    unmountEffects()
    assert.equal(disposedCount, 2)
  } finally {
    unmountEffects()
    globalThis.__onUseEffect = prevOnUseEffect
    if (prevReg === undefined) delete host.registerHostedSession
    else host.registerHostedSession = prevReg
    store.dispose()
  }
})
