// node --test: Unified Attention Inbox (merging, dedup, recommendations, Split/Stream UI, inline decide/riff/undo/peek, Calm Sidebar).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { register } from 'node:module'

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,' + encodeURIComponent(
    'export const host = globalThis.__host = { state: {} };' +
    'export const atom = v => { let x = v; const ls = new Set(); return { get: () => x, set: n => { x = n; for (const fn of [...ls]) fn(n) }, listen: fn => { ls.add(fn); return () => ls.delete(fn) } } };' +
    'export const COMPOSER_AREAS = { top: "composer.top" }; export const SIDEBAR_SECTIONS_AREA = "sidebar.sections";' +
    'export const ROUTES_AREA = "routes";' +
    'export const PALETTE_AREA = "palette"; export const KEYBINDS_AREA = "keybinds";' +
    'export const TRANSCRIPT_DIRECTIVE_AREA = "transcript.directives";' +
    'export const SidebarSection = props => ({ type: "SidebarSection", props });' +
    'export const SidebarSectionRow = props => ({ type: "SidebarSectionRow", props });' +
    'export const useValue = a => a.get();'), shortCircuit: true }
  if (spec === 'react' || spec === 'react/jsx-runtime') return { url: 'data:text/javascript,export const useState=v=>[v,()=>{}];export const useEffect=fn=>{globalThis.__onUseEffect?.(fn)};export const jsx=(type,props,key)=>({type,props,key});export const jsxs=(type,props,key)=>({type,props,key})', shortCircuit: true }
  return next(spec, ctx)
}`))

const m = await import('../plugin.js')
const host = globalThis.__host
const sleep = ms => new Promise(r => setTimeout(r, ms))

function render(node) {
  if (node == null || node === false || typeof node === 'string' || typeof node === 'number') return node
  if (Array.isArray(node)) return node.map(render)
  if (typeof node.type === 'function') return render(node.type(node.props || {}))
  const kids = node.props && node.props.children
  return { type: node.type, props: { ...node.props, children: Array.isArray(kids) ? kids.map(render) : render(kids) } }
}

function all(tree, pred, out = []) {
  if (tree == null || typeof tree !== 'object') return out
  if (Array.isArray(tree)) { for (const t of tree) all(t, pred, out); return out }
  if (pred(tree)) out.push(tree)
  all(tree.props && tree.props.children, pred, out)
  return out
}

function text(tree) {
  if (tree == null || tree === false) return ''
  if (typeof tree === 'string' || typeof tree === 'number') return String(tree)
  if (Array.isArray(tree)) return tree.map(text).join('')
  return text(tree.props && tree.props.children)
}

const slot = (tree, s) => all(tree, n => n.props && n.props['data-slot'] === s)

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

test('syncInboxSelectionStyle mounts and cleanly removes stylesheet including project_inbox row hiding', () => {
  const children = []
  globalThis.document = {
    createElement: tag => ({
      tagName: tag,
      attrs: {},
      dataset: {},
      textContent: '',
      setAttribute(k, v) { this.attrs[k] = v },
      getAttribute(k) { return this.attrs[k] },
      remove() {
        const i = children.indexOf(this)
        if (i >= 0) children.splice(i, 1)
      }
    }),
    head: {
      children,
      appendChild(el) { children.push(el) },
      querySelector(sel) {
        return sel.includes(m.INBOX_STYLE_ATTR) ? children.find(c => c.attrs[m.INBOX_STYLE_ATTR] === 'true') || null : null
      }
    }
  }
  try {
    const el = m.syncInboxSelectionStyle(true)
    assert.ok(el)
    assert.equal(children.length, 1)
    assert.match(el.textContent, /\[data-sidebar-session-id="needs_you_inbox"\]/)
    assert.match(el.textContent, /\[data-sidebar-session-id\^="project_inbox_"\]/)
    assert.equal(el.textContent.includes('needs-you-toggle-pill'), false, 'no orphaned needs-you-toggle-pill CSS')
    m.syncInboxSelectionStyle(false)
    assert.equal(children.length, 0)
  } finally {
    delete globalThis.document
  }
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

test('Horizontal Mail Top-Drawer layout: keeps left sidebar open, calm Titlebar pills, single-stage /attention, Seam #2 openWorkingSession, ProjectInboxRowMarker, and Loop Provenance', async () => {
  const prevWin = globalThis.window
  const prevDoc = globalThis.document
  const prevFocus = host.state.focusedStoredSessionId
  const prevPaneVis = host.paneVisibility
  const prevRevealPane = host.revealPane
  const prevUndismissPane = host.undismissPane
  const prevNavigate = host.navigate
  const prevViewport = host.state.viewport
  const prevOpenSession = host.openSession

  const sessionsVisAtom = { _v: true, get() { return this._v }, set(v) { this._v = v } }
  const drawerVisAtom = { _v: true, get() { return this._v }, set(v) { this._v = v } }
  const navCalls = []
  const revealCalls = []
  const undismissCalls = []
  const runActionCalls = []
  const openedSessions = []
  const desktopApiCalls = []
  const listeners = new Map()
  const registrations = []
  const disposers = []

  const fakeWin = {
    location: { hash: '#/', search: '' },
    hermesDesktop: {
      api: async req => {
        desktopApiCalls.push(req)
        if (req.path === '/api/plugins/session-panel/open-working-session') {
          return { ok: true, worker_session_id: `card_sess_${req.body.card_id}` }
        }
        return { ok: true }
      }
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, [])
      listeners.get(type).push(fn)
    },
    removeEventListener(type, fn) {
      const arr = listeners.get(type)
      if (!arr) return
      const i = arr.indexOf(fn)
      if (i >= 0) arr.splice(i, 1)
    }
  }
  const emitHash = newHash => {
    fakeWin.location.hash = newHash
    for (const fn of [...(listeners.get('hashchange') || [])]) fn()
  }

  try {
    globalThis.window = fakeWin
    globalThis.document = { hidden: false, documentElement: { dataset: {} } }
    host.state.focusedStoredSessionId = { get: () => null, listen: () => () => {} }
    host.state.viewport = { get: () => ({ width: 1440, height: 900, narrow: false }) }
    host.paneVisibility = id => (
      id === 'sessions' ? sessionsVisAtom : id === m.NEEDS_YOU_DRAWER_PANE_ID ? drawerVisAtom : null
    )
    host.revealPane = id => {
      revealCalls.push(id)
      if (id === 'sessions') sessionsVisAtom.set(true)
      if (id === m.NEEDS_YOU_DRAWER_PANE_ID) drawerVisAtom.set(true)
    }
    host.undismissPane = id => {
      undismissCalls.push(id)
      if (id === m.NEEDS_YOU_DRAWER_PANE_ID) drawerVisAtom.set(true)
    }
    host.navigate = p => {
      navCalls.push(p)
      emitHash(`#${p}`)
    }
    host.openSession = async sid => {
      openedSessions.push(sid)
      emitHash(`#/${sid}`)
    }

    const ctx = {
      storage: { get: (_k, f) => f, set() {} },
      rest: async path => {
        if (path === '/loops') {
          return {
            available: true,
            cp_available: true,
            loops: [{ lane: 'babybear', repo_name: 'babybear', settled: 41, total: 100, pct: 41, running: 12, max_concurrent_runs: 16 }],
            unconfigured_repos: []
          }
        }
        return {
          items: [],
          asks: [
            {
              ask_id: 'ask-nav-1',
              card_id: 'c_nav_1',
              session_id: 'project_inbox_babybear',
              lane: 'babybear',
              waterfall_tier: 'T2',
              fanout: 7,
              spec_sections: [{ heading: 'Goal', text: 'Unblock GPU lane' }],
              ask_kind: 'decision',
              title: 'Deploy canary?',
              choices: [{ id: 'ship', label: 'Ship', recommended: true }]
            },
            {
              ask_id: 'ask-nav-2',
              card_id: 'c_nav_2',
              session_id: 'sess-worker-2',
              ask_kind: 'decision',
              title: 'Approve migration?',
              choices: [{ id: 'yes', label: 'Approve', recommended: true }]
            }
          ],
          asks_ok: true,
          social_sessions: []
        }
      },
      setInterval() {},
      register: r => registrations.push(r),
      onDispose: fn => disposers.push(fn),
      addEventListener: (target, type, fn) => {
        target.addEventListener(type, fn)
        disposers.push(() => target.removeEventListener(type, fn))
      },
      runAction: id => {
        runActionCalls.push(id)
        return { ok: true }
      }
    }

    // 1. Cold boot navigates '#/' -> '/attention' while keeping left Sessions sidebar OPEN (never calls view.toggleSidebar)
    m.default.register(ctx)
    await sleep(10)
    const store = fakeWin.__inbox.store
    await store.refresh()
    await store.fetchLoops()
    assert.deepEqual(navCalls, ['/attention'])
    assert.equal(sessionsVisAtom.get(), true, 'left Sessions sidebar stays open on cold boot')
    assert.equal(runActionCalls.includes('view.toggleSidebar'), false, 'never auto-collapses left sidebar')

    // Registrations: horizontal top drawer auto-expanded when items arrived, /loops single-segment route, sessionRow.trailing marker
    const drawerReg = registrations.find(r => r.id === 'needs-you-drawer' && r.area === 'panes')
    assert.ok(drawerReg, 'registers inbox:needs-you-drawer in panes area once items arrive')
    assert.deepEqual(drawerReg.data.dock, { pane: 'workspace', pos: 'top' }, 'omits enforce: true so enforceDockedPanes never decays workspace vertical split weight')
    assert.equal(drawerReg.data.height, '178px')
    assert.equal(drawerReg.data.headerVeto, true, 'suppresses duplicate pane tab strip on Needs You right-pane section')
    assert.equal(drawerReg.data.collapsible, true)
    assert.equal(drawerReg.data.hideOnly, true)

    const loopsRouteReg = registrations.find(r => r.id === 'loops-page' && r.area === 'routes')
    assert.ok(loopsRouteReg && loopsRouteReg.data.path === '/loops', 'registers exact single-segment /loops route')

    assert.equal(
      registrations.some(r => r.area === 'sessionRow.trailing'),
      false,
      'no per-row sessionRow.trailing React component needed; CSS hides synthetic rows via data-sidebar-session-id'
    )
    assert.ok(m.INBOX_SELECTION_CSS.includes('data-sidebar-session-id="needs_you_inbox"'), 'hides needs_you_inbox via core data-sidebar-session-id attribute')
    assert.ok(m.INBOX_SELECTION_CSS.includes('data-sidebar-session-id$=":needs_you_inbox"'), 'hides gateway-scoped needs_you_inbox')
    assert.ok(m.INBOX_SELECTION_CSS.includes('data-sidebar-session-id^="project_inbox_"'), 'hides project_inbox_* rows')
    assert.ok(m.INBOX_SELECTION_CSS.includes('data-session-pin-drop'), 'collapses PINNED drop group when only synthetic rows are pinned')

    // 2. Calm Titlebar omits top-left Needs You button completely and renders ONLY Loops pill [12↻]
    const navTabReg = registrations.find(r => r.id === 'nav-tabs' && r.area === 'titleBar.center')
    assert.ok(navTabReg)
    const barTree = render(navTabReg.render())
    assert.equal(slot(barTree, 'inbox-nav-tab').length, 0, 'legacy 3-tab switcher removed')
    assert.equal(slot(barTree, 'inbox-nav-new').length, 0, 'duplicate + button removed')
    assert.equal(slot(barTree, 'layout-mode-switcher').length, 0, '1|2 layout switcher removed')
    assert.equal(slot(barTree, 'needs-you-toggle-pill').length, 0, 'top-left Needs You pill removed')
    const loopsPill = slot(barTree, 'loops-nav-pill')[0]
    assert.ok(loopsPill, 'renders Loops pill')
    assert.equal(text(slot(barTree, 'loops-nav-badge')[0]), '12↻')

    // 2b. Left sidebar Lanes section (`sidebar.sections`): fixed-column table (`lane | run | max | asks | tok/m`); row click -> lane detail; header click -> global /loops
    const lanesReg = registrations.find(r => r.id === 'lanes-section' && r.area === 'sidebar.sections')
    assert.ok(lanesReg, 'registers LanesSidebarSection in sidebar.sections')
    const lanesTree = render(lanesReg.render())
    assert.equal(slot(lanesTree, 'sidebar-lanes-section').length, 1)
    assert.match(text(slot(lanesTree, 'lanes-header-running')[0]), /^12(?:\/\d+)?↻$/)
    assert.equal(slot(lanesTree, 'lanes-header-blocked').length, 0, 'header omits blocked count')
    assert.equal(text(slot(lanesTree, 'lanes-header-needs-you')[0]), '1 ask')
    const colHdrs = slot(lanesTree, 'lanes-column-headers')[0]
    assert.ok(colHdrs, 'renders fixed-column header strip')
    assert.equal(colHdrs.props.style.gridTemplateColumns, m.LANES_GRID_COLS)
    assert.equal(text(colHdrs), 'lanerunmaxtotaskstok/m')
    const laneRows = slot(lanesTree, 'lane-table-row')
    assert.equal(laneRows.length, 1)
    assert.equal(laneRows[0].props.style.gridTemplateColumns, m.LANES_GRID_COLS, 'rows share exact gridTemplateColumns with header strip')
    assert.match(text(slot(laneRows[0], 'lane-col-name')[0]), /babybear/)
    assert.equal(slot(laneRows[0], 'lane-row-needs-you').length, 0, 'row omits duplicate inline ask badge')
    assert.equal(text(slot(laneRows[0], 'lane-col-run')[0]), '12')
    assert.equal(slot(laneRows[0], 'lane-col-total').length, 1)
    assert.equal(text(slot(laneRows[0], 'lane-col-asks')[0]), '1')
    laneRows[0].props.onClick()
    assert.equal(fakeWin.location.hash, '#/', '3-column lane click opens/focuses chat in middle column instead of hijacking middle pane to #/loops')
    assert.equal(store.$loopsMode.get(), 'detail')
    assert.equal(store.$laneDeckMode.get(), 'detail')
    assert.equal(store.$selectedLoopLane.get(), 'babybear')
    const laneDeckReg = [...registrations].reverse().find(r => r.id === 'lane-deck' && r.area === 'panes')
    assert.ok(laneDeckReg, 'registers right-docked inbox:lane-deck in panes area')
    assert.equal(laneDeckReg.data.placement, 'main')
    assert.deepEqual(laneDeckReg.data.dock, { pane: 'workspace', pos: 'right' })
    slot(lanesTree, 'lanes-section-header')[0].props.onClick()
    assert.equal(store.$loopsMode.get(), 'portfolio')
    assert.equal(store.$laneDeckMode.get(), 'portfolio')
    let stoppedProp = false
    slot(lanesTree, 'lanes-header-needs-you')[0].props.onClick({ stopPropagation() { stoppedProp = true } })
    assert.equal(stoppedProp, true, 'clicking N asks pill in LANES header stops propagation')
    assert.equal(fakeWin.location.hash, '#/attention', 'clicking N asks pill opens Attention Inbox directly')
    store.syncRouteState()

    // 3. HorizontalMailDrawer renders section title + rows, hides 0-count filter pills, single Hide button, j/k nav, and row click -> /attention
    const drawerTree = render(drawerReg.render())
    const drawerTitleBtn = all(drawerTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'drawer-collapse-title')[0]
    assert.ok(drawerTitleBtn && text(drawerTitleBtn) === '▾ Needs You')
    const drawerFilterBtns = all(drawerTree, n => n && n.type === 'button' && n.props?.['data-drawer-category'])
    assert.deepEqual(
      drawerFilterBtns.map(b => b.props['data-drawer-category']),
      ['all', 'decisions'],
      'HorizontalMailDrawer hides 0-count category chips (proposals, handson, tweets)'
    )
    assert.equal(all(drawerTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'drawer-density-compact').length, 0, 'Compact button removed')
    assert.equal(all(drawerTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'drawer-density-expanded').length, 0, 'Expand button removed')
    const hideBtn = all(drawerTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'drawer-collapse')[0]
    assert.ok(hideBtn, 'renders single Hide button')
    assert.equal(text(hideBtn), 'Hide')

    const mailRows = slot(drawerTree, 'horizontal-mail-row')
    assert.equal(mailRows.length, 2)
    assert.match(text(mailRows[0]), /Unblocks 7/)
    mailRows[1].props.onClick()
    assert.equal(store.$selectedUid.get(), store.$attention.get()[1].uid)
    assert.equal(fakeWin.location.hash, '#/attention')

    // j/k keyboard navigation inside HorizontalMailDrawer
    let prevented = false
    drawerTree.props.onKeyDown({ key: 'k', preventDefault() { prevented = true } })
    assert.equal(prevented, true)
    assert.equal(store.$selectedUid.get(), store.$attention.get()[0].uid)

    // 4. Single-stage /attention when top drawer is open (no redundant left attention-queue) + Loop Provenance banner
    const singleStageTree = render(m.AttentionInboxPage({ store }))
    assert.equal(slot(singleStageTree, 'attention-single-stage').length, 1, 'renders single-stage when drawer is open')
    assert.equal(slot(singleStageTree, 'attention-queue').length, 0, 'omits redundant left queue column when drawer is open')
    const provBanner = slot(singleStageTree, 'attention-loop-provenance')[0]
    assert.ok(provBanner, 'renders Campaign & Loop Provenance banner for loop-backed card')
    assert.match(text(provBanner), /↻ babybear loop/)
    assert.match(text(provBanner), /Waterfall T2/)
    assert.match(text(provBanner), /unblocks 7/)

    // 5. Seam #2 Fix: Open in Session calls POST /api/plugins/session-panel/open-working-session and opens materialized card_sess_<card_id>
    const openInSessBtn = all(singleStageTree, n => n.type === 'button' && n.props?.['data-action'] === 'open-in-session')[0]
    assert.ok(openInSessBtn)
    await openInSessBtn.props.onClick()
    await sleep(5)
    const workingSessCalls = desktopApiCalls.filter(c => c.path === '/api/plugins/session-panel/open-working-session')
    assert.equal(workingSessCalls.length, 1)
    assert.equal(workingSessCalls[0].body.card_id, 'c_nav_1')
    assert.deepEqual(openedSessions, ['card_sess_c_nav_1'])

    // 6. Collapsing the Needs You section on /attention shrinks it to the 30px header bar and falls /attention back to split view; clicking ▸ Needs You expands back to 178px
    emitHash('#/attention')
    hideBtn.props.onClick()
    assert.equal(store.$drawerCollapsed.get(), true)
    const latestDrawerReg = [...registrations].reverse().find(r => r.id === 'needs-you-drawer' && r.area === 'panes')
    assert.equal(latestDrawerReg.data.height, '30px', 'keeps 30px collapsed section header on right pane while items > 0')
    assert.equal(latestDrawerReg.data.maxHeight, '30px', 'clamps maxHeight to 30px so prior sash drag heightOverride cannot stretch collapsed bar')
    const collapsedDrawerTree = render(latestDrawerReg.render())
    assert.equal(collapsedDrawerTree.props['data-collapsed'], 'true')
    const splitFallbackTree = render(m.AttentionInboxPage({ store }))
    assert.equal(slot(splitFallbackTree, 'attention-split-view').length, 1, 'falls back to split view when drawer collapsed')
    assert.equal(slot(splitFallbackTree, 'attention-queue').length, 1)

    const expandBtn = all(collapsedDrawerTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'drawer-expand')[0]
    assert.ok(expandBtn)
    expandBtn.props.onClick()
    assert.equal(store.$drawerCollapsed.get(), false)
    const reopenedDrawerReg = [...registrations].reverse().find(r => r.id === 'needs-you-drawer' && r.area === 'panes')
    assert.equal(reopenedDrawerReg.data.height, '178px')
    assert.ok(undismissCalls.includes(m.NEEDS_YOU_DRAWER_PANE_ID))
    assert.ok(revealCalls.includes(m.NEEDS_YOU_DRAWER_PANE_ID))

    // 7. Clicking Loops pill navigates to /loops portfolio
    loopsPill.props.onClick()
    assert.equal(fakeWin.location.hash, '#/loops')
    assert.equal(store.$loopsMode.get(), 'portfolio')

    // 8. Auxiliary windows (?win=hud) and Portal shell skip boot redirect / hide TitlebarNavTabs
    fakeWin.location.search = '?win=hud'
    fakeWin.location.hash = '#/'
    delete fakeWin.__hermesInboxBootRouted
    const navBeforeAux = navCalls.length
    m.default.register(ctx)
    assert.equal(navCalls.length, navBeforeAux, 'HUD window skips Inbox boot redirect')
    assert.equal(render(navTabReg.render()), null, 'TitlebarNavTabs hides in auxiliary HUD window')
    fakeWin.location.search = ''
    globalThis.document.documentElement.dataset.shell = 'portal'
    assert.equal(render(navTabReg.render()), null, 'TitlebarNavTabs hides when Portal shell is active')
  } finally {
    disposers.forEach(fn => fn())
    globalThis.window = prevWin
    globalThis.document = prevDoc
    host.state.focusedStoredSessionId = prevFocus
    host.paneVisibility = prevPaneVis
    host.revealPane = prevRevealPane
    host.undismissPane = prevUndismissPane
    host.navigate = prevNavigate
    host.state.viewport = prevViewport
    host.openSession = prevOpenSession
  }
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

test('Needs You drawer lifecycle: auto-collapses when empty, auto-expands on item arrival, and manual toggle/Hide dispose and re-register pane', async () => {
  const prevWin = globalThis.window
  const prevDoc = globalThis.document
  const prevPaneVis = host.paneVisibility
  const prevRevealPane = host.revealPane
  const prevUndismissPane = host.undismissPane
  const prevNavigate = host.navigate
  const prevFocus = host.state.focusedStoredSessionId

  const listeners = new Map()
  const registrations = []
  const disposers = []
  const drawerVisAtom = { _v: false, get() { return this._v }, set(v) { this._v = v } }
  let activeDrawerPanes = 0
  let paneRegistrations = 0
  let paneDisposals = 0
  let currentDrawerReg = null

  const fakeWin = {
    location: { hash: '#/attention', search: '' },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, [])
      listeners.get(type).push(fn)
    },
    removeEventListener(type, fn) {
      const arr = listeners.get(type)
      if (!arr) return
      const i = arr.indexOf(fn)
      if (i >= 0) arr.splice(i, 1)
    }
  }

  let serverAsks = []
  try {
    globalThis.window = fakeWin
    globalThis.document = { hidden: false, documentElement: { dataset: {} } }
    host.state.focusedStoredSessionId = { get: () => null, listen: () => () => {} }
    host.paneVisibility = id => (id === m.NEEDS_YOU_DRAWER_PANE_ID ? drawerVisAtom : null)
    host.revealPane = id => { if (id === m.NEEDS_YOU_DRAWER_PANE_ID) drawerVisAtom.set(true) }
    // undismissPane clears dismissed state in core without revealing an unrevealed pane
    host.undismissPane = () => {}
    host.navigate = p => { fakeWin.location.hash = `#${p}` }

    const ctx = {
      storage: { get: (_k, f) => f, set() {} },
      rest: async () => ({
        items: [],
        asks: serverAsks.slice(),
        asks_ok: true,
        social_sessions: []
      }),
      setInterval() {},
      register: r => {
        registrations.push(r)
        if (r.id === 'needs-you-drawer' && r.area === 'panes') {
          paneRegistrations += 1
          activeDrawerPanes += 1
          currentDrawerReg = r
          return () => {
            paneDisposals += 1
            activeDrawerPanes -= 1
            drawerVisAtom.set(false)
            if (currentDrawerReg === r) currentDrawerReg = null
          }
        }
        return () => {}
      },
      onDispose: fn => disposers.push(fn),
      addEventListener: (target, type, fn) => {
        target.addEventListener(type, fn)
        disposers.push(() => target.removeEventListener(type, fn))
      }
    }

    // 1. Cold boot with 0 items: drawer starts collapsed, 0 panes registered, no legacy Mod+1/Mod+2 keybinds
    m.default.register(ctx)
    await sleep(5)
    const store = fakeWin.__inbox.store
    await store.refresh()
    assert.equal(store.$drawerCollapsed.get(), true, 'starts collapsed on boot when empty')
    assert.equal(activeDrawerPanes, 0, 'no top drawer pane registered when empty on boot')
    assert.equal(registrations.some(r => r.data?.defaultBinding === 'Mod+1' || r.data?.defaultBinding === 'Mod+2'), false, 'no legacy Mod+1/Mod+2 keybinds')
    assert.equal(fakeWin.__inboxLayoutKeyDown, undefined, 'no legacy window.__inboxLayoutKeyDown listener')

    // 2. Items arrive (0 -> 1): auto-expands and registers top drawer pane
    serverAsks = [
      { ask_id: 'ask-auto-1', card_id: 'c_auto_1', session_id: 'hub:project_inbox_babybear', ask_kind: 'decision', title: 'Ship PR?', choices: [{ id: 'yes', label: 'Ship', recommended: true }] }
    ]
    await store.refresh()
    assert.equal(store.$drawerCollapsed.get(), false, 'auto-expands when attention transitions 0 -> >0')
    assert.equal(activeDrawerPanes, 1, 'registers top drawer pane on auto-expand')
    assert.equal(paneRegistrations, 1)

    // 3. Items drop back to 0 (1 -> 0): auto-collapses and disposes top drawer pane
    serverAsks = []
    await store.refresh()
    assert.equal(store.$drawerCollapsed.get(), true, 'auto-collapses when attention drops to 0')
    assert.equal(activeDrawerPanes, 0, 'disposes top drawer pane on auto-collapse')
    assert.equal(paneDisposals, 1)

    // 4. Items arrive again -> auto-expands; clicking Hide collapses to slim 30px right-pane bar while items > 0, and stays at 30px across subsequent refreshes
    serverAsks = [
      { ask_id: 'ask-auto-2', card_id: 'c_auto_2', session_id: 'project_inbox_babybear', ask_kind: 'decision', title: 'Another PR?', choices: [{ id: 'yes', label: 'Ship', recommended: true }] }
    ]
    await store.refresh()
    assert.equal(store.$drawerCollapsed.get(), false)
    assert.equal(activeDrawerPanes, 1)
    assert.equal(currentDrawerReg.data.height, '178px')

    const openDrawerTree = render(currentDrawerReg.render())
    const hideBtn = all(openDrawerTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'drawer-collapse')[0]
    assert.ok(hideBtn && text(hideBtn) === 'Hide')
    hideBtn.props.onClick()
    assert.equal(store.$drawerCollapsed.get(), true, 'Hide button collapses drawer to 30px bar')
    assert.equal(activeDrawerPanes, 1, 'mounts slim 30px collapsed Needs You header on right pane when items > 0')
    assert.equal(currentDrawerReg.data.height, '30px')
    assert.equal(currentDrawerReg.data.maxHeight, '30px')
    assert.equal(drawerVisAtom.get(), true, '30px collapsed Needs You bar stays revealed after pane re-registration')

    // Dropping to 0 and re-arriving still respects explicit user Hide at 30px bar
    serverAsks = []
    await store.refresh()
    assert.equal(activeDrawerPanes, 0, 'disposes drawer completely when items drop to 0')
    serverAsks = [
      { ask_id: 'ask-auto-3', card_id: 'c_auto_3', session_id: 'project_inbox_babybear', ask_kind: 'decision', title: 'Third PR?', choices: [{ id: 'yes', label: 'Ship', recommended: true }] }
    ]
    await store.refresh()
    assert.equal(store.$drawerCollapsed.get(), true, 'respects explicit user Hide when new items arrive')
    assert.equal(activeDrawerPanes, 1)
    assert.equal(currentDrawerReg.data.height, '30px')

    // Clicking ▸ Needs You on the 30px right-pane header re-opens drawer to 178px
    const slimTree = render(currentDrawerReg.render())
    const slimExpand = all(slimTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'drawer-expand')[0]
    slimExpand.props.onClick()
    assert.equal(store.$drawerCollapsed.get(), false)
    assert.equal(activeDrawerPanes, 1)
    assert.equal(currentDrawerReg.data.height, '178px')
  } finally {
    disposers.forEach(fn => fn())
    globalThis.window = prevWin
    globalThis.document = prevDoc
    host.paneVisibility = prevPaneVis
    host.revealPane = prevRevealPane
    host.undismissPane = prevUndismissPane
    host.navigate = prevNavigate
    host.state.focusedStoredSessionId = prevFocus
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

test('ensureSingleLeftSidebarPanel, LanesSidebarSection velocity/asks/detail nav, and fetchLoops primary error guard', async () => {
  const prevWin = globalThis.window
  const prevDoc = globalThis.document
  const prevActive = host.activeConnectionId
  const prevGws = host.state.gateways
  const prevNavigate = host.navigate

  const mem = new Map([
    ['hermes.desktop.cardStatusFilter', '["red"]'],
    ['hermes.desktop.layoutTree.v2', JSON.stringify({
      type: 'split',
      orientation: 'row',
      children: [
        { type: 'group', id: 'g-left', panes: ['sessions', 'hermes-bots:pane'], active: 'sessions', tabStrip: 'always' },
        { type: 'group', id: 'g-main', panes: ['workspace'], active: 'workspace' }
      ]
    })]
  ])
  let reloads = 0
  const fakeWin = {
    location: { hash: '#/', search: '', reload() { reloads += 1 } },
    localStorage: {
      getItem: k => (mem.has(k) ? mem.get(k) : null),
      setItem: (k, v) => { mem.set(k, String(v)) },
      removeItem: k => { mem.delete(k) }
    }
  }
  try {
    globalThis.window = fakeWin
    globalThis.document = { hidden: false, documentElement: { dataset: {} } }
    host.activeConnectionId = () => 'hub-gw'
    host.state.gateways = { get: () => [{ id: 'hub-gw', kind: 'ssh' }, { id: 'mini-gw', kind: 'ssh' }] }
    host.navigate = p => { fakeWin.location.hash = `#${p}` }

    // 1. One-time single-panel migration hides hermes-bots:pane, clears cardStatusFilter, and strips tabStrip pin
    assert.equal(m.ensureSingleLeftSidebarPanel(fakeWin), true)
    assert.deepEqual(JSON.parse(mem.get('hermes.desktop.hiddenStripTabs.v1')), ['hermes-bots:pane'])
    assert.deepEqual(JSON.parse(mem.get('hermes.desktop.hiddenStripTabs.v1.simple')), ['hermes-bots:pane'])
    assert.equal(mem.has('hermes.desktop.cardStatusFilter'), false)
    const cleanedTree = JSON.parse(mem.get('hermes.desktop.layoutTree.v2'))
    assert.equal(cleanedTree.children[0].tabStrip, undefined)
    assert.equal(reloads, 1)
    assert.equal(m.ensureSingleLeftSidebarPanel(fakeWin), false, 'idempotent once migrated so ⌘K Bots toggle stays respected')
    assert.equal(reloads, 1)

    // 2. fmtLaneTokensPerMin (unitless tabular tok/m cells) & retired legacy exports absent
    assert.equal(m.fmtLaneTokensPerMin(1_240_000), '1.2M')
    assert.equal(m.fmtLaneTokensPerMin(127_400), '127k')
    assert.equal(m.fmtLaneTokensPerMin(65_784), '65.8k')
    assert.equal(m.fmtLaneTokensPerMin(1722), '1.7k')
    assert.equal(m.fmtLaneTokensPerMin(660.2), '660')
    assert.equal(m.fmtLaneTokensPerMin(0.4), '<1')
    assert.equal(m.fmtLaneTokensPerMin(0), '—')
    for (const dead of ['fmtLaneTokensPerSec', 'RowActions', 'rowActions', 'rowMeta', 'sessionPath']) {
      assert.equal(dead in m, false, `${dead} must stay pruned`)
    }

    // 3. LanesSidebarSection + fetchLoops primary error / fallback guard
    let failAll = false
    const stored = {}
    const store = m.createStore({
      storage: { get: (k, f) => (k in stored ? stored[k] : f), set: (k, v) => { stored[k] = v } },
      rest: async (path, opts) => {
        if (path === '/items') {
          return {
            items: [],
            asks: [
              { ask_id: 'a-chr', card_id: 'c1', session_id: 'hub:project_inbox_chromax', title: 'Approve Chromax?', choices: [{ id: 'ok', label: 'OK', recommended: true }] },
              { ask_id: 'a-def', card_id: 'c2', lane: 'default', session_id: 'needs_you_inbox', title: 'Approve default?', choices: [{ id: 'ok', label: 'OK', recommended: true }] }
            ],
            asks_ok: true,
            social_sessions: []
          }
        }
        if (path.startsWith('/loops')) {
          if (failAll) {
            if (opts?.connectionId === 'mini-gw') throw new Error("404: {'detail': 'Not Found'}")
            throw new Error('Request timed out on hub-gw')
          }
          return {
            available: true,
            cp_available: true,
            window: '7d',
            loops: [
              { lane: 'hermes', title: 'hermes', running: 5, max_concurrent_runs: 1, max_concurrent_runs_set_by: 'repopt:watch-main', max_concurrent_runs_reason: 'red_main_cap', concurrency_capped: true, blocked: 53, tokens_per_min: 65_784, needs_you: 0 },
              { lane: 'chromax', title: 'Chromax', running: 1, max_concurrent_runs: 6, blocked: 6, tokens_per_min: 8172, needs_you: 1 }
            ],
            project_role_mixes: [],
            lanes_without_loop: [
              { lane: 'default', name: 'default', title: 'default', running: 3, max_concurrent_runs: null, blocked: 7, tokens_per_sec: 45.0, needs_you: 1 }
            ]
          }
        }
        return { ok: true }
      }
    })

    failAll = true
    await store.fetchLoops()
    assert.match(store.$loopsError.get(), /hub-gw/, 'prefers primary gateway error over secondary gateway 404 when cold')

    failAll = false
    await store.refresh()
    await store.fetchLoops()
    assert.equal(store.$loopsError.get(), '')

    // Subsequent transient failure preserves hydrated loops without clobbering with 404
    failAll = true
    await store.fetchLoops()
    assert.equal(store.$loopsError.get(), '', 'preserves loaded loopsData without flashing 404 on transient error')
    assert.equal(store.$loopsData.get().loops.length, 2)

    const secTree = render(m.LanesSidebarSection({ store }))
    assert.equal(text(slot(secTree, 'lanes-header-running')[0]), '6/7↻ +3', 'header separates capped running/slots from uncapped running')
    assert.equal(text(slot(secTree, 'lanes-header-total-tasks')[0]), '· 75', 'header shows total open tasks across all lanes')
    assert.equal(slot(secTree, 'lanes-header-blocked').length, 0, 'header omits blocked count in favor of asks')
    assert.equal(text(slot(secTree, 'lanes-header-throttled')[0]), '1 throt', 'header flags throttled lanes')
    assert.equal(text(slot(secTree, 'lanes-header-needs-you')[0]), '2 asks', 'header flags lanes needing attention')

    const rows = slot(secTree, 'lane-table-row')
    assert.deepEqual(rows.map(r => r.props['data-lane']), ['default', 'chromax', 'hermes'], 'sorts lanes needing input first, then by running/throttled/velocity')
    // Row 0: default (uncapped max -> '—', 10 open tasks, 1 human ask, 45 tok/s * 60 = 2.7k tok/m)
    assert.equal(slot(rows[0], 'lane-row-needs-you').length, 0)
    assert.equal(text(slot(rows[0], 'lane-col-run')[0]), '3')
    assert.equal(text(slot(rows[0], 'lane-col-max')[0]), '—')
    assert.equal(text(slot(rows[0], 'lane-col-total')[0]), '10')
    assert.equal(text(slot(rows[0], 'lane-col-asks')[0]), '1')
    assert.equal(text(slot(rows[0], 'lane-col-tpm')[0]), '2.7k')
    // Row 1: chromax (1/6 running, 7 open tasks, 1 human ask, 8.2k tok/m)
    assert.equal(slot(rows[1], 'lane-row-needs-you').length, 0)
    assert.equal(rows[1].props['data-ci-red'], undefined)
    assert.equal(slot(rows[1], 'lane-row-ci-red').length, 0)
    assert.equal(text(slot(rows[1], 'lane-col-run')[0]), '1')
    assert.equal(text(slot(rows[1], 'lane-col-max')[0]), '6')
    assert.equal(text(slot(rows[1], 'lane-col-total')[0]), '7')
    assert.equal(text(slot(rows[1], 'lane-col-asks')[0]), '1')
    assert.equal(text(slot(rows[1], 'lane-col-tpm')[0]), '8.2k')
    // Row 2: hermes (5/1 throttled by repopt:watch-main -> red CI indicator + throt badge, 58 open tasks, 0 human asks -> '—', 65.8k tok/m)
    assert.equal(rows[2].props['data-ci-red'], 'true')
    assert.equal(slot(rows[2], 'lane-row-dot')[0].props.style.background, '#ef4444', 'red-CI lane shows red status dot')
    assert.equal(text(slot(rows[2], 'lane-row-ci-red')[0]), 'CI', 'red-CI lane renders red CI indicator badge')
    assert.equal(slot(rows[2], 'lane-row-ci-red')[0].props.style.color, '#ef4444')
    assert.match(rows[2].props.title, /main CI red/)
    assert.equal(rows[2].props['data-throttled'], 'true')
    assert.equal(text(slot(rows[2], 'lane-row-throttled')[0]), 'throt')
    assert.equal(text(slot(rows[2], 'lane-col-run')[0]), '5')
    assert.equal(text(slot(rows[2], 'lane-col-max')[0]), '1')
    assert.equal(text(slot(rows[2], 'lane-col-total')[0]), '58')
    assert.equal(text(slot(rows[2], 'lane-col-asks')[0]), '—')
    assert.equal(text(slot(rows[2], 'lane-col-tpm')[0]), '65.8k')
    assert.equal(text(slot(rows[2], 'lane-col-tpm')[0]).includes('tok'), false, 'row velocity cell omits repeated unit text')

    // Clicking Aurora-only lane opens detail view and populates lane selector
    rows[0].props.onClick()
    assert.equal(store.$loopsMode.get(), 'detail')
    assert.equal(store.$selectedLoopLane.get(), 'default')
    const detailTree = render(m.LoopsPage({ store }))
    const selOpts = all(slot(detailTree, 'loops-lane-select')[0], n => n && n.type === 'option').map(o => o.props.value)
    assert.ok(selOpts.includes('default'), 'detail lane selector includes Aurora-only lane')

    // Toggle caret collapses Lanes rows & column headers without changing route/mode
    slot(secTree, 'lanes-section-toggle')[0].props.onClick({ stopPropagation() {} })
    assert.equal(store.$lanesOpen.get(), false)
    assert.equal(stored.lanesOpen, false)
    const collapsedSec = render(m.LanesSidebarSection({ store }))
    assert.equal(slot(collapsedSec, 'lane-table-row').length, 0)
    assert.equal(slot(collapsedSec, 'lanes-column-headers').length, 0)

    // Multi-gateway guard: local asksHealthy=true must NOT zero out hub-gw backendNeedsYou when hub-gw /items is unhealthy, owner/repo slugs strip owner/, and watch-main green restore is NOT marked throttled
    // Also verifies openTasks does not double-count in_ci_mq on top of scheduled + blocked / remaining
    const mgRows = m.buildSidebarLaneRows({
      loopsData: {
        loops: [
          { lane: 'repoptimizer', title: 'softmax-universe/repoptimizer', running: 1, needs_you: 2, tokens_per_sec: 50 },
          { lane: 'babybear', title: 'babybear', running: 2, ready: 1, scheduled: 5, blocked: 2, in_ci_mq: 3, remaining: 10, max_concurrent_runs: 16, max_concurrent_runs_set_by: 'repopt:watch-main', max_concurrent_runs_reason: 'main_green_restore: abc123 [restore_cap=16]', concurrency_capped: false },
          { lane: 'craftmax', title: 'craftmax', running: 2, max_concurrent_runs: 12, max_concurrent_runs_set_by: 'david', health: { watch_main: { main_state: 'red' } } }
        ]
      },
      loopsGateway: 'hub-gw',
      attention: [{ uid: 'local-tweet', category: 'tweets', raw: {} }],
      asksHealthy: { local: true, 'hub-gw': false }
    })
    assert.equal(mgRows[0].needsYou, 2, 'preserves backendNeedsYou when loopsGateway asks are not healthy')
    assert.equal(mgRows[0].title, 'repoptimizer', 'strips owner/ org prefix from repo slug titles in sidebar lanes')
    const bbRestored = mgRows.find(r => r.lane === 'babybear')
    assert.equal(bbRestored.openTasks, 10, 'openTasks must not double-count in_ci_mq on top of scheduled + blocked / remaining')
    assert.equal(bbRestored.isThrottled, false, 'watch-main main_green_restore must not falsely mark lane as throttled')
    assert.equal(bbRestored.isCiRed, false, 'watch-main main_green_restore must not falsely mark lane CI as red')
    const cmRed = mgRows.find(r => r.lane === 'craftmax')
    assert.equal(cmRed.isCiRed, true, 'watch_main main_state=red marks lane CI red even when human-pinned')
    assert.equal(cmRed.isThrottled, false, 'red main CI on a human-pinned non-throttled lane must not falsely mark lane throttled')

    // Concurrent fetchLoops calls for the same window coalesce into a single REST request and upgrade loading state
    let loopsRestCalls = 0
    let resolveLoopsRest = null
    const coalesceStore = m.createStore({
      rest: path => {
        if (path === '/loops') {
          loopsRestCalls += 1
          return new Promise(resolve => { resolveLoopsRest = resolve })
        }
        return Promise.resolve({ items: [], asks: [], asks_ok: true, social_sessions: [] })
      }
    })
    const p1 = coalesceStore.fetchLoops({ silent: true })
    assert.equal(coalesceStore.$loopsLoading.get(), false)
    const p2 = coalesceStore.fetchLoops({ silent: false })
    assert.equal(coalesceStore.$loopsLoading.get(), true, 'loud caller upgrades in-flight silent fetchLoops to loading=true')
    const p3 = coalesceStore.fetchLoops({ silent: true })
    assert.equal(loopsRestCalls, 1, 'coalesces concurrent /loops fetches into 1 backend request')
    resolveLoopsRest({ available: true, cp_available: true, window: '7d', loops: [{ lane: 'hermes', title: 'hermes', running: 1 }] })
    await Promise.all([p1, p2, p3])
    assert.equal(coalesceStore.$loopsLoading.get(), false, 'clears loading once coalesced flight settles')
    assert.equal(coalesceStore.$loopsData.get().loops.length, 1)

    // 4. Live retro regression guards:
    // (a) Empty [data-sessions-project] folders collapse when all rendered rows are hidden inbox sessions
    assert.equal(m.INBOX_SELECTION_CSS.includes('[data-sessions-project]:has([data-sidebar-session-id])'), true)
    // (b) React Router pushState navigation off #/loops (without hashchange) clears $currentRoutePath on LoopsPage unmount
    globalThis.window.location.hash = '#/loops'
    coalesceStore.setOnLoopsRoute(true)
    assert.equal(coalesceStore.$currentRoutePath.get(), '/loops')
    globalThis.window.location.hash = '#/'
    coalesceStore.setOnLoopsRoute(false)
    assert.equal(coalesceStore.$currentRoutePath.get(), '/', 'clears stale /loops route path on unmount when pushState skipped hashchange')
    // (c) Idle 7d-historical unlinked project_role_mixes rows (askeve 0/—/—/—) stay hidden while configured loops & uncapped running split cleanly
    const filteredRows = m.buildSidebarLaneRows({
      loopsData: {
        loops: [
          { lane: 'babybear', title: 'babybear', running: 8, max_concurrent_runs: 12, blocked: 5, tokens_per_min: 3200 },
          { lane: 'repoptimizer', title: 'repoptimizer', status: 'missing_lane', running: 0, max_concurrent_runs: null, blocked: 0, tokens_per_min: 0 }
        ],
        lanes_without_loop: [
          { lane: 'default', running: 10, max_concurrent_runs: null, blocked: 27, tokens_per_min: 380 },
          { lane: 'askeve', running: 0, max_concurrent_runs: null, blocked: 0, tokens_per_min: 0 }
        ],
        project_role_mixes: [
          { lane: 'askeve', running: 0, max_concurrent_runs: null, blocked: 0, tokens_per_min: 0, totals: { runs: 9, tokens: 0 } }
        ]
      }
    })
    assert.deepEqual(filteredRows.map(r => r.lane), ['default', 'babybear', 'repoptimizer'], 'omits idle unconfigured askeve row while keeping configured repoptimizer loop')
    coalesceStore.$loopsData.set({
      loops: [{ lane: 'babybear', title: 'babybear', running: 8, max_concurrent_runs: 12, blocked: 5, tokens_per_min: 3200 }],
      lanes_without_loop: [{ lane: 'default', running: 10, max_concurrent_runs: null, blocked: 27, tokens_per_min: 380 }]
    })
    coalesceStore.$lanesOpen.set(true)
    const splitHeaderTree = render(m.LanesSidebarSection({ store: coalesceStore }))
    assert.equal(text(slot(splitHeaderTree, 'lanes-header-running')[0]), '8/12↻ +10', 'separates uncapped default running count from capped slot denominator')
    assert.equal(slot(splitHeaderTree, 'lanes-section-header')[0].props['aria-pressed'], 'false', 'LANES header is not stuck aria-pressed after leaving #/loops')
    coalesceStore.dispose()

    store.dispose()
  } finally {
    globalThis.window = prevWin
    globalThis.document = prevDoc
    host.activeConnectionId = prevActive
    host.state.gateways = prevGws
    host.navigate = prevNavigate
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
