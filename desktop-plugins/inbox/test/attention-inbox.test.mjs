// node --test: Unified Attention Inbox (merging, dedup, recommendations, Split/Stream UI, inline decide/riff/undo/peek, Calm Sidebar).
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { register } from 'node:module'

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,' + encodeURIComponent(
    'export const host = globalThis.__host = { state: {} };' +
    'export const atom = v => { let x = v; return { get: () => x, set: n => { x = n } } };' +
    'export const COMPOSER_AREAS = { top: "composer.top" }; export const SIDEBAR_SECTIONS_AREA = "sidebar.sections";' +
    'export const ROUTES_AREA = "routes"; export const SIDEBAR_NAV_AREA = "sidebarNav";' +
    'export const PALETTE_AREA = "palette"; export const KEYBINDS_AREA = "keybinds";' +
    'export const TRANSCRIPT_DIRECTIVE_AREA = "transcript.directives";' +
    'export const SidebarSection = props => ({ type: "SidebarSection", props });' +
    'export const SidebarSectionRow = props => ({ type: "SidebarSectionRow", props });' +
    'export const useValue = a => a.get();'), shortCircuit: true }
  if (spec === 'react' || spec === 'react/jsx-runtime') return { url: 'data:text/javascript,export const useState=v=>[v,()=>{}];export const useEffect=()=>{};export const jsx=(type,props,key)=>({type,props,key});export const jsxs=(type,props,key)=>({type,props,key})', shortCircuit: true }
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

  // 1. Default Split Triage renders queue + stage + mandatory ★ Recommended callout
  const splitTree = render(m.AttentionInboxPage({ store }))
  assert.equal(slot(splitTree, 'attention-split-view').length, 1)
  assert.equal(slot(splitTree, 'attention-recommended').length, 1)
  assert.match(text(slot(splitTree, 'attention-recommended')[0]), /Recommended/)

  // 2. Switch to Focused Stream renders all cards inline
  store.setLayout('stream')
  assert.equal(stored.get('attention.layout'), 'stream')
  const streamTree = render(m.AttentionInboxPage({ store }))
  assert.equal(slot(streamTree, 'attention-stream-view').length, 1)
  assert.equal(slot(streamTree, 'attention-recommended').length, 2)

  // 3. Peek working session loads worker_session_id (card_sess_c_1), NOT empty project_inbox_acme!
  const askEntry = store.$attention.get().find(e => e.ask_id === 'ask-1')
  store.togglePeek(askEntry)
  await sleep(20)
  assert.ok(restCalls.some(([p]) => p === '/peek?session=card_sess_c_1'))
  store.openWorkingSession(askEntry)
  assert.equal(openedSessions[0][0], 'card_sess_c_1')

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

test('syncCalmSidebarStyle mounts and cleanly removes the calm-sidebar stylesheet', () => {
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
        return sel.includes(m.CALM_SIDEBAR_ATTR) ? children.find(c => c.attrs[m.CALM_SIDEBAR_ATTR] === 'true') || null : null
      }
    }
  }
  try {
    const el = m.syncCalmSidebarStyle(true)
    assert.ok(el)
    assert.equal(children.length, 1)
    assert.match(el.textContent, /session-status-stripe/)
    m.syncCalmSidebarStyle(false)
    assert.equal(children.length, 0)
  } finally {
    delete globalThis.document
  }
})
