// Attention Inbox: normalization.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { m, host, sleep, render, all, text, slot } from '../test-support/attention-inbox.mjs'

test('buildAttentionItems: merges Inbox cards, deduplicated Aurora asks, and pr social sessions with guaranteed recommendations', () => {
  const items = [
    {
      session_id: 'tw-1',
      gateway: 'local',
      type: 'x-reply-draft',
      type_label: 'X reply draft',
      title: 'Reply to @alice on push feeds',
      unread: true,
      updated_at: 100,
      fields: {
        author: '@alice',
        text: 'Push feeds cut client CPU.',
        option_1_angle: 'Concrete numbers',
        grounding: 'Verified against benchmark run.',
        thread: JSON.stringify([{ author: '@alice', text: 'Polling SQLite hurts laptops.', target: true }])
      },
      actions: [{ id: 'post', label: 'Post option 1', style: 'primary', kind: 'prompt', confirm: 'Post now?', prompt: 'post {{text}}' }]
    },
    {
      session_id: 'prop-1',
      gateway: 'local',
      type: 'default',
      title: 'Stop idle GPU rental',
      accept_prompt: 'Stop instance vast-101 and keep volume',
      unread: false,
      updated_at: 90
    }
  ]

  const asks = [
    {
      ask_id: 'ask-99',
      card_id: 'c_123',
      session_id: 'sess-hub-1',
      worker_session_id: 'card_sess_c_123',
      gateway: 'hub-1',
      lane: 'acme-api',
      ask_kind: 'decision',
      title: 'Archive stale rows or backfill?',
      situation: 'Found 3 legacy rows before removing fallback reader.',
      tried: 'Inspected all 3 rows; all belong to merged PRs.',
      if_skipped: 'PR #42 stays parked.',
      unblocks_count: 3,
      recommended_choice_id: 'opt-a',
      choices: [
        { id: 'opt-a', label: 'Archive 3 stale rows', consequence: '0m downtime, reversible via backup', recommended: true },
        { id: 'opt-b', label: 'Write backfill script', consequence: '+25m worker run' }
      ],
      created_at: '2026-12-03T05:00:00Z'
    },
    // Duplicate of ask-99 reported from a second gateway connection: must dedupe!
    {
      ask_id: 'ask-99',
      card_id: 'c_123',
      session_id: 'sess-hub-1',
      gateway: 'local',
      title: 'Duplicate copy'
    },
    {
      requestId: 'card:c_tty',
      card_id: 'c_tty',
      session_id: 'sess-tty',
      gateway: 'hub-1',
      ask_kind: 'user_terminal',
      title: 'Refresh expired CLI token',
      why_human: 'Requires interactive browser passkey.',
      unblock_effect: 'Run auth login & auto-verify',
      context: { command: 'acme-cli auth login' },
      created_at: 110
    }
  ]

  const socialSessions = [
    // Duplicate of tw-1 already in inbox items: must skip!
    { session_id: 'tw-1', gateway: 'local', title: 'Duplicate social session', updated_at: 105 },
    {
      session_id: 'tw-chat-2',
      gateway: 'local',
      title: 'Draft X thread on context rotation',
      unread: true,
      drafting: false,
      latest_assistant_text: '1/3 Rotate before compaction...',
      updated_at: 95
    }
  ]

  const merged = m.buildAttentionItems({ items, asks, socialSessions })
  assert.equal(merged.length, 5)
  const counts = m.categoryCounts(merged)
  assert.deepEqual(counts, { all: 5, tweets: 2, decisions: 1, handson: 1, proposals: 1 })

  // Every single entry MUST carry non-empty recommended.label and recommended.why
  for (const entry of merged) {
    assert.ok(entry.recommended && entry.recommended.label.length > 0, `missing label on ${entry.uid}`)
    assert.ok(entry.recommended && entry.recommended.why.length > 0, `missing why on ${entry.uid}`)
  }

  const proposal = merged.find(e => e.session_id === 'prop-1')
  assert.equal(proposal.recommended.id, 'archive')
  assert.equal(proposal.recommended.label, 'Archive')

  const decision = merged.find(e => e.card_id === 'c_123')
  assert.equal(decision.impact, 'Unblocks 3 cards')
  assert.equal(decision.workerSessionId, 'card_sess_c_123')
  assert.equal(decision.peekSessionId, 'card_sess_c_123')
  assert.match(decision.recommended.why, /reversible via backup/)
})

test('signal hygiene: cross-gateway global dedup and clean non-repetitive open ask normalization', async () => {
  const items = m.mergeItems([
    { gateway: 'hermes-hub', profile: 'default', items: [{ session_id: 'dm-1', key: 'x-dm:42', updated_at: 20 }] },
    { gateway: 'local', profile: 'default', items: [{ session_id: 'dm-1', key: 'x-dm:42', updated_at: 20 }] },
    { gateway: 'mac-mini', profile: 'default', items: [{ session_id: 'dm-1', key: 'x-dm:42', updated_at: 20 }] }
  ])
  assert.equal(items.length, 1, 'same item key across 3 gateways must dedupe globally to 1')
  assert.equal(items[0].gateway, 'hermes-hub')

  const social = m.mergeSocialSessions([
    { gateway: 'hermes-hub', profile: 'default', social_sessions: [{ session_id: 'soc-1', updated_at: 20 }] },
    { gateway: 'local', profile: 'default', social_sessions: [{ session_id: 'soc-1', updated_at: 20 }] },
    { gateway: 'mac-mini', profile: 'default', social_sessions: [{ session_id: 'soc-1', updated_at: 20 }] }
  ])
  assert.equal(social.length, 1, 'same social session_id across 3 gateways must dedupe globally to 1')

  const merged = m.buildAttentionItems({
    asks: [
      {
        attention_normalized: true,
        card_id: 't_clean_1',
        gateway: 'hermes-hub',
        category: 'decisions',
        archetype_label: 'Card Hold',
        origin: 'default · t_clean_1',
        title: 'Restore safe hub dashboard promotion blocked by lanes_fleet_sanity 404',
        question: 'Owning-session repo coordination required, decide PR5101 supersession.',
        situation: 'Owning-session repo coordination required, decide PR5101 supersession.',
        tried: 'Verified PR #5107 restored lanes; PR #5101 still needs coordination.',
        choices: [],
        recommendation: {
          id: 'open_nuance',
          choice_id: null,
          label: 'Reply with guidance',
          why: 'Owning-session repo coordination required, decide PR5101 supersession.',
          action: 'open_nuance'
        }
      }
    ]
  })
  assert.equal(merged.length, 1)
  const entry = merged[0]
  assert.equal(entry.recommended.action, 'open_nuance')
  assert.equal(entry.recommended.label, 'Reply with guidance')
  assert.match(entry.tried, /Verified PR #5107 restored lanes/)

  // Clicking Reply with guidance (or pressing Enter) opens inline Discuss instead of submitting card title!
  host.activeConnectionId = () => 'hermes-hub'
  host.state.gateways = { get: () => [{ id: 'hermes-hub', kind: 'ssh' }] }
  const decideBodies = []
  const store = m.createStore({
    rest: async (path, opts) => {
      if (path === '/items') return { items: [], asks: [], asks_ok: true, social_sessions: [] }
      if (path.startsWith('/decide')) { decideBodies.push(opts.body); return { ok: true } }
      return {}
    }
  })
  store.$discussOpen.set({ [entry.uid]: false })
  const openOk = await store.decideAsk(entry, entry.recommended)
  assert.equal(openOk, true)
  assert.equal(decideBodies.length, 0, 'open_nuance must open inline Discuss rather than posting card title as answer')
  assert.equal(store.$discussOpen.get()[entry.uid], true, 'open_nuance opens inline Discuss section')
  assert.equal(store.$nuanceDraft.get(), null, 'no legacy nuance draft box is opened')

  const submitOk = await store.decideAsk(entry, { id: 'answer', action: 'answer', answerText: 'Supersede PR5101 cleanly' })
  assert.equal(submitOk, true)
  assert.equal(decideBodies.length, 1)
  assert.equal(decideBodies[0].choiceId, 'answer')
  assert.equal(decideBodies[0].choiceAction, undefined)
  assert.equal(decideBodies[0].answerText, 'Supersede PR5101 cleanly')

  // Primary social/proposal action must not duplicate as a secondary button in the action bar
  assert.equal(m.mergeItems(null).length, 0)
  const dmEntry = m.buildAttentionItems({
    items: [
      {
        session_id: 'dm-dup-btn',
        gateway: 'hermes-hub',
        type: 'x-dm',
        title: 'X DM from @alice',
        fields: { option_1: 'Reply 1', option_2: 'Reply 2', text: 'Hi' },
        recommended: { id: 'send_1', label: 'Send option 1', why: 'Best fit' },
        actions: [
          { id: 'send_1', label: 'Send option 1', kind: 'prompt' },
          { id: 'send_2', label: 'Send option 2', kind: 'prompt' },
          { id: 'alternatives', label: 'Three new options', kind: 'prompt', keep_in_inbox: true },
          { id: 'done', label: 'Skip', kind: 'resolve' }
        ],
        updated_at: 200
      }
    ]
  })[0]
  store.$items.set([dmEntry.raw])
  const cardTree = render(m.AttentionCardDetail({ store, entry: dmEntry }))
  const send1Btns = all(cardTree, n => n && n.type === 'button' && /Send option 1/.test(text(n)))
  assert.equal(send1Btns.length, 1, 'primary Send option 1 button must appear once, not twice')

  // Progressive refresh(): fast gateway publishes immediately without waiting for slow/hung secondary gateways
  host.activeConnectionId = () => 'fast-gw'
  host.state.gateways = { get: () => [{ id: 'fast-gw', kind: 'ssh' }, { id: 'hung-gw', kind: 'ssh' }] }
  let releaseHung
  const progStore = m.createStore({
    refreshTimeoutMs: 60,
    rest: (path, opts = {}) => {
      if ((path === '/items' || path.startsWith('/items?')) && opts.connectionId === 'hung-gw') {
        return new Promise(r => { releaseHung = r }) // never settles within timeoutMs
      }
      if (path === '/items') {
        return Promise.resolve({
          items: [{ session_id: 'fast-dm', key: 'x-dm:fast', type: 'x-dm', title: 'Fast DM', updated_at: 10 }],
          asks: [{ ask_id: 'ask-fast', title: 'Fast decision', created_at: 20 }],
          asks_ok: true,
          social_sessions: []
        })
      }
      return Promise.resolve({ ok: true })
    }
  })
  const refPromise = progStore.refresh()
  await sleep(15)
  assert.equal(progStore.$attention.get().length, 2, 'fast gateway asks+items appear immediately before slow gateway finishes')
  await refPromise
  assert.equal(progStore.$asksHealthy.get()['fast-gw'], true)
  assert.equal(progStore.$asksHealthy.get()['hung-gw'], false)
  releaseHung?.({ items: [] })
  progStore.dispose()

  // mergeAsks drops malformed empty ask objects lacking identifiers and session_id
  assert.equal(m.mergeAsks([{ gateway: 'hub', profile: 'default', asks: [{}, { ask_id: 'a-valid', title: 'Valid' }] }]).length, 1)

  // Unified Discuss UX: no legacy Reply with Nuance / Riff buttons or boxes render on any card type, 'r' & 'd' focus Discuss, and Edit & Post stays intact
  const nuanceCalls = []
  const nStore = m.createStore({
    rest: (path, opts = {}) => {
      if (path === '/decide') nuanceCalls.push(opts.body)
      return Promise.resolve({ ok: true, items: [], asks: [], asks_ok: true, social_sessions: [] })
    }
  })
  nStore.$asks.set([
    {
      ask_id: 'ask-nuance-override',
      session_id: 'sess-nuance',
      title: 'Pick rollout lane',
      ask_kind: 'decision',
      recommended_choice_id: 'canary',
      choices: [
        { id: 'canary', label: 'Canary 10%', choice_action: 'release', recommended: true },
        { id: 'full', label: 'Full 100%', choice_action: 'release' }
      ]
    },
    {
      ask_id: 'ask-handson-clean',
      session_id: 'sess-handson',
      title: 'Add secret token',
      ask_kind: 'physical_step',
      command: 'echo ok'
    }
  ])
  nStore.$items.set([
    {
      session_id: 'tw-edit-kept',
      key: 'tw-edit-kept',
      type: 'x-post',
      title: 'Single tweet draft',
      fields: { text: 'Ship inline discuss' },
      actions: [
        { id: 'approve', label: 'Post', kind: 'resolve', style: 'primary' },
        { id: 'edit', label: 'Edit', kind: 'resolve', input: { field: 'text', multiline: true, max: 280 } }
      ],
      updated_at: 210
    },
    {
      session_id: 'prop-clean',
      key: 'prop-clean',
      type: 'proposal',
      title: 'Cleanup proposal',
      body: 'Remove redundant boxes',
      updated_at: 205
    }
  ])
  nStore.$socialSessions.set([
    { session_id: 'soc-clean', title: 'Active PR draft thread', updated_at: 200 }
  ])
  for (const cardEntry of nStore.$attention.get()) {
    const tree = render(m.AttentionCardDetail({ store: nStore, entry: cardEntry }))
    assert.equal(
      all(tree, n => n?.props && ['reply-nuance', 'riff-tweet', 'riff-proposal', 'submit-nuance', 'submit-riff', 'submit-proposal-riff'].includes(n.props['data-action'])).length,
      0,
      `no legacy nuance/riff buttons on ${cardEntry.category} (${cardEntry.kind})`
    )
    assert.equal(
      all(tree, n => n?.props && ['attention-nuance-box', 'attention-riff-box'].includes(n.props['data-slot'])).length,
      0,
      `no legacy nuance/riff boxes on ${cardEntry.category} (${cardEntry.kind})`
    )
    assert.equal(
      all(tree, n => n?.props?.['data-slot'] === 'attention-discuss').length,
      1,
      `inline Discuss section renders on ${cardEntry.category} (${cardEntry.kind})`
    )
  }

  // Edit & Post (e) remains available on inbox tweet cards
  const twKeep = nStore.$attention.get().find(e => e.session_id === 'tw-edit-kept')
  const twTree = render(m.AttentionCardDetail({ store: nStore, entry: twKeep }))
  const editBtn = all(twTree, n => n?.type === 'button' && n.props?.['data-action'] === 'edit-tweet')[0]
  assert.ok(editBtn, 'Edit & Post (e) button remains rendered on inbox tweet card')
  editBtn.props.onClick()
  assert.equal(nStore.$nuanceDraft.get()?.mode, 'edit')
  const twTreeEditing = render(m.AttentionCardDetail({ store: nStore, entry: twKeep }))
  assert.equal(all(twTreeEditing, n => n?.props?.['data-slot'] === 'attention-tweet-editor').length, 1, 'inline tweet editor renders for Edit & Post')
  nStore.$nuanceDraft.set(null)

  // Both 'r' and 'd' shortcuts (and Enter on social_session) open & focus the active card's Discuss input
  const focusCalls = []
  const fakeInput = { focus: () => focusCalls.push('focused') }
  const fakePageEl = { querySelector: sel => (sel.includes('attention-discuss-input') ? fakeInput : null) }
  const pageTree = render(m.AttentionInboxPage({ store: nStore }))
  const activeAsk = nStore.$attention.get()[0]
  nStore.$discussOpen.set({ [activeAsk.uid]: false })
  let preventedR = false
  pageTree.props.onKeyDown({
    key: 'r',
    target: { tagName: 'DIV' },
    currentTarget: fakePageEl,
    preventDefault: () => { preventedR = true }
  })
  assert.equal(preventedR, true)
  assert.equal(nStore.$discussOpen.get()[activeAsk.uid], true, "'r' shortcut expands collapsed Discuss section")
  assert.ok(focusCalls.length >= 1, "'r' shortcut focuses Discuss textarea")

  const socCard = nStore.$attention.get().find(e => e.kind === 'social_session')
  nStore.$selectedUid.set(socCard.uid)
  nStore.$discussOpen.set({ [socCard.uid]: false })
  const pageTreeSoc = render(m.AttentionInboxPage({ store: nStore }))
  const prevFocusCount = focusCalls.length
  pageTreeSoc.props.onKeyDown({
    key: 'Enter',
    target: { tagName: 'DIV' },
    currentTarget: fakePageEl,
    preventDefault: () => {}
  })
  assert.equal(nStore.$discussOpen.get()[socCard.uid], true, 'Enter on social_session opens inline Discuss')
  assert.ok(focusCalls.length > prevFocusCount, 'Enter on social_session focuses Discuss textarea')

  // Programmatic isNuance answerText on decideAsk still never inherits recommended choice_id or release action
  const choiceAsk = nStore.$attention.get().find(e => e.ask_id === 'ask-nuance-override')
  await nStore.decideAsk(choiceAsk, { id: 'answer', action: 'answer', isNuance: true, answerText: 'Use canary at 5% only' })
  assert.equal(nuanceCalls.length, 1)
  assert.equal(nuanceCalls[0].choice_id, 'answer')
  assert.equal(nuanceCalls[0].choice_action, undefined)
  assert.equal(nuanceCalls[0].answer_text, 'Use canary at 5% only')
  nStore.dispose()

  store.dispose()
})

test('user-step instructions render prominently as numbered steps or actionable question', () => {
  const s = m.createStore({ rest: () => Promise.resolve({ ok: true, items: [], asks: [], asks_ok: true, social_sessions: [] }) })
  s.$asks.set([
    {
      ask_id: 'ask-steps-array',
      card_id: 'c_steps_arr',
      session_id: 'sess-steps-1',
      ask_kind: 'physical_step',
      title: 'Unlock login Keychain on mini',
      situation: 'Keychain is locked.',
      context: {
        steps: [
          'Open Screen Sharing to my-mac.example.local.',
          'Select "login" in Keychain Access and click Unlock.',
          'Enter your Mac password in the macOS dialog and click Done here.'
        ]
      }
    },
    {
      attention_normalized: true,
      ask_id: 'ask-steps-question-fallback',
      card_id: 'c_steps_q',
      session_id: 'sess-steps-2',
      category: 'handson',
      archetype_label: 'Hands-On Step',
      title: 'Record Ring probe phrases',
      situation: 'PR #1418 landed; 0/3 holds verified.',
      step_instructions: '1. Hold the Ring button and say "Probe blue notebook".\\n2. Repeat for the other two phrases.\\n3. Click Done and reply with approximate times.',
      step_list: [
        'Hold the Ring button and say "Probe blue notebook".',
        'Repeat for the other two phrases.',
        'Click Done and reply with approximate times.'
      ]
    },
    {
      ask_id: 'ask-decision-action-question',
      card_id: 'c_dec_q',
      session_id: 'sess-steps-3',
      ask_kind: 'decision',
      title: 'Wedding album verification',
      situation: 'PR #1341 is installed; no matching request seen yet.',
      question: 'Open Baby Bear on your iPhone, ask for both wedding album share links, then click Request sent.',
      choices: [
        { id: 'sent', label: 'Request sent', choice_action: 'release', recommended: true },
        { id: 'later', label: 'Not sent yet', choice_action: 'keep_parked' }
      ]
    },
    {
      ask_id: 'ask-empty-steps-fallthrough',
      card_id: 'c_steps_empty',
      session_id: 'sess-steps-4',
      ask_kind: 'physical_step',
      title: 'Reconnect USB hub on desk',
      situation: 'Device disconnected after sleep.',
      steps: [],
      context: {
        steps: [
          'Unplug the USB-C cable from the hub.',
          'Plug it back in and wait for the green LED.'
        ]
      }
    },
    {
      attention_normalized: true,
      ask_id: 'ask-decision-numbered-question',
      card_id: 'c_dec_num',
      session_id: 'sess-steps-5',
      category: 'decisions',
      title: 'Confirm staging smoke test',
      situation: 'Build #402 is live on staging.example.local.',
      action_question: '1. Open staging.example.local in Safari.\\n2. Trigger one checkout flow.\\n3. Click Verified to promote to production.',
      step_list: [
        'Open staging.example.local in Safari.',
        'Trigger one checkout flow.',
        'Click Verified to promote to production.'
      ],
      choices: [
        { id: 'verified', label: 'Verified', action: 'release', recommended: true },
        { id: 'hold', label: 'Hold', action: 'keep_parked' }
      ]
    },
    {
      ask_id: 'ask-decision-dup-situation',
      card_id: 'c_dec_dup_sit',
      session_id: 'sess-steps-6',
      ask_kind: 'decision',
      title: 'Merge release PR #912',
      situation: 'Approve release PR #912 to deploy to staging?',
      question: 'Approve release PR #912 to deploy to staging?',
      choices: [
        { id: 'approve', label: 'Approve', choice_action: 'release', recommended: true }
      ]
    },
    {
      ask_id: 'ask-decision-dup-title',
      card_id: 'c_dec_dup_title',
      session_id: 'sess-steps-7',
      ask_kind: 'decision',
      title: 'Rotate staging API token now?',
      situation: 'Current staging token expires in 2 days.',
      question: 'Rotate staging API token now?',
      choices: [
        { id: 'rotate', label: 'Rotate now', choice_action: 'release', recommended: true }
      ]
    }
  ])

  const entries = s.$attention.get()

  // 1. Structured context.steps renders as an <ol>
  const e1 = entries.find(e => e.ask_id === 'ask-steps-array')
  assert.equal(e1.stepList.length, 3)
  const t1 = render(m.AttentionCardDetail({ store: s, entry: e1 }))
  const ol1 = all(t1, n => n.type === 'ol' && n.props?.['data-slot'] === 'attention-user-steps-list')[0]
  assert.ok(ol1, 'structured context.steps renders as numbered <ol>')
  assert.equal(all(ol1, n => n.type === 'li').length, 3)

  // 2. physical_step with numbered ask.question (no context.instructions) falls back & parses into <ol>
  const e2 = entries.find(e => e.ask_id === 'ask-steps-question-fallback')
  assert.equal(e2.stepList.length, 3)
  const t2 = render(m.AttentionCardDetail({ store: s, entry: e2 }))
  const ol2 = all(t2, n => n.type === 'ol' && n.props?.['data-slot'] === 'attention-user-steps-list')[0]
  assert.ok(ol2, 'numbered physical_step ask.question parses into <ol>')
  assert.equal(all(ol2, n => n.type === 'li').length, 3)

  // 3. decision ask with distinct actionable question surfaces it in attention-user-steps
  const e3 = entries.find(e => e.ask_id === 'ask-decision-action-question')
  assert.ok(e3.actionQuestion.includes('Open Baby Bear on your iPhone'))
  const t3 = render(m.AttentionCardDetail({ store: s, entry: e3 }))
  const stepsText3 = all(t3, n => n.props?.['data-slot'] === 'attention-user-steps-text')[0]
  assert.ok(stepsText3, 'decision ask with distinct actionable question renders attention-user-steps')
  assert.ok(String(stepsText3.props?.children || '').includes('Open Baby Bear on your iPhone'))

  // 4. Empty ask.steps: [] falls through to populated ask.context.steps
  const e4 = entries.find(e => e.ask_id === 'ask-empty-steps-fallthrough')
  assert.deepEqual(e4.stepList, [
    'Unplug the USB-C cable from the hub.',
    'Plug it back in and wait for the green LED.'
  ])
  const t4 = render(m.AttentionCardDetail({ store: s, entry: e4 }))
  const ol4 = all(t4, n => n.type === 'ol' && n.props?.['data-slot'] === 'attention-user-steps-list')[0]
  assert.ok(ol4, 'empty ask.steps falls through to context.steps <ol>')
  assert.equal(all(ol4, n => n.type === 'li').length, 2)

  // 5. Multi-line numbered decision ask.question parses into <ol>
  const e5 = entries.find(e => e.ask_id === 'ask-decision-numbered-question')
  assert.equal(e5.stepList.length, 3)
  const t5 = render(m.AttentionCardDetail({ store: s, entry: e5 }))
  const ol5 = all(t5, n => n.type === 'ol' && n.props?.['data-slot'] === 'attention-user-steps-list')[0]
  assert.ok(ol5, 'multi-line numbered decision ask.question renders as <ol>')
  assert.equal(all(ol5, n => n.type === 'li').length, 3)

  // 6. Negative: decision ask whose question duplicates situation or title does NOT render attention-user-steps
  const e6 = entries.find(e => e.ask_id === 'ask-decision-dup-situation')
  assert.equal(e6.actionQuestion, '')
  assert.equal(e6.stepList.length, 0)
  const t6 = render(m.AttentionCardDetail({ store: s, entry: e6 }))
  assert.equal(
    all(t6, n => n.props?.['data-slot'] === 'attention-user-steps').length,
    0,
    'decision ask duplicating situation does not render attention-user-steps'
  )

  const e7 = entries.find(e => e.ask_id === 'ask-decision-dup-title')
  assert.equal(e7.actionQuestion, '')
  assert.equal(e7.stepList.length, 0)
  const t7 = render(m.AttentionCardDetail({ store: s, entry: e7 }))
  assert.equal(
    all(t7, n => n.props?.['data-slot'] === 'attention-user-steps').length,
    0,
    'decision ask duplicating title does not render attention-user-steps'
  )

  s.dispose()
})

test('server-normalized extension rationale & circuit-breaker cards: embeds Why extend vs alternatives + What’s different inside the recommended option card and warns when unspecified', () => {
  const s = m.createStore({ rest: () => Promise.resolve({ ok: true, items: [], asks: [], asks_ok: true, social_sessions: [] }) })
  s.$asks.set([
    // 1. Server-normalized circuit-breaker ask recommending Release with guidance
    {
      attention_normalized: true,
      ask_id: 'ask_286ea824e4fd4533',
      card_id: 't_2dfefe2b45614180',
      session_id: '20261203_085040_edec6c',
      category: 'decisions',
      archetype_label: 'Decision',
      origin: 'default · t_2dfefe2b45614180',
      title: 'CP-1 recovery implementation: reviewed explicit old-generation adapter and pre-mutation startup gate',
      action_question: '',
      situation:
        'Latest note: FINAL independent REQUEST_CHANGES for EXACT PR51 f440f65f/base b60b49eb.\n' +
        'Last run: Resume after independent exact-head review t_2196dfd22f264b73',
      tried: 'Runs 6/10 — recent: worker-a2 blocked (11m), worker-a4 blocked (27m), vetter-hub auto_resolved (39s)',
      recommendation: {
        id: 'release',
        choice_id: 'release',
        action: 'release',
        label: 'Release with guidance',
        why: 'No change since the last run was recorded — steer with guidance rather than restarting against the same state.'
      },
      is_extension_recommended: false,
      choices: [
        { id: 'retry', choice_id: 'retry', label: 'Approve & extend caps (retry)', consequence: 'Raises card caps and immediately queues a new worker run.', action: 'retry', recommended: false },
        { id: 'release', choice_id: 'release', label: 'Release with guidance', consequence: 'Unblocks the card so you can steer scope or add guidance first.', reason: 'Safest default while reviewing PR51.', action: 'release', recommended: true },
        { id: 'archive', choice_id: 'archive', label: 'Archive', consequence: 'Stops work and archives this card without running again.', action: 'archive', recommended: false }
      ]
    },
    // 2. Properly justified extension ask with what_changes + why_extend_over_alternatives
    {
      attention_normalized: true,
      ask_id: 'ask_justified_ext',
      card_id: 't_ext_ok',
      session_id: 'sess-ext-ok',
      category: 'decisions',
      archetype_label: 'Decision',
      origin: 'default · t_ext_ok',
      title: 'SQLite→Aurora B1: cron/executions.db',
      situation: 'PR #5134 has green CI and 1 remaining P2 review note on f440f65f.',
      tried: '10/10 runs ($2.10) landed CP PR #86 and resolved all P1 findings.',
      recommendation: {
        id: 'retry',
        choice_id: 'retry',
        action: 'retry',
        label: 'Approve & extend caps (retry)',
        why: 'Extending max_runs 10 → 20 finishes PR #5134 in one pass on its verified worktree rather than re-cloning on a new card or stranding CP PR #86.'
      },
      is_extension_recommended: true,
      what_changes: 'Next run addresses the single remaining P2 alias-precedence note from review t_9670d380.',
      why_extend_over_alternatives: 'Extending max_runs 10 → 20 finishes PR #5134 in one pass on its verified worktree rather than re-cloning on a new card or stranding CP PR #86.',
      choices: [
        { id: 'retry', choice_id: 'retry', label: 'Approve & extend caps (retry)', consequence: 'Raises card caps and immediately queues a new worker run.', action: 'retry', recommended: true },
        { id: 'release', choice_id: 'release', label: 'Release with guidance', consequence: 'Unblocks the card so you can steer scope or add guidance first.', action: 'release', recommended: false },
        { id: 'archive', choice_id: 'archive', label: 'Archive', consequence: 'Stops work and archives this card without running again.', action: 'archive', recommended: false }
      ]
    },
    // 3. Forced retry WITHOUT what_changes -> warns user inside recommended choice card
    {
      attention_normalized: true,
      ask_id: 'ask_legacy_forced_ext',
      card_id: 't_ext_legacy',
      session_id: 'sess-ext-legacy',
      category: 'decisions',
      archetype_label: 'Decision',
      origin: 'default · t_ext_legacy',
      title: 'Legacy forced retry card',
      situation: 'Worker hit max_runs 6/6.',
      tried: '6 runs failed.',
      recommendation: {
        id: 'retry',
        choice_id: 'retry',
        action: 'retry',
        label: 'Approve & extend caps (retry)',
        why: 'No explanation was provided for why extending beats releasing with guidance or archiving.'
      },
      is_extension_recommended: true,
      what_changes: '',
      choices: [
        { id: 'retry', choice_id: 'retry', label: 'Approve & extend caps (retry)', consequence: 'Raises card caps and immediately queues a new worker run.', action: 'retry', recommended: true },
        { id: 'archive', choice_id: 'archive', label: 'Archive', consequence: 'Stops work and archives this card without running again.', action: 'archive', recommended: false }
      ]
    }
  ])

  const entries = s.$attention.get()
  const e1 = entries.find(e => e.ask_id === 'ask_286ea824e4fd4533')
  assert.equal(e1.recommended.choice_id, 'release')
  const t1 = render(m.AttentionCardDetail({ store: s, entry: e1 }))
  assert.equal(slot(t1, 'attention-user-steps').length, 0)
  const recChoice1 = all(t1, n => n.props?.['data-slot'] === 'attention-ask-choice' && n.props?.['data-recommended'] === 'true')[0]
  assert.ok(recChoice1)
  assert.match(text(recChoice1), /Why: Safest default while reviewing PR51\./, 'preserves distinct choice.reason')
  assert.match(text(recChoice1), /Why: No change since the last run was recorded/, 'also preserves distinct overall recommended.why')

  // Verify #2 (justified extension ask embeds rationale & what_changes inside the recommended option card)
  const e2 = entries.find(e => e.ask_id === 'ask_justified_ext')
  assert.equal(e2.recommended.choice_id, 'retry')
  assert.equal(e2.isExtensionRecommended, true)
  const t2 = render(m.AttentionCardDetail({ store: s, entry: e2 }))
  assert.equal(slot(t2, 'attention-recommended').length, 0, 'multi-choice extension ask omits duplicate top attention-recommended box')
  const recChoice2 = all(t2, n => n.props?.['data-slot'] === 'attention-ask-choice' && n.props?.['data-recommended'] === 'true')[0]
  assert.ok(recChoice2)
  const recText2 = text(recChoice2)
  assert.match(recText2, /Why extend vs alternatives: Extending max_runs 10 → 20/)
  assert.match(recText2, /What’s different this time: Next run addresses the single remaining P2/)

  // Verify #3 (forced retry without what_changes surfaces explicit warning)
  const e3 = entries.find(e => e.ask_id === 'ask_legacy_forced_ext')
  const t3 = render(m.AttentionCardDetail({ store: s, entry: e3 }))
  const whatNode3 = slot(t3, 'attention-what-changes')[0]
  assert.ok(whatNode3, 'warning slot rendered when extension lacks whatChanges')
  assert.match(text(whatNode3), /What’s different this time: Not specified/)

  s.dispose()
})

test('server-normalized asks (attention_normalized: true) and hermes-inbox-refresh cross-plugin event', async () => {
  const [entry] = m.buildAttentionItems({
    asks: [
      {
        attention_normalized: true,
        ask_id: 'ask-srv-1',
        card_id: 'c_srv_1',
        session_id: 'sess-srv-1',
        gateway: 'local',
        category: 'handson',
        archetype_label: 'Auth / Credential',
        origin: 'acme-api · c_srv_1',
        impact: 'Unblocks 2 cards',
        unblocks_count: 2,
        title: 'Re-authenticate Acme CLI',
        question: 'Run acme auth login.',
        choices: [],
        recommendation: {
          id: 'release',
          choice_id: null,
          action: 'release',
          label: 'Mark step done & unblock',
          why: 'Re-auth restores CLI token.'
        },
        command: 'acme auth login',
        step_instructions: '1. Run acme auth login\n2. Click Done',
        step_list: ['Run acme auth login', 'Click Done'],
        action_question: '',
        situation: 'Token expired.',
        tried: 'Verified 401 from API.',
        if_skipped: 'Card remains parked waiting on your input.',
        created_at: 500
      }
    ]
  })
  assert.equal(entry.category, 'handson')
  assert.equal(entry.archetypeLabel, 'Auth / Credential')
  assert.equal(entry.origin, 'acme-api · c_srv_1')
  assert.equal(entry.unblocksCount, 2)
  assert.equal(entry.command, 'acme auth login')
  assert.deepEqual(entry.stepList, ['Run acme auth login', 'Click Done'])
  assert.equal(entry.recommended.action, 'release')
  assert.equal(entry.recommended.why, 'Re-auth restores CLI token.')

  const listeners = new Map()
  const disposers = []
  let refreshes = 0
  const prevWin = globalThis.window
  globalThis.window = {
    addEventListener: (ev, fn) => listeners.set(ev, fn),
    removeEventListener: ev => listeners.delete(ev)
  }
  try {
    host.activeConnectionId = () => 'local'
    host.state.gateways = { get: () => [{ id: 'local', kind: 'local' }] }
    host.state.focusedStoredSessionId = { get: () => null, listen: () => () => {} }
    m.default.register({
      storage: { get: (_k, f) => f, set() {} },
      rest: async path => {
        if (path === '/items') refreshes++
        return { items: [], asks: [], asks_ok: true, social_sessions: [] }
      },
      setInterval() {},
      register() {},
      onDispose: fn => disposers.push(fn)
    })
    await sleep(10)
    const before = refreshes
    const refreshHandler = listeners.get(m.INBOX_REFRESH_EVENT)
    assert.equal(typeof refreshHandler, 'function')
    refreshHandler({ __alreadyRefreshed: true })
    await sleep(10)
    assert.equal(refreshes, before, '__alreadyRefreshed skips duplicate refresh')
    refreshHandler({})
    await sleep(10)
    assert.equal(refreshes, before + 1, 'standalone hermes-inbox-refresh triggers store.refresh()')
  } finally {
    disposers.forEach(fn => fn())
    globalThis.window = prevWin
  }
})
