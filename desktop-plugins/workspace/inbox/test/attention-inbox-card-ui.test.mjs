// Attention Inbox: card ui.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { m, host, sleep, render, all, text, slot } from '../test-support/attention-inbox.mjs'

test('ask summaries hydrate peek only when opened, cache the result, and route to the worker', async () => {
  const calls = []
  const messages = [{ role: 'assistant', content: 'Lazy worker context' }]
  const store = m.createStore({
    storage: { get: (_k, fallback) => fallback, set() {} },
    rest: async path => {
      calls.push(path)
      if (path === '/items') return { items: [], asks: [{
        ask_id: 'lazy-ask', session_id: 'owner', worker_session_id: 'worker-lazy',
        title: 'Lazy ask', ask_kind: 'decision', created_at: 1
      }], social_sessions: [] }
      if (path.startsWith('/peek?')) return { messages }
      return {}
    }
  })
  const previous = globalThis.__onUseEffect
  try {
    await store.refresh()
    const entry = store.$attention.get()[0]
    assert.equal('peek_messages' in entry.raw, false)
    assert.deepEqual(entry.peekMessages, [])
    assert.equal(calls.filter(p => p.startsWith('/peek?')).length, 0)
    globalThis.__onUseEffect = fn => fn()
    render(m.AttentionCardDetail({ store, entry, isActive: false }))
    assert.equal(calls.filter(p => p.startsWith('/peek?')).length, 0)
    render(m.AttentionCardDetail({ store, entry, isActive: true }))
    await sleep(0)
    assert.deepEqual(calls.filter(p => p.startsWith('/peek?')), ['/peek?session=worker-lazy'])
    assert.deepEqual(store.$peekCache.get()[store.peekKeyFor(entry)], messages)
    render(m.AttentionCardDetail({ store, entry, isActive: true }))
    await sleep(0)
    assert.equal(calls.filter(p => p.startsWith('/peek?')).length, 1)
  } finally {
    globalThis.__onUseEffect = previous
    store.dispose()
  }
})

test('AttentionInboxPage renders Split Triage & Focused Stream, decideAsk, in-place riffItem, 5s Undo toast, and Peek worker session', async () => {
  host.activeConnectionId = () => 'local'
  host.state.gateways = { get: () => [{ id: 'local', kind: 'local' }] }
  const submittedPrompts = []
  host.composer = { submit: (sid, p) => { submittedPrompts.push([sid, p]); return true } }
  const openedSessions = []
  host.openSession = async (sid, opts) => { openedSessions.push([sid, opts]) }

  const restCalls = []
  const stored = new Map()
  const serverItems = [
    {
      session_id: 'tw-1',
      type: 'x-reply-draft',
      type_label: 'X reply draft',
      title: 'Reply to @alice',
      unread: true,
      updated_at: 200,
      fields: {
        author: '@alice',
        text: 'Option one text',
        thread: JSON.stringify([{ author: '@alice', text: 'Target post', target: true }])
      },
      actions: [
        { id: 'post', label: 'Post option 1', style: 'primary', kind: 'prompt', confirm: 'Post now?', prompt: 'POST:{{text}}' },
        { id: 'skip', label: 'Skip', kind: 'resolve' }
      ]
    }
  ]
  const serverAsks = [
    {
      ask_id: 'ask-1',
      card_id: 'c_1',
      session_id: 'project_inbox_acme',
      worker_session_id: 'card_sess_c_1',
      lane: 'acme',
      ask_kind: 'decision',
      title: 'Choose rollout mode',
      situation: 'Ready to roll out.',
      tried: 'Canary green.',
      recommended_choice_id: 'fast',
      choices: [
        { id: 'fast', label: 'Fast rollout', consequence: 'Ships in 2m', recommended: true },
        { id: 'slow', label: 'Staged rollout', consequence: 'Ships in 1h' }
      ],
      created_at: 210
    }
  ]

  const ctx = {
    undoDelayMs: 60,
    storage: {
      get: (k, f) => (stored.has(k) ? stored.get(k) : f),
      set: (k, v) => stored.set(k, v)
    },
    rest: async (path, opts = {}) => {
      restCalls.push([path, opts])
      if (path === '/items') return { items: serverItems, asks: serverAsks, social_sessions: [], profile: 'default', feed: 'f1' }
      if (path === '/decide') return { ok: true, state: 'delivered' }
      if (path === '/items/tw-1/riff') return { session_id: 'tw-1', state: 'open', kind: 'riff', keep_in_inbox: true, riff_count: 1, last_riff_prompt: opts.body.input, prompt: `RIFF:${opts.body.input}` }
      if (path === '/items/tw-1/act') return { session_id: 'tw-1', state: 'accepted', prompt: 'POST:Option one text' }
      if (path.startsWith('/peek?session=card_sess_c_1')) return { ok: true, messages: [{ role: 'assistant', content: 'Worker log from card_sess_c_1' }] }
      return { ok: true }
    }
  }

  const store = m.createStore(ctx)
  await store.refresh()
  assert.equal(store.$attention.get().length, 2)

  // 1. Always-on Split Triage renders queue + stage with no layout or calm-sidebar header toggles; multi-choice ask embeds Recommended directly inside option card
  assert.equal(store.$layout, undefined, 'dual-layout atom retired')
  assert.equal(store.setLayout, undefined, 'setLayout retired')
  assert.equal(store.$calmSidebar, undefined, 'calmSidebar toggle atom retired (always on)')
  assert.equal(store.setCalmSidebar, undefined, 'setCalmSidebar retired')
  const splitTree = render(m.AttentionInboxPage({ store }))
  assert.equal(slot(splitTree, 'attention-split-view').length, 1)
  assert.equal(slot(splitTree, 'attention-stream-view').length, 0)
  assert.equal(slot(splitTree, 'attention-layout-toggle').length, 0, 'Split/Stream toggle removed')
  assert.equal(slot(splitTree, 'calm-sidebar-toggle').length, 0, 'Calm Sidebar toggle button removed')
  assert.equal(slot(splitTree, 'attention-recommended').length, 0, 'multi-choice ask omits duplicate top attention-recommended box')
  const recChoiceCard = all(splitTree, n => n.props?.['data-slot'] === 'attention-ask-choice' && n.props?.['data-recommended'] === 'true')
  assert.equal(recChoiceCard.length, 1)
  assert.match(text(recChoiceCard[0]), /Recommended/)

  // 2. Selecting non-choice tweet card shows top attention-recommended callout in the stage
  const twSelectEntry = store.$attention.get().find(e => e.session_id === 'tw-1')
  store.$selectedUid.set(twSelectEntry.uid)
  const twStageTree = render(m.AttentionInboxPage({ store }))
  assert.equal(slot(twStageTree, 'attention-recommended').length, 1)
  const askEntry = store.$attention.get().find(e => e.ask_id === 'ask-1')
  store.$selectedUid.set(askEntry.uid)

  // 3. Header origin renders as a clickable working-session link (opening worker_session_id card_sess_c_1, NOT project_inbox_acme), with no Peek drawer/button!
  assert.equal(store.$peekOpen, undefined, 'legacy $peekOpen atom removed')
  assert.equal(store.togglePeek, undefined, 'legacy togglePeek method removed')
  const askCardTree = render(m.AttentionCardDetail({ store, entry: askEntry }))
  assert.equal(all(askCardTree, n => n?.props?.['data-action'] === 'peek-session').length, 0, 'Peek Session (p) button removed')
  assert.equal(all(askCardTree, n => n?.props?.['data-slot'] === 'attention-peek').length, 0, 'Transcript Peek drawer removed')
  const originLink = all(askCardTree, n => n?.type === 'a' && n?.props?.['data-slot'] === 'attention-origin' && n?.props?.['data-action'] === 'open-working-session')[0]
  assert.ok(originLink, 'header origin renders as clickable working-session link')
  let preventedOriginClick = false
  originLink.props.onClick({ preventDefault: () => { preventedOriginClick = true } })
  assert.equal(preventedOriginClick, true)
  assert.equal(openedSessions[0][0], 'card_sess_c_1')

  // Pressing 'p' on AttentionInboxPage is now a no-op (does not preventDefault or open any drawer)
  let preventedP = false
  splitTree.props.onKeyDown({
    key: 'p',
    target: { tagName: 'DIV' },
    currentTarget: {},
    preventDefault: () => { preventedP = true }
  })
  assert.equal(preventedP, false, "'p' key is no longer claimed by AttentionInboxPage")

  // Background fetchPeek still loads worker_session_id for weekly-drafts fallback & discuss seed context
  await store.fetchPeek(askEntry)
  assert.ok(restCalls.some(([p]) => p === '/peek?session=card_sess_c_1'))

  // Card without workerSessionId or session_id renders plain span origin (no broken link)
  const bareOriginEntry = { ...askEntry, workerSessionId: null, session_id: '' }
  const bareCardTree = render(m.AttentionCardDetail({ store, entry: bareOriginEntry }))
  const bareOriginSpan = all(bareCardTree, n => n?.type === 'span' && n?.props?.['data-slot'] === 'attention-origin')[0]
  assert.ok(bareOriginSpan && !bareOriginSpan.props?.['data-action'], 'sessionless entry renders plain origin span')

  // 4. Inline decideAsk resolves ask via POST /decide
  serverAsks.length = 0
  await store.decideAsk(askEntry, askEntry.recommended)
  const decideCall = restCalls.find(([p]) => p === '/decide')
  assert.ok(decideCall)
  assert.equal(decideCall[1].body.askId, 'ask-1')
  assert.equal(decideCall[1].body.choiceId, 'fast')

  // 5. In-place riffItem keeps tweet session in Attention Inbox with drafting=true & submits riff prompt
  const twEntry = store.$attention.get().find(e => e.session_id === 'tw-1')
  await store.riffItem(twEntry, 'Make it shorter')
  assert.ok(restCalls.some(([p]) => p === '/items/tw-1/riff'))
  assert.deepEqual(submittedPrompts.at(-1), ['tw-1', 'RIFF:Make it shorter'])
  const afterRiff = store.$attention.get().find(e => e.session_id === 'tw-1')
  assert.ok(afterRiff, 'tweet card stays inside Attention Inbox after riff!')
  assert.equal(afterRiff.drafting, true)
  assert.equal(afterRiff.riffCount, 1)

  // 6. 5-second Undo toast: cancelling restores item without firing /act; letting timer fire dispatches /act without confirm modal!
  const actCallsBefore = restCalls.filter(([p]) => p === '/items/tw-1/act').length
  const toast1 = store.schedulePublishWithUndo(afterRiff, afterRiff.raw.actions[0])
  assert.equal(store.$attention.get().some(e => e.session_id === 'tw-1'), false, 'hidden while undo toast active')
  assert.equal(store.undoPublish(toast1), true)
  assert.equal(store.$attention.get().some(e => e.session_id === 'tw-1'), true, 'restored on Undo')
  await sleep(90)
  assert.equal(restCalls.filter(([p]) => p === '/items/tw-1/act').length, actCallsBefore, 'cancelled undo never posts')

  store.schedulePublishWithUndo(afterRiff, afterRiff.raw.actions[0], undefined, { delayMs: 30 })
  await sleep(80)
  assert.equal(restCalls.filter(([p]) => p === '/items/tw-1/act').length, actCallsBefore + 1, 'fires after undo window expires')
  store.dispose()
})

test('weekly drafts batch UI: parses numbered drafts & threads, supports Yes/No/Change per tweet, fast paths, and legacy edit fallback', async () => {
  const weeklyBody = [
    '**X drafts for week of Dec 7**',
    '',
    'All [ ] drafts, text-only, slots PST.',
    '',
    '1. Q-37 · Mon Dec 7 9am · alignment (original)',
    'An alignment check tells us about an agent in a particular context.',
    '',
    '2. Q-38 · Tue Dec 8 9am · multi-agent RL (original) ⚠',
    'Internal benchmark detail that needs review before posting.',
    '',
    '3. Q-T6 · Thread · Sun Dec 13 3pm · alignment (original)',
    '1/ Local relationships between agents can produce a larger collective.',
    '2/ The alignment question then repeats at the next scale.',
    '3/ Compare agents learning through local interactions vs centrally scripted.',
    '',
    'Notes: 1 ⚠ item; all other sources are public.',
    '',
    '_X weekly drafts from x-post. Actions: **Approve all**, **Skip week**, **Edit / kill…**, **Archive**._'
  ].join('\n')

  const legacyItem = {
    session_id: 'wk-2026-w50',
    gateway: 'local',
    type: 'x-weekly-drafts',
    type_label: 'X weekly drafts',
    poster: 'x-post',
    title: 'X drafts for week of Dec 7',
    body: weeklyBody,
    fields: { week: '2026-W50' },
    actions: [
      { id: 'approve_all', label: 'Approve all', kind: 'task', style: 'primary' },
      { id: 'skip_all', label: 'Skip week', kind: 'task' },
      { id: 'edit', label: 'Edit / kill…', kind: 'prompt', input: { placeholder: 'changes' } }
    ],
    recommended: { id: 'approve_all', label: 'Approve all', why: 'Weekly batch review.' },
    updated_at: 500
  }

  const entry = m.buildAttentionItems({ items: [legacyItem] })[0]
  assert.equal(entry.category, 'tweets')
  assert.ok(!/Drafted grounded reply options/.test(entry.tried), 'weekly batch should not show reply-draft boilerplate')

  // 1. Parser extracts all 3 items (including thread parts and warning flag)
  const parsed = m.parseWeeklyDrafts(entry)
  assert.equal(parsed.drafts.length, 3)
  assert.equal(parsed.drafts[0].id, 'Q-37')
  assert.equal(parsed.drafts[0].hasWarning, false)
  assert.equal(parsed.drafts[1].id, 'Q-38')
  assert.equal(parsed.drafts[1].hasWarning, true)
  assert.equal(parsed.drafts[2].id, 'Q-T6')
  assert.equal(parsed.drafts[2].isThread, true)
  assert.equal(parsed.drafts[2].parts.length, 3)
  assert.ok(parsed.notes.includes('1 ⚠ item'))

  // 2. Structured fields.drafts JSON also parses cleanly
  const structuredParsed = m.parseWeeklyDrafts({
    raw: {
      type: 'x-weekly-drafts',
      fields: {
        week: '2026-W51',
        drafts: JSON.stringify([{ id: 'Q-50', slot: 'Mon 9am', topic: 'alignment', text: 'Structured draft text.' }])
      }
    }
  })
  assert.equal(structuredParsed.drafts.length, 1)
  assert.equal(structuredParsed.drafts[0].id, 'Q-50')

  // 3. resolveWeeklyBatchSubmit: mixed Yes/No/Change on legacy card uses `edit`, flags missing change note
  const missingPlan = m.resolveWeeklyBatchSubmit(entry, parsed.drafts, {
    'Q-37': { choice: 'yes', note: '' },
    'Q-38': { choice: 'no', note: '' },
    'Q-T6': { choice: 'change', note: '   ' }
  })
  assert.deepEqual(missingPlan.missingChangeNotes, ['Q-T6'])

  const mixedPlan = m.resolveWeeklyBatchSubmit(entry, parsed.drafts, {
    'Q-37': { choice: 'yes', note: '' },
    'Q-38': { choice: 'no', note: '' },
    'Q-T6': { choice: 'change', note: 'Tighten part 3' }
  })
  assert.equal(mixedPlan.action.id, 'edit')
  assert.equal(mixedPlan.missingChangeNotes.length, 0)
  assert.ok(mixedPlan.input.includes('APPROVE (mark [x]): Q-37'))
  assert.ok(mixedPlan.input.includes('KILL (mark [-]): Q-38'))
  assert.ok(mixedPlan.input.includes('- Q-T6: Tighten part 3'))

  // 4. Card with `apply_decisions` prefers `apply_decisions` (task action) over `edit`
  const modernEntry = {
    ...entry,
    raw: {
      ...legacyItem,
      actions: [
        ...legacyItem.actions,
        { id: 'apply_decisions', label: 'Apply decisions', kind: 'task', input: { multiline: true } }
      ]
    }
  }
  const modernPlan = m.resolveWeeklyBatchSubmit(modernEntry, parsed.drafts, {
    'Q-37': { choice: 'yes', note: '' },
    'Q-38': { choice: 'no', note: '' },
    'Q-T6': { choice: 'yes', note: '' }
  })
  assert.equal(modernPlan.action.id, 'apply_decisions')
  assert.ok(modernPlan.input.includes('do NOT re-post x-weekly-drafts:2026-W50'))

  // 5. Fast paths: all non-⚠ Yes -> approve_all; all No -> skip_all
  const noWarnDrafts = parsed.drafts.filter(d => !d.hasWarning)
  const allYesPlan = m.resolveWeeklyBatchSubmit(entry, noWarnDrafts, {
    'Q-37': { choice: 'yes', note: '' },
    'Q-T6': { choice: 'yes', note: '' }
  })
  assert.equal(allYesPlan.action.id, 'approve_all')
  assert.equal(allYesPlan.input, null)

  const allNoPlan = m.resolveWeeklyBatchSubmit(entry, parsed.drafts, {
    'Q-37': { choice: 'no', note: '' },
    'Q-38': { choice: 'no', note: '' },
    'Q-T6': { choice: 'no', note: '' }
  })
  assert.equal(allNoPlan.action.id, 'skip_all')
  assert.equal(allNoPlan.input, null)

  // 5b. Marking a ⚠ draft Yes must NOT use approve_all fast path (approve_all skips ⚠ items!)
  const warnApprovedPlan = m.resolveWeeklyBatchSubmit(entry, parsed.drafts, {
    'Q-37': { choice: 'yes', note: '' },
    'Q-38': { choice: 'yes', note: '' },
    'Q-T6': { choice: 'yes', note: '' }
  })
  assert.equal(warnApprovedPlan.action.id, 'edit')
  assert.ok(warnApprovedPlan.input.includes('Q-38'))

  // 5c. Aurora-primary fallback (no raw.body, parsed from peekMessages) + 1/3 thread format + inline numbered list preserved
  const peekOnlyEntry = {
    raw: { type: 'x-weekly-drafts', fields: { week: '2026-W52' } }
  }
  const peekParsed = m.parseWeeklyDrafts(peekOnlyEntry, [
    {
      role: 'assistant',
      content: [
        '1. Q-60 · Mon 9am · alignment',
        'Two reasons:',
        '1. Local incentives matter.',
        '2. Scaling changes them.',
        '',
        '2. Q-T7 · Thread · Tue 3pm · RL',
        '1/3 First post in fraction thread.',
        '2/3 Second post in fraction thread.',
        '3/3 Third post in fraction thread.'
      ].join('\n')
    }
  ])
  assert.equal(peekParsed.drafts.length, 2, 'inline numbered list inside tweet must not split into extra drafts')
  assert.equal(peekParsed.drafts[0].id, 'Q-60')
  assert.ok(peekParsed.drafts[0].text.includes('1. Local incentives matter.'))
  assert.equal(peekParsed.drafts[1].parts.length, 3)
  assert.equal(peekParsed.drafts[1].parts[0], '1/3 First post in fraction thread.')

  // 6. AttentionCardDetail renders WeeklyDraftsBatchView with all 3 draft rows and hides bogus Edit & Post (e)
  const wStore = m.createStore({
    rest: () => Promise.resolve({ ok: true, items: [], asks: [], asks_ok: true, social_sessions: [] })
  })
  wStore.$items.set([legacyItem])
  const detailTree = render(m.AttentionCardDetail({ store: wStore, entry }))
  const draftRows = all(detailTree, n => n && n.props?.['data-slot'] === 'weekly-draft-row')
  assert.equal(draftRows.length, 3, 'all 3 weekly drafts must render inline in Attention Inbox')
  const editPostBtn = all(detailTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'edit-tweet')
  assert.equal(editPostBtn.length, 0, 'single-tweet Edit & Post button must not render on weekly batch')
  const primaryBtns = all(detailTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'publish-primary')
  assert.equal(primaryBtns.length, 1, 'unified bar shows Approve all once when no per-tweet selection is active')
  const skipBtns = all(detailTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'tweet-skip_all')
  assert.equal(skipBtns.length, 1, 'Skip week renders once in the unified bottom bar')
  const submitBtn = all(detailTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'weekly-submit')
  assert.equal(submitBtn.length, 0, 'weekly-submit replaces Approve all only once a selection is made')
  wStore.dispose()
})

test('AttentionCardDetail and SocialCardView opt into text selection and scope Mod+A to each surface', async () => {
  host.activeConnectionId = () => 'local'
  host.state.gateways = { get: () => [{ id: 'local', kind: 'local' }] }
  host.state.focusedStoredSessionId = { get: () => 'prop-sel-1' }

  const store = m.createStore({
    rest: async path => {
      if (path === '/items') {
        return {
          ok: true,
          items: [{ session_id: 'prop-sel-1', title: 'Proposal bar item', accept_prompt: 'do it', actions: [{ id: 'edit', label: 'Edit', kind: 'resolve', input: { field: 'text' } }] }],
          asks: [
            {
              ask_id: 'ask-token',
              card_id: 'c_101',
              session_id: 'sess-acme',
              lane: 'default',
              ask_kind: 'decision',
              title: 'acme-sdk baseline: supported Python env',
              situation: 'Acme PR #3 (head 1111111111111111111111111111111111111111) adds pinned setup.',
              tried: 'Worker rechecked repo secrets, reran CI, and read the logs.',
              if_skipped: 'Card remains parked waiting on your input.',
              user_steps: [
                'Open https://example.com/settings/tokens/new.',
                'Set secret ACME_READ_TOKEN and click Release.'
              ],
              choices: [
                { id: 'release', label: 'I added ACME_READ_TOKEN - Release', consequence: 'Agent re-runs PR #3 CI', recommended: true },
                { id: 'drop', label: 'Drop this card', consequence: 'PR #3 stays unmerged' }
              ]
            }
          ],
          asks_ok: true,
          social_sessions: []
        }
      }
      return { ok: true }
    }
  })
  await store.refresh()
  store.$selectedUid.set('ask:ask-token')

  // 1. AttentionCardDetail opts into Hermes Desktop's selectable-text contract + brief column wrap
  const pageTree = render(m.AttentionInboxPage({ store }))
  const card = slot(pageTree, 'attention-card-detail')[0]
  assert.ok(card, 'attention-card-detail renders')
  assert.equal(card.props['data-selectable-text'], 'true')
  assert.equal(card.props.style.userSelect, 'text')
  assert.equal(card.props.style.WebkitUserSelect, 'text')
  const brief = slot(card, 'attention-brief')[0]
  for (const col of brief.props.children.filter(Boolean)) {
    assert.equal(col.props.style.minWidth, 0)
    assert.equal(col.props.style.overflowWrap, 'anywhere')
  }

  // 2. SocialCardView also opts into selectable text
  const socialTree = render(m.SocialCardView({
    item: {
      type: 'x-reply-draft',
      fields: {
        thread: JSON.stringify([{ author: '@bob', text: 'Thread post', target: true }]),
        option_1: 'Option one text',
        option_2: 'Option two text'
      },
      actions: [
        { id: 'post', label: 'Post 1', kind: 'prompt' },
        { id: 'post_2', label: 'Post 2', kind: 'prompt' }
      ]
    }
  }))
  assert.equal(socialTree.props['data-selectable-text'], 'true')
  assert.equal(socialTree.props.style.userSelect, 'text')

  // 3. Injected style sheet covers selectable slots (including attention-discuss) while keeping buttons/kbd non-selectable
  const fakeHead = { children: [], querySelector: () => null, appendChild(el) { this.children.push(el) } }
  const prevDoc = globalThis.document
  const prevWin = globalThis.window
  try {
    const selectedNodes = []
    const stageCardNode = { id: 'stage-card' }
    globalThis.document = {
      head: fakeHead,
      createElement: tag => ({ tag, dataset: {}, setAttribute(k, v) { this[k] = v }, remove() {} }),
      createRange: () => ({
        node: null,
        selectNodeContents(n) { this.node = n }
      })
    }
    globalThis.window = {
      getSelection: () => ({
        removeAllRanges() {},
        addRange(r) { selectedNodes.push(r.node) }
      })
    }
    const styleEl = m.syncInboxSelectionStyle(true)
    assert.match(styleEl.textContent, /\[data-slot="attention-card-detail"\].*\[data-slot="attention-discuss"\].*user-select:text/)
    assert.match(styleEl.textContent, /\[data-slot="attention-card-detail"\] button:not\(\[data-slot="social-option"\]\).*user-select:none/)
    assert.doesNotMatch(styleEl.textContent, /inbox-bar|inbox-editor/)
    assert.equal(m.syncInboxSelectionStyle(false), null)

    // 4. Mod+A on non-editable page target selects only the Attention Inbox stage card
    let prevented = false
    pageTree.props.onKeyDown({
      key: 'a',
      metaKey: true,
      ctrlKey: false,
      altKey: false,
      shiftKey: false,
      defaultPrevented: false,
      target: { tagName: 'DIV' },
      currentTarget: {
        querySelector: sel => sel.includes('attention-card-detail') ? stageCardNode : null
      },
      preventDefault: () => { prevented = true }
    })
    assert.equal(prevented, true, 'Mod+A prevents global window select-all when Attention Inbox handles it')
    assert.deepEqual(selectedNodes, [stageCardNode])

    // 5. SocialCardView scopes Mod+A to itself
    const mountEl = { id: 'mount-social' }
    let surfPrevented = false
    socialTree.props.onKeyDown({
      key: 'a',
      metaKey: true,
      ctrlKey: false,
      altKey: false,
      shiftKey: false,
      defaultPrevented: false,
      target: { tagName: 'SPAN' },
      currentTarget: mountEl,
      preventDefault: () => { surfPrevented = true }
    })
    assert.equal(surfPrevented, true, 'social card scopes Mod+A on non-editable text')
    assert.equal(selectedNodes.at(-1), mountEl)

    // Mod+A inside an <input> must NOT be hijacked by page handler
    const countBefore = selectedNodes.length
    let inputPrevented = false
    pageTree.props.onKeyDown({
      key: 'a',
      metaKey: true,
      ctrlKey: false,
      altKey: false,
      shiftKey: false,
      defaultPrevented: false,
      target: { tagName: 'INPUT' },
      currentTarget: { id: 'any', querySelector: () => stageCardNode },
      preventDefault: () => { inputPrevented = true }
    })
    assert.equal(inputPrevented, false, 'Mod+A inside <input> leaves native input select-all intact')
    assert.equal(selectedNodes.length, countBefore)
  } finally {
    globalThis.document = prevDoc
    globalThis.window = prevWin
    store.dispose()
  }
})

test('Per-card Vetting Badge in AttentionCardDetail renders inline context and expandable rationale, or fetches by card_id', async () => {
  const calls = []
  host.activeConnectionId = () => 'local'
  host.state.gateways = { get: () => [{ id: 'local', kind: 'local' }] }
  const store = m.createStore({
    rest: async (path, opts = {}) => {
      calls.push([path, opts])
      if (path.startsWith('/vetting/history')) {
        return {
          items: [
            {
              run_id: 'run-2',
              card_id: 'c_102',
              pass_number: 1,
              vetted_by: 'auto-vetter',
              escalation_category: 'spend_approval',
              rationale: 'Production credential rotation requires explicit human approval.'
            }
          ]
        }
      }
      return { items: [], asks: [], social_sessions: [] }
    }
  })

  // Case A: ask with inline context vetting metadata
  const askWithContext = {
    ask_id: 'ask-vet-1',
    card_id: 'c_102',
    session_id: 'local-def',
    title: 'Rotate prod billing key',
    question: 'Approve rotating live billing key now?',
    context: {
      vetting_passes: 2,
      vetted_by: 'auto-vetter',
      escalation_category: 'spend_approval',
      why_agent_could_not_decide: 'Production credential rotation exceeds autonomous authority.'
    }
  }
  const [entry] = m.buildAttentionItems({ asks: [askWithContext] })
  let tree = render(m.AttentionCardDetail({ store, entry }))
  assert.equal(slot(tree, 'card-vetting-badge').length, 1)
  assert.equal(text(slot(tree, 'card-vetting-passes')[0]), 'Auto-vetted 2×')
  assert.equal(text(slot(tree, 'card-vetting-category')[0]), 'spend approval')
  assert.equal(slot(tree, 'card-vetting-rationale').length, 0)

  // Toggle rationale open
  all(tree, n => n.props && n.props['data-action'] === 'toggle-card-vetting-rationale')[0].props.onClick()
  tree = render(m.AttentionCardDetail({ store, entry }))
  assert.equal(slot(tree, 'card-vetting-rationale').length, 1)
  assert.match(text(slot(tree, 'card-vetting-rationale')[0]), /Production credential rotation exceeds autonomous authority\./)

  // Case B: ask without inline context -> fetched via /vetting/history?card_id=c_102
  const askNoContext = {
    ask_id: 'ask-vet-2',
    card_id: 'c_102',
    session_id: 'local-def',
    title: 'Rotate prod billing key'
  }
  const [entry2] = m.buildAttentionItems({ asks: [askNoContext] })
  await store.fetchCardVetting('c_102')
  assert.ok(calls.some(([p]) => p === '/vetting/history?card_id=c_102&limit=10&include_failed=false'))
  tree = render(m.AttentionCardDetail({ store, entry: entry2 }))
  assert.equal(slot(tree, 'card-vetting-badge').length, 1)
  assert.equal(text(slot(tree, 'card-vetting-passes')[0]), 'Auto-vetted 1×')
  assert.equal(text(slot(tree, 'card-vetting-category')[0]), 'spend approval')

  // Case C: failed / interrupted vetter run (e.g. worker shutdown) must NOT render Auto-vetted 1×
  const askFailedRun = {
    ask_id: 'ask-vet-failed',
    card_id: 'c_failed_vet',
    session_id: 'project_inbox_babybear',
    title: 'BB-212 card with interrupted vetter pass'
  }
  const [entryFailed] = m.buildAttentionItems({ asks: [askFailedRun] })
  const failedInfo = m.extractCardVettingInfo(entryFailed, [
    {
      run_id: 'vr-shutdown',
      pass_number: 1,
      status: 'failed',
      outcome: 'failed',
      action_taken: 'none',
      rationale: 'Vetter batch interrupted by worker shutdown'
    }
  ])
  assert.equal(failedInfo, null)

  // Case D: mixed failed + completed runs only count completed passes
  const mixedInfo = m.extractCardVettingInfo(entryFailed, [
    {
      run_id: 'vr-shutdown-2',
      pass_number: 2,
      status: 'failed',
      outcome: 'failed',
      action_taken: 'none',
      rationale: 'Vetter batch interrupted by worker shutdown'
    },
    {
      run_id: 'vr-ok-1',
      pass_number: 1,
      status: 'done',
      outcome: 'escalated',
      action_taken: 'escalated',
      escalation_category: 'human_decision',
      rationale: 'Genuine decision needed'
    }
  ])
  assert.equal(mixedInfo.passes, 1)
  assert.equal(mixedInfo.whyNotDecided, 'Genuine decision needed')
  store.dispose()
})

test('long decision choices render full-width numbered option cards with compact Choose CTAs, Alt+1..9 shortcuts, and wrap-safe action buttons', async () => {
  host.activeConnectionId = () => 'local'
  host.state.gateways = { get: () => [{ id: 'local', kind: 'local' }] }

  const decideBodies = []
  const longLabel1 = 'Single-transaction trigger install + UUID-only census (accept brief writer lock, init-time only)'
  const longLabel2 = 'BEFORE UPDATE/DELETE preimage-capture triggers on all tables holding nested JSON, then batched census'

  const store = m.createStore({
    rest: async (path, opts = {}) => {
      if (path === '/items') {
        return {
          ok: true,
          items: [
            {
              session_id: 'prop-long-btn',
              title: 'Long proposal button label',
              actions: [
                { id: 'long_primary', label: 'Apply staged schema cutover across both writer shards after canary warm-up', style: 'primary', kind: 'resolve' },
                { id: 'long_secondary', label: 'Keep dual-write shadow verification enabled for another 24 hours', kind: 'resolve' }
              ]
            }
          ],
          asks: [
            {
              ask_id: 'ask-long-multi',
              card_id: 't_long_multi',
              session_id: 'sess-long',
              ask_kind: 'decision',
              title: 'Factory prerequisite: immutable former-child census',
              recommended_choice_id: 'single_txn',
              choices: [
                {
                  id: 'single_txn',
                  label: longLabel1,
                  explain: 'Closes the erase interleaving by construction (no gap between trigger install and snapshot).',
                  cost_estimate: '$0 · reversible',
                  recommended: true
                },
                {
                  id: 'preimage_batched',
                  label: longLabel2,
                  detail: 'Short locks but larger schema surface and more code.',
                  reason: 'Fallback if init lock contention exceeds budget.'
                }
              ],
              created_at: 600
            },
            {
              ask_id: 'ask-long-single',
              card_id: 't_long_single',
              session_id: 'sess-single',
              ask_kind: 'decision',
              title: 'Single verbose choice ask',
              choices: [
                {
                  id: 'verbose_only',
                  label: 'Promote canary snapshot with strict foreign-key verification enabled across all partitions',
                  consequence: 'Runs 90s online check before flipping traffic.',
                  recommended: true
                }
              ],
              created_at: 590
            }
          ],
          asks_ok: true,
          social_sessions: []
        }
      }
      if (path === '/decide') {
        decideBodies.push(opts.body)
        return { ok: true }
      }
      return { ok: true }
    }
  })

  await store.refresh()
  const multiEntry = store.$attention.get().find(e => e.ask_id === 'ask-long-multi')
  assert.ok(multiEntry)
  assert.equal(multiEntry.choices[0].consequence, 'Closes the erase interleaving by construction (no gap between trigger install and snapshot).')
  assert.equal(multiEntry.choices[0].cost_estimate, '$0 · reversible')
  assert.equal(multiEntry.choices[1].consequence, 'Short locks but larger schema surface and more code.')
  assert.equal(multiEntry.choices[1].reason, 'Fallback if init lock contention exceeds budget.')

  // 1. Multi-choice card renders structured grid option cards with compact Choose CTAs (never repeating long choice.label)
  const multiCard = render(m.AttentionCardDetail({ store, entry: multiEntry }))
  const choiceCards = slot(multiCard, 'attention-ask-choice')
  assert.equal(choiceCards.length, 2)
  assert.equal(choiceCards[0].props.style.display, 'grid')
  assert.equal(choiceCards[0].props.style.gridTemplateColumns, '22px minmax(0, 1fr) auto')

  const indices = slot(multiCard, 'attention-choice-index').map(text)
  assert.deepEqual(indices, ['1', '2'])
  assert.equal(text(slot(multiCard, 'attention-choice-cost')[0]), '$0 · reversible')
  assert.match(text(slot(multiCard, 'attention-choice-reason')[0]), /Fallback if init lock contention/)

  const cta1 = all(multiCard, n => n.type === 'button' && n.props?.['data-action'] === 'decide-single_txn')[0]
  const cta2 = all(multiCard, n => n.type === 'button' && n.props?.['data-action'] === 'decide-preimage_batched')[0]
  assert.ok(cta1 && cta2)
  assert.match(text(cta1), /^Choose⏎$/)
  assert.doesNotMatch(text(cta1), /Single-transaction/, 'CTA button must stay compact and never duplicate choice.label')
  assert.doesNotMatch(text(cta2), /BEFORE UPDATE/, 'CTA button must stay compact and never duplicate choice.label')
  assert.equal(cta1.props['aria-keyshortcuts'], 'Enter')
  assert.equal(cta2.props['aria-keyshortcuts'], 'Alt+2')

  // Recommended inline badge uses whiteSpace: nowrap so it never wraps mid-word
  const recBadge = all(choiceCards[0], n => n.props?.['data-ui-chrome'] === 'true' && text(n) === 'Recommended')[0]
  assert.ok(recBadge, 'Recommended pill renders inside recommended choice')
  assert.equal(recBadge.props.style.whiteSpace, 'nowrap')

  // 2. Single verbose choice (>48 chars / has consequence) also uses structured option card and avoids duplicate primary button
  const singleEntry = store.$attention.get().find(e => e.ask_id === 'ask-long-single')
  const singleCard = render(m.AttentionCardDetail({ store, entry: singleEntry }))
  assert.equal(slot(singleCard, 'attention-ask-choice').length, 1)
  assert.equal(
    all(singleCard, n => n.type === 'button' && n.props?.['data-action'] === 'decide-recommended').length,
    0,
    'single verbose choice rendered as option card must not duplicate decide-recommended button'
  )

  // 3. Long Proposal primary & secondary buttons allow wrapping inside card bounds
  const propEntry = store.$attention.get().find(e => e.session_id === 'prop-long-btn')
  const propCard = render(m.AttentionCardDetail({ store, entry: propEntry }))
  const propAcceptBtn = all(propCard, n => n.type === 'button' && n.props?.['data-action'] === 'accept-proposal')[0]
  const propSecBtn = all(propCard, n => n.type === 'button' && n.props?.['data-action'] === 'proposal-long_secondary')[0]
  assert.equal(propAcceptBtn.props.style.whiteSpace, 'normal')
  assert.equal(propAcceptBtn.props.style.maxWidth, '100%')
  assert.equal(propSecBtn.props.style.whiteSpace, 'normal')

  // 4. Page-level ⌥2 / Alt+2 shortcut picks the second option directly (and ignores editable inputs)
  store.$selectedUid.set(multiEntry.uid)
  const pageTree = render(m.AttentionInboxPage({ store }))
  const pageEl = slot(pageTree, 'attention-inbox-page')[0]

  let inputPrevented = false
  pageEl.props.onKeyDown({
    code: 'Digit2',
    key: '2',
    altKey: true,
    metaKey: false,
    ctrlKey: false,
    shiftKey: false,
    repeat: false,
    isComposing: false,
    defaultPrevented: false,
    target: { tagName: 'INPUT' },
    preventDefault: () => { inputPrevented = true }
  })
  assert.equal(inputPrevented, false, 'Alt+2 inside editable input must not trigger choice')
  assert.equal(decideBodies.length, 0)

  let choicePrevented = false
  pageEl.props.onKeyDown({
    code: 'Digit2',
    key: '™',
    altKey: true,
    metaKey: false,
    ctrlKey: false,
    shiftKey: false,
    repeat: false,
    isComposing: false,
    defaultPrevented: false,
    target: { tagName: 'DIV' },
    preventDefault: () => { choicePrevented = true }
  })
  await sleep(15)
  assert.equal(choicePrevented, true, '⌥2 triggers choice 2 on active ask card')
  assert.equal(decideBodies.length, 1)
  assert.equal(decideBodies[0].choice_id, 'preimage_batched')

  // 5. Hands-on asks with choices advertise Alt+1 (not Enter, which runs startVerifyAsk)
  store.$asks.set([
    {
      ask_id: 'ask-handson-choices',
      session_id: 'sess-ho',
      ask_kind: 'physical_step',
      title: 'Unlock device and choose follow-up',
      recommended_choice_id: 'ho_1',
      choices: [
        { id: 'ho_1', label: 'Unlocked — resume verification run immediately', recommended: true },
        { id: 'ho_2', label: 'Device unavailable — park until tomorrow' }
      ],
      created_at: 700
    }
  ])
  const hoEntry = store.$attention.get().find(e => e.ask_id === 'ask-handson-choices')
  const hoCard = render(m.AttentionCardDetail({ store, entry: hoEntry }))
  const hoCta1 = all(hoCard, n => n.type === 'button' && n.props?.['data-action'] === 'decide-ho_1')[0]
  assert.equal(hoCta1.props['aria-keyshortcuts'], 'Alt+1', 'handson choice uses Alt+1 rather than Enter')
  assert.doesNotMatch(text(hoCta1), /⏎/)

  // Resolved-in-place cards hide Choose shortcut badges while Enter means Next item
  const resolvedCard = render(m.AttentionCardDetail({ store, entry: { ...multiEntry, resolvedByAgent: true }, isActive: true }))
  const resolvedCta1 = all(resolvedCard, n => n.type === 'button' && n.props?.['data-action'] === 'decide-single_txn')[0]
  assert.equal(resolvedCta1.props['aria-keyshortcuts'], undefined)
  assert.equal(text(resolvedCta1), 'Choose')

  store.dispose()
})

test('streamlined Attention Inbox: single-row header hides 0-count filters, sidebar dedupes on /attention, compact Discuss composer, and boilerplate If skipped suppression', async () => {
  host.activeConnectionId = () => 'local'
  host.state.gateways = { get: () => [{ id: 'local', kind: 'local' }] }
  host.state.focusedStoredSessionId = { get: () => null }

  const store = m.createStore({
    rest: async () => ({ items: [], asks: [], asks_ok: true, social_sessions: [] })
  })

  // 1. Homogeneous queue (all items in Decisions & PRs): filter bar is hidden completely when category === 'all'
  store.$asks.set([
    {
      ask_id: 'ask-homog-1',
      card_id: 'c_homog_1',
      session_id: 'sess-homog-1',
      ask_kind: 'decision',
      title: 'Homogeneous decision 1',
      if_skipped: 'Card remains parked waiting on your input.',
      context: { vetting_passes: 2, vetted_by: 'vetter:1', why_agent_could_not_decide: 'Needs architecture call.' },
      choices: [
        { id: 'opt_a', label: 'Option A', recommended: true },
        { id: 'opt_b', label: 'Option B' }
      ]
    },
    {
      ask_id: 'ask-homog-2',
      card_id: 'c_homog_2',
      session_id: 'sess-homog-2',
      ask_kind: 'decision',
      title: 'Single-action decision with custom consequence',
      if_skipped: 'Deploy freeze starts at 5pm PT and blocks release until Monday.'
    }
  ])

  const homogPage = render(m.AttentionInboxPage({ store }))
  assert.equal(slot(homogPage, 'attention-filter-bar').length, 0, 'filter bar hidden when all items belong to a single category')

  // Active card (ask-homog-1) has 2 choices -> omits top attention-recommended & boilerplate If skipped, renders compact borderless composer & vetting strip
  assert.equal(slot(homogPage, 'attention-recommended').length, 0)
  assert.equal(slot(homogPage, 'attention-if-skipped').length, 0, 'boilerplate If skipped suppressed')
  const vetBadge = slot(homogPage, 'card-vetting-badge')[0]
  assert.ok(vetBadge)
  assert.equal(vetBadge.props.style.border, 0, 'collapsed CardVettingBadge renders as borderless inline strip')
  assert.equal(vetBadge.props.style.padding, 0)

  const compactDiscuss = slot(homogPage, 'attention-discuss')[0]
  assert.ok(compactDiscuss)
  assert.equal(compactDiscuss.props['data-compact'], 'true', 'untouched composer renders in compact single-row mode')
  assert.equal(slot(compactDiscuss, 'attention-discuss-header').length, 0, 'compact mode omits heavy Discuss header until thread has activity')
  assert.equal(all(homogPage, n => n.type === 'button' && n.props?.['data-action'] === 'send-discuss').length, 1)

  // 0-choice ask (ask-homog-2) omits legacy singleDecisionBar & attention-recommended, preserves custom If skipped, and uses Discuss directly;
  // even a 2-char single choice renders as a unified option card (no !useChoiceCards legacy button split).
  const eZeroChoice = store.$attention.get().find(e => e.ask_id === 'ask-homog-2')
  const zeroTree = render(m.AttentionCardDetail({ store, entry: eZeroChoice }))
  assert.equal(slot(zeroTree, 'attention-recommended').length, 0, '0-choice ask omits legacy attention-recommended box')
  assert.equal(slot(zeroTree, 'attention-actions').length, 0, '0-choice decision ask omits legacy singleDecisionBar')
  assert.equal(slot(zeroTree, 'attention-if-skipped').length, 1, 'custom If skipped consequence is preserved')
  assert.match(text(slot(zeroTree, 'attention-if-skipped')[0]), /Deploy freeze starts at 5pm PT/)

  store.$asks.set([
    ...store.$asks.get(),
    { ask_id: 'ask-short-single', card_id: 'c_short_1', session_id: 'sess-short-1', ask_kind: 'decision', title: 'Short 1-choice ask', choices: [{ id: 'ok', label: 'OK' }] }
  ])
  const eShortSingle = store.$attention.get().find(e => e.ask_id === 'ask-short-single')
  const shortSingleTree = render(m.AttentionCardDetail({ store, entry: eShortSingle }))
  assert.equal(slot(shortSingleTree, 'attention-ask-choice').length, 1, 'even a 2-char single choice renders as unified option card')
  assert.equal(slot(shortSingleTree, 'attention-recommended').length, 0)

  // Stable Discuss composer tree across compact -> expanded transition (preserves textarea focus on first send)
  const sk = m.discussScopeKey(eZeroChoice)
  assert.equal(slot(zeroTree, 'attention-discuss-body').length, 1, 'compact Discuss mounts composer inside attention-discuss-body')
  store.$discussThreads.set({ [sk]: { sessionId: 'disc_1', loaded: true, loading: false, running: false, messages: [{ role: 'user', content: 'Hi' }] } })
  const expandedTree = render(m.AttentionCardDetail({ store, entry: eZeroChoice }))
  const expDiscuss = slot(expandedTree, 'attention-discuss')[0]
  assert.equal(expDiscuss.props['data-compact'], undefined)
  assert.equal(slot(expDiscuss, 'attention-discuss-header').length, 1)
  assert.equal(slot(expDiscuss, 'attention-discuss-body').length, 1, 'expanded Discuss keeps composer inside same attention-discuss-body parent')

  // 2. Mixed categories: inline filter bar inside attention-header shows only All + non-zero categories (hides 0-count pills)
  store.$items.set([
    { session_id: 'tw-mix-1', type: 'x-post-draft', title: 'Draft post', fields: { text: 'Ship it' }, updated_at: 400 }
  ])
  const mixedPage = render(m.AttentionInboxPage({ store }))
  const headerNode = slot(mixedPage, 'attention-header')[0]
  const filterBarsInHeader = slot(headerNode, 'attention-filter-bar')
  assert.equal(filterBarsInHeader.length, 1, 'filter bar renders inline inside single top header')
  const catButtons = all(filterBarsInHeader[0], n => n.type === 'button' && n.props?.['data-category'])
  assert.deepEqual(
    catButtons.map(b => b.props['data-category']),
    ['all', 'tweets', 'decisions'],
    '0-count categories (handson, proposals) are hidden'
  )

  // 3. Mounting/unmounting AttentionInboxPage toggles $onAttentionRoute via useEffect
  const effectCleanups = []
  globalThis.__onUseEffect = fn => {
    const cleanup = fn?.()
    if (typeof cleanup === 'function') effectCleanups.push(cleanup)
  }
  try {
    render(m.AttentionInboxPage({ store }))
    assert.equal(store.$onAttentionRoute.get(), true, 'mounting AttentionInboxPage sets $onAttentionRoute via useEffect')
  } finally {
    globalThis.__onUseEffect = null
  }

  for (const cleanup of effectCleanups) cleanup()
  assert.equal(store.$onAttentionRoute.get(), false, 'unmounting AttentionInboxPage resets $onAttentionRoute via useEffect cleanup')

  assert.equal(m.isBoilerplateIfSkipped('Card remains parked waiting on your input.'), true)
  assert.equal(m.isBoilerplateIfSkipped('Draft stays unpublished until you approve or archive.'), true)
  assert.equal(m.isBoilerplateIfSkipped('Canary auto-rolls back in 15m.'), false)

  store.dispose()
})
