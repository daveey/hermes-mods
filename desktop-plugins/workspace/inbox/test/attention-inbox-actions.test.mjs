// Attention Inbox: actions.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { m, host, sleep, render, all, text, slot } from '../test-support/attention-inbox.mjs'

for (const tweet of [false, true]) {
  test(`shared draft editor preserves ${tweet ? 'tweet' : 'proposal'} controls and submission`, async () => {
    const action = { id: tweet ? 'post' : 'run_note', label: 'Submit note', kind: 'resolve', input: { max: 10 } }
    const item = { session_id: 'editor', type: tweet ? 'x-reply-draft' : 'custom-proposal', title: 'Editor', actions: [action] }
    const store = m.createStore({ rest: async () => ({ items: [item], asks: [], social_sessions: [] }) })
    await store.refresh()
    const entry = store.$attention.get().find(e => e.session_id === 'editor')
    const calls = []
    store.act = async (...args) => { calls.push(['act', ...args]); return true }
    store.schedulePublishWithUndo = (...args) => calls.push(['undo', ...args])
    const setDraft = (value, editAction = action) => store.$nuanceDraft.set({ uid: entry.uid, mode: 'edit', value, action: editAction })
    const editor = () => {
      const tree = render(m.AttentionCardDetail({ store, entry }))
      const box = slot(tree, tweet ? 'attention-tweet-editor' : 'attention-proposal-editor')[0]
      assert.ok(box)
      return {
        input: slot(box, 'attention-edit-textarea')[0],
        count: slot(box, 'attention-edit-count')[0],
        submit: all(box, n => n.props?.['data-action'] === (tweet ? 'submit-tweet-edit' : 'submit-proposal-edit'))[0],
        cancel: all(box, n => n.type === 'button' && text(n) === 'Cancel')[0]
      }
    }
    const key = (input, name, modifiers = {}) => {
      let prevented = false
      input.props.onKeyDown({ key: name, ...modifiers, preventDefault: () => { prevented = true } })
      return prevented
    }
    try {
      setDraft('hello')
      let view = editor()
      assert.equal(view.input.props.rows, tweet ? 4 : 3)
      assert.equal(view.input.props.autoFocus, true)
      assert.equal(text(view.submit), tweet ? 'Post (5s Undo)' : action.label)
      assert.equal(text(view.count), '5/10')
      assert.equal(view.submit.props.disabled, false)
      view.input.props.onChange({ target: { value: 'changed' } })
      assert.equal(store.$nuanceDraft.get().value, 'changed')
      view = editor()
      assert.equal(key(view.input, 'Enter'), false, 'plain Enter does not submit')
      view.submit.props.onClick()
      await sleep(0)
      assert.equal(calls[0][0], tweet ? 'undo' : 'act')
      assert.equal(calls[0][3], 'changed')
      if (!tweet) assert.equal(store.$nuanceDraft.get(), null)
      calls.length = 0
      for (const modifiers of [{ metaKey: true }, { ctrlKey: true }]) {
        setDraft('hello')
        assert.equal(key(editor().input, 'Enter', modifiers), true)
        await sleep(0)
        assert.equal(calls.pop()[3], 'hello')
      }
      for (const value of ['', 'eleven chars']) {
        setDraft(value)
        view = editor()
        assert.equal(view.submit.props.disabled, true)
        assert.equal(key(view.input, 'Enter', { metaKey: true }), false)
      }
      setDraft('', { ...action, input: { max: 10, required: false } })
      assert.equal(editor().submit.props.disabled, tweet, 'only proposals permit optional empty input')
      setDraft('hello')
      assert.equal(key(editor().input, 'Escape'), true)
      assert.equal(store.$nuanceDraft.get(), null)
      setDraft('hello')
      editor().cancel.props.onClick()
      assert.equal(store.$nuanceDraft.get(), null)
    } finally {
      store.dispose()
    }
  })
}

test('submitPrompt headless RPC fallback, Send Now single-fire, keep_in_inbox act(), secondary Tweet Skip, inline Proposal input, and registration shapes', async () => {
  // 0. PALETTE_AREA and KEYBINDS_AREA registration shapes (no legacy sidebar/layout registrations)
  const registrations = []
  m.default.register({
    register: r => registrations.push(r),
    rest: async () => ({ items: [], asks: [], social_sessions: [] }),
    setInterval: () => {},
    onDispose: () => {}
  })
  const paletteReg = registrations.find(r => r.id === 'open-attention')
  const keybindReg = registrations.find(r => r.id === 'keybind-attention')
  assert.equal(paletteReg.data.action, 'inbox.openAttention')
  assert.deepEqual(keybindReg.data.defaults, ['mod+shift+i'])
  assert.equal(keybindReg.data.category, 'navigation')
  assert.equal(registrations.some(r => r.area === 'sidebar.nav' || (r.area === 'sidebar.sections' && r.id === 'section')), false, 'no legacy inbox sidebar registrations')
  assert.ok(registrations.some(r => r.area === 'sidebar.sections' && r.id === 'lanes-section'), 'registers Lanes section in sidebar.sections')
  assert.equal(registrations.some(r => /layout-legacy|layout-horizontal|session-tab|bots-tab/.test(r.id)), false, 'no legacy layout/tab registrations')

  // 1. Unmounted composer on /attention: submitPrompt falls back to host.request / host.requestProfile (with profile + retainProfile!)
  assert.deepEqual(m.routeFor({ profile: 'social' }, 'local', [{ id: 'local', kind: 'local' }]), {
    connectionId: 'local',
    mode: 'local',
    profile: 'social',
    targetProfile: 'social'
  })
  host.activeConnectionId = () => 'local'
  host.state.gateways = {
    get: () => [
      { id: 'local', kind: 'local' },
      { id: 'hub-remote', kind: 'remote' }
    ]
  }
  host.composer = { submit: () => false } // unmounted session composer!
  const rpcCalls = []
  let retainAcquired = 0
  let retainReleased = 0
  let remoteRunning = false
  host.retainProfile = async route => {
    retainAcquired++
    rpcCalls.push([route, 'retainProfile', {}])
    return () => { retainReleased++ }
  }
  host.request = async (method, params) => {
    rpcCalls.push(['local', method, params])
    if (method === 'session.resume') return { session_id: `rt_${params.session_id}`, running: false }
    return { ok: true }
  }
  host.requestProfile = async (route, method, params) => {
    rpcCalls.push([route, method, params])
    if (method === 'session.resume') return { session_id: `rt_${params.session_id}`, running: remoteRunning }
    if (method === 'prompt.submit') remoteRunning = true
    return { ok: true }
  }

  const restCalls = []
  const serverItems = [
    {
      session_id: 'tw-remote',
      type: 'x-reply-draft',
      type_label: 'X reply draft',
      title: 'Remote reply draft',
      unread: true,
      updated_at: 300,
      fields: {
        author: '@bob',
        text: 'Draft option 1',
        thread: JSON.stringify([{ author: '@bob', text: 'Question?', target: true }])
      },
      actions: [
        { id: 'post', label: 'Post option 1', style: 'primary', kind: 'prompt', confirm: 'Post?', prompt: 'POST:{{text}}' },
        { id: 'alternatives', label: 'Three new options', kind: 'prompt', keep_in_inbox: true, prompt: 'ALT:{{text}}' },
        { id: 'skip', label: 'Skip', kind: 'resolve' }
      ]
    },
    {
      session_id: 'prop-input',
      type: 'custom-proposal',
      title: 'Configure deployment note',
      unread: true,
      updated_at: 290,
      fields: { note: 'Initial note' },
      actions: [
        { id: 'run_note', label: 'Deploy with note', style: 'primary', kind: 'resolve', input: { field: 'note', max: 200 } }
      ]
    }
  ]

  const ctx = {
    retainPollMs: 15,
    retainMaxPolls: 5,
    rest: async (path, opts = {}) => {
      restCalls.push([path, opts])
      if (path === '/items' || path.startsWith('/items?')) {
        if (opts.connectionId === 'hub-remote') {
          return { items: [serverItems[0]], asks: [], social_sessions: [], profile: 'social', feed: 'f-rem' }
        }
        return { items: [serverItems[1]], asks: [], social_sessions: [], profile: 'default', feed: 'f-loc' }
      }
      if (path === '/items/tw-remote/riff?profile=social') {
        return { session_id: 'tw-remote', state: 'open', kind: 'riff', keep_in_inbox: true, riff_count: 1, last_riff_prompt: opts.body.input, prompt: `RIFF_REMOTE:${opts.body.input}` }
      }
      if (path === '/items/tw-remote/act?profile=social') {
        if (opts.body.action === 'alternatives') {
          return { session_id: 'tw-remote', state: 'open', kind: 'prompt', keep_in_inbox: true, riff_count: 2, last_riff_prompt: 'ALT:Draft option 1', prompt: 'ALT:Draft option 1' }
        }
        return { session_id: 'tw-remote', state: 'resolved', action: opts.body.action }
      }
      if (path === '/items/prop-input/act') {
        return { session_id: 'prop-input', state: 'resolved', action: opts.body.action, outcome_value: opts.body.input }
      }
      return { ok: true }
    }
  }

  const store = m.createStore(ctx)
  await store.refresh()

  // Remote riff retains profile socket, sends profile on both session.resume & prompt.submit, and releases once turn settles!
  const twEntry = store.$attention.get().find(e => e.session_id === 'tw-remote')
  await store.riffItem(twEntry, 'Sharpen opening')
  assert.equal(retainAcquired, 1)
  assert.equal(retainReleased, 0, 'retainProfile stays held while remote turn is running')
  assert.equal(rpcCalls[0][1], 'retainProfile')
  assert.equal(rpcCalls[1][0].connectionId, 'hub-remote')
  assert.equal(rpcCalls[1][0].profile, 'social')
  assert.equal(rpcCalls[1][1], 'session.resume')
  assert.equal(rpcCalls[1][2].profile, 'social')
  assert.equal(rpcCalls[2][1], 'prompt.submit')
  assert.equal(rpcCalls[2][2].session_id, 'rt_tw-remote')
  assert.equal(rpcCalls[2][2].profile, 'social')
  assert.equal(rpcCalls[2][2].text, 'RIFF_REMOTE:Sharpen opening')
  remoteRunning = false
  await sleep(30)
  assert.equal(retainReleased, 1, 'retainProfile releases cleanly after session settles')

  // Secondary Tweet buttons render (`Three new options` + `Skip`), and `keep_in_inbox` action keeps card in Inbox!
  const cardTree = render(m.AttentionCardDetail({ store, entry: store.$attention.get().find(e => e.session_id === 'tw-remote') }))
  const altBtn = all(cardTree, n => n.props && n.props['data-action'] === 'tweet-alternatives')[0]
  const skipBtn = all(cardTree, n => n.props && n.props['data-action'] === 'tweet-skip')[0]
  assert.ok(altBtn, 'secondary Three new options button rendered on Tweet card')
  assert.ok(skipBtn, 'secondary Skip button rendered on Tweet card')

  await store.act(twEntry.raw, twEntry.raw.actions[1]) // alternatives (keep_in_inbox: true)
  const stillInAttention = store.$attention.get().find(e => e.session_id === 'tw-remote')
  assert.ok(stillInAttention, 'keep_in_inbox action keeps Tweet card in Attention Inbox')
  assert.equal(stillInAttention.drafting, true)
  assert.equal(stillInAttention.riffCount, 2)

  // Proposal action with `input` opens inline editor on /attention!
  const propEntry = store.$attention.get().find(e => e.session_id === 'prop-input')
  store.runAttentionAction(propEntry, propEntry.raw.actions[0])
  assert.equal(store.$editing, undefined)
  assert.equal(store.$nuanceDraft.get()?.uid, propEntry.uid)
  assert.equal(store.$nuanceDraft.get()?.mode, 'edit')
  assert.equal(store.$nuanceDraft.get()?.value, 'Initial note')

  // Send Now (flushPublishNow) fires /act strictly ONCE even after delayMs expires!
  const actCountBefore = restCalls.filter(([p]) => p === '/items/tw-remote/act?profile=social').length
  const toastId = store.schedulePublishWithUndo(stillInAttention, stillInAttention.raw.actions[0], undefined, { delayMs: 35 })
  await store.flushPublishNow(toastId)
  await sleep(80)
  assert.equal(
    restCalls.filter(([p]) => p === '/items/tw-remote/act?profile=social').length,
    actCountBefore + 1,
    'flushPublishNow must clear pending timer and never double-post'
  )
  store.dispose()
})

test('vet regression guards: button Enter isolation, choice_action filter, recommended.id execution, undo draft preservation, and authoritative verify', async () => {
  host.activeConnectionId = () => 'local'
  host.state.gateways = { get: () => [{ id: 'local', kind: 'local' }] }
  const notifications = []
  host.notify = n => notifications.push(n)

  const restCalls = []
  let serverAsks = [
    {
      ask_id: 'ask-handson',
      card_id: 'c_handson',
      session_id: 'sess-h',
      gateway: 'local',
      ask_kind: 'user_terminal',
      title: 'Run CLI re-auth',
      recommendation: { choice_id: null, label: 'Re-auth', why: 'Needed for deploy', action: 'answer' },
      created_at: 400
    }
  ]
  const serverItems = [
    {
      session_id: 'prop-rec-second',
      type: 'custom-type',
      title: 'Pick second action as recommended',
      recommended: { id: 'safe_review', label: 'Safe review', why: 'Always review before firing actions[0]' },
      unread: true,
      updated_at: 350,
      actions: [
        { id: 'danger_first', label: 'Danger First', kind: 'prompt', prompt: 'DANGER' },
        { id: 'safe_review', label: 'Safe Review', kind: 'resolve' }
      ]
    },
    {
      session_id: 'tw-undo-edit',
      type: 'x-reply-draft',
      title: 'Reply to @carol',
      recommended: { id: 'post', label: 'Post option 1', why: 'Grounded reply' },
      unread: true,
      updated_at: 340,
      fields: {
        author: '@carol',
        text: 'Original reply',
        thread: JSON.stringify([{ author: '@carol', text: 'Question?', target: true }])
      },
      actions: [
        { id: 'post', label: 'Post option 1', style: 'primary', kind: 'prompt', confirm: 'Post?', prompt: 'POST:{{text}}' }
      ]
    }
  ]

  let failItems = false
  let asksOk = true
  let failActOnce = false
  const ctx = {
    verifyIntervalMs: 15,
    undoDelayMs: 60,
    rest: async (path, opts = {}) => {
      restCalls.push([path, opts])
      if (path === '/items') {
        if (failItems) throw new Error('gateway disconnected')
        return { items: serverItems, asks: asksOk ? serverAsks : [], asks_ok: asksOk, social_sessions: [], profile: 'default', feed: 'f1' }
      }
      if (path === '/decide') return { ok: true }
      if (path === '/items/tw-undo-edit/act') {
        if (failActOnce) {
          failActOnce = false
          throw new Error('temporary 503')
        }
        return { session_id: 'tw-undo-edit', state: 'accepted', prompt: 'POST:Edited reply text' }
      }
      return { ok: true }
    }
  }

  const store = m.createStore(ctx)
  await store.refresh()

  // 1. decision forwards valid choice_action ('release') ONLY, omitting synthesized 'answer' / 'decide'
  const handsonEntry = store.$attention.get().find(e => e.ask_id === 'ask-handson')
  const pageTree = render(m.AttentionInboxPage({ store }))
  const pageEl = slot(pageTree, 'attention-inbox-page')[0]

  // Pressing Enter on a focused <button> inside the page MUST NOT trigger the page-level Enter shortcut!
  let prevented = false
  pageEl.props.onKeyDown({
    key: 'Enter',
    target: { tagName: 'BUTTON', closest: sel => (sel.includes('button') ? {} : null) },
    preventDefault: () => { prevented = true }
  })
  assert.equal(prevented, false)
  assert.equal(restCalls.some(([p]) => p === '/decide'), false)

  // Calling decideAsk with synthesized action='answer' omits choice_action on wire
  await store.decideAsk(handsonEntry, { id: 'opt1', label: 'Custom text', action: 'answer' })
  const firstDecideBody = restCalls.filter(([p]) => p === '/decide')[0][1].body
  assert.equal('choice_action' in firstDecideBody, false, 'invalid action="answer" must be omitted')
  assert.equal('choiceAction' in firstDecideBody, false)

  // Valid choice_action='release' IS forwarded cleanly
  await store.decideAsk(handsonEntry, { id: 'opt2', label: 'Release', action: 'release' })
  const secondDecideBody = restCalls.filter(([p]) => p === '/decide')[1][1].body
  assert.equal(secondDecideBody.choice_action, 'release')

  // 2. Primary button & page-level Enter honor entry.recommended.id rather than hardcoded actions[0]!
  await store.refresh()
  const propEntry = store.$attention.get().find(e => e.session_id === 'prop-rec-second')
  store.$selectedUid.set(propEntry.uid)
  const propCard = render(m.AttentionCardDetail({ store, entry: propEntry }))
  const propPrimaryBtn = all(propCard, n => n.props && n.props['data-action'] === 'accept-proposal')[0]
  assert.match(text(propPrimaryBtn), /Safe Review \(⏎\)/)

  const pageTree2 = render(m.AttentionInboxPage({ store }))
  const pageEl2 = slot(pageTree2, 'attention-inbox-page')[0]
  pageEl2.props.onKeyDown({
    key: 'Enter',
    target: { tagName: 'DIV', closest: () => null },
    preventDefault: () => {}
  })
  await sleep(10)
  const propActCall = restCalls.find(([p]) => p === '/items/prop-rec-second/act')
  assert.ok(propActCall, 'Enter executes recommended action')
  assert.equal(propActCall[1].body.action, 'safe_review', 'must execute entry.recommended.id, never actions[0]')

  // 3. Undo & failed publish preserve and restore edited $nuanceDraft!
  const twEntry = store.$attention.get().find(e => e.session_id === 'tw-undo-edit')
  store.openInlineInput(twEntry, 'edit')
  store.$nuanceDraft.set({ ...store.$nuanceDraft.get(), value: 'Edited reply text' })
  const undoToastId = store.schedulePublishWithUndo(twEntry, twEntry.raw.actions[0], 'Edited reply text', { delayMs: 80 })
  assert.equal(store.$nuanceDraft.get(), null)
  assert.equal(store.undoPublish(undoToastId), true)
  assert.equal(store.$nuanceDraft.get()?.value, 'Edited reply text', 'Undo must restore edited draft text!')

  failActOnce = true
  const failToastId = store.schedulePublishWithUndo(twEntry, twEntry.raw.actions[0], 'Edited reply text', { delayMs: 15 })
  assert.ok(failToastId)
  await sleep(40)
  assert.equal(store.$nuanceDraft.get()?.value, 'Edited reply text', 'Failed publish must restore edited draft text!')

  // 4. Hands-on verification NEVER emits false "Verified & unblocked" on gateway/Aurora failure!
  await store.refresh()
  notifications.length = 0
  const verifyTarget = store.$attention.get().find(e => e.ask_id === 'ask-handson')
  failItems = true
  serverAsks = [] // empty on transient failure
  await store.startVerifyAsk(verifyTarget)
  await sleep(30)
  assert.equal(notifications.some(n => /Verified/.test(n.message || '')), false, 'failed /items must not emit false success')

  failItems = false
  asksOk = false
  await sleep(30)
  assert.equal(notifications.some(n => /Verified/.test(n.message || '')), false, 'asks_ok=false must not emit false success')

  asksOk = true
  await sleep(30)
  assert.equal(notifications.some(n => /Verified & unblocked/.test(n.message || '')), true, 'authoritative empty read completes verify')

  // 5. Primary gateway switch mid-submit aborts BEFORE prompt.submit, and social_session riff failure restores snapshot!
  let currentGw = 'local'
  host.activeConnectionId = () => currentGw
  host.composer = { submit: () => false }
  const primaryRpcMethods = []
  host.request = async method => {
    primaryRpcMethods.push(method)
    if (method === 'session.resume') {
      currentGw = 'other-gw' // user switched gateway while resume was in-flight!
      return { session_id: 'rt_soc_1' }
    }
    return { ok: true }
  }
  store.$socialSessions.set([
    { session_id: 'soc-fail-1', gateway: 'local', profile: 'default', title: 'Draft thread', drafting: false, riff_count: 0, updated_at: 500 }
  ])
  const socEntry = store.$attention.get().find(e => e.session_id === 'soc-fail-1')
  store.$discussOpen.set({ [socEntry.uid]: false })
  store.openInlineInput(socEntry, 'riff')
  assert.equal(store.$discussOpen.get()[socEntry.uid], true, 'non-edit openInlineInput routes straight to inline Discuss')
  assert.notEqual(store.$nuanceDraft.get()?.uid, socEntry.uid, 'no separate riff draft box is created for social_session')
  const riffOk = await store.riffItem(socEntry, 'Keep this unsent riff')
  assert.equal(riffOk, false)
  assert.deepEqual(primaryRpcMethods, ['session.resume'], 'must abort before prompt.submit if active gateway switched')
  const restoredSoc = store.$socialSessions.get().find(s => s.session_id === 'soc-fail-1')
  assert.equal(restoredSoc.drafting, false, 'social_session drafting restored on failure')
  assert.equal(restoredSoc.riff_count, 0, 'social_session riff_count restored on failure')

  store.dispose()
})

test('decideAsk restores ask only when targeted ask/hold stays active, and unblockAskNow 404 fallback refreshes once', async () => {
  const errors = []
  const serverAsks = [
    {
      ask_id: 'ask-multi-1',
      card_id: 'c_multi',
      session_id: 'needs_you_inbox',
      title: 'Multi-hold card',
      question: 'Pick region?',
      choices: [{ id: 'usw2', label: 'us-west-2', choice_action: 'select_value', recommended: true }]
    },
    {
      card_id: 'c_still_red',
      session_id: 'needs_you_inbox',
      title: 'Still blocked card',
      question: 'Keep parked?',
      choices: [{ id: 'keep', label: 'Keep parked', choice_action: 'keep_parked', recommended: true }]
    }
  ]
  let itemsPolls = 0
  const ctx = {
    rest: async (path, opts) => {
      if (path === '/items') {
        itemsPolls += 1
        return { items: [], asks: serverAsks.slice(), social_sessions: [], feed: 'f' }
      }
      if (path === '/card-action') {
        throw new Error('404 Not Found')
      }
      if (path === '/decide') {
        const cid = opts?.body?.cardId
        if (cid === 'c_multi') {
          return {
            ok: true,
            result: {
              card: {
                id: 'c_multi',
                status: 'blocked',
                red: true,
                holds: [{ id: 'h2', state: 'active', ask_id: 'ask-multi-2', clear_authority: 'human' }]
              },
              session: { id: 'needs_you_inbox', asks: [{ id: 'ask-multi-2', state: 'open' }] }
            }
          }
        }
        return { ok: true, result: { card: { id: 'c_still_red', status: 'blocked', red: true } } }
      }
      return { ok: true }
    }
  }
  const prevNotifyError = host.notifyError
  host.notifyError = (err, title) => errors.push({ message: String(err?.message || err), title })
  const store = m.createStore(ctx)
  try {
    await store.refresh()

    // 1. Multi-hold card: resolving ask-multi-1 leaves ask-multi-2 active (card still red+blocked),
    //    so ask-multi-1 MUST NOT roll back!
    const multiEntry = store.$attention.get().find(e => e.ask_id === 'ask-multi-1')
    assert.ok(multiEntry)
    const okMulti = await store.decideAsk(multiEntry, multiEntry.choices[0])
    assert.equal(okMulti, true)
    assert.equal(errors.length, 0)
    assert.equal(store.$asks.get().some(a => a.ask_id === 'ask-multi-1'), false)

    // 2. Synthesized card ask where server returns card still blocked+red without clearing it -> roll back & notify
    const redEntry = store.$attention.get().find(e => e.card_id === 'c_still_red')
    assert.ok(redEntry)
    const okRed = await store.decideAsk(redEntry, redEntry.choices[0])
    assert.equal(okRed, false)
    assert.equal(errors.length, 1)
    assert.equal(errors[0].title, 'Decision did not clear ask')
    assert.ok(store.$asks.get().some(a => a.card_id === 'c_still_red'), 'restores ask instead of silently disappearing')

    // 3. unblockAskNow 404 fallback invokes submitDecide once inside a single runOptimisticAskAction (single refresh)
    // Earlier decisions reconcile asynchronously; drain those before measuring this action.
    await sleep(20)
    const pollsBefore = itemsPolls
    serverAsks.length = 0
    await store.unblockAskNow({ uid: 'u-404', card_id: 'c_404', session_id: 's1', raw: { card_id: 'c_404' } })
    await sleep(20)
    assert.equal(itemsPolls - pollsBefore, 1, '404 fallback must trigger exactly one refresh')
  } finally {
    host.notifyError = prevNotifyError
    store.dispose()
  }
})

test('refresh() preserves previously loaded asks when a subsequent /items poll times out or fails', async () => {
  const prevActive = host.activeConnectionId
  const prevGws = host.state.gateways
  host.activeConnectionId = () => 'hub-gw'
  host.state.gateways = { get: () => [{ id: 'hub-gw', kind: 'ssh' }] }
  let shouldFail = false
  const store = m.createStore({
    refreshTimeoutMs: 50,
    rest: (path) => {
      if (path === '/items') {
        if (shouldFail) return Promise.reject(new Error('timeout'))
        return Promise.resolve({
          items: [],
          asks: [{ ask_id: 'ask-keep', card_id: 't_keep', session_id: 's_keep', title: 'Keep visible on transient error', created_at: 100 }],
          asks_ok: true,
          social_sessions: []
        })
      }
      return Promise.resolve({ ok: true })
    }
  })
  try {
    await store.refresh()
    assert.equal(store.$attention.get().length, 1)
    assert.equal(store.$asksHealthy.get()['hub-gw'], true)

    shouldFail = true
    await store.refresh()
    assert.equal(store.$attention.get().length, 1, 'transient /items error must not wipe already-loaded asks')
    assert.equal(store.$attention.get()[0].ask_id, 'ask-keep')
    assert.equal(store.$asksHealthy.get()['hub-gw'], false, 'transient /items error still marks asksHealthy=false')
  } finally {
    store.dispose()
    host.activeConnectionId = prevActive
    host.state.gateways = prevGws
  }
})

test('decideAsk suppresses stale background refresh() polls while POST /decide is in flight and rolls back on failure', async () => {
  const prevActive = host.activeConnectionId
  const prevGws = host.state.gateways
  host.activeConnectionId = () => 'hub-gw'
  host.state.gateways = { get: () => [{ id: 'hub-gw', kind: 'ssh' }] }

  let serverHasAsk = true
  let resolveDecide = null
  let rejectDecide = null
  const askObj = {
    ask_id: 'ask-slow-decide',
    card_id: 't_slow_decide',
    session_id: 's_slow_decide',
    title: 'Block B physical step',
    choices: [{ id: 'selected-relaunched', label: 'B done', choice_action: 'release' }],
    created_at: 100
  }

  const store = m.createStore({
    refreshTimeoutMs: 500,
    rest: (path) => {
      if (path === '/items') {
        return Promise.resolve({
          items: [],
          asks: serverHasAsk ? [askObj] : [],
          asks_ok: true,
          social_sessions: []
        })
      }
      if (path.startsWith('/decide')) {
        return new Promise((resolve, reject) => {
          resolveDecide = resolve
          rejectDecide = reject
        })
      }
      return Promise.resolve({ ok: true })
    }
  })

  try {
    await store.refresh()
    assert.equal(store.$attention.get().length, 1)
    const entry = store.$attention.get()[0]

    // 1. Click Choose -> ask disappears immediately, POST /decide stays in flight
    const decidePromise = store.decideAsk(entry, entry.choices[0])
    assert.equal(store.$attention.get().length, 0, 'ask is optimistically hidden immediately')

    // 2. Concurrent background refresh() returns stale open ask before POST /decide commits
    await store.refresh()
    assert.equal(store.$attention.get().length, 0, 'in-flight refresh() must not resurrect optimistically dismissed ask')

    // 3. Server commits and POST /decide resolves -> post-commit refresh() sees empty list and clears pending suppression
    serverHasAsk = false
    resolveDecide({ ok: true, result: { ok: true } })
    assert.equal(await decidePromise, true)
    // Wait for the post-decide refresh() (triggered in finally) to settle
    await new Promise(r => setTimeout(r, 0))
    assert.equal(store.$attention.get().length, 0)

    // 4. Failure path: if POST /decide rejects, ask rolls back cleanly
    serverHasAsk = true
    await store.refresh()
    assert.equal(store.$attention.get().length, 1)
    const entry2 = store.$attention.get()[0]
    const failPromise = store.decideAsk(entry2, entry2.choices[0])
    assert.equal(store.$attention.get().length, 0)
    rejectDecide(new Error('502 Bad Gateway'))
    assert.equal(await failPromise, false)
    assert.equal(store.$attention.get().length, 1, 'failed POST /decide restores ask')
  } finally {
    store.dispose()
    host.activeConnectionId = prevActive
    host.state.gateways = prevGws
  }
})
