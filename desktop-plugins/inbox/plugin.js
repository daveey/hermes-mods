/**
 * Hermes Inbox & Unified Attention Inbox:
 * - Horizontal Mail Top-Drawer (`inbox:needs-you-drawer`) auto-collapsing when empty
 * - Full-page Unified Attention Inbox (`/attention`) combining Inbox proposals, social cards,
 *   Aurora human asks / card holds, and active `pr` social drafting sessions into one calm surface.
 * - Repo & Campaign Loops (`/loops`) for tracking `.repopt/` loops and Aurora lanes.
 *
 * Auto-Vetter titlebar chip & history panel live in standalone `desktop-plugins/vetter/plugin.js`.
 *
 * Each Inbox message is a real session (hidden from Recents) whose first message is
 * the proposal; see plugins/inbox/store.py. Data: GET /api/plugins/inbox/items
 * on EVERY gateway (`ctx.rest(path, { connectionId })`), read on load, after each
 * action, and when a gateway pushes `plugin.inbox.changed` {feed, seq} (a card was
 * posted, updated or archived there): only the connection whose /items answer
 * carried that `feed` is read again (coalesced; an unknown feed reads them all).
 * A 5-minute safety poll covers missed pushes; nothing is read while the window
 * is hidden, and one pass runs when it is shown again (a push that arrived while
 * hidden is kept for then).
 */
import {
  atom,
  host,
  SIDEBAR_SECTIONS_AREA,
  TRANSCRIPT_DIRECTIVE_AREA,
  useValue
} from '@hermes/plugin-sdk'
import * as sdk from '@hermes/plugin-sdk'
import { useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'inbox'
// Safety net only: pushes (`plugin.inbox.changed`) drive refreshes.
const POLL_MS = 5 * 60_000
const LOOPS_POLL_MS = 20_000
export const CHANGED_EVENT = 'plugin.inbox.changed'
export const SESSION_PANEL_CHANGED_EVENT = 'plugin.session-panel.changed'
export const ROUTES_AREA = sdk.ROUTES_AREA || 'routes'
export const TITLEBAR_CENTER_AREA = sdk.TITLEBAR_AREAS?.center || 'titleBar.center'
export const SIDEBAR_SECTIONS = SIDEBAR_SECTIONS_AREA || sdk.SIDEBAR_SECTIONS_AREA || 'sidebar.sections'
export const PANES_AREA = sdk.PANES_AREA || 'panes'
export const PALETTE_AREA = sdk.PALETTE_AREA || 'palette'
export const KEYBINDS_AREA = sdk.KEYBINDS_AREA || 'keybinds'
export const ATTENTION_PATH = '/attention'
export const LOOPS_PATH = '/loops'
export const ROLE_LOG_PATH = '/role-log'
export const NEEDS_YOU_DRAWER_PANE_ID = 'inbox:needs-you-drawer'
export const LANE_DECK_PANE_ID = 'inbox:lane-deck'
export const SESSIONS_PANE_ID = 'sessions'
export const BOTS_PANE_ID = 'hermes-bots:pane'
export const SINGLE_LEFT_PANEL_KEY = 'hermes.inbox.singleLeftPanel.v1'
export const THREE_COL_LAYOUT_HEALED_KEY = 'hermes.inbox.threeColLayoutHealed.v3'
export const LANE_DECK_CHANGED_EVENT = 'hermes-lane-deck-change'
const OVERLAY_PATH_RE = /^\/(?:settings|command-center|agents|profiles|cron|webhooks|starmap|session-import)(?:\/|$)/
const FALLBACK_BOOL_ATOM = atom(false)
const EMPTY_LOOPS_ATOM = atom({ loops: [] })

export function normalizeLoopSpecs(view) {
  const kaizen = view?.telemetry?.kaizen || {}
  const queue = view?.queue || {}
  const out = []
  const seen = new Set()
  const pushSpec = (item, defaultStage) => {
    if (!item) return
    const obj = typeof item === 'string'
      ? { file: item, title: item.split('/').pop(), stage: defaultStage }
      : { ...item, stage: str(item.stage || item.status || defaultStage) }
    const rawFile = str(obj.file || obj.path || obj.filename || obj.name || obj.id || '')
    const basename = rawFile ? rawFile.split('/').pop() : ''
    const key = `${str(obj.stage).toLowerCase()}:${basename || str(obj.title)}`
    if (seen.has(key)) return
    seen.add(key)
    out.push({ ...obj, file: rawFile || basename, basename })
  }
  const proposed = Array.isArray(queue.proposed_specs) && queue.proposed_specs.length
    ? queue.proposed_specs
    : Array.isArray(kaizen?.specDetails?.proposed) && kaizen.specDetails.proposed.length
      ? kaizen.specDetails.proposed
      : Array.isArray(kaizen?.specs?.proposed)
        ? kaizen.specs.proposed
        : []
  const active = Array.isArray(queue.active_specs) && queue.active_specs.length
    ? queue.active_specs
    : Array.isArray(kaizen?.specDetails?.active) && kaizen.specDetails.active.length
      ? kaizen.specDetails.active
      : Array.isArray(kaizen?.specs?.active)
        ? kaizen.specs.active
        : []
  const implemented = Array.isArray(kaizen?.specDetails?.implemented) && kaizen.specDetails.implemented.length
    ? kaizen.specDetails.implemented
    : Array.isArray(kaizen?.specs?.implemented)
      ? kaizen.specs.implemented
      : []
  for (const s of proposed) pushSpec(s, 'proposed')
  for (const s of active) pushSpec(s, 'active')
  for (const s of implemented) pushSpec(s, 'implemented')
  if (Array.isArray(kaizen?.specs)) {
    for (const s of kaizen.specs) pushSpec(s, 'proposed')
  }
  return out
}

// A burst of pushes (a poster updating several cards) becomes one read per connection.
const COALESCE_MS = 400
const LOCAL = 'local'
const UNDO_PUBLISH_MS = 5_000
const VERIFY_POLL_MS = 2_500
const VERIFY_MAX_TICKS = 24

export const CATEGORIES = [
  { id: 'all', label: 'All Needs You' },
  { id: 'tweets', label: 'Tweets & Social' },
  { id: 'decisions', label: 'Decisions & PRs' },
  { id: 'handson', label: 'Hands-On / Auth' },
  { id: 'proposals', label: 'Proposals' }
]

export const INBOX_STYLE_ATTR = 'data-hermes-inbox-style'
export const INBOX_REFRESH_EVENT = 'hermes-inbox-refresh'
const HIDDEN_SIDEBAR_ROW_NOT = ':not([data-sidebar-session-id="needs_you_inbox"]):not([data-sidebar-session-id$=":needs_you_inbox"]):not([data-sidebar-session-id^="project_inbox_"]):not([data-sidebar-session-id*=":project_inbox_"])'

export const INBOX_SELECTION_CSS = [
  // Hermes Desktop sets `body { -webkit-user-select: none; user-select: none }` app-wide.
  // Opt readable Inbox surfaces back into text selection while keeping action buttons/kbd chrome non-selectable.
  '[data-slot="attention-card-detail"],[data-slot="attention-card-detail"] *,[data-slot="attention-discuss"],[data-slot="attention-discuss"] *,[data-slot="social-card"],[data-slot="social-card"] *,[data-slot="loops-page"],[data-slot="loops-page"] *,[data-slot="lane-deck-pane"],[data-slot="lane-deck-pane"] *,[data-slot="role-log-page"],[data-slot="role-log-page"] *{-webkit-user-select:text;user-select:text}',
  '[data-slot="attention-card-detail"] button:not([data-slot="social-option"]),[data-slot="attention-card-detail"] button:not([data-slot="social-option"]) *,[data-slot="attention-card-detail"] [role="button"],[data-slot="attention-card-detail"] [role="button"] *,[data-slot="attention-card-detail"] kbd,[data-slot="attention-card-detail"] [data-ui-chrome="true"],[data-slot="attention-card-detail"] [data-ui-chrome="true"] *,[data-slot="attention-discuss"] button,[data-slot="attention-discuss"] button *,[data-slot="social-card"] button:not([data-slot="social-option"]),[data-slot="social-card"] button:not([data-slot="social-option"]) *,[data-slot="loops-page"] button,[data-slot="loops-page"] button *,[data-slot="lane-deck-pane"] button,[data-slot="lane-deck-pane"] button *,[data-slot="role-log-page"] button,[data-slot="role-log-page"] button *{-webkit-user-select:none;user-select:none}',
  '[data-sidebar-session-id="needs_you_inbox"],[data-sidebar-session-id$=":needs_you_inbox"],[data-sidebar-session-id^="project_inbox_"],[data-sidebar-session-id*=":project_inbox_"]{display:none!important}',
  `[data-session-pin-drop]:has([data-sidebar-session-id]):not(:has([data-sidebar-session-id]${HIDDEN_SIDEBAR_ROW_NOT})),[data-sessions-project]:has([data-sidebar-session-id]):not([data-sessions-mode]):not(:has([data-sidebar-session-id]${HIDDEN_SIDEBAR_ROW_NOT})){display:none!important}`,
  '[data-slot="attention-ask-choice"]{transition:border-color 120ms ease,background-color 120ms ease}',
  '[data-slot="attention-ask-choice"]:hover{border-color:color-mix(in srgb,var(--foreground) 24%,var(--border))}',
  '[data-slot="attention-ask-choice"][data-recommended="true"]:hover{border-color:var(--accent)}',
  '[data-slot="attention-origin"][data-action="open-working-session"]:hover{color:var(--foreground);text-decoration:underline;text-underline-offset:2px}',
  '[data-slot="attention-discuss-input"]:focus{border-color:var(--accent)!important}',
  '[data-slot="loops-nav-pill"],[data-slot="lane-deck-nav-pill"]{transition:background-color 120ms ease,color 120ms ease,border-color 120ms ease}',
  '[data-slot="loops-nav-pill"]:hover,[data-slot="lane-deck-nav-pill"]:hover{color:var(--foreground)!important;background:color-mix(in srgb,var(--foreground) 7%,transparent)}',
  '[data-slot="loops-nav-pill"][aria-pressed="true"]:hover,[data-slot="lane-deck-nav-pill"][aria-pressed="true"]:hover{background:color-mix(in srgb,var(--foreground) 12%,transparent)}',
  '[data-slot="horizontal-mail-row"]{transition:background-color 100ms ease,border-color 100ms ease}',
  '[data-slot="horizontal-mail-row"]:hover{background:color-mix(in srgb,var(--foreground) 5%,transparent)!important}',
  '[data-slot="horizontal-mail-row"][aria-selected="true"]{background:color-mix(in srgb,var(--accent) 11%,transparent)!important}',
  '@media (max-width: 860px){[data-slot="attention-split-view"] [data-slot="attention-ask-choice"]{grid-template-columns:22px minmax(0,1fr)!important}[data-slot="attention-split-view"] [data-slot="attention-ask-choice"]>[data-slot="attention-choice-cta"]{grid-column:2;justify-self:start;margin-top:6px}}'
].join('')

const str = v => (typeof v === 'string' ? v : v == null ? '' : String(v))
const firstLine = v => str(v).split('\n').map(s => s.trim()).find(Boolean) || ''
const log = (...a) => console.info(`[${ID}]`, ...a)

export function currentHashPath() {
  if (typeof window === 'undefined' || !window.location) return ''
  const raw = str(window.location.hash || '').replace(/^#/, '')
  const path = raw.split(/[?#]/)[0]
  return path || '/'
}

export function isAuxiliaryDesktopWindow() {
  if (typeof window === 'undefined' || !window.location) return false
  try {
    const win = new URLSearchParams(window.location.search || '').get('win')
    return win === 'hud' || win === 'browser' || win === 'secondary'
  } catch {
    return false
  }
}

export function isPortalShellActive() {
  return typeof document !== 'undefined' && document.documentElement?.dataset?.shell === 'portal'
}

const getDesktopStorage = (win, { skipPortal = true } = {}) => {
  if (!win || isAuxiliaryDesktopWindow() || (skipPortal && isPortalShellActive())) return null
  try {
    const s = win.localStorage || null
    return s && typeof s.getItem === 'function' && typeof s.setItem === 'function' ? s : null
  } catch {
    return null
  }
}

/** One-time migration: hide `hermes-bots:pane` from the left sidebar tab strip (keeping Bots reachable via ⌘K)
 *  and clear any forced `tabStrip` pin on the `sessions` zone so the left sidebar renders as a single tabless panel. */
export function ensureSingleLeftSidebarPanel(win = typeof window !== 'undefined' ? window : null) {
  if (!win || isAuxiliaryDesktopWindow() || isPortalShellActive()) return false
  const storage = getDesktopStorage(win)
  if (!storage) {
    host.setStripTabHidden?.(BOTS_PANE_ID, true)
    return false
  }
  try {
    if (storage.getItem(SINGLE_LEFT_PANEL_KEY) === '1') return false
    let newlyHidBots = false
    for (const key of ['hermes.desktop.hiddenStripTabs.v1', 'hermes.desktop.hiddenStripTabs.v1.simple']) {
      let arr = []
      try {
        const parsed = JSON.parse(storage.getItem(key) || '[]')
        if (Array.isArray(parsed)) arr = parsed.filter(x => typeof x === 'string' && x)
      } catch {}
      if (!arr.includes(BOTS_PANE_ID)) {
        arr.push(BOTS_PANE_ID)
        storage.setItem(key, JSON.stringify(arr))
        if (key === 'hermes.desktop.hiddenStripTabs.v1') newlyHidBots = true
      }
    }
    try { storage.removeItem?.('hermes.desktop.cardStatusFilter') } catch {}
    try { storage.removeItem?.('hermes.desktop.cardNoCardsFilter') } catch {}
    for (const treeKey of ['hermes.desktop.layoutTree.v2', 'hermes.desktop.layoutTree.v2.simple']) {
      try {
        const raw = storage.getItem(treeKey)
        if (!raw) continue
        const tree = JSON.parse(raw)
        const sessGrp = findGroupWithPane(tree, SESSIONS_PANE_ID)
        if (sessGrp && sessGrp.tabStrip) {
          delete sessGrp.tabStrip
          storage.setItem(treeKey, JSON.stringify(tree))
          newlyHidBots = true
        }
      } catch {}
    }
    storage.setItem(SINGLE_LEFT_PANEL_KEY, '1')
    if (typeof host.setStripTabHidden === 'function') {
      host.setStripTabHidden(BOTS_PANE_ID, true)
    } else if (newlyHidBots && typeof win.location?.reload === 'function') {
      win.location.reload()
    }
    return true
  } catch {
    return false
  }
}

const TRANSCRIPT_TAIL_V2_PREFIX = 'hermes.transcript-tail.v2:'
const TRANSCRIPT_TAIL_V2_INDEX = 'hermes.transcript-tail.v2-index'

const isCronSpamCachedMessage = msg => {
  if (!msg || typeof msg !== 'object' || msg.role !== 'user') return false
  if (typeof msg.content === 'string' && msg.content.trimStart().startsWith('Cronjob Response:')) return true
  return Array.isArray(msg.parts) && msg.parts.some(p => p && typeof p.text === 'string' && p.text.trimStart().startsWith('Cronjob Response:'))
}

/** Strip legacy `Cronjob Response:` user rows from Desktop's localStorage transcript-tail cache
 *  (`hermes.transcript-tail.v2:*`) so monotonic client tail hydration never re-appends purged cron spam. */
export function purgeCronTranscriptTailCache(win = typeof window !== 'undefined' ? window : null) {
  const storage = getDesktopStorage(win, { skipPortal: false })
  if (!storage) return false
  const cleanedSessionIds = new Set()
  const removedSuffixes = new Set()
  try {
    const keys = []
    if (typeof storage.length === 'number' && typeof storage.key === 'function') {
      for (let i = 0; i < storage.length; i++) {
        const k = storage.key(i)
        if (k && k.startsWith(TRANSCRIPT_TAIL_V2_PREFIX)) keys.push(k)
      }
    } else {
      for (const k of Object.keys(storage)) {
        if (k && k.startsWith(TRANSCRIPT_TAIL_V2_PREFIX)) keys.push(k)
      }
    }
    for (const key of keys) {
      const raw = storage.getItem(key)
      if (!raw || !raw.includes('Cronjob Response:')) continue
      let parsed = null
      try { parsed = JSON.parse(raw) } catch { parsed = null }
      if (!parsed || !Array.isArray(parsed.messages)) continue
      const filtered = parsed.messages.filter(m => !isCronSpamCachedMessage(m))
      if (filtered.length === parsed.messages.length) continue
      const suffix = key.slice(TRANSCRIPT_TAIL_V2_PREFIX.length)
      try {
        const arr = JSON.parse(suffix)
        if (Array.isArray(arr) && arr[2]) cleanedSessionIds.add(str(arr[2]).trim())
      } catch {
        cleanedSessionIds.add(suffix.trim())
      }
      if (filtered.length === 0) {
        storage.removeItem?.(key)
        removedSuffixes.add(suffix)
      } else {
        storage.setItem(key, JSON.stringify({ ...parsed, messages: filtered }))
      }
    }
    if (removedSuffixes.size > 0) {
      try {
        const idxRaw = storage.getItem(TRANSCRIPT_TAIL_V2_INDEX)
        const idxArr = idxRaw ? JSON.parse(idxRaw) : null
        if (Array.isArray(idxArr)) {
          storage.setItem(TRANSCRIPT_TAIL_V2_INDEX, JSON.stringify(idxArr.filter(s => !removedSuffixes.has(s))))
        }
      } catch {}
    }
    if (cleanedSessionIds.size > 0) {
      const curSid = str(win.location?.hash || '').replace(/^#\/?/, '').split(/[?#]/)[0].trim()
      if (curSid && cleanedSessionIds.has(curSid) && typeof win.location?.reload === 'function') {
        win.location.reload()
      }
      return true
    }
    return false
  } catch {
    return false
  }
}

const treeContainsPane = (node, paneId) => {
  if (!node || typeof node !== 'object') return false
  if (node.type === 'group' && Array.isArray(node.panes)) return node.panes.includes(paneId)
  if (Array.isArray(node.children)) return node.children.some(ch => treeContainsPane(ch, paneId))
  return false
}

const findRootRowSplit = node => {
  if (!node || typeof node !== 'object') return null
  if (
    node.type === 'split'
    && node.orientation === 'row'
    && Array.isArray(node.children)
    && node.children.length >= 2
    && node.children.some(ch => treeContainsPane(ch, 'workspace'))
    && node.children.some(ch => !treeContainsPane(ch, 'workspace'))
  ) {
    return node
  }
  if (Array.isArray(node.children)) {
    for (const ch of node.children) {
      const found = findRootRowSplit(ch)
      if (found) return found
    }
  }
  return null
}

const findGroupWithPane = (node, paneId) => {
  if (!node || typeof node !== 'object') return null
  if (node.type === 'group' && Array.isArray(node.panes) && node.panes.includes(paneId)) return node
  if (Array.isArray(node.children)) {
    for (const ch of node.children) {
      const found = findGroupWithPane(ch, paneId)
      if (found) return found
    }
  }
  return null
}

const treeHasBrokenThreeColLayout = rawJson => {
  if (!rawJson || typeof rawJson !== 'string') return false
  try {
    const parsed = JSON.parse(rawJson)
    const sessGrp = findGroupWithPane(parsed, SESSIONS_PANE_ID)
    if (sessGrp && (sessGrp.minimized || (Array.isArray(sessGrp.panes) && sessGrp.panes.includes('terminal')))) {
      return true
    }
    const row = findRootRowSplit(parsed)
    if (!row || !Array.isArray(row.weights)) return false
    const wsIdx = row.children.findIndex(ch => treeContainsPane(ch, 'workspace'))
    return wsIdx >= 0 && Number(row.weights[wsIdx]) < 0.35
  } catch {
    return false
  }
}

const paneStatesHasBloatedWidths = rawJson => {
  if (!rawJson || typeof rawJson !== 'string') return false
  try {
    const pObj = JSON.parse(rawJson)
    if (!pObj || typeof pObj !== 'object') return false
    if (typeof pObj[LANE_DECK_PANE_ID]?.widthOverride === 'number' && pObj[LANE_DECK_PANE_ID].widthOverride > 560) return true
    return [SESSIONS_PANE_ID, BOTS_PANE_ID, 'chat-sidebar'].some(id => typeof pObj[id]?.widthOverride === 'number' && pObj[id].widthOverride > 350)
  } catch {
    return false
  }
}

/** Repair corrupted 3-column layout trees where legacy `dock.enforce: true` + `placement: 'right'`
 *  decayed `workspace` flex weight to ~0.01, un-collapsed the right-side `TERMINAL` rail, or stacked
 *  `terminal` inside `grp-sessions` and minimized the left `SESSIONS` column. */
export function healThreeColumnLayoutTree(win = typeof window !== 'undefined' ? window : null) {
  const storage = getDesktopStorage(win)
  if (!storage) return false
  try {
    const alreadyMigrated = storage.getItem(THREE_COL_LAYOUT_HEALED_KEY) === '1'
    let healedPrimaryTree = false
    let healedAny = false

    const normalizeGroups = (node, collapseTerminal) => {
      if (!node || typeof node !== 'object') return false
      let mutated = false
      if (node.type === 'group' && Array.isArray(node.panes)) {
        if (node.panes.includes(SESSIONS_PANE_ID) && node.panes.includes('terminal')) {
          node.panes = node.panes.filter(p => p !== 'terminal')
          if (node.active === 'terminal') node.active = SESSIONS_PANE_ID
          mutated = true
        }
        if (
          collapseTerminal
          && node.panes.includes('terminal')
          && !node.panes.includes('workspace')
          && !node.panes.includes(SESSIONS_PANE_ID)
          && !node.panes.includes(LANE_DECK_PANE_ID)
          && !node.minimized
        ) {
          node.minimized = true
          mutated = true
        }
        if (
          (node.panes.includes('workspace') || node.panes.includes(LANE_DECK_PANE_ID) || node.panes.includes(SESSIONS_PANE_ID))
          && node.minimized
        ) {
          node.minimized = false
          mutated = true
        }
      }
      if (Array.isArray(node.children)) {
        for (const ch of node.children) {
          if (normalizeGroups(ch, collapseTerminal)) mutated = true
        }
      }
      return mutated
    }

    for (const suffix of ['', '.simple']) {
      const treeKey = `hermes.desktop.layoutTree.v2${suffix}`
      const raw = storage.getItem(treeKey)
      let wsCrushed = false
      let sessBroken = false
      if (raw) {
        let tree = null
        try { tree = JSON.parse(raw) } catch { tree = null }
        const row = findRootRowSplit(tree)
        const sessGrp = findGroupWithPane(tree, SESSIONS_PANE_ID)
        sessBroken = Boolean(sessGrp && (sessGrp.minimized || (Array.isArray(sessGrp.panes) && sessGrp.panes.includes('terminal'))))
        if (tree && row && Array.isArray(row.children)) {
          const weights = Array.isArray(row.weights) ? row.weights : []
          const wsIdx = row.children.findIndex(ch => treeContainsPane(ch, 'workspace'))
          const deckIdx = row.children.findIndex(ch => treeContainsPane(ch, LANE_DECK_PANE_ID))
          const sessIdx = row.children.findIndex(ch => treeContainsPane(ch, SESSIONS_PANE_ID))
          const wsWeight = wsIdx >= 0 ? Number(weights[wsIdx]) : 1
          const deckWeight = deckIdx >= 0 ? Number(weights[deckIdx]) : 1
          const sessWeight = sessIdx >= 0 ? Number(weights[sessIdx]) : 1
          wsCrushed = wsIdx >= 0 && (!Number.isFinite(wsWeight) || wsWeight < 0.35)
          const deckCrushed = deckIdx >= 0 && (!Number.isFinite(deckWeight) || deckWeight < 0.12)
          const sessCrushed = sessIdx >= 0 && (!Number.isFinite(sessWeight) || sessWeight < 0.2)
          if (!alreadyMigrated || wsCrushed || deckCrushed || sessCrushed || sessBroken) {
            const hadTerminalBefore = treeContainsPane(tree, 'terminal')
            normalizeGroups(tree, !alreadyMigrated || wsCrushed || sessBroken)
            if (hadTerminalBefore && !treeContainsPane(tree, 'terminal')) {
              row.children.push({
                type: 'group',
                id: 'grp-terminal',
                panes: ['terminal'],
                active: 'terminal',
                minimized: true
              })
            }
            row.weights = row.children.map(ch => {
              if (treeContainsPane(ch, 'workspace')) return 1.36
              if (treeContainsPane(ch, LANE_DECK_PANE_ID)) return 0.70
              if (treeContainsPane(ch, SESSIONS_PANE_ID)) return 0.50
              return 0.5
            })
            storage.setItem(treeKey, JSON.stringify(tree))
            healedAny = true
            if (suffix === '') healedPrimaryTree = true
          }
        }
      }

      if (!alreadyMigrated || wsCrushed || sessBroken) {
        const paneStatesKey = `hermes.desktop.paneStates.v1${suffix}`
        try {
          const pRaw = storage.getItem(paneStatesKey)
          if (pRaw) {
            const pObj = JSON.parse(pRaw)
            if (pObj && typeof pObj === 'object' && !Array.isArray(pObj)) {
              let pMutated = false
              const deckSt = pObj[LANE_DECK_PANE_ID]
              if (deckSt && typeof deckSt === 'object' && typeof deckSt.widthOverride === 'number') {
                delete deckSt.widthOverride
                pMutated = true
              }
              for (const leftId of [SESSIONS_PANE_ID, BOTS_PANE_ID, 'chat-sidebar']) {
                const st = pObj[leftId]
                if (st && typeof st === 'object' && typeof st.widthOverride === 'number' && st.widthOverride > 350) {
                  st.widthOverride = 332
                  pMutated = true
                }
              }
              if (pMutated) {
                storage.setItem(paneStatesKey, JSON.stringify(pObj))
                healedAny = true
                if (suffix === '') healedPrimaryTree = true
              }
            }
          }
        } catch {}
        for (const shareKey of [`hermes.desktop.paneShare.v1${suffix}`, `hermes.desktop.paneSharePartners.v1${suffix}`]) {
          try {
            const sRaw = storage.getItem(shareKey)
            if (!sRaw) continue
            const sObj = JSON.parse(sRaw)
            if (sObj && typeof sObj === 'object' && LANE_DECK_PANE_ID in sObj) {
              delete sObj[LANE_DECK_PANE_ID]
              storage.setItem(shareKey, JSON.stringify(sObj))
              healedAny = true
            }
          } catch {}
        }
        const collapsedKey = `hermes.desktop.collapsedTreeSides.v1${suffix}`
        try {
          let sides = []
          const cRaw = storage.getItem(collapsedKey)
          if (cRaw) {
            const parsed = JSON.parse(cRaw)
            if (Array.isArray(parsed)) sides = parsed.filter(s => typeof s === 'string' && s)
          }
          const hadLeft = sides.includes('left')
          const hadRight = sides.includes('right')
          if (hadLeft || !hadRight) {
            sides = sides.filter(s => s !== 'left')
            if (!sides.includes('right')) sides.push('right')
            storage.setItem(collapsedKey, JSON.stringify(sides))
            healedAny = true
            if (suffix === '' && raw) healedPrimaryTree = true
          }
        } catch {}
      }
    }

    if (!alreadyMigrated) {
      storage.setItem(THREE_COL_LAYOUT_HEALED_KEY, '1')
    }

    if (healedPrimaryTree && typeof win.location?.reload === 'function') {
      // Prevent late plugin/pane registrations on the unloading page from re-persisting stale in-memory layout or widthOverrides
      try {
        const origSetItem = storage.setItem.bind(storage)
        storage.setItem = (k, v) => {
          if (typeof k === 'string') {
            if (k.startsWith('hermes.desktop.layoutTree.v2') && treeHasBrokenThreeColLayout(v)) return
            if (k.startsWith('hermes.desktop.paneStates.v1') && paneStatesHasBloatedWidths(v)) return
            if (k.startsWith('hermes.desktop.collapsedTreeSides.v1') && typeof v === 'string' && !v.includes('"right"')) return
          }
          return origSetItem(k, v)
        }
      } catch {}
      win.location.reload()
      return true
    }
    return healedAny
  } catch {
    return false
  }
}

const isHidden = () => typeof document !== 'undefined' && !!document.hidden

/** Mount or remove a `<style>` tag identified by `attr` / `datasetKey`. */
export function syncStyleTag(attr, datasetKey, css, enabled) {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function' || !document.head) return null
  const head = document.head
  const selector = `style[${attr}="true"]`
  let existing = typeof head.querySelector === 'function' ? head.querySelector(selector) : null
  if (!existing && Array.isArray(head.children)) {
    existing = head.children.find(n => n && (n.getAttribute?.(attr) === 'true' || (datasetKey && n.dataset?.[datasetKey] === 'true'))) || null
  }
  if (!enabled) {
    if (existing) {
      if (typeof existing.remove === 'function') existing.remove()
      else existing.parentNode?.removeChild?.(existing)
      if (Array.isArray(head.children)) {
        const idx = head.children.indexOf(existing)
        if (idx >= 0) head.children.splice(idx, 1)
      }
    }
    return null
  }
  if (existing) {
    existing.textContent = css
    return existing
  }
  const el = document.createElement('style')
  el.setAttribute?.(attr, 'true')
  if (el.dataset && datasetKey) el.dataset[datasetKey] = 'true'
  el.textContent = css
  head.appendChild?.(el)
  return el
}

export const syncInboxSelectionStyle = enabled =>
  syncStyleTag(INBOX_STYLE_ATTR, 'hermesInboxStyle', INBOX_SELECTION_CSS, enabled)

export const LANE_SESSIONS_STYLE_ATTR = 'data-hermes-lane-sessions-style'
const cssAttrVal = v => str(v).replace(/\\/g, '\\\\').replace(/"/g, '\\"')

export function buildLaneLinkedSidebarCss(laneSessionsByLane) {
  if (!laneSessionsByLane || typeof laneSessionsByLane !== 'object') return ''
  const ids = new Set()
  for (const info of Object.values(laneSessionsByLane)) {
    if (info?.primarySessionId) ids.add(str(info.primarySessionId).trim())
    if (Array.isArray(info?.threads)) {
      for (const th of info.threads) {
        if (th?.id) ids.add(str(th.id).trim())
      }
    }
  }
  ids.delete('')
  if (!ids.size) return ''
  const hideRules = []
  const notClauses = [HIDDEN_SIDEBAR_ROW_NOT]
  for (const id of ids) {
    const esc = cssAttrVal(id)
    hideRules.push(`[data-sidebar-session-id="${esc}"]`, `[data-sidebar-session-id$=":${esc}"]`)
    notClauses.push(`:not([data-sidebar-session-id="${esc}"])`, `:not([data-sidebar-session-id$=":${esc}"])`)
  }
  const combinedNot = notClauses.join('')
  return `${hideRules.join(',')}{display:none!important}`
    + `[data-session-pin-drop]:has([data-sidebar-session-id]):not(:has([data-sidebar-session-id]${combinedNot})),`
    + `[data-sessions-project]:not([data-sessions-mode]):has([data-sidebar-session-id]):not(:has([data-sidebar-session-id]${combinedNot})),`
    + `[data-sessions-project]:not([data-sessions-mode])[data-hermes-lane-project="true"]:not(:has([data-sidebar-session-id]${combinedNot})){display:none!important}`
}

const normLaneProjectKey = s => str(s).trim().toLowerCase().replace(/[^a-z0-9]+/g, '')

export function syncLaneLinkedSidebarStyle(laneSessionsByLane, laneNames = [], enabled = true) {
  if (typeof document !== 'undefined' && typeof document.querySelectorAll === 'function') {
    const known = new Set((Array.isArray(laneNames) ? laneNames : []).map(normLaneProjectKey).filter(Boolean))
    try {
      for (const el of document.querySelectorAll('[data-sessions-project]:not([data-sessions-mode])')) {
        if (!enabled || !known.size) {
          if (el.dataset?.hermesLaneProject) delete el.dataset.hermesLaneProject
          continue
        }
        const btn = typeof el.querySelector === 'function' ? el.querySelector('[data-slot="row-button"]') : null
        const label = normLaneProjectKey(btn?.textContent || '')
        if (label && known.has(label)) {
          if (el.dataset) el.dataset.hermesLaneProject = 'true'
          else el.setAttribute?.('data-hermes-lane-project', 'true')
        } else if (el.dataset?.hermesLaneProject) {
          delete el.dataset.hermesLaneProject
        }
      }
    } catch {}
  }
  const css = enabled ? buildLaneLinkedSidebarCss(laneSessionsByLane) : ''
  return syncStyleTag(LANE_SESSIONS_STYLE_ATTR, 'hermesLaneSessionsStyle', css, Boolean(enabled && css))
}

/** Run `tick` every `ms` while the window is visible, and `onShow` when it is shown again. Exported for tests. */
export function pollWhileVisible(ctx, tick, ms, onShow = tick) {
  ctx.setInterval(() => { if (!isHidden()) tick() }, ms)
  if (typeof document === 'undefined' || !document.addEventListener) return
  const onVis = () => { if (!isHidden()) onShow() }
  document.addEventListener('visibilitychange', onVis)
  ctx.onDispose?.(() => document.removeEventListener?.('visibilitychange', onVis))
}

// ── pure helpers (exported for tests) ───────────────────────────────────────

export function toUnixSec(v) {
  if (typeof v === 'number' && Number.isFinite(v)) return v > 1e11 ? Math.floor(v / 1000) : v
  const s = str(v).trim()
  if (!s) return 0
  if (/^\d+(\.\d+)?$/.test(s)) {
    const n = Number(s)
    return n > 1e11 ? Math.floor(n / 1000) : n
  }
  const ms = Date.parse(s)
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : 0
}

export function ago(sec, nowMs = Date.now()) {
  const t = toUnixSec(sec)
  if (!t) return ''
  const s = Math.max(0, Math.floor(nowMs / 1000 - t))
  if (s < 60) return 'now'
  if (s < 3600) return `${Math.floor(s / 60)}m`
  if (s < 86400) return `${Math.floor(s / 3600)}h`
  return `${Math.floor(s / 86400)}d`
}

/** Short poster label: "cron · Vast idle audit" → "cron". */
export function posterShort(poster) {
  return str(poster).split('·')[0].trim()
}

function mergeByKey(answers, pickArray, mapEntry) {
  const seen = new Set()
  const out = []
  for (const ans of answers || []) {
    const list = pickArray(ans)
    for (const raw of Array.isArray(list) ? list : []) {
      const mapped = mapEntry(raw, ans)
      if (!mapped || !mapped.key || seen.has(mapped.key)) continue
      seen.add(mapped.key)
      out.push(mapped.value)
    }
  }
  return out
}

/** Flatten per-gateway answers into one list: unread first, then newest, deduped across gateways. */
export function mergeItems(answers) {
  return mergeByKey(
    answers,
    a => a?.items,
    (item, { gateway, profile }) => {
      const sid = str(item && item.session_id).trim()
      const key = str(item && item.key).trim() || sid
      if (!sid) return null
      return { key, value: { ...item, session_id: sid, gateway, profile: item.profile || profile || 'default' } }
    }
  ).sort((a, b) => Number(!!b.unread) - Number(!!a.unread) || Number(b.updated_at) - Number(a.updated_at))
}

/** Global deduplication key for an Aurora ask or card hold across gateways. */
export function askDedupeKey(ask) {
  if (!ask || typeof ask !== 'object') return ''
  const rawAsk = str(ask.ask_id).trim()
  const cardId = str(ask.card_id || (rawAsk.startsWith('card:') ? rawAsk.slice(5) : '')).trim()
  const realAsk = rawAsk && !rawAsk.startsWith('card:') ? rawAsk : ''
  const reqId = str(ask.requestId || ask.request_id || ask.id || '').trim()
  return realAsk || cardId || reqId
}

export function fmtStaleAge(lastSyncedAt, now = Date.now()) {
  if (!Number.isFinite(lastSyncedAt) || lastSyncedAt <= 0) return ''
  const sec = Math.max(0, Math.floor((now - lastSyncedAt) / 1000))
  if (sec < 60) return 'just now'
  if (sec < 3600) return `${Math.floor(sec / 60)}m ago`
  return `${Math.floor(sec / 3600)}h ago`
}

function AsksStaleBanner({ asksMeta, onRetry, compact = false }) {
  if (!asksMeta || !asksMeta.stale) return null
  const age = fmtStaleAge(asksMeta.lastSyncedAt)
  const msg = age
    ? `Cached asks (last synced ${age}) · not live`
    : 'Cached asks · not live'
  return jsxs('div', {
    'data-slot': 'inbox-asks-stale-banner',
    role: 'status',
    style: {
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'space-between',
      gap: 8,
      padding: compact ? '4px 8px' : '6px 10px',
      borderRadius: 6,
      border: '1px solid color-mix(in srgb, #f59e0b 40%, var(--border))',
      background: 'color-mix(in srgb, #f59e0b 10%, transparent)',
      color: '#f59e0b',
      fontSize: compact ? '0.66rem' : '0.72rem',
      lineHeight: 1.3
    },
    children: [
      jsx('span', { children: msg }),
      onRetry
        ? jsx('button', {
            type: 'button',
            'data-action': 'retry-stale-asks',
            className: BTN,
            onClick: () => void onRetry(),
            style: {
              height: compact ? 18 : 22,
              padding: '0 7px',
              fontSize: compact ? '0.62rem' : '0.68rem',
              color: '#f59e0b',
              borderColor: 'color-mix(in srgb, #f59e0b 45%, var(--border))'
            },
            children: 'Retry'
          })
        : null
    ]
  })
}

/** True when an ask originates from the shared Aurora CP feed (global across gateways). */
export function isAuroraAsk(ask) {
  if (!ask || typeof ask !== 'object') return false
  const src = str(ask.source || ask.target).trim().toLowerCase()
  return !src || src === 'aurora'
}

function isAuthoritativeAuroraAnswer(ans, routed) {
  if (!ans || ans.failed || ans.asks_ok === false) return false
  if (ans.asks_configured === true) return true
  if (ans.asks_configured === false) return false
  return ans.gateway === routed || (Array.isArray(ans.asks) && ans.asks.some(isAuroraAsk))
}

/**
 * When at least one gateway in `answers` returned a live authoritative Aurora CP
 * ask list, drop stale cached Aurora asks carried by failed, unhealthy, or
 * not-yet-resolved gateway snapshots so resolved cards are never pinned alive by
 * an offline/timed-out secondary gateway.
 */
export function pruneStaleAuroraAsks(answers, { routed = LOCAL, liveGateways = null } = {}) {
  const list = Array.isArray(answers) ? answers : []
  const isLive = a => (!liveGateways || liveGateways.has(a.gateway)) && !a.failed && a.asks_ok !== false
  const hasAuthoritative = list.some(a => isLive(a) && isAuthoritativeAuroraAnswer(a, routed))
  if (!hasAuthoritative) return list
  return list.map(a => {
    if (isLive(a)) return a
    const asks = Array.isArray(a.asks) ? a.asks.filter(x => !isAuroraAsk(x)) : []
    return { ...a, asks }
  })
}

/** Flatten per-gateway Aurora asks, deduplicating globally by ask_id || card_id || requestId. */
export function mergeAsks(answers) {
  return mergeByKey(
    answers,
    a => a?.asks,
    (ask, { gateway, profile }) => {
      if (!ask || typeof ask !== 'object') return null
      const baseKey = askDedupeKey(ask)
      const sid = str(ask.session_id).trim()
      const dedupe = baseKey || (sid ? `${gateway}:${sid}` : '')
      if (!dedupe) return null
      return {
        key: dedupe,
        value: {
          ...ask,
          gateway: ask.gateway || gateway || LOCAL,
          profile: ask.profile || ask.owner?.profile || profile || 'default'
        }
      }
    }
  )
}

/** Flatten per-gateway active `pr` social sessions, deduped globally by session_id. */
export function mergeSocialSessions(answers) {
  return mergeByKey(
    answers,
    a => a?.social_sessions,
    (s, { gateway, profile }) => {
      if (!s || typeof s !== 'object') return null
      const sid = str(s.session_id || s.id).trim()
      if (!sid) return null
      return {
        key: sid,
        value: {
          ...s,
          session_id: sid,
          gateway: s.gateway || gateway || LOCAL,
          profile: s.profile || profile || 'default'
        }
      }
    }
  )
}

/** Owner route for an item on another gateway; null = the routed gateway. */
export function routeFor(item, routed, gateways) {
  const profile = item.profile || 'default'
  const gateway = item.gateway || routed
  if ((!item.gateway || item.gateway === routed) && profile === 'default') return null
  const kind = (gateways || []).find(g => g.id === gateway)?.kind
  return { connectionId: gateway, mode: kind === 'local' ? 'local' : 'remote', profile, targetProfile: profile }
}

export function restOpts(item, routed, extra = {}) {
  return item.gateway && item.gateway !== routed ? { ...extra, connectionId: item.gateway } : extra
}

/** REST path for an item action on its own profile (the gateway's root dashboard serves all profiles). */
export function itemPath(item, action) {
  const p = item.profile && item.profile !== 'default' ? `?profile=${encodeURIComponent(item.profile)}` : ''
  return `/items/${encodeURIComponent(item.session_id)}/${action}${p}`
}

/** A v4 UUID (crypto.randomUUID exists only in secure contexts). */
export function uuid() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  const b = new Uint8Array(16)
  if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') crypto.getRandomValues(b)
  else for (let i = 0; i < 16; i++) b[i] = Math.floor(Math.random() * 256)
  b[6] = (b[6] & 0x0f) | 0x40
  b[8] = (b[8] & 0x3f) | 0x80
  const h = Array.from(b, x => x.toString(16).padStart(2, '0')).join('')
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`
}

// Core's isUnroutedRestPath: the gateway has no such route (pre-fence runtime).
const unroutedRest = e => /no such api endpoint|endpoint is likely missing/i.test(str(e && e.message ? e.message : e))

/** One fenced session write, core's protocol (web_server_sessions.py::_mutate_session_request,
 *  desktop sdk setPersistedSessionHidden): read the session's mutation snapshot on the same
 *  connection, then PATCH with request_id + expected_revision (+ expected_generation). */
export async function patchSessionFenced(api, item, via, payload) {
  const profile = item.profile && item.profile !== 'default' ? item.profile : ''
  const q = profile ? `?profile=${encodeURIComponent(profile)}` : ''
  const path = `/api/sessions/${encodeURIComponent(item.session_id)}`
  let snap
  try {
    snap = await api({ ...via, path: `${path}/mutation-snapshot${q}` })
  } catch (e) {
    if (unroutedRest(e)) return api({ ...via, path: `${path}${q}`, method: 'PATCH', body: payload })
    throw e
  }
  const ok = n => Number.isSafeInteger(n) && n >= 0
  if (!snap || snap.exists !== true || !ok(snap.runtime_revision) || !ok(snap.runtime_generation)) {
    throw new Error('Session mutation snapshot unavailable')
  }
  const body = {
    ...payload,
    request_id: uuid(),
    expected_revision: snap.runtime_revision,
    expected_generation: snap.runtime_generation,
    ...(profile ? { profile } : {})
  }
  return api({ ...via, path: `${path}${q}`, method: 'PATCH', body })
}

export function itemFor(items, sessionId) {
  if (!sessionId) return null
  return items.find(i => i.session_id === sessionId) || null
}

/** The message ⌘⇧A opens after archiving `item`: the one below it, else the
 *  top of what's left; null when it was the last one (core steps on). */
export function nextItemAfter(items, item) {
  const rest = items.filter(i => i !== item)
  if (!rest.length) return null
  const at = items.indexOf(item)
  return (at >= 0 && items[at + 1]) || rest[0]
}

const ARCHIVE = { id: 'archive', label: 'Archive', icon: 'archive', kind: 'archive' }
// Owner reports a card as noise: archive + mute its poster family + file a five-whys Kanban card.
const JUNK = { id: 'junk', label: 'Junk (mute poster, file five-whys)', icon: 'trash', kind: 'junk' }
const IS_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(str(navigator.platform || navigator.userAgent))

/** The bar's buttons for an item: the type's actions (primary first), then Archive.
 *  Items missing an `actions` array safely fall back to [Archive]. */
export function barActions(item) {
  const acts = Array.isArray(item && item.actions) ? item.actions.filter(a => a && a.id && a.id !== 'archive') : []
  const primary = acts.filter(a => a.style === 'primary')
  return [...primary, ...acts.filter(a => a.style !== 'primary'), ARCHIVE]
}

/** Digit 1–9 of a bare ⌥/Alt+digit chord (by physical key), else 0. */
export function actionKeyDigit(e) {
  if (!e || !e.altKey || e.metaKey || e.ctrlKey || e.shiftKey || e.repeat) return 0
  if (e.isComposing || e.key === 'Process' || e.keyCode === 229) return 0
  const m = /^Digit([1-9])$/.exec(str(e.code))  // not Numpad: Windows Alt-codes
  return m ? Number(m[1]) : 0
}

const isEditable = el =>
  !!el && (!!el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(str(el.tagName)))

/** True when the user dragged a non-empty text selection inside `e.currentTarget` (suppress accidental click-toggle). */
function hasSelectionWithin(e) {
  if (!e || typeof window === 'undefined' || typeof window.getSelection !== 'function') return false
  const sel = window.getSelection()
  if (!sel || sel.isCollapsed || !str(sel).trim()) return false
  const root = e.currentTarget
  if (!root || typeof root.contains !== 'function') return false
  return Boolean((sel.anchorNode && root.contains(sel.anchorNode)) || (sel.focusNode && root.contains(sel.focusNode)))
}

/** Select all readable text inside `scope`. */
export function selectElementText(scope) {
  if (!scope || typeof window === 'undefined' || typeof window.getSelection !== 'function') return false
  if (typeof document === 'undefined' || typeof document.createRange !== 'function') return false
  const sel = window.getSelection()
  if (!sel) return false
  const range = document.createRange()
  range.selectNodeContents(scope)
  sel.removeAllRanges()
  sel.addRange(range)
  return true
}

/** Select all readable card text inside the active Attention Inbox stage container. */
export function selectAttentionStageText(pageEl) {
  if (!pageEl || typeof pageEl.querySelector !== 'function') return false
  const scope = pageEl.querySelector('[data-slot="attention-stage"] [data-slot="attention-card-detail"]')
    || pageEl.querySelector('[data-slot="attention-stage"]')
  return selectElementText(scope)
}

/** Scope Mod+A (when not inside an editable input/textarea) to `e.currentTarget`. */
export function onScopedSelectAllKeyDown(e) {
  if (!e || e.defaultPrevented) return
  if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && str(e.key).toLowerCase() === 'a' && !isEditable(e.target)) {
    if (selectElementText(e.currentTarget)) e.preventDefault()
  }
}

const isInteractiveTarget = el => {
  if (isEditable(el)) return true
  if (!el) return false
  const tag = str(el.tagName).toUpperCase()
  if (tag === 'BUTTON' || tag === 'A' || tag === 'SUMMARY') return true
  if (typeof el.closest === 'function') {
    return !!el.closest('button, a[href], summary, [role="button"], [role="link"], [role="menuitem"], [role="option"], [role="tab"], [role="dialog"], [role="alertdialog"]')
  }
  return false
}

const VALID_CHOICE_ACTIONS = new Set(['release', 'retry', 'archive', 'keep_parked', 'select_value'])

const recommendedInboxAction = (entry, selectedMap) => {
  if (!entry || !entry.raw) return null
  const actions = entry.category === 'tweets' ? socialBarActions(entry.raw, selectedMap) : barActions(entry.raw)
  const recId = str(entry.recommended?.id || entry.recommended?.choice_id).trim()
  return (recId && actions.find(a => a && a.id === recId)) || actions[0] || null
}

// What ⌥1…⌥9 type on a US Mac layout; Alt+digit elsewhere reports the digit.
const US_OPTION_DIGITS = '¡™£¢∞§¶•ª'

/** In an editable, claim ⌥n only when it would type the US Option character or
 *  the digit itself: on German/French/Nordic layouts ⌥5…⌥9 type [ ] | { } @ ~. */
export function keyCharAllowed(e, n) {
  if (!isEditable(e && e.target)) return true
  const k = str(e.key)
  return k === String(n) || k === US_OPTION_DIGITS[n - 1]
}

/** Initial editor text for an input action: the field it edits, else empty. */
export function inputDefault(item, action, selected) {
  const f = action && action.input && action.input.field
  if (f) return str(item && item.fields && item.fields[f])
  // Edit & post on a social card starts from the selected option.
  const sel = action && action.input && socialOptions(item).length ? selectedOption(item, selected) : null
  return sel ? sel.text : ''
}

/** A bare 1–9 (no modifiers, not typed into an editable): select that option. */
export function optionKeyDigit(e) {
  if (!e || e.altKey || e.metaKey || e.ctrlKey || e.shiftKey || e.repeat || e.isComposing) return 0
  if (isEditable(e.target)) return 0
  const m = /^Digit([1-9])$/.exec(str(e.code))
  return m ? Number(m[1]) : 0
}

/** Length in code points (what the server's len() counts; emoji are 1, not 2). */
export const charCount = v => [...str(v)].length

export function counterText(value, max) {
  const n = charCount(value)
  return max ? `${n}/${max}` : `${n}`
}

// ── social cards (::social-card directive) ──────────────────────────────────

const DRAFT_TEXT_TYPES = new Set(['bsky-reply-draft', 'x-reply-draft'])
const KEEP_SHOWN = 3

/** The card's turns, or null when it has no valid `thread` field. */
export function parseThread(item) {
  let turns
  try {
    turns = JSON.parse(str(item && item.fields && item.fields.thread))
  } catch {
    return null
  }
  if (!Array.isArray(turns) || !turns.length || !turns.every(t => t && typeof t === 'object' && typeof t.text === 'string')) return null
  return turns.map(t => ({ author: str(t.author), self: !!t.self, text: t.text, url: safeUrl(t.url), target: !!t.target }))
}

/** http(s) URLs only (thread data is untrusted). */
export function safeUrl(u) {
  const v = str(u).trim()
  return /^https?:\/\/[^\s"'<>]+$/i.test(v) ? v : ''
}

/** Earlier turns fold away once there are more than KEEP_SHOWN + 1. */
export function foldTurns(turns) {
  if (turns.length <= KEEP_SHOWN + 1) return { folded: [], shown: turns }
  return { folded: turns.slice(0, -KEEP_SHOWN), shown: turns.slice(-KEEP_SHOWN) }
}

/** The option number an action posts (`post` = 1, `post_2`/`choose_2`/`send_2` = 2), else 0. */
export function optionOfAction(action) {
  const id = str(action && action.id)
  if (id === 'post') return 1
  const m = /^(?:post|choose|send)_([1-9])$/.exec(id)
  return m ? Number(m[1]) : 0
}

/** [{n, text, angle, action}] for the card's reply options, in order. */
export function socialOptions(item) {
  const f = (item && item.fields) || {}
  const acts = Array.isArray(item && item.actions) ? item.actions : []
  const out = []
  for (let n = 1; n <= 9; n++) {
    let text = f[`option_${n}`]
    if (n === 1 && text == null && DRAFT_TEXT_TYPES.has(str(item && item.type))) text = f.text
    if (typeof text !== 'string' || !text.trim()) continue
    out.push({ n, text, angle: str(f[`option_${n}_angle`]), action: acts.find(a => optionOfAction(a) === n) || null })
  }
  return out
}

/** The selected option for a card (default the first). */
export function selectedOption(item, selected) {
  const opts = socialOptions(item)
  if (!opts.length) return null
  const want = selected && item ? selected[item.session_id] : undefined
  return opts.find(o => o.n === want) || opts[0]
}

/** Bar buttons with a selection: the per-option buttons collapse into the selected one (primary). */
export function socialBarActions(item, selected) {
  const base = barActions(item)
  const opts = socialOptions(item).filter(o => o.action)
  if (opts.length < 2) return base
  const sel = selectedOption(item, selected)
  const pick = sel && sel.action ? { ...sel.action, style: 'primary' } : null
  const rest = base.filter(a => !optionOfAction(a))
  return pick ? [pick, ...rest] : rest
}

/** Sources field: JSON [{label,url}] or "label: url" lines. */
export function parseSources(raw) {
  const v = str(raw).trim()
  if (!v) return []
  try {
    const j = JSON.parse(v)
    if (Array.isArray(j)) return j.filter(x => x && typeof x === 'object').map(x => ({ label: str(x.label || x.url), url: safeUrl(x.url) })).filter(x => x.label)
  } catch {}
  return v.split('\n').map(l => l.trim()).filter(Boolean).map(l => {
    const m = /^(.*?):?\s*(https?:\/\/\S+)$/.exec(l)
    return m ? { label: m[1] || m[2], url: safeUrl(m[2]) } : { label: l, url: '' }
  })
}

const PLATFORM = t => (str(t).startsWith('bsky') || str(t).startsWith('bluesky') ? 'Bluesky' : str(t).startsWith('x-') ? 'X' : '')

/** "Bluesky · reply draft" style header label, without repeating the platform. */
export function kindLabel(item) {
  const plat = PLATFORM(item && item.type)
  const label = str(item && item.type_label).trim()
  if (!plat) return label
  if (!label) return plat
  return label.toLowerCase().startsWith(plat.toLowerCase()) ? label : `${plat} · ${label}`
}

/** True when an Inbox item represents a tweet / Bluesky / social post or reply card. */
export function isSocialItem(item) {
  if (!item || typeof item !== 'object') return false
  const t = str(item.type).trim().toLowerCase()
  const k = str(item.key).trim().toLowerCase()
  if (/^(?:x-|bsky-|bluesky-|social-)/.test(t) || /^(?:x-|bsky-|bluesky-|social-)/.test(k)) return true
  return Boolean(parseThread(item))
}

/** True when an action on a social card publishes publicly and should use the 5-second Undo Toast. */
export function isLiveSocialPublishAction(entry, action) {
  if (!entry || !action) return false
  if (entry.category !== 'tweets' && !isSocialItem(entry.raw || entry)) return false
  const id = str(action.id).trim().toLowerCase()
  if (optionOfAction(action) > 0) return true
  if (id === 'post' || id === 'publish' || id === 'send' || id === 'approve') return true
  if (action.confirm) return true
  if (id === 'edit' && (action.kind === 'resolve' || /post|reply|publish|send/i.test(str(action.label)))) return true
  return false
}

// ── Unified Attention Inbox normalization ───────────────────────────────────

const HANDSON_ASK_KINDS = new Set(['physical_step', 'user_terminal'])
const HANDSON_HOLD_KINDS = new Set(['human_physical_step', 'capability_tcc', 'auth_revoked'])

function ensureRecommended(rec, fallback) {
  const r = rec && typeof rec === 'object' ? rec : {}
  const id = str(r.id || r.choice_id || fallback.id || 'approve').trim() || 'approve'
  const choiceId = str(r.choice_id || r.id || fallback.choice_id || id).trim() || id
  const label = str(r.label || fallback.label || 'Accept recommended').trim() || 'Accept recommended'
  const why = str(r.why || r.reason || fallback.why || 'Recommended action proposed by Hermes.').trim() || 'Recommended action proposed by Hermes.'
  const action = str(r.action || fallback.action || '').trim() || undefined
  return { id, choice_id: choiceId, label, why, ...(action ? { action } : {}) }
}

function normalizeInboxEntry(item) {
  const gw = str(item.gateway || LOCAL)
  const profile = str(item.profile || 'default')
  const sid = str(item.session_id)
  const social = isSocialItem(item)
  const interaction = str(item.ask && item.ask.interaction).trim().toLowerCase()
  const category = social
    ? 'tweets'
    : interaction === 'approval'
      ? 'decisions'
      : interaction === 'physical' || interaction === 'credential'
        ? 'handson'
        : 'proposals'

  const baseArchetype = social
    ? kindLabel(item) || 'Social Post'
    : (str(item.type_label).trim() && item.type !== 'default'
        ? str(item.type_label).trim()
        : category === 'decisions'
          ? 'Approval'
          : category === 'handson'
            ? 'Hands-On'
            : 'Proposal')
  const riffCount = Number(item.riff_count) || 0
  const drafting = !!item.drafting
  const archetypeLabel = drafting
    ? `${baseArchetype} · Drafting…`
    : riffCount > 0
      ? `${baseArchetype} · v${1 + riffCount}`
      : baseArchetype

  const f = (item && item.fields) || {}
  const turns = parseThread(item)
  const targetTurn = turns ? (turns.find(t => t.target && !t.self) || turns.find(t => !t.self)) : null
  const origin = social
    ? (targetTurn && targetTurn.author
        ? `pr · ${str(targetTurn.author).replace(/\.bsky\.social$/, '')}`
        : f.handle || f.account
          ? `pr · ${str(f.handle || f.account)}`
          : posterShort(item.poster) || 'pr')
    : str(item.poster).trim() || gw

  const primary = socialBarActions(item, {})[0] || barActions(item)[0] || ARCHIVE
  const fallbackWhy =
    str(f.recommendation_why).trim() ||
    str(f.option_1_angle).trim() ||
    str(f.grounding).trim() ||
    str(item.ask && item.ask.why_human).trim() ||
    str(item.prompt_label).trim() ||
    str(item.accept_prompt).trim() ||
    'Recommended action proposed by Hermes.'
  const recommended = ensureRecommended(item.recommended, {
    id: primary.id || 'archive',
    choice_id: primary.id || 'archive',
    label: str(primary.label || item.prompt_label || 'Archive').trim() || 'Archive',
    why: fallbackWhy
  })

  const unblocks = Number(item.unblocks_count) || 0
  const impact = str(item.impact).trim() || (
    unblocks > 0
      ? `Unblocks ${unblocks} card${unblocks === 1 ? '' : 's'}`
      : social
        ? 'Public post'
        : category === 'decisions'
          ? 'Awaiting approval'
          : category === 'handson'
            ? 'Needs hands-on step'
            : 'Proposal'
  )

  const isWeekly = isWeeklyDraftsItem(item)
  const situation = str(
    item.situation ||
    f.summary ||
    (isWeekly ? (item.title || `Weekly X drafts (${str(f.week || 'upcoming week')})`) : (item.body || f.text || item.title)) ||
    'Hermes prepared an item for your review.'
  ).trim()
  const tried = str(
    item.tried ||
    f.grounding ||
    (isWeekly
      ? 'Drafted weekly X queue in QUEUE.md. Review each tweet below to approve, skip, or request changes.'
      : social
        ? 'Drafted grounded reply options from conversation context.'
        : 'Validated context before posting to your Inbox.')
  ).trim()
  const ifSkipped = str(
    item.if_skipped ||
    item.ifSkipped ||
    (isWeekly
      ? 'Drafts stay unapproved [ ]; approved items still get per-slot review ~24h before posting.'
      : social
        ? 'Nothing is published unless you approve.'
        : 'Remains in Inbox; no changes are applied.')
  ).trim()
  const evidence = Array.isArray(item.evidence) ? item.evidence : parseSources(f.sources)
  const updatedAt = toUnixSec(item.updated_at ?? item.created_at)
  const createdAt = toUnixSec(item.created_at ?? item.updated_at)

  return {
    uid: `inbox:${gw}:${sid}`,
    kind: 'inbox',
    category,
    archetypeLabel,
    gateway: gw,
    profile,
    session_id: sid,
    title: str(item.title).trim() || firstLine(f.summary || f.text || f.option_1) || 'Untitled proposal',
    origin,
    impact,
    recommended,
    situation,
    tried,
    ifSkipped,
    evidence,
    peekMessages: Array.isArray(item.peek_messages) ? item.peek_messages : [],
    latestAssistantText: str(item.latest_assistant_text || ''),
    drafting,
    riffCount,
    lastRiffPrompt: str(item.last_riff_prompt || ''),
    workerSessionId: str(item.worker_session_id || '').trim() || null,
    peekSessionId: str(item.peek_session_id || item.worker_session_id || sid).trim(),
    unread: !!item.unread,
    urgent: !!item.unread || category === 'handson' || category === 'decisions',
    updated_at: updatedAt,
    created_at: createdAt,
    raw: item
  }
}

const BOILERPLATE_IF_SKIPPED_RE = /^(?:card remains parked waiting on your input|remains in inbox;\s*no changes are applied|nothing is published unless you approve|draft remains unpublished in your pr session|draft stays unpublished until you approve(?:\s+or\s+archive)?|drafts stay unapproved \[ \];\s*approved items still get per-slot review ~24h before posting)\.?$/i

export function isBoilerplateIfSkipped(value) {
  const s = str(value).trim()
  return !s || BOILERPLATE_IF_SKIPPED_RE.test(s)
}

function normalizeAskEntry(ask) {
  const gw = str(ask.gateway || ask.owner?.connectionId || LOCAL)
  const profile = str(ask.profile || ask.owner?.profile || 'default')
  const rawAskId = str(ask.ask_id).trim()
  const cardId = str(ask.card_id || (rawAskId.startsWith('card:') ? rawAskId.slice(5) : '')).trim() || null
  const askId = rawAskId && !rawAskId.startsWith('card:') ? rawAskId : null
  const requestId = str(ask.requestId || ask.request_id || rawAskId || (cardId ? `card:${cardId}` : '') || ask.id || '').trim()
  const sessionId = str(ask.session_id || ask.owner?.storedSessionId || '').trim()
  const askKind = str(ask.ask_kind || ask.kind || '').trim().toLowerCase()
  const holdKind = str(ask.hold_kind || ask.hold?.kind || ask.reason_kind || '').trim().toLowerCase()
  const peekMessages = Array.isArray(ask.peek_messages) ? ask.peek_messages : []
  const workerSessionId = str(ask.worker_session_id || '').trim() || null
  const peekSessionId = str(ask.peek_session_id || workerSessionId || sessionId).trim()
  const updatedAt = toUnixSec(ask.updated_at ?? ask.created_at)
  const createdAt = toUnixSec(ask.created_at ?? ask.updated_at)
  const dedupe = askDedupeKey(ask) || `${gw}:${sessionId}`
  const baseEntry = {
    uid: `ask:${dedupe}`,
    kind: 'ask',
    gateway: gw,
    profile,
    session_id: sessionId,
    ask_id: askId,
    card_id: cardId,
    requestId,
    ask_kind: askKind,
    hold_kind: holdKind,
    evidence: Array.isArray(ask.evidence) ? ask.evidence : [],
    workerSessionId,
    peekSessionId,
    peekMessages,
    latestAssistantText: str(ask.latest_assistant_text || ''),
    drafting: false,
    unread: ask.unread !== false,
    urgent: true,
    updated_at: updatedAt,
    created_at: createdAt,
    raw: ask
  }

  const interaction = str(ask.interaction || '').trim().toLowerCase()
  const isHandsOn =
    ask.category === 'handson' ||
    (ask.category !== 'decisions' &&
      (HANDSON_ASK_KINDS.has(askKind) ||
        HANDSON_HOLD_KINDS.has(holdKind) ||
        HANDSON_HOLD_KINDS.has(askKind) ||
        interaction === 'physical' ||
        interaction === 'credential'))
  const lane = str(ask.lane || ask.repo || ask.board || 'default').trim() || 'default'
  const unblocksCount = Number(ask.unblocks_count ?? ask.unblocksCount ?? 0) || 0
  const title = str(ask.title || firstLine(ask.question) || (cardId ? `Card ${cardId}` : 'Needs your decision')).trim()
  const question = str(ask.question || '').trim()
  const upRec = ask.recommendation && typeof ask.recommendation === 'object' ? ask.recommendation : null
  const recChoiceId = str(ask.recommended_choice_id || upRec?.choice_id || upRec?.id || '').trim()
  const choices = (Array.isArray(ask.choices) ? ask.choices : [])
    .filter(c => c && typeof c === 'object' && str(c.id || c.choice_id).trim())
    .map(c => {
      const id = str(c.id || c.choice_id).trim()
      return {
        id,
        choice_id: id,
        label: str(c.label || c.name || c.title || id).trim() || id,
        consequence: str(c.consequence || c.description || c.explain || c.detail || '').trim(),
        cost_estimate: str(c.cost_estimate || '').trim(),
        reason: str(c.reason || '').trim(),
        action: str(c.action || c.choice_action || '').trim(),
        effect: str(c.effect || '').trim(),
        recommended: Boolean(c.recommended || (recChoiceId && id === recChoiceId))
      }
    })
  const picked = choices.find(c => c.recommended) || choices[0] || null
  const fallbackWhy = str(
    upRec?.why ||
      upRec?.reason ||
      picked?.consequence ||
      ask.why_human ||
      ask.unblock_effect ||
      firstLine(question) ||
      (isHandsOn ? 'Complete this hands-on step so the worker can resume.' : 'Discuss with Hermes inline to unblock waiting work.')
  ).trim()
  const recommended = picked
    ? ensureRecommended(upRec, { id: picked.id, choice_id: picked.id, action: picked.action, label: picked.label, why: fallbackWhy })
    : isHandsOn
      ? {
          id: str(upRec?.choice_id || upRec?.id || 'release').trim() || 'release',
          choice_id: str(upRec?.choice_id || '').trim() || null,
          action: str(upRec?.action || 'release').trim() || 'release',
          label: str(upRec?.label || ask.unblock_effect || 'Run / Verify & Unblock').trim() || 'Run / Verify & Unblock',
          why: fallbackWhy
        }
      : {
          id: str(upRec?.id || 'open_discuss').trim() || 'open_discuss',
          choice_id: null,
          action: upRec?.action === 'open_nuance' ? 'open_nuance' : 'open_discuss',
          label: str(upRec?.label && upRec.label !== title ? upRec.label : 'Discuss with Hermes').trim() || 'Discuss with Hermes',
          why: fallbackWhy
        }
  const rawSteps = [ask.step_list, ask.steps, ask.context?.steps, ask.user_steps, ask.context?.user_steps].find(a => Array.isArray(a) && a.length > 0) || []
  const stepList = ask.attention_normalized && Array.isArray(ask.step_list)
    ? ask.step_list
    : rawSteps.map(s => str(typeof s === 'string' ? s : s?.text || s?.step || s?.label || '').replace(/^\s*(?:\d+[.)]\s+|[-*•]\s+)/, '').trim()).filter(Boolean)
  const stepInstructions = str(ask.step_instructions ?? ask.instructions ?? ask.context?.instructions ?? '').trim()
  const situation = ask.attention_normalized
    ? str(ask.situation || '')
    : str(ask.situation || ask.scope?.markdown || question || title || 'Worker needs your input to continue.').trim()
  const actionQuestion = ask.attention_normalized
    ? str(ask.action_question || '')
    : str(ask.action_question || (!stepList.length && !stepInstructions && question && question !== title && question !== situation ? question : '')).trim()

  const rawCtx = ask.context && typeof ask.context === 'object' ? ask.context : {}
  const rawCardHolds = Array.isArray(ask.card?.active_holds)
    ? ask.card.active_holds
    : Array.isArray(ask.card?.holds)
      ? ask.card.holds
      : []
  const holdCreators = rawCardHolds.map(h => str(h?.created_by || '').trim().toLowerCase()).filter(Boolean)
  const explicitSource = str(ask.ask_source || rawCtx.ask_source || '').trim().toLowerCase()
  const escCat = str(rawCtx.escalation_category || '').trim().toLowerCase()
  const askSource = ['vetter', 'system', 'worker'].includes(explicitSource)
    ? explicitSource
    : (
        str(rawCtx.vetter_rationale || '').trim()
        || ['vetter_fallback', 'vetter_recalled', 'loop_escalation', 'spend_over_threshold'].includes(escCat)
        || holdCreators.some(c => c.startsWith('vetter') || c.startsWith('system:vetter'))
      )
      ? 'vetter'
      : (
          Boolean(rawCtx.materialized)
          || str(ask.ask_kind || '').trim().toLowerCase() === 'turn_failed'
          || str(askId).startsWith('turn_failed:')
          || str(askId).startsWith('stuck:')
          || holdCreators.some(c => c.startsWith('system:') || c.startsWith('control-plane:'))
        )
        ? 'system'
        : 'worker'

  return {
    ...baseEntry,
    category: isHandsOn ? 'handson' : 'decisions',
    archetypeLabel: str(ask.archetype_label || ask.type_label || (isHandsOn ? 'Hands-On Step' : cardId && !askId ? 'Card Hold' : 'Decision')).trim(),
    askSource,
    title,
    question,
    origin: str(ask.origin || (cardId ? `${lane} · ${cardId}` : sessionId || lane)),
    impact: str(ask.impact || (unblocksCount > 0 ? `Unblocks ${unblocksCount} card${unblocksCount === 1 ? '' : 's'}` : 'Waiting on you')),
    unblocksCount,
    choices,
    recommended,
    isExtensionRecommended: Boolean(ask.is_extension_recommended),
    whatChanges: str(ask.what_changes ?? ask.context?.what_changes ?? '').trim(),
    whyExtendOverAlternatives: str(ask.why_extend_over_alternatives ?? ask.context?.why_extend_over_alternatives ?? '').trim(),
    command: str(ask.command ?? ask.step_command ?? ask.context?.command ?? '').trim(),
    stepInstructions,
    stepList,
    actionQuestion,
    situation,
    tried: str(ask.tried || '').trim(),
    ifSkipped: str(ask.if_skipped || ask.archive_effect || 'Card remains parked waiting on your input.').trim()
  }
}

function normalizeSocialSessionEntry(s) {
  const gw = str(s.gateway || LOCAL)
  const profile = str(s.profile || 'default')
  const sid = str(s.session_id || s.id).trim()
  const drafting = !!s.drafting
  const archetypeLabel = drafting ? 'Tweet Session · Drafting…' : 'Tweet Session'
  const recommended = ensureRecommended(s.recommended, {
    id: 'discuss',
    choice_id: 'discuss',
    action: 'open_discuss',
    label: 'Discuss & steer draft inline',
    why: 'Active social drafting session in your pr workspace.'
  })
  const origin = str(s.origin || (s.handle ? `pr · ${s.handle}` : '') || s.project || 'pr').trim()
  const latest = str(s.latest_assistant_text || '')
  const situation = str(s.situation || s.summary || firstLine(latest) || s.title || 'Active social drafting session in your pr workspace.').trim()
  const tried = str(s.tried || 'Hermes started drafting options in your social workspace.').trim()
  const ifSkipped = str(s.if_skipped || 'Draft remains unpublished in your pr session.').trim()
  const updatedAt = toUnixSec(s.updated_at ?? s.last_active ?? s.created_at)
  const createdAt = toUnixSec(s.created_at ?? s.updated_at ?? s.last_active)

  return {
    uid: `social:${gw}:${sid}`,
    kind: 'social_session',
    category: 'tweets',
    archetypeLabel,
    gateway: gw,
    profile,
    session_id: sid,
    title: str(s.title || firstLine(latest) || 'Active tweet draft').trim(),
    origin,
    impact: drafting ? 'Drafting in progress' : 'Active draft session',
    recommended,
    situation,
    tried,
    ifSkipped,
    evidence: Array.isArray(s.evidence) ? s.evidence : [],
    peekMessages: Array.isArray(s.peek_messages) ? s.peek_messages : [],
    latestAssistantText: latest,
    drafting,
    riffCount: Number(s.riff_count) || 0,
    lastRiffPrompt: str(s.last_riff_prompt || ''),
    workerSessionId: null,
    peekSessionId: str(s.peek_session_id || sid).trim(),
    unread: !!s.unread,
    urgent: !!s.unread,
    updated_at: updatedAt,
    created_at: createdAt,
    raw: s
  }
}

/** Normalize Inbox cards, Aurora asks, and active `pr` social sessions into one sorted Attention Inbox list. */
export function buildAttentionItems({ items = [], asks = [], socialSessions = [] } = {}) {
  const out = []
  const inboxSessionIds = new Set()
  const seenItemKeys = new Set()

  for (const item of Array.isArray(items) ? items : []) {
    if (!item || typeof item !== 'object') continue
    const sid = str(item.session_id).trim()
    if (!sid) continue
    const itemKey = str(item.key).trim() || sid
    if (seenItemKeys.has(itemKey)) continue
    seenItemKeys.add(itemKey)
    inboxSessionIds.add(sid)
    out.push(normalizeInboxEntry(item))
  }

  const seenAsks = new Set()
  for (const ask of Array.isArray(asks) ? asks : []) {
    if (!ask || typeof ask !== 'object') continue
    const key = askDedupeKey(ask) || `${str(ask.gateway || LOCAL)}:${str(ask.session_id)}`
    if (!key || seenAsks.has(key)) continue
    seenAsks.add(key)
    out.push(normalizeAskEntry(ask))
  }

  const seenSocial = new Set()
  for (const s of Array.isArray(socialSessions) ? socialSessions : []) {
    if (!s || typeof s !== 'object') continue
    const sid = str(s.session_id || s.id).trim()
    if (!sid || inboxSessionIds.has(sid) || seenSocial.has(sid)) continue
    seenSocial.add(sid)
    out.push(normalizeSocialSessionEntry(s))
  }

  return out.sort((a, b) => {
    const urgA = a.kind === 'ask' || a.unread ? 1 : 0
    const urgB = b.kind === 'ask' || b.unread ? 1 : 0
    if (urgB !== urgA) return urgB - urgA
    const timeA = a.updated_at || a.created_at || 0
    const timeB = b.updated_at || b.created_at || 0
    return timeB - timeA
  })
}

export function categoryCounts(attention) {
  const counts = { all: 0, tweets: 0, decisions: 0, handson: 0, proposals: 0 }
  for (const e of Array.isArray(attention) ? attention : []) {
    counts.all++
    if (counts[e.category] != null) counts[e.category]++
  }
  return counts
}

// ── store ───────────────────────────────────────────────────────────────────

const routedGateway = () => {
  try {
    return host.activeConnectionId?.() || LOCAL
  } catch {
    return LOCAL
  }
}

function gatewayIds() {
  const routed = routedGateway()
  const ids = (host.state.gateways?.get?.() ?? []).map(g => g.id)
  return ids.length < 2 ? [routed] : [routed, ...ids.filter(id => id !== routed)]
}

function hookAtom(a, afterSet) {
  try {
    const orig = a.set.bind(a)
    a.set = v => {
      orig(v)
      afterSet()
    }
  } catch {}
  return a
}

const GATEWAY_RETRY_BUDGET_MS = 35_000
const GATEWAY_RETRY_DELAYS_MS = [500, 1000, 1500, 2000, 2500]

export function isTransientGatewayError(err) {
  if (!err) return false
  const status = Number(err?.status ?? err?.statusCode ?? err?.response?.status)
  if (status === 502 || status === 503 || status === 504) return true
  const msg = str(err?.message ?? err).toLowerCase()
  if (!msg) return false
  return (
    msg.includes('gateway connection closed') ||
    msg.includes('gateway not connected') ||
    msg.includes('connection closed before protocol readiness') ||
    msg.includes('connection closed') ||
    msg.includes('socket closed') ||
    msg.includes('websocket closed') ||
    msg.includes('econnrefused') ||
    msg.includes('econnreset') ||
    msg.includes('etimedout') ||
    msg.includes('fetch failed') ||
    msg.includes('failed to fetch') ||
    msg.includes('networkerror') ||
    msg.includes('network error') ||
    /\bhttp\s*50[234]\b/.test(msg)
  )
}

function createSubmissionId() {
  try {
    if (typeof globalThis.crypto?.randomUUID === 'function') {
      return globalThis.crypto.randomUUID()
    }
  } catch {}
  return `sub-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

// ── Per-card vetting metadata helper ────────────────────────────────────────

function finiteNum(v) {
  if (v == null || v === '') return null
  const n = Number(v)
  return Number.isFinite(n) ? n : null
}

function isFailedVetterRun(run) {
  if (!run || typeof run !== 'object') return true
  const outcome = str(run.outcome).trim().toLowerCase()
  const status = str(run.status).trim().toLowerCase()
  const action = str(run.action_taken).trim().toLowerCase()
  return outcome === 'failed' || status === 'failed' || action === 'none'
}

export function extractCardVettingInfo(entry, cachedRuns = null) {
  const raw = entry?.raw && typeof entry.raw === 'object' ? entry.raw : {}
  const ctx = raw.context && typeof raw.context === 'object' ? raw.context : {}
  const vet = raw.vetting && typeof raw.vetting === 'object' ? raw.vetting : {}
  const runs = Array.isArray(cachedRuns) ? cachedRuns : (Array.isArray(vet.runs) ? vet.runs : [])
  const completedRuns = runs.filter(r => !isFailedVetterRun(r))
  const latestRun = completedRuns[0] || null

  const inlinePasses = finiteNum(
    ctx.vetting_passes ?? vet.vetting_passes ?? raw.vetting_passes ?? ctx.pass_count
  )
  const passes = inlinePasses ?? (
    completedRuns.length > 0
      ? (finiteNum(latestRun?.pass_number ?? latestRun?.vetting_passes) ?? completedRuns.length)
      : 0
  )

  const vettedBy = str(
    ctx.vetted_by ?? vet.vetted_by ?? raw.vetted_by ?? latestRun?.vetted_by ?? ''
  ).trim()

  const escalationCategory = str(
    ctx.escalation_category ?? vet.escalation_category ?? raw.escalation_category ?? latestRun?.escalation_category ?? ''
  ).trim()

  const whyNotDecided = str(
    ctx.why_agent_could_not_decide ?? vet.why_agent_could_not_decide ?? raw.why_agent_could_not_decide ??
    ctx.vetter_rationale ?? vet.rationale ?? latestRun?.rationale ?? latestRun?.why_agent_could_not_decide ?? ''
  ).trim()

  if (!passes && !vettedBy && !escalationCategory && !whyNotDecided) return null
  return { passes, vettedBy, escalationCategory, whyNotDecided, runs: completedRuns }
}

export function discussTargetKey(entry) {
  if (!entry || typeof entry !== 'object') return ''
  if (entry.kind === 'ask') {
    const cid = str(entry.card_id).trim()
    if (cid) return `card:${cid}`
    const aid = str(entry.ask_id || entry.requestId || entry.session_id).trim()
    return aid ? `ask:${aid}` : ''
  }
  const sid = str(entry.session_id).trim()
  if (!sid) return ''
  if (entry.kind === 'social_session') return `social:${sid}`
  return `inbox:${sid}`
}

export function discussScopeKey(entry) {
  const tkey = discussTargetKey(entry)
  if (!tkey) return ''
  return `${str(entry.gateway || LOCAL)}:${str(entry.profile || 'default')}:${tkey}`
}

export function summarizeSaturateResult(res, laneKey = '') {
  if (!res || typeof res !== 'object') return null
  const scopeLabel = laneKey ? `Refilled ${laneKey}` : 'Saturated fleet'
  const actions = Array.isArray(res.actions) ? res.actions : []
  const spawnedCards = Array.isArray(res.spawned_cards)
    ? res.spawned_cards
    : actions.filter(a => a && a.kind === 'spawn_card')
  const spawnedCount = typeof res.spawned_count === 'number' ? res.spawned_count : spawnedCards.length
  const decomposedSpecs = Array.isArray(res.decomposed_specs)
    ? res.decomposed_specs
    : actions.filter(a => a && a.kind === 'in_process_decompose')
  const decomposedCount = typeof res.decomposed_count === 'number'
    ? res.decomposed_count
    : decomposedSpecs.reduce((acc, a) => acc + (typeof a?.posted_count === 'number' && a.posted_count > 0 ? a.posted_count : 0), 0)
  const bursts = Array.isArray(res.burst_actions)
    ? res.burst_actions
    : actions.filter(a => a && a.kind === 'cap_burst')

  const parts = []
  if (spawnedCount > 0) {
    const byLane = [...new Set(spawnedCards.map(c => str(c?.lane).trim()).filter(Boolean))]
    const suffix = !laneKey && byLane.length > 0 ? ` (${byLane.slice(0, 3).join(', ')})` : ''
    parts.push(`spawned ${spawnedCount} card${spawnedCount === 1 ? '' : 's'}${suffix}`)
  }
  if (decomposedCount > 0) {
    const byLane = [...new Set(decomposedSpecs.map(c => str(c?.lane).trim()).filter(Boolean))]
    const suffix = !laneKey && byLane.length > 0 ? ` (${byLane.slice(0, 3).join(', ')})` : ''
    parts.push(`decomposed ${decomposedCount} slice card${decomposedCount === 1 ? '' : 's'}${suffix}`)
  }
  if (bursts.length > 0) {
    const burstText = bursts
      .slice(0, 2)
      .map(b => `${str(b?.lane || laneKey).trim()} ${b?.from_cap ?? '?'}→${b?.to_cap ?? '?'}`)
      .join(', ')
    parts.push(`burst ${burstText}`)
  }

  if (parts.length > 0) {
    return { kind: 'success', message: `${scopeLabel}: ${parts.join(', ')}` }
  }

  const repos = res.repos && typeof res.repos === 'object' ? res.repos : {}
  const targetEntries = laneKey && repos[laneKey]
    ? [[laneKey, repos[laneKey]]]
    : Object.entries(repos).filter(([, r]) => r && typeof r === 'object' && r.starved)
  const reasonLabels = {
    open_card_exists: 'card already open',
    meta_role_active: 'meta-role already running',
    cooldown_active: 'cooldown active',
    already_decomposed: 'active specs already decomposed'
  }
  const skipNotes = []
  for (const [ln, rinfo] of targetEntries.slice(0, 2)) {
    const skipped = Array.isArray(rinfo?.skipped) ? rinfo.skipped : []
    const reasons = [...new Set(skipped.map(s => reasonLabels[s?.reason] || str(s?.reason).trim()).filter(Boolean))]
    if (reasons.length > 0) {
      skipNotes.push(laneKey ? reasons.slice(0, 2).join(', ') : `${ln}: ${reasons.slice(0, 2).join(', ')}`)
    }
  }
  const detail = skipNotes.length > 0 ? ` (${skipNotes.join('; ')})` : ''
  return {
    kind: 'info',
    message: laneKey
      ? `No new cards needed on ${laneKey}${detail}`
      : `No new saturation cards spawned${detail}`
  }
}

export function createStore(ctx) {
  const $items = atom([])
  const $asks = atom([])
  const $socialSessions = atom([])
  const $attention = atom([])
  const $selectedUid = atom(null)
  const $category = atom('all')
  const $peekCache = atom({})
  const $peekLoading = atom({})
  const $nuanceDraft = atom(null)
  const $verifying = atom({})
  const $asksHealthy = atom({})
  const $asksMeta = atom({ stale: false, lastSyncedAt: 0, gateway: '', reason: '' })
  const $undoQueue = atom([])

  // Per-card inline discussion state
  const $discussionsByGw = atom({}) // { [gateway]: { [targetKey]: sessionId } }
  const $discussOpen = atom({}) // { [uid]: boolean }
  const $discussThreads = atom({}) // { [scopeKey]: { sessionId, runtimeId, loaded, loading, running, streamingText, activeTool, error, messages } }
  const $discussDrafts = atom({}) // { [uid]: string }
  const $resolvedInDiscuss = atom({}) // { [uid]: entry }
  const $onAttentionRoute = atom(false)
  const $onLoopsRoute = atom(false)
  const $onRoleLogRoute = atom(false)
  const $currentRoutePath = atom(currentHashPath())
  const $lastSessionRoute = atom('/')

  // Horizontal Mail Top-Drawer state (starts collapsed on boot; auto-expands when items arrive)
  const $drawerCollapsed = atom(true)
  let userCollapsedDrawer = false

  // Sidebar Lanes section state (persisted open/collapsed)
  const $lanesOpen = atom(ctx.storage?.get?.('lanesOpen', true) ?? true)
  const setLanesOpen = val => {
    const next = Boolean(val)
    $lanesOpen.set(next)
    ctx.storage?.set?.('lanesOpen', next)
  }
  const toggleLanesOpen = () => setLanesOpen(!$lanesOpen.get())

  // Three-Column Right-Pane Lane Deck state
  const $laneDeckOpen = atom(ctx.storage?.get?.('laneDeckOpen', true) ?? true)
  const $laneDeckAutoHidden = atom(false)
  const $laneDeckMode = atom('detail') // 'detail' | 'portfolio'
  // Right-pane sections are independent collapsible panels (no tabs). Burndown open by default.
  const $laneDeckSections = atom(normalizeLaneDeckSections(ctx.storage?.get?.('laneDeckSections', null)))
  const setLaneDeckSection = (id, open) => {
    if (!LANE_DECK_SECTION_IDS.includes(id)) return
    const next = { ...$laneDeckSections.get(), [id]: Boolean(open) }
    $laneDeckSections.set(next)
    ctx.storage?.set?.('laneDeckSections', next)
  }
  const toggleLaneDeckSection = id => setLaneDeckSection(id, !$laneDeckSections.get()?.[id])
  const $throttleDrawerOpen = atom(false)
  const $laneDeckWaitingScope = atom('lane') // 'lane' | 'all'
  const $laneSessionsByLane = atom({})
  const $laneSessionsHydrated = atom(false)
  const $nonLaneSessionIds = atom({})
  const $roleLogInspector = atom(null)
  const $localRoleOverrides = atom({})
  const $localThrottleOverrides = atom({})

  // Unified Repo & Campaign Loops state (single-segment /loops route)
  const $loopsData = atom({ available: false, cp_available: false, window: '7d', loops: [], workers: [], role_mix: null, factory_share: null, project_role_mixes: [], role_policy_presets: null, rolePolicyPresets: null, lanes_without_loop: [], aurora_lanes: {}, unconfigured_repos: [], system_health: null, fleet_saturation: null })
  const $loopsWindow = atom('7d') // '1h' | '1d' | '7d' | '30d'
  const $loopsGateway = atom('')
  const $loopsLoading = atom(false)
  const $loopsError = atom('')
  const $loopsMode = atom('portfolio') // 'portfolio' | 'detail' | 'setup'
  const $selectedLoopLane = atom(null)
  const $selectedLoopCampaign = atom(null)
  const $selectedLoopTab = atom('progress') // 'progress' | 'dag' | 'kaizen' | 'explorer' | 'roles'
  const $selectedDagKey = atom(null)
  const $explorerGroupFilter = atom('all')
  const $setupRepoPath = atom('')
  const $loopViewByLane = atom({})
  const $loopViewLoading = atom(false)
  const $loopViewError = atom('')
  const $loopViewErrorByLane = atom({})
  const $loopActionBusy = atom('')
  const $decidedSpecFiles = atom({})
  const $expandedIdeaDetails = atom({})
  const $expandedLaneMilestones = atom({})
  const $setupPreview = atom(null)
  const $setupPreviewLoading = atom(false)
  const $setupPreviewError = atom('')

  const $busy = atom('')
  const $selected = atom({})

  // Per-card vetting badge cache
  const $cardVettingCache = atom({})
  const $cardVettingExpanded = atom({})

  const hiddenUndoUids = new Set()
  const manualDismissUids = new Set()
  const undoTimers = new Map()
  const verifyTimers = new Map()
  const discussPollTimers = new Map()
  const sessionToDiscussScope = new Map() // sessionId or runtimeId -> { scopeKey, entry }
  const retainHolders = new Map()
  const localRiffs = new Map() // session_id -> { drafting, riff_count, last_riff_prompt, baseUpdatedAt }

  const applyLocalRiff = item => {
    const ov = item && localRiffs.get(item.session_id)
    if (!ov) return item
    const curStamp = toUnixSec(item.updated_at)
    if (curStamp > ov.baseUpdatedAt && item.drafting === false) {
      localRiffs.delete(item.session_id)
      return item
    }
    if (curStamp > ov.baseUpdatedAt && item.drafting == null && str(item.fields?.option_1 || item.fields?.text)) {
      localRiffs.delete(item.session_id)
      return item
    }
    return {
      ...item,
      drafting: item.drafting ?? ov.drafting,
      riff_count: Math.max(Number(item.riff_count) || 0, ov.riff_count),
      last_riff_prompt: item.last_riff_prompt || ov.last_riff_prompt
    }
  }

  let prevAttentionByUid = new Map()

  const syncAttention = () => {
    const items = ($items.get() || []).map(applyLocalRiff)
    const asks = $asks.get() || []
    const socialSessions = ($socialSessions.get() || []).map(applyLocalRiff)
    const liveAll = buildAttentionItems({ items, asks, socialSessions }).filter(e => !hiddenUndoUids.has(e.uid))
    const liveUids = new Set(liveAll.map(e => e.uid))
    const curSel = $selectedUid.get()

    // Keep an active inline-discussed card pinned in place if the agent resolved it mid-conversation,
    // until the user navigates to another item.
    const curPinned = { ...($resolvedInDiscuss.get() || {}) }
    let pinnedChanged = false
    for (const uid of Object.keys(curPinned)) {
      if (liveUids.has(uid) || uid !== curSel || manualDismissUids.has(uid)) {
        delete curPinned[uid]
        pinnedChanged = true
      }
    }
    if (curSel && !liveUids.has(curSel) && !manualDismissUids.has(curSel) && !hiddenUndoUids.has(curSel) && !curPinned[curSel]) {
      const prevEntry = prevAttentionByUid.get(curSel)
      if (prevEntry) {
        const sk = discussScopeKey(prevEntry)
        const thread = sk ? $discussThreads.get()?.[sk] : null
        const gwOk = prevEntry.kind !== 'ask' || $asksHealthy.get()?.[prevEntry.gateway || routedGateway()] === true
        if (gwOk && thread && (thread.running || (Array.isArray(thread.messages) && thread.messages.length > 0))) {
          curPinned[curSel] = { ...prevEntry, resolvedByAgent: true, impact: '✓ Resolved' }
          pinnedChanged = true
        }
      }
    }
    if (pinnedChanged) $resolvedInDiscuss.set(curPinned)

    const all = curSel && curPinned[curSel] && !liveUids.has(curSel)
      ? [curPinned[curSel], ...liveAll]
      : liveAll
    const prevCount = ($attention.get() || []).length
    prevAttentionByUid = new Map(liveAll.map(e => [e.uid, e]))
    if (prevCount === 0 && all.length > 0 && !userCollapsedDrawer) {
      $drawerCollapsed.set(false)
      $attention.set(all)
    } else if (all.length === 0 && !$drawerCollapsed.get()) {
      $attention.set(all)
      $drawerCollapsed.set(true)
    } else {
      $attention.set(all)
    }
    if (all.length && (!curSel || !all.some(e => e.uid === curSel))) {
      $selectedUid.set(all[0].uid)
    } else if (!all.length && curSel) {
      $selectedUid.set(null)
    }
  }

  hookAtom($items, syncAttention)
  hookAtom($asks, syncAttention)
  hookAtom($socialSessions, syncAttention)
  hookAtom($selectedUid, () => {
    const curSel = $selectedUid.get()
    const curPinned = $resolvedInDiscuss.get() || {}
    const stale = Object.keys(curPinned).filter(uid => uid !== curSel)
    if (stale.length) {
      const next = { ...curPinned }
      for (const uid of stale) delete next[uid]
      $resolvedInDiscuss.set(next)
      syncAttention()
    }
  })

  const advanceSelectionFrom = uid => {
    const cur = $attention.get()
    const cat = $category.get()
    const visible = cat === 'all' ? cur : cur.filter(e => e.category === cat)
    const idx = visible.findIndex(e => e.uid === uid)
    const next = (idx >= 0 && visible[idx + 1]) || visible.find(e => e.uid !== uid) || cur.find(e => e.uid !== uid) || null
    $selectedUid.set(next ? next.uid : null)
  }

  let inflight = null
  let again = false
  let readGen = 0
  const shownGen = new Map()
  // Track optimistically dismissed asks (dedupeKey -> { minPass, gateway }) so in-flight or stale
  // background polls cannot resurrect a card while POST /decide or /card-action is still committing.
  const pendingAskDismissals = new Map()
  const filterPendingAsks = (asks, pass, { prune = false, failedGateways = null, gateway = null } = {}) => {
    if (!pendingAskDismissals.size) return asks
    const filtered = asks.filter(a => {
      const entry = pendingAskDismissals.get(askDedupeKey(a))
      return !entry || pass >= entry.minPass
    })
    if (prune) {
      for (const [key, entry] of pendingAskDismissals) {
        if (pass < entry.minPass) continue
        if (gateway && entry.gateway && entry.gateway !== gateway) continue
        if (failedGateways && entry.gateway && failedGateways.has(entry.gateway)) continue
        pendingAskDismissals.delete(key)
      }
    }
    return filtered
  }
  const feeds = new Map()
  const noteFeed = (gateway, feed) => {
    if (typeof feed !== 'string' || !feed) return
    for (const [f, ids] of feeds) if (f !== feed) ids.delete(gateway)
    if (!feeds.has(feed)) feeds.set(feed, new Set())
    feeds.get(feed).add(gateway)
  }

  const restWithTimeout = (promise, ms = 8500) =>
    new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(`Inbox request timed out after ${ms}ms`)), ms)
      Promise.resolve(promise).then(
        val => { clearTimeout(timer); resolve(val) },
        err => { clearTimeout(timer); reject(err) }
      )
    })

  const snapshotAnswer = gateway => {
    const cur = $items.get()
    const curAsks = $asks.get()
    const curSocial = $socialSessions.get()
    const curHealth = $asksHealthy.get()
    return {
      gateway,
      items: cur.filter(i => i.gateway === gateway),
      asks: curAsks.filter(x => x.gateway === gateway),
      asks_ok: !!curHealth[gateway],
      social_sessions: curSocial.filter(s => s.gateway === gateway),
      failed: false
    }
  }

  const refresh = () => {
    if (inflight) {
      again = true
      return inflight
    }
    const routed = routedGateway()
    const gws = gatewayIds()
    const pass = ++readGen
    const resolvedByGw = new Map()
    const timeoutMs = Number(ctx.refreshTimeoutMs ?? 8500)

    const commitPartial = () => {
      const partial = []
      const nextHealth = { ...$asksHealthy.get() }
      for (const gw of gws) {
        if ((shownGen.get(gw) || 0) > pass) {
          const snap = snapshotAnswer(gw)
          partial.push(snap)
          nextHealth[gw] = !!snap.asks_ok
        } else if (resolvedByGw.has(gw)) {
          const a = resolvedByGw.get(gw)
          partial.push(a)
          if (!a.failed) nextHealth[gw] = a.asks_ok !== false
        } else {
          partial.push(snapshotAnswer(gw))
        }
      }
      const askAnswers = pruneStaleAuroraAsks(partial, { routed, liveGateways: resolvedByGw })
      $asksHealthy.set(nextHealth)
      $asks.set(filterPendingAsks(mergeAsks(askAnswers), pass))
      $socialSessions.set(mergeSocialSessions(partial))
      $items.set(mergeItems(partial))
    }

    inflight = Promise.all(
      gws.map(gateway => {
        const isPrimary = gateway === routed
        const itemsPath = isPrimary ? '/items' : '/items?include_asks=0'
        return restWithTimeout(
          ctx.rest(itemsPath, isPrimary ? { timeoutMs: 8000 } : { connectionId: gateway, timeoutMs: 8000 }),
          timeoutMs
        )
          .then(r => {
            noteFeed(gateway, r && r.feed)
            const rawAsks = Array.isArray(r && r.asks) ? r.asks : []
            const asks = isPrimary ? rawAsks : rawAsks.filter(x => !isAuroraAsk(x))
            const ans = {
              gateway,
              profile: r && r.profile,
              items: r && r.items,
              asks,
              asks_ok: isPrimary ? !!(r && r.asks_ok !== false) : false,
              asks_configured: isPrimary
                ? (r && typeof r.asks_configured === 'boolean' ? r.asks_configured : undefined)
                : false,
              asks_skipped: !isPrimary,
              social_sessions: Array.isArray(r && r.social_sessions) ? r.social_sessions : [],
              discussions: r && typeof r.discussions === 'object' && r.discussions ? r.discussions : null,
              failed: false
            }
            if ((shownGen.get(gateway) || 0) <= pass) {
              shownGen.set(gateway, pass)
              resolvedByGw.set(gateway, ans)
              if (gws.length > 1 && resolvedByGw.size < gws.length) commitPartial()
            }
            return ans
          })
          .catch(() => {
            const snap = snapshotAnswer(gateway)
            const ans = { ...snap, asks_ok: false, failed: true }
            resolvedByGw.set(gateway, ans)
            return ans
          })
      })
    )
      .then(answers => {
        const curHealth = $asksHealthy.get()
        answers = answers.map(a => {
          if ((shownGen.get(a.gateway) || 0) > pass) return snapshotAnswer(a.gateway)
          if (!a.failed) shownGen.set(a.gateway, pass)
          return a
        })
        const finalize = (finalAnswers, authAns, fallbackFailed = false) => {
          const nextHealth = { ...curHealth }
          const nextDiscByGw = { ...($discussionsByGw.get() || {}) }
          let discChanged = false
          for (const a of finalAnswers) {
            nextHealth[a.gateway] = !a.failed && !a.asks_skipped && a.asks_ok !== false
            if (!a.failed && a.discussions) {
              nextDiscByGw[a.gateway] = a.discussions
              discChanged = true
            }
          }
          if (discChanged) $discussionsByGw.set(nextDiscByGw)
          const failedGateways = new Set(finalAnswers.filter(a => a.failed).map(a => a.gateway))
          const askAnswers = authAns
            ? pruneStaleAuroraAsks(finalAnswers, { routed: authAns.gateway })
            : finalAnswers
          const prevMeta = $asksMeta.get() || {}
          const hadAsksFailure = fallbackFailed || finalAnswers.some(a => a.failed || (!a.asks_skipped && a.asks_ok === false))
          if (authAns) {
            $asksMeta.set({ stale: false, lastSyncedAt: Date.now(), gateway: authAns.gateway, reason: '' })
          } else if (hadAsksFailure || prevMeta.lastSyncedAt > 0 || $asks.get().some(isAuroraAsk)) {
            $asksMeta.set({ ...prevMeta, stale: true, reason: 'Control plane unreachable' })
          } else {
            $asksMeta.set({ stale: false, lastSyncedAt: 0, gateway: '', reason: '' })
          }
          $asksHealthy.set(nextHealth)
          $asks.set(filterPendingAsks(mergeAsks(askAnswers), pass, { prune: true, failedGateways }))
          $socialSessions.set(mergeSocialSessions(finalAnswers))
          $items.set(mergeItems(finalAnswers))
          markRead(itemFor($items.get(), host.state.focusedStoredSessionId?.get?.()), { poll: true })
        }

        const primaryAuth = answers.find(a => isAuthoritativeAuroraAnswer(a, routed)) || null
        if (primaryAuth || gws.length <= 1) {
          finalize(answers, primaryAuth, false)
          return
        }
        // Single-source fallback: only probe reachable secondary gateways for Aurora asks if primary failed or isn't configured.
        return (async () => {
          let authAns = null
          let fallbackFailed = false
          for (const a of answers) {
            if (a.gateway === routed || a.failed) continue
            const idx = answers.findIndex(x => x.gateway === a.gateway)
            try {
              const fb = await restWithTimeout(
                ctx.rest('/items', { connectionId: a.gateway, timeoutMs: 8000 }),
                timeoutMs
              )
              noteFeed(a.gateway, fb && fb.feed)
              const fbAns = {
                ...a,
                asks: Array.isArray(fb && fb.asks) ? fb.asks : [],
                asks_ok: !!(fb && fb.asks_ok !== false),
                asks_configured: fb && typeof fb.asks_configured === 'boolean' ? fb.asks_configured : undefined,
                asks_skipped: false,
                failed: false
              }
              if (idx >= 0) answers[idx] = fbAns
              if (!fbAns.asks_ok) fallbackFailed = true
              if (fbAns.asks_ok && fbAns.asks_configured !== false) {
                authAns = fbAns
                break
              }
            } catch {
              fallbackFailed = true
              if (idx >= 0) answers[idx] = { ...answers[idx], asks_ok: false, asks_skipped: false }
            }
          }
          finalize(answers, authAns, fallbackFailed)
        })()
      })
      .finally(() => {
        inflight = null
        if (again) {
          again = false
          void refresh()
        }
      })
    return inflight
  }

  const refreshGateway = gateway => {
    if (inflight) {
      again = true
      return inflight
    }
    const routed = routedGateway()
    const curMeta = $asksMeta.get() || {}
    const isAsksOwner = gateway === routed || (curMeta.gateway && curMeta.gateway === gateway) || !curMeta.gateway
    const itemsPath = isAsksOwner ? '/items' : '/items?include_asks=0'
    const mine = ++readGen
    return Promise.resolve()
      .then(() => ctx.rest(itemsPath, gateway === routed ? { timeoutMs: 8000 } : { connectionId: gateway, timeoutMs: 8000 }))
      .then(r => {
        if (!r || !Array.isArray(r.items)) return refresh()
        noteFeed(gateway, r.feed)
        if ((shownGen.get(gateway) || 0) > mine) return
        shownGen.set(gateway, mine)
        const others = $items.get().filter(i => i.gateway !== gateway)
        const live = mergeItems([{ gateway, profile: r.profile, items: r.items }, ...others.map(i => ({ gateway: i.gateway, profile: i.profile, items: [i] }))])

        if (isAsksOwner) {
          const liveAns = {
            gateway,
            profile: r.profile,
            asks: Array.isArray(r.asks) ? r.asks : [],
            asks_ok: r.asks_ok !== false,
            asks_configured: typeof r.asks_configured === 'boolean' ? r.asks_configured : undefined,
            failed: false
          }
          const isAuth = isAuthoritativeAuroraAnswer(liveAns, routed)
            || (Boolean(curMeta.gateway) && curMeta.gateway === gateway && liveAns.asks_ok && liveAns.asks_configured !== false)
          if (isAuth) {
            const otherAsks = $asks.get().filter(a => a.gateway !== gateway && !isAuroraAsk(a))
            const nextAsks = mergeAsks([
              liveAns,
              ...otherAsks.map(a => ({ gateway: a.gateway, profile: a.profile, asks: [a] }))
            ])
            $asksMeta.set({ stale: false, lastSyncedAt: Date.now(), gateway, reason: '' })
            $asks.set(filterPendingAsks(nextAsks, mine, { prune: true, gateway }))
          } else if (r.asks_ok === false) {
            $asksMeta.set({ ...curMeta, stale: true, reason: 'Aurora asks unavailable' })
          }
          $asksHealthy.set({ ...$asksHealthy.get(), [gateway]: r.asks_ok !== false })
        }
        const otherSocial = $socialSessions.get().filter(s => s.gateway !== gateway)
        const nextSocial = mergeSocialSessions([
          { gateway, profile: r.profile, social_sessions: Array.isArray(r.social_sessions) ? r.social_sessions : [] },
          ...otherSocial.map(s => ({ gateway: s.gateway, profile: s.profile, social_sessions: [s] }))
        ])
        if (r.discussions && typeof r.discussions === 'object') {
          $discussionsByGw.set({ ...($discussionsByGw.get() || {}), [gateway]: r.discussions })
        }
        $socialSessions.set(nextSocial)
        $items.set(live)
        markRead(itemFor($items.get(), host.state.focusedStoredSessionId?.get?.()), { poll: true })
      })
      .catch(() => refresh())
  }

  const dirty = new Set()
  let dirtyAll = false
  let flushTimer = null
  const flush = () => {
    flushTimer = null
    if (isHidden()) return
    const all = dirtyAll
    const ids = [...dirty]
    dirtyAll = false
    dirty.clear()
    if (all) return void refresh()
    for (const id of ids) void refreshGateway(id)
  }
  const onChanged = ev => {
    const feed = ev && ev.payload && ev.payload.feed
    const ids = typeof feed === 'string' ? feeds.get(feed) : null
    if (ids && ids.size) for (const id of ids) dirty.add(id)
    else dirtyAll = true
    if (!flushTimer && !isHidden()) flushTimer = setTimeout(flush, COALESCE_MS)
  }
  const onPanelChanged = ev => {
    if (ev && ev.payload && ev.payload.heartbeat) return
    onChanged(ev)
  }
  const onShow = () => {
    dirty.clear()
    dirtyAll = false
    return refresh()
  }

  const polledRead = new Set()
  const markRead = (item, { poll = false } = {}) => {
    if (!item || !item.unread) return
    const key = `${item.gateway}:${item.profile || 'default'}:${item.session_id}:${item.updated_at ?? ''}`
    if (poll && polledRead.has(key)) return
    polledRead.add(key)
    $items.set($items.get().map(i => (i === item ? { ...i, unread: false } : i)))
    const api = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
    if (!api) return
    const via = item.gateway && item.gateway !== routedGateway() ? { connectionId: item.gateway } : {}
    void patchSessionFenced(api, item, via, { unread: false }).catch(e => log('mark read failed', item.session_id, str(e && e.message ? e.message : e)))
  }

  const recordNonAttentionRoute = path => {
    if (!path || path === ATTENTION_PATH || path === LOOPS_PATH || path === ROLE_LOG_PATH || OVERLAY_PATH_RE.test(path)) return
    $lastSessionRoute.set(path)
  }

  const setOnLoopsRoute = v => {
    const next = Boolean(v)
    if ($onLoopsRoute.get() !== next) $onLoopsRoute.set(next)
    if (next) {
      if ($currentRoutePath.get() !== LOOPS_PATH) $currentRoutePath.set(LOOPS_PATH)
    } else if (currentHashPath() !== LOOPS_PATH) {
      syncRouteState()
    }
  }

  const syncRouteState = () => {
    const rawPath = currentHashPath()
    const path = rawPath || '/'
    if ($currentRoutePath.get() !== path) $currentRoutePath.set(path)
    if (path === ATTENTION_PATH) {
      if (!$onAttentionRoute.get()) $onAttentionRoute.set(true)
      if ($onLoopsRoute.get()) $onLoopsRoute.set(false)
      if ($onRoleLogRoute.get()) $onRoleLogRoute.set(false)
      return
    }
    if (path === LOOPS_PATH) {
      if ($onAttentionRoute.get()) $onAttentionRoute.set(false)
      if (!$onLoopsRoute.get()) $onLoopsRoute.set(true)
      if ($onRoleLogRoute.get()) $onRoleLogRoute.set(false)
      return
    }
    if (path === ROLE_LOG_PATH) {
      if ($onAttentionRoute.get()) $onAttentionRoute.set(false)
      if ($onLoopsRoute.get()) $onLoopsRoute.set(false)
      if (!$onRoleLogRoute.get()) $onRoleLogRoute.set(true)
      return
    }
    if ($onAttentionRoute.get()) $onAttentionRoute.set(false)
    if ($onLoopsRoute.get()) $onLoopsRoute.set(false)
    if ($onRoleLogRoute.get()) $onRoleLogRoute.set(false)
    if (rawPath && rawPath !== '/' && !OVERLAY_PATH_RE.test(rawPath)) {
      recordNonAttentionRoute(rawPath)
    }
  }

  const setDrawerCollapsed = val => {
    const next = Boolean(val)
    if (next) {
      userCollapsedDrawer = true
      $drawerCollapsed.set(true)
      return
    }
    userCollapsedDrawer = false
    $drawerCollapsed.set(false)
    host.undismissPane?.(NEEDS_YOU_DRAWER_PANE_ID)
    host.revealPane?.(NEEDS_YOU_DRAWER_PANE_ID)
  }

  const selectFromDrawer = uid => {
    if (uid) {
      const cat = $category.get()
      const found = $attention.get().find(e => e.uid === uid)
      if (found && cat !== 'all' && found.category !== cat) $category.set('all')
      $selectedUid.set(uid)
    }
    host.navigate?.(ATTENTION_PATH)
  }

  const openInboxTab = () => {
    if (($attention.get() || []).length > 0) setDrawerCollapsed(false)
    if (currentHashPath() === ATTENTION_PATH) {
      setOnAttentionRoute(true)
      setOnLoopsRoute(false)
      return
    }
    host.navigate?.(ATTENTION_PATH)
  }

  const open = item => {
    const route = routeFor(item, routedGateway(), host.state.gateways?.get?.() ?? [])
    markRead(item)
    void host.openSession(item.session_id, route ? { route } : {}).catch(e => host.notifyError?.(e, 'Could not open inbox message'))
  }

  // Seam #2 Fix: materialize card working session + local worktree via session-panel before opening chat
  const openCardWorkingSession = async ({ cardId, sessionId = '', workerSessionId = '', wipBranch = '', gateway = '', profile = 'default' } = {}) => {
    const cid = str(cardId).trim()
    const gw = str(gateway || $loopsGateway.get() || routedGateway()).trim() || LOCAL
    const prof = str(profile || 'default').trim() || 'default'
    let targetSid = str(workerSessionId || sessionId).trim() || (cid ? `card_sess_${cid}` : '')
    if (cid) {
      const body = {
        session: str(sessionId).trim() || undefined,
        card_id: cid,
        cardId: cid,
        worker_session_id: str(workerSessionId).trim() || undefined,
        wip_branch: str(wipBranch).trim() || undefined
      }
      const api = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
      try {
        let res = null
        if (typeof api === 'function') {
          res = await api({
            path: '/api/plugins/session-panel/open-working-session',
            connectionId: gw,
            profile: prof,
            method: 'POST',
            timeoutMs: 40_000,
            body
          })
        } else if (typeof ctx.api === 'function') {
          res = await ctx.api({
            path: '/api/plugins/session-panel/open-working-session',
            connectionId: gw,
            profile: prof,
            method: 'POST',
            timeoutMs: 40_000,
            body
          })
        }
        if (str(res?.worker_session_id || res?.session_id).trim()) {
          targetSid = str(res.worker_session_id || res.session_id).trim()
        }
      } catch (e) {
        log('open-working-session materialize fallback', cid, str(e?.message || e))
      }
    }
    if (!targetSid) return false
    const route = routeFor({ gateway: gw, profile: prof }, routedGateway(), host.state.gateways?.get?.() ?? [])
    try {
      await host.openSession?.(targetSid, route ? { route } : {})
      return true
    } catch (e) {
      host.notifyError?.(e, 'Could not open working session')
      return false
    }
  }

  const openWorkingSession = async entry => {
    if (!entry) return false
    if (entry.kind === 'inbox' && entry.raw) markRead(entry.raw)
    if (str(entry.card_id).trim()) {
      return openCardWorkingSession({
        cardId: entry.card_id,
        sessionId: entry.session_id,
        workerSessionId: entry.workerSessionId || entry.raw?.worker_session_id || '',
        wipBranch: entry.wipBranch || entry.raw?.wip_branch || entry.raw?.context?.wip_branch || '',
        gateway: entry.gateway,
        profile: entry.profile
      })
    }
    const targetSid = str(entry.workerSessionId || entry.session_id).trim()
    if (!targetSid) return false
    const route = routeFor({ gateway: entry.gateway, profile: entry.profile }, routedGateway(), host.state.gateways?.get?.() ?? [])
    try {
      await host.openSession?.(targetSid, route ? { route } : {})
      return true
    } catch (e) {
      host.notifyError?.(e, 'Could not open working session')
      return false
    }
  }

  // ── Unified Repo & Campaign Loops store actions ──────────────────────────

  const loopsRestOpts = (extra = {}) => {
    const gw = str($loopsGateway.get()).trim()
    const routed = routedGateway()
    const base = gw && gw !== routed ? { connectionId: gw } : {}
    return { ...base, ...extra }
  }

  // Keep acknowledged controls while slower projections catch up. Read snapshots
  // also fence responses that started before a newer acknowledgement.
  let throttleOvSeq = 0
  const laneWriteTokens = new Map()
  const laneControlAcks = new Map()
  const beginLaneControl = lane => {
    const token = ++throttleOvSeq
    laneWriteTokens.set(lane, token)
    return token
  }
  const mergeLaneControls = (lane, row, snapshot, surface) => {
    const ack = laneControlAcks.get(lane)
    if (!ack) return row
    row = row || {}
    // Detail summaries project cap metadata + paused, but not portfolio share.
    // Other surfaces have narrower shapes: compare their projected keys, including
    // TTL/reason, rather than letting a same-cap stale row acknowledge new metadata.
    const keys = Object.keys(ack.patch).filter(key => surface === 'viewPending'
      ? ['max_concurrent_runs', 'max_concurrent_runs_set_by', 'max_concurrent_runs_reason', 'max_concurrent_runs_expires_at', 'paused'].includes(key)
      : key in row)
    const matches = keys.length > 0 && keys.every(key => row[key] === ack.patch[key])
    if (snapshot.get(lane) === ack && matches) ack[surface] = false
    return snapshot.get(lane) !== ack || ack[surface] ? { ...row, ...ack.patch } : row
  }
  const mergeControlList = (rows, snapshot, surface = 'listPending') => Array.isArray(rows)
    ? rows.map(row => mergeLaneControls(str(row?.lane || row?.name), row, snapshot, surface)) : []
  const acknowledgeLaneControl = (lane, res, token) => {
    if (laneWriteTokens.get(lane) !== token) return
    const row = res?.lane
    if (!row || typeof row !== 'object') return
    const patch = {}
    for (const [key, value] of Object.entries(row)) {
      if (key.startsWith('max_concurrent_runs') || ['paused', 'target_share_pct', 'target_share_pct_set_by', 'target_share_pct_expires_at'].includes(key)) patch[key] = value
    }
    if (!Object.keys(patch).length) return
    laneControlAcks.set(lane, { token, patch, listPending: true, mixPending: true, noLoopPending: true, auroraPending: true, viewPending: true, governorPending: true })
    const data = $loopsData.get() || {}
    // Only the written lane changes here; other lanes may already have accepted
    // newer authoritative values after their own acknowledgements converged.
    const patchRows = rows => Array.isArray(rows) ? rows.map(row =>
      str(row?.lane || row?.name) === lane ? { ...row, ...patch } : row) : []
    $loopsData.set({ ...data,
      loops: patchRows(data.loops),
      project_role_mixes: patchRows(data.project_role_mixes),
      lanes_without_loop: patchRows(data.lanes_without_loop),
      aurora_lanes: Object.fromEntries(Object.entries(data.aurora_lanes || {}).map(([key, value]) => [key, key === lane ? { ...value, ...patch } : value]))
    })
    const views = $loopViewByLane.get() || {}
    const view = views[lane] || { lane }
    $loopViewByLane.set({ ...views, [lane]: { ...view,
      lane_summary: { ...(view.lane_summary || {}), ...patch },
      governor: { ...(view.governor || {}), ...patch }
    } })
  }

  let loopsFetchSeq = 0
  let loopsInflight = null
  let loopsInflightWin = ''
  let loopsInflightLoud = false
  let lastAskDriftRefreshAt = 0
  const fetchLoops = async ({ silent = false, window = null, force = false } = {}) => {
    const win = str(window || $loopsWindow.get() || '7d').trim() || '7d'
    if (window) $loopsWindow.set(win)
    if (!force && loopsInflight && loopsInflightWin === win) {
      if (!silent && !loopsInflightLoud) {
        loopsInflightLoud = true
        $loopsLoading.set(true)
      }
      return loopsInflight
    }
    const controlSnapshot = new Map(laneControlAcks)
    const seq = ++loopsFetchSeq
    loopsInflightWin = win
    loopsInflightLoud = !silent || Boolean($loopsLoading.get())
    if (!silent) $loopsLoading.set(true)
    $loopsError.set('')
    const run = (async () => {
      const routed = routedGateway()
      const gws = [routed, ...gatewayIds().filter(g => g !== routed)]
      const qs = []
      if (win !== '7d') qs.push(`window=${encodeURIComponent(win)}`)
      if (force) qs.push('refresh=1')
      const loopsPath = qs.length > 0 ? `/loops?${qs.join('&')}` : '/loops'
      let chosen = null
      let chosenGw = routed
      let primaryErr = null
      let lastErr = null
      for (const gw of gws) {
        try {
          const opts = gw && gw !== routed ? { connectionId: gw, timeoutMs: 35_000 } : { timeoutMs: 35_000 }
          const res = await ctx.rest(loopsPath, opts)
          if (seq !== loopsFetchSeq) return $loopsData.get()
          if (res && typeof res === 'object') {
            const hasLoops = Array.isArray(res.loops) && res.loops.length > 0
            const hasProjMix = Array.isArray(res.project_role_mixes) && res.project_role_mixes.length > 0
            const chosenHasProjMix = Array.isArray(chosen?.project_role_mixes) && chosen.project_role_mixes.length > 0
            if (!chosen || (!chosen.available && !chosenHasProjMix && hasProjMix)) {
              chosen = res
              chosenGw = gw
            }
            if (res.available || hasLoops) {
              chosen = res
              chosenGw = gw
              break
            }
          }
        } catch (e) {
          if (gw === routed && !primaryErr) primaryErr = e
          lastErr = e
        }
      }
      if (seq !== loopsFetchSeq) return $loopsData.get()
      if (chosen) {
        const rawPresets = (chosen.role_policy_presets && typeof chosen.role_policy_presets === 'object')
          ? chosen.role_policy_presets
          : null
        $loopsGateway.set(chosenGw)
        $loopsData.set({
          available: Boolean(chosen.available),
          cp_available: Boolean(chosen.cp_available),
          window: str(chosen.window || win),
          loops: mergeControlList(chosen.loops, controlSnapshot),
          workers: Array.isArray(chosen.workers) ? chosen.workers : [],
          role_mix: chosen.role_mix && typeof chosen.role_mix === 'object' ? chosen.role_mix : null,
          factory_share: chosen.factory_share && typeof chosen.factory_share === 'object' ? chosen.factory_share : null,
          project_role_mixes: mergeControlList(chosen.project_role_mixes, controlSnapshot, 'mixPending'),
          role_policy_presets: rawPresets,
          rolePolicyPresets: rawPresets,
          lanes_without_loop: mergeControlList(chosen.lanes_without_loop, controlSnapshot, 'noLoopPending'),
          aurora_lanes: Object.fromEntries(Object.entries(chosen.aurora_lanes || {}).map(([key, row]) => [key, mergeLaneControls(key, row, controlSnapshot, 'auroraPending')])),
          unconfigured_repos: Array.isArray(chosen.unconfigured_repos) ? chosen.unconfigured_repos : [],
          system_health: chosen.system_health && typeof chosen.system_health === 'object' ? chosen.system_health : null,
          fleet_saturation: chosen.fleet_saturation && typeof chosen.fleet_saturation === 'object' ? chosen.fleet_saturation : null
        })
        void hydrateThreeColumnAfterLoops()
        if (chosen.cp_available && Array.isArray(chosen.loops) && chosen.loops.some(lp => lp && typeof lp.needs_you === 'number')) {
          const gwAsks = ($asks.get() || []).filter(a => a && a.gateway === chosenGw)
          const liveByLane = new Map()
          for (const a of gwAsks) {
            const ln = str(a.lane || a.context?.lane || a.card?.lane || '').trim().toLowerCase()
            if (ln) liveByLane.set(ln, (liveByLane.get(ln) || 0) + 1)
          }
          const drifted = chosen.loops.some(lp => {
            const ln = str(lp?.lane || '').trim().toLowerCase()
            if (!ln || typeof lp.needs_you !== 'number') return false
            return lp.needs_you !== (liveByLane.get(ln) || 0)
          })
          const nowMs = Date.now()
          if (drifted && (nowMs - lastAskDriftRefreshAt) > 10_000) {
            lastAskDriftRefreshAt = nowMs
            void refreshGateway(chosenGw)
          }
        }
      } else if (primaryErr || lastErr) {
        const prev = $loopsData.get()
        const hasPrev = (Array.isArray(prev?.loops) && prev.loops.length > 0) || (Array.isArray(prev?.project_role_mixes) && prev.project_role_mixes.length > 0)
        if (!hasPrev) {
          const errToShow = (primaryErr && !/^\s*404\b/.test(str(primaryErr?.message || primaryErr)))
            ? primaryErr
            : (lastErr || primaryErr)
          $loopsError.set(str(errToShow?.message || errToShow))
        }
      }
      return $loopsData.get()
    })().finally(() => {
      if (seq === loopsFetchSeq) {
        if (loopsInflightLoud) $loopsLoading.set(false)
        loopsInflight = null
        loopsInflightWin = ''
        loopsInflightLoud = false
      }
    })
    loopsInflight = run
    return run
  }

  const setLoopsWindow = win => {
    const next = ['1h', '1d', '7d', '30d'].includes(str(win)) ? str(win) : '7d'
    $loopsWindow.set(next)
    return fetchLoops({ window: next })
  }

  const loopViewFetchSeq = new Map()
  const loopViewInFlight = new Map()
  const fetchLoopView = async (lane, { campaign = null, silent = false, coalesce = false } = {}) => {
    const laneKey = str(lane).trim()
    if (!laneKey) return null
    const campKey = str(campaign).trim()
    const inflightKey = `${laneKey}|${campKey}`
    if (coalesce && loopViewInFlight.has(inflightKey)) {
      return loopViewInFlight.get(inflightKey)
    }
    const controlSnapshot = new Map(laneControlAcks)
    const seq = (loopViewFetchSeq.get(laneKey) || 0) + 1
    loopViewFetchSeq.set(laneKey, seq)
    if (!silent) $loopViewLoading.set(true)
    $loopViewError.set('')
    const run = (async () => {
      try {
        const qs = new URLSearchParams({ lane: laneKey })
        if (campKey) qs.set('campaign', campKey)
        const res = await ctx.rest(`/loops/view?${qs.toString()}`, loopsRestOpts({ timeoutMs: 25_000 }))
        if (seq !== loopViewFetchSeq.get(laneKey)) return null
        if (res && typeof res === 'object') {
          $loopViewByLane.set({ ...($loopViewByLane.get() || {}), [laneKey]: { ...res, lane_summary: mergeLaneControls(laneKey, res.lane_summary, controlSnapshot, 'viewPending'), governor: mergeLaneControls(laneKey, res.governor, controlSnapshot, 'governorPending') } })
        }
        const prevErrs = $loopViewErrorByLane.get() || {}
        if (prevErrs[laneKey]) {
          const nextErrs = { ...prevErrs }
          delete nextErrs[laneKey]
          $loopViewErrorByLane.set(nextErrs)
        }
        return res
      } catch (e) {
        const msg = str(e?.message || e)
        $loopViewError.set(msg)
        if (seq === loopViewFetchSeq.get(laneKey)) {
          $loopViewErrorByLane.set({ ...($loopViewErrorByLane.get() || {}), [laneKey]: msg })
        }
        return null
      } finally {
        if (loopViewInFlight.get(inflightKey) === run) loopViewInFlight.delete(inflightKey)
        if (!silent) $loopViewLoading.set(false)
      }
    })()
    loopViewInFlight.set(inflightKey, run)
    return run
  }

  const updateLoopGovernor = async (lane, payload = {}, writeToken = null) => {
    const laneKey = str(lane).trim()
    if (!laneKey) return null
    const token = writeToken ?? beginLaneControl(laneKey)
    $loopActionBusy.set(`governor:${laneKey}`)
    try {
      const res = await ctx.rest(`/loops/${encodeURIComponent(laneKey)}/governor`, loopsRestOpts({
        method: 'PUT',
        timeoutMs: 12_000,
        body: payload
      }))
      acknowledgeLaneControl(laneKey, res, token)
      void Promise.allSettled([
        fetchLoopView(laneKey, { campaign: $selectedLoopCampaign.get(), silent: true }),
        fetchLoops({ silent: true })
      ])
      return res
    } catch (e) {
      host.notifyError?.(e, 'Could not update loop governor')
      return null
    } finally {
      if (laneWriteTokens.get(laneKey) === token && $loopActionBusy.get() === `governor:${laneKey}`) $loopActionBusy.set('')
    }
  }

  const updateLaneRolePolicy = async (lane, payload = {}) => {
    const laneKey = str(lane).trim()
    if (!laneKey) return null
    $loopActionBusy.set(`role-policy:${laneKey}`)
    try {
      const res = await ctx.rest(`/loops/lanes/${encodeURIComponent(laneKey)}/role-policy`, loopsRestOpts({
        method: 'PUT',
        timeoutMs: 12_000,
        body: payload
      }))
      const laneObj = (res && typeof res.lane === 'object' && res.lane) ? res.lane : (res && typeof res === 'object' ? res : {})
      const policyPatch = {}
      for (const k of ['role_policy', 'effective_role_policy', 'role_policy_set_by', 'role_policy_set_at', 'role_policy_expires_at']) {
        if (k in laneObj) policyPatch[k] = laneObj[k]
        else if (res && typeof res === 'object' && k in res) policyPatch[k] = res[k]
      }
      if (Object.keys(policyPatch).length > 0) {
        const curData = $loopsData.get() || {}
        const patchLaneList = arr => Array.isArray(arr)
          ? arr.map(item => (item && str(item.lane || item.name) === laneKey ? { ...item, ...policyPatch } : item))
          : []
        $loopsData.set({
          ...curData,
          loops: patchLaneList(curData.loops),
          project_role_mixes: patchLaneList(curData.project_role_mixes),
          lanes_without_loop: patchLaneList(curData.lanes_without_loop)
        })
        const curViews = $loopViewByLane.get() || {}
        if (curViews[laneKey] && typeof curViews[laneKey] === 'object') {
          const prevView = curViews[laneKey]
          const prevTel = (prevView.telemetry && typeof prevView.telemetry === 'object') ? prevView.telemetry : {}
          const prevRr = (prevTel.rolesAndRoi && typeof prevTel.rolesAndRoi === 'object') ? prevTel.rolesAndRoi : {}
          $loopViewByLane.set({
            ...curViews,
            [laneKey]: {
              ...prevView,
              telemetry: {
                ...prevTel,
                rolesAndRoi: { ...prevRr, ...policyPatch }
              }
            }
          })
        }
      }
      // Clear dial-backed local role overrides on preset/policy save so newly applied presets are never masked
      const curOv = $localRoleOverrides.get() || {}
      const nextOv = { ...curOv }
      let ovChanged = false
      for (const k of Object.keys(nextOv)) {
        if (k.startsWith(`${laneKey}:`)) {
          const rName = k.slice(laneKey.length + 1)
          if (rName !== 'critic_promoter' && rName !== 'vetter') {
            delete nextOv[k]
            ovChanged = true
          }
        }
      }
      if (ovChanged) $localRoleOverrides.set(nextOv)
      const refreshes = [fetchLoops({ silent: true })]
      if ($selectedLoopLane.get() === laneKey) {
        refreshes.push(fetchLoopView(laneKey, { campaign: $selectedLoopCampaign.get(), silent: true }))
      }
      void Promise.allSettled(refreshes)
      return res
    } catch (e) {
      host.notifyError?.(e, 'Could not update role policy')
      throw e
    } finally {
      $loopActionBusy.set('')
    }
  }

  const patchLaneGuardianCache = (laneKey, patch) => {
    if (!laneKey || !patch || typeof patch !== 'object' || Object.keys(patch).length === 0) return
    const curData = $loopsData.get() || {}
    const patchList = arr => Array.isArray(arr)
      ? arr.map(item => (item && str(item.lane || item.name) === laneKey ? { ...item, ...patch } : item))
      : []
    const curAurora = (curData.aurora_lanes && typeof curData.aurora_lanes === 'object') ? curData.aurora_lanes : {}
    const nextAurora = laneKey in curAurora && curAurora[laneKey] && typeof curAurora[laneKey] === 'object'
      ? { ...curAurora, [laneKey]: { ...curAurora[laneKey], ...patch } }
      : curAurora
    $loopsData.set({
      ...curData,
      loops: patchList(curData.loops),
      project_role_mixes: patchList(curData.project_role_mixes),
      lanes_without_loop: patchList(curData.lanes_without_loop),
      aurora_lanes: nextAurora
    })
    const curViews = $loopViewByLane.get() || {}
    if (curViews[laneKey] && typeof curViews[laneKey] === 'object') {
      const prevView = curViews[laneKey]
      const prevGuardian = (prevView.guardian && typeof prevView.guardian === 'object') ? prevView.guardian : {}
      const prevSummary = (prevView.lane_summary && typeof prevView.lane_summary === 'object') ? prevView.lane_summary : {}
      $loopViewByLane.set({
        ...curViews,
        [laneKey]: {
          ...prevView,
          guardian: { ...prevGuardian, ...patch },
          lane_summary: { ...prevSummary, ...patch }
        }
      })
    }
  }

  const extractGuardianPatch = res => {
    const laneObj = (res && typeof res.lane === 'object' && res.lane) ? res.lane : (res && typeof res === 'object' ? res : {})
    const patch = {}
    for (const k of ['guardian_mode', 'guardian_mode_set_by', 'guardian_mode_set_at', 'guardian_state', 'guardian_updated_at']) {
      if (k in laneObj) patch[k] = laneObj[k]
      else if (res && typeof res === 'object' && k in res) patch[k] = res[k]
    }
    return patch
  }

  const refreshGuardianLane = laneKey => {
    const refreshes = [fetchLoops({ silent: true })]
    if ($selectedLoopLane.get() === laneKey) {
      refreshes.push(fetchLoopView(laneKey, { campaign: $selectedLoopCampaign.get(), silent: true }))
    }
    void Promise.allSettled(refreshes)
  }

  const updateLaneGuardian = async (lane, payload = {}) => {
    const laneKey = str(lane).trim()
    if (!laneKey) return null
    const prevLoopsData = $loopsData.get()
    const prevViews = $loopViewByLane.get()
    const optimisticPatch = {}
    if (payload && typeof payload === 'object') {
      if (payload.guardian_mode !== undefined) optimisticPatch.guardian_mode = str(payload.guardian_mode).trim().toLowerCase()
      if (payload.guardian_state && typeof payload.guardian_state === 'object') optimisticPatch.guardian_state = payload.guardian_state
    }
    if (Object.keys(optimisticPatch).length > 0) patchLaneGuardianCache(laneKey, optimisticPatch)
    $loopActionBusy.set(`guardian:${laneKey}`)
    try {
      const res = await ctx.rest(`/loops/lanes/${encodeURIComponent(laneKey)}/guardian`, loopsRestOpts({
        method: 'PUT',
        timeoutMs: 12_000,
        body: payload
      }))
      const serverPatch = extractGuardianPatch(res)
      if (Object.keys(serverPatch).length > 0) patchLaneGuardianCache(laneKey, serverPatch)
      refreshGuardianLane(laneKey)
      return res
    } catch (e) {
      $loopsData.set(prevLoopsData)
      $loopViewByLane.set(prevViews)
      host.notifyError?.(e, 'Could not update lane guardian')
      throw e
    } finally {
      $loopActionBusy.set('')
    }
  }

  const triggerLaneGuardian = async (lane, kind) => {
    const laneKey = str(lane).trim()
    const k = str(kind).trim().toLowerCase()
    if (!laneKey || !k) return null
    $loopActionBusy.set(`guardian-trigger:${laneKey}:${k}`)
    try {
      const res = await ctx.rest(`/loops/lanes/${encodeURIComponent(laneKey)}/guardian/trigger`, loopsRestOpts({
        method: 'POST',
        timeoutMs: 12_000,
        body: { kind: k }
      }))
      const serverPatch = extractGuardianPatch(res)
      if (Object.keys(serverPatch).length > 0) patchLaneGuardianCache(laneKey, serverPatch)
      refreshGuardianLane(laneKey)
      return res
    } catch (e) {
      host.notifyError?.(e, `Could not trigger guardian ${k}`)
      throw e
    } finally {
      $loopActionBusy.set('')
    }
  }

  const applyGuardianSuggestion = async (lane, suggestionId) => {
    const laneKey = str(lane).trim()
    const sid = str(suggestionId).trim()
    if (!laneKey || !sid) return null
    $loopActionBusy.set(`guardian-suggestion:${laneKey}:${sid}`)
    try {
      const res = await ctx.rest(
        `/loops/lanes/${encodeURIComponent(laneKey)}/guardian/suggestions/${encodeURIComponent(sid)}/apply`,
        loopsRestOpts({ method: 'POST', timeoutMs: 12_000, body: {} })
      )
      const serverPatch = extractGuardianPatch(res)
      if (Object.keys(serverPatch).length > 0) patchLaneGuardianCache(laneKey, serverPatch)
      refreshGuardianLane(laneKey)
      return res
    } catch (e) {
      host.notifyError?.(e, 'Could not apply guardian suggestion')
      throw e
    } finally {
      $loopActionBusy.set('')
    }
  }

  const dismissGuardianSuggestion = async (lane, suggestionId) => {
    const laneKey = str(lane).trim()
    const sid = str(suggestionId).trim()
    if (!laneKey || !sid) return null
    $loopActionBusy.set(`guardian-suggestion:${laneKey}:${sid}`)
    try {
      const res = await ctx.rest(
        `/loops/lanes/${encodeURIComponent(laneKey)}/guardian/suggestions/${encodeURIComponent(sid)}/dismiss`,
        loopsRestOpts({ method: 'POST', timeoutMs: 12_000, body: {} })
      )
      const serverPatch = extractGuardianPatch(res)
      if (Object.keys(serverPatch).length > 0) patchLaneGuardianCache(laneKey, serverPatch)
      refreshGuardianLane(laneKey)
      return res
    } catch (e) {
      host.notifyError?.(e, 'Could not dismiss guardian suggestion')
      throw e
    } finally {
      $loopActionBusy.set('')
    }
  }

  const previewLoopBootstrap = async repoPath => {
    const rp = str(repoPath).trim()
    if (!rp) return null
    $setupPreviewLoading.set(true)
    $setupPreviewError.set('')
    try {
      const res = await ctx.rest('/loops/bootstrap/preview', loopsRestOpts({
        method: 'POST',
        timeoutMs: 15_000,
        body: { repo_path: rp }
      }))
      $setupPreview.set(res || null)
      return res
    } catch (e) {
      $setupPreviewError.set(str(e?.message || e))
      return null
    } finally {
      $setupPreviewLoading.set(false)
    }
  }

  const runLoopBootstrap = async ({ repo_path, lane = '', merge_mode = '' } = {}) => {
    const rp = str(repo_path).trim()
    if (!rp) return null
    $loopActionBusy.set('bootstrap')
    $setupPreviewError.set('')
    try {
      const body = { repo_path: rp }
      if (str(lane).trim()) body.lane = str(lane).trim()
      if (str(merge_mode).trim()) body.merge_mode = str(merge_mode).trim()
      const res = await ctx.rest('/loops/bootstrap', loopsRestOpts({
        method: 'POST',
        timeoutMs: 25_000,
        body
      }))
      await fetchLoops({ silent: true })
      const createdLane = str(res?.lane || lane || '').trim()
      if (createdLane) openLoopDetail(createdLane, 'progress')
      else openLoopsPortfolio()
      return res
    } catch (e) {
      $setupPreviewError.set(str(e?.message || e))
      host.notifyError?.(e, 'Could not bootstrap repo loop')
      return null
    } finally {
      $loopActionBusy.set('')
    }
  }

  const submitLoopIdea = async ({ lane = '', repo_path = '', title = '', priority = 'P2', create_github_issue = false } = {}) => {
    const cleanTitle = str(title).trim()
    if (!cleanTitle) return null
    $loopActionBusy.set('idea')
    try {
      const body = { title: cleanTitle, priority: str(priority || 'P2'), create_github_issue: Boolean(create_github_issue) }
      if (str(lane).trim()) body.lane = str(lane).trim()
      if (str(repo_path).trim()) body.repo_path = str(repo_path).trim()
      const res = await ctx.rest('/loops/idea', loopsRestOpts({
        method: 'POST',
        timeoutMs: 15_000,
        body
      }))
      if (str(lane).trim()) void fetchLoopView(lane, { campaign: $selectedLoopCampaign.get(), silent: true })
      return res
    } catch (e) {
      host.notifyError?.(e, 'Could not record idea')
      return null
    } finally {
      $loopActionBusy.set('')
    }
  }

  const runLoopDoctor = async ({ lane = '', repo_path = '', run_probes = true } = {}) => {
    $loopActionBusy.set('doctor')
    try {
      const body = { run_probes: Boolean(run_probes) }
      if (str(lane).trim()) body.lane = str(lane).trim()
      if (str(repo_path).trim()) body.repo_path = str(repo_path).trim()
      const res = await ctx.rest('/loops/doctor', loopsRestOpts({
        method: 'POST',
        timeoutMs: 30_000,
        body
      }))
      if (str(lane).trim()) void fetchLoopView(lane, { campaign: $selectedLoopCampaign.get(), silent: true })
      return res
    } catch (e) {
      host.notifyError?.(e, 'Could not run probes')
      return null
    } finally {
      $loopActionBusy.set('')
    }
  }

  const inFlightSpecKeys = new Set()
  const inFlightSpecByLane = new Map()
  const specRefreshTimers = new Map()
  const specRefreshPendingLanes = new Set()
  let storeDisposed = false

  const scheduleSpecDecisionRefresh = (laneKey) => {
    if (storeDisposed) return
    const lk = str(laneKey).trim()
    if (!lk) {
      void fetchLoops({ silent: true })
      return
    }
    if (!specRefreshPendingLanes.has(lk)) return
    const pendingInLane = inFlightSpecByLane.get(lk)
    if (pendingInLane && pendingInLane.size > 0) return
    const existingTimer = specRefreshTimers.get(lk)
    if (existingTimer) clearTimeout(existingTimer)
    const timer = setTimeout(() => {
      specRefreshTimers.delete(lk)
      if (storeDisposed) return
      specRefreshPendingLanes.delete(lk)
      void (async () => {
        const refreshed = await fetchLoopView(lk, { campaign: $selectedLoopCampaign.get(), silent: true })
        if (storeDisposed) return
        if (refreshed) {
          const stillPendingRefs = new Set()
          const pendingList = Array.isArray(refreshed?.pending_idea_approvals)
            ? refreshed.pending_idea_approvals
            : []
          for (const sp of pendingList) {
            const ref = str(sp?.file || sp?.path || sp?.spec_file || sp?.basename || sp?.id || '').trim().replace(/^\/+/, '')
            if (!ref) continue
            stillPendingRefs.add(`${lk}:${ref}`)
            stillPendingRefs.add(`${lk}:${ref.split('/').pop()}`)
          }
          const cur = { ...($decidedSpecFiles.get() || {}) }
          let changed = false
          const prefix = `${lk}:`
          for (const key of Object.keys(cur)) {
            if (!key.startsWith(prefix)) continue
            if (inFlightSpecKeys.has(key) || stillPendingRefs.has(key)) continue
            delete cur[key]
            changed = true
          }
          if (changed) $decidedSpecFiles.set(cur)
        }
        void fetchLoops({ silent: true })
      })()
    }, 250)
    specRefreshTimers.set(lk, timer)
  }

  const submitSpecDecision = async ({ lane = '', repo_path = '', spec_file = '', decision = 'approve', reason = '' } = {}) => {
    const rawRef = str(spec_file).trim().replace(/^\/+/, '')
    const sf = rawRef.split('/').pop()
    if (!rawRef || !sf) return null
    const laneKey = str(lane).trim()
    const optKey = `${laneKey}:${rawRef}`
    const optBaseKey = `${laneKey}:${sf}`
    if (inFlightSpecKeys.has(optKey) || inFlightSpecKeys.has(optBaseKey)) return null
    inFlightSpecKeys.add(optKey)
    inFlightSpecKeys.add(optBaseKey)
    if (laneKey) {
      let laneSet = inFlightSpecByLane.get(laneKey)
      if (!laneSet) {
        laneSet = new Set()
        inFlightSpecByLane.set(laneKey, laneSet)
      }
      laneSet.add(optKey)
      const existingTimer = specRefreshTimers.get(laneKey)
      if (existingTimer) {
        clearTimeout(existingTimer)
        specRefreshTimers.delete(laneKey)
      }
    }
    $decidedSpecFiles.set({ ...($decidedSpecFiles.get() || {}), [optKey]: decision, [optBaseKey]: decision })
    try {
      const body = { spec_file: rawRef, decision }
      if (laneKey) body.lane = laneKey
      if (str(repo_path).trim()) body.repo_path = str(repo_path).trim()
      if (str(reason).trim()) body.reason = str(reason).trim()
      const res = await ctx.rest('/loops/spec-decision', loopsRestOpts({
        method: 'POST',
        timeoutMs: 15_000,
        body
      }))
      if (laneKey) specRefreshPendingLanes.add(laneKey)
      const verb = decision === 'approve' ? 'Approved' : (decision === 'defer' || decision === 'backlog' ? 'Moved to backlog' : 'Rejected')
      host.notify?.(`${verb}: ${sf.replace(/\.md$/i, '')}`)
      return res
    } catch (e) {
      const cur = { ...($decidedSpecFiles.get() || {}) }
      delete cur[optKey]
      delete cur[optBaseKey]
      $decidedSpecFiles.set(cur)
      host.notifyError?.(e, `Could not ${decision} idea/spec`)
      return null
    } finally {
      inFlightSpecKeys.delete(optKey)
      inFlightSpecKeys.delete(optBaseKey)
      if (laneKey) {
        const laneSet = inFlightSpecByLane.get(laneKey)
        if (laneSet) {
          laneSet.delete(optKey)
          if (laneSet.size === 0) inFlightSpecByLane.delete(laneKey)
        }
      }
      scheduleSpecDecisionRefresh(laneKey)
    }
  }

  let saturateInflight = null
  const saturateLoops = async ({ lane = '' } = {}) => {
    if (saturateInflight) return saturateInflight
    const laneKey = str(lane).trim()
    const busyKey = laneKey ? `saturate:${laneKey}` : 'saturate:all'
    $loopActionBusy.set(busyKey)
    const run = (async () => {
      try {
        const body = laneKey ? { lane: laneKey } : {}
        const res = await ctx.rest('/loops/saturate', loopsRestOpts({
          method: 'POST',
          timeoutMs: 50_000,
          body
        }))
        const refreshes = [fetchLoops({ silent: true, force: true })]
        const selLane = str($selectedLoopLane.get()).trim()
        if (selLane && (!laneKey || selLane === laneKey)) {
          refreshes.push(fetchLoopView(selLane, { campaign: $selectedLoopCampaign.get(), silent: true }))
        }
        await Promise.allSettled(refreshes)
        const summary = summarizeSaturateResult(res, laneKey)
        if (summary) host.notify?.(summary)
        return res
      } catch (e) {
        host.notifyError?.(e, laneKey ? `Could not refill ${laneKey}` : 'Could not saturate starved lanes')
        return null
      } finally {
        saturateInflight = null
        $loopActionBusy.set('')
      }
    })()
    saturateInflight = run
    return run
  }

  const openLoopsPortfolio = () => {
    $loopsMode.set('portfolio')
    $selectedDagKey.set(null)
    host.navigate?.(LOOPS_PATH)
    void fetchLoops()
  }

  const openLoopDetail = (lane, tab = 'progress', { campaign = null, dagKey = null, group = null } = {}) => {
    const laneKey = str(lane).trim()
    if (!laneKey) { openLoopsPortfolio(); return }
    $selectedLoopLane.set(laneKey)
    $selectedLoopCampaign.set(campaign || null)
    $selectedLoopTab.set(tab || 'progress')
    $selectedDagKey.set(dagKey || null)
    if (group != null) $explorerGroupFilter.set(group)
    $loopsMode.set('detail')
    host.navigate?.(LOOPS_PATH)
    void fetchLoopView(laneKey, { campaign })
  }

  const openLoopSetup = repoPath => {
    const rp = str(repoPath).trim()
    $setupRepoPath.set(rp)
    $setupPreview.set(null)
    $setupPreviewError.set('')
    $loopsMode.set('setup')
    host.navigate?.(LOOPS_PATH)
    if (rp) void previewLoopBootstrap(rp)
  }

  // ── Three-Column Lane Deck & Human Session Mapping ───────────────────────

  const emitLaneDeckChanged = () => {
    if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof Event === 'function') {
      try { window.dispatchEvent(new Event(LANE_DECK_CHANGED_EVENT)) } catch {}
    }
  }

  const callDesktopCoreApi = async (path, extra = {}) => {
    const gw = str($loopsGateway.get() || routedGateway()).trim() || LOCAL
    const api = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
    const opts = { path, connectionId: gw, method: extra.method || 'GET', timeoutMs: extra.timeoutMs || 10_000, ...(extra.body ? { body: extra.body } : {}) }
    if (typeof api === 'function') return api(opts)
    if (typeof ctx.api === 'function') return ctx.api(opts)
    return null
  }

  const isSyntheticOrAutomatedSession = s => {
    if (!s || typeof s !== 'object') return true
    const id = str(s.id || s.session_id).trim()
    if (!id || id === 'needs_you_inbox' || id.endsWith(':needs_you_inbox')) return true
    if (id.startsWith('project_inbox_') || id.includes(':project_inbox_')) return true
    if (id.startsWith('card_sess_') || id.includes(':card_sess_')) return true
    if (Boolean(s.archived) || Boolean(s.automated)) return true
    const rawSrc = str(s.source || '').trim().toLowerCase()
    const createdSrc = str(s.created_source ?? s?.metadata?.created_source ?? '').trim().toLowerCase()
    // Gateway peer-refresh rewrites `sessions.source` on `local-*` chats to `'local'` while
    // preserving `created_source` (`'desktop'`, `'gui'`, `'cli'`, `'acp'`, etc.). Unwrap
    // `'local'` through `created_source` and accept only interactive Desktop/GUI human chats.
    const src = rawSrc === 'local' ? (createdSrc || 'local') : (rawSrc || createdSrc)
    if (src && src !== 'desktop' && src !== 'gui' && src !== 'local') return true
    const title = str(s.title || '').trim()
    if (/^repo-manager-/i.test(title) || /background tasks$/i.test(title)) return true
    return false
  }

  const knownLaneSpecs = () => {
    const ld = $loopsData.get() || {}
    const out = new Map()
    const add = obj => {
      const lane = str(obj?.lane || obj?.name).trim()
      if (!lane || out.has(lane)) return
      out.set(lane, {
        lane,
        repoPath: str(obj?.repo_path || '').trim().replace(/\/+$/, ''),
        title: str(obj?.title || obj?.repo_name || lane).trim()
      })
    }
    for (const l of (Array.isArray(ld.loops) ? ld.loops : [])) add(l)
    for (const p of (Array.isArray(ld.project_role_mixes) ? ld.project_role_mixes : [])) add(p)
    for (const x of (Array.isArray(ld.lanes_without_loop) ? ld.lanes_without_loop : [])) add(x)
    return [...out.values()]
  }

  const laneTitleKey = value => str(value).trim()
    .replace(/^repopt:\s*/i, '')
    .toLowerCase().replace(/[^a-z0-9_-]/g, '')

  const laneSessionActivity = row => {
    for (const value of [row.last_active, row.last_activity_at, row.started_at]) {
      if (value === null || value === undefined || value === '') continue
      const numeric = Number(value)
      if (Number.isFinite(numeric)) return numeric
      const parsed = Date.parse(value)
      if (Number.isFinite(parsed)) return parsed / 1000
    }
    return 0
  }

  const sortLaneThreads = threads => threads.sort((x, y) => {
    if (x.isRepoptPrimary !== y.isRepoptPrimary) return x.isRepoptPrimary ? -1 : 1
    return y.lastActive - x.lastActive
  })

  const matchLaneSpec = ({ repoptTarget = '', cwd = '', specs = null } = {}) => {
    const cleanCwd = str(cwd || '').trim().replace(/\/+$/, '')
    const list = Array.isArray(specs) ? specs : knownLaneSpecs()
    if (repoptTarget) {
      const matched = list.find(sp => [sp.lane, sp.title].some(t => laneTitleKey(t) === repoptTarget))
      return matched?.lane || ''
    }
    for (const sp of list) {
      if (sp.repoPath && cleanCwd && (cleanCwd === sp.repoPath || cleanCwd.startsWith(`${sp.repoPath}/`))) return sp.lane
      if (cleanCwd && (cleanCwd.endsWith(`/code/${sp.lane}`) || cleanCwd.endsWith(`/${sp.lane}`))) return sp.lane
    }
    return ''
  }

  const classifyLaneSessionRow = (s, specs = null) => {
    const sid = str(s?.id || s?.session_id).trim()
    if (!sid || isSyntheticOrAutomatedSession(s)) return null
    const title = str(s.title || '').trim()
    const cwd = str(s.cwd || '').trim().replace(/\/+$/, '')
    const repoptMatch = title.match(/^repopt:\s*(.+)$/i)
    const repoptTarget = repoptMatch ? laneTitleKey(repoptMatch[1]) : ''
    const matchedLane = matchLaneSpec({ repoptTarget, cwd, specs })
    if (!matchedLane) return { sid, matchedLane: '' }
    const outcomeKind = str(s.outcome?.kind || s.outcome?.status?.kind || '').toLowerCase()
    return {
      sid,
      matchedLane,
      isRepoptPrimary: Boolean(repoptMatch),
      threadRow: {
        id: sid,
        title: title || `Chat · ${matchedLane}`,
        isRepoptPrimary: Boolean(repoptMatch),
        lastActive: laneSessionActivity(s),
        unread: Boolean(s.unread),
        running: outcomeKind === 'running' || Boolean(s.is_active)
      }
    }
  }

  let laneSessionsInflight = null
  const probedUnknownSessions = new Map()
  const probedLaneThreads = new Map()
  const probedNonLaneIds = new Set()
  const fetchLaneSessions = async ({ silent = true } = {}) => {
    if (laneSessionsInflight) return laneSessionsInflight
    const run = (async () => {
      try {
        // Use source-filtered /api/profiles/sessions (limit <= 100, including peer-refreshed
        // `source='local'` rows) so high-frequency cron/oneshot runs never starve interactive
        // desktop/gui lane chats (`repopt: <Repo>`). Fall back to /api/sessions?limit=100.
        let res = null
        try {
          res = await callDesktopCoreApi(
            '/api/profiles/sessions?limit=100&offset=0&min_messages=0&archived=exclude&order=recent&profile=all&sources=desktop,gui,local',
            { timeoutMs: 8_000 }
          )
        } catch {
          res = null
        }
        if (!Array.isArray(res?.sessions) && !Array.isArray(res)) {
          try {
            res = await callDesktopCoreApi(
              '/api/sessions?limit=100&offset=0&archived=exclude&order=recent&sources=desktop,gui,local',
              { timeoutMs: 8_000 }
            )
          } catch {
            res = null
          }
        }
        if (!Array.isArray(res?.sessions) && !Array.isArray(res)) {
          res = await callDesktopCoreApi(
            '/api/sessions?limit=100&offset=0&archived=exclude&order=recent',
            { timeoutMs: 8_000 }
          )
        }
        const hasSessionsArray = Array.isArray(res?.sessions) || Array.isArray(res)
        const list = Array.isArray(res?.sessions) ? res.sessions : (Array.isArray(res) ? res : [])
        if (!list.length && !silent) return $laneSessionsByLane.get()
        const specs = knownLaneSpecs()
        const byLane = {}
        const nonLane = {}
        for (const sp of specs) {
          byLane[sp.lane] = { primarySessionId: '', primaryTitle: '', threads: [] }
        }
        for (const s of list) {
          const classified = classifyLaneSessionRow(s, specs)
          if (!classified) continue
          if (!classified.matchedLane) {
            nonLane[classified.sid] = true
            continue
          }
          const bucket = byLane[classified.matchedLane] || (byLane[classified.matchedLane] = { primarySessionId: '', primaryTitle: '', threads: [] })
          bucket.threads.push(classified.threadRow)
          if (classified.isRepoptPrimary && !bucket.primarySessionId) {
            bucket.primarySessionId = classified.sid
            bucket.primaryTitle = classified.threadRow.title
          }
        }
        for (const [probedId, entry] of probedLaneThreads.entries()) {
          const b = byLane[entry.lane]
          if (b && !b.threads.some(t => t.id === probedId)) {
            b.threads.push(entry.threadRow)
          }
        }
        for (const id of probedNonLaneIds) {
          const matchedAny = Object.values(byLane).some(b => b.threads.some(t => t.id === id))
          if (!matchedAny) nonLane[id] = true
        }
        for (const lane of Object.keys(byLane)) {
          const b = byLane[lane]
          sortLaneThreads(b.threads)
          if (b.threads.length > 0) {
            b.primarySessionId = b.threads[0].id
            b.primaryTitle = b.threads[0].title
          }
        }
        if (Object.keys(byLane).length > 0) $laneSessionsByLane.set(byLane)
        if (hasSessionsArray && list.length > 0) $laneSessionsHydrated.set(true)
        $nonLaneSessionIds.set(nonLane)
        emitLaneDeckChanged()
        return byLane
      } catch {
        return $laneSessionsByLane.get()
      } finally {
        laneSessionsInflight = null
      }
    })()
    laneSessionsInflight = run
    return run
  }

  const focusedSessionMatchesLoopsGateway = (explicitConnectionId = '') => {
    const loopsGw = str($loopsGateway.get() || routedGateway()).trim()
    const conn = str(
      explicitConnectionId
      || host.state?.focusedSessionOwner?.get?.()?.connectionId
      || host.state?.connectionId?.get?.()
      || ''
    ).trim()
    if (!conn || !loopsGw) return true
    return conn === loopsGw
  }

  const matchLaneForSessionId = sid => {
    const clean = str(sid).trim()
    if (!clean) return ''
    const plain = clean.includes(':') ? clean.split(':').pop() : clean
    const byLane = $laneSessionsByLane.get() || {}
    for (const [lane, info] of Object.entries(byLane)) {
      if (info?.primarySessionId === plain || info?.primarySessionId === clean) return lane
      if (Array.isArray(info?.threads) && info.threads.some(t => t.id === plain || t.id === clean)) return lane
    }
    return ''
  }

  const resolveUnknownSessionLane = async sid => {
    const clean = str(sid).trim()
    if (!clean) return ''
    const plain = clean.includes(':') ? clean.split(':').pop() : clean
    if (!plain) return ''
    const existing = matchLaneForSessionId(clean)
    if (existing) return existing
    const curNonLane = $nonLaneSessionIds.get() || {}
    if (curNonLane[plain] || curNonLane[clean]) return ''
    if (probedUnknownSessions.has(plain)) return probedUnknownSessions.get(plain)
    const job = (async () => {
      try {
        const res = await callDesktopCoreApi(`/api/sessions/${encodeURIComponent(plain)}`, { timeoutMs: 6_000 })
        const row = res?.session && typeof res.session === 'object' ? res.session : res
        const rowId = str(row?.id || row?.session_id || '').trim()
        if (!rowId) return ''
        const classified = classifyLaneSessionRow(row)
        if (classified && classified.matchedLane) {
          const { matchedLane, threadRow } = classified
          const prevByLane = $laneSessionsByLane.get() || {}
          const prevBucket = prevByLane[matchedLane] || { primarySessionId: '', primaryTitle: '', threads: [] }
          probedLaneThreads.set(rowId, { lane: matchedLane, threadRow })
          probedNonLaneIds.delete(plain)
          probedNonLaneIds.delete(clean)
          const nextThreads = sortLaneThreads([
            threadRow,
            ...(Array.isArray(prevBucket.threads) ? prevBucket.threads.filter(t => t.id !== rowId) : [])
          ])
          $laneSessionsByLane.set({
            ...prevByLane,
            [matchedLane]: {
              primarySessionId: nextThreads[0].id,
              primaryTitle: nextThreads[0].title,
              threads: nextThreads
            }
          })
          const nowFocused = str(host.state?.focusedStoredSessionId?.get?.() || '').trim()
          const nowPlain = nowFocused.includes(':') ? nowFocused.split(':').pop() : nowFocused
          if ((nowPlain === plain || nowFocused === clean) && focusedSessionMatchesLoopsGateway()) {
            $laneDeckAutoHidden.set(false)
            if ($selectedLoopLane.get() !== matchedLane) {
              $selectedLoopLane.set(matchedLane)
              void fetchLoopView(matchedLane, { silent: true })
            }
          }
          emitLaneDeckChanged()
          return matchedLane
        }
        probedNonLaneIds.add(plain)
        probedNonLaneIds.add(clean)
        $nonLaneSessionIds.set({ ...($nonLaneSessionIds.get() || {}), [plain]: true, [clean]: true })
        const nowFocused = str(host.state?.focusedStoredSessionId?.get?.() || '').trim()
        const nowPlain = nowFocused.includes(':') ? nowFocused.split(':').pop() : nowFocused
        if ((nowPlain === plain || nowFocused === clean) && $laneDeckMode.get() !== 'portfolio') {
          $laneDeckAutoHidden.set(true)
        }
        emitLaneDeckChanged()
        return ''
      } catch {
        return ''
      } finally {
        probedUnknownSessions.delete(plain)
      }
    })()
    probedUnknownSessions.set(plain, job)
    return job
  }

  const syncFocusedSessionLane = sid => {
    const clean = str(sid).trim()
    if (!clean) return
    const plain = clean.includes(':') ? clean.split(':').pop() : clean
    if (!focusedSessionMatchesLoopsGateway()) {
      if ($laneDeckMode.get() !== 'portfolio') {
        $laneDeckAutoHidden.set(true)
        emitLaneDeckChanged()
      }
      return
    }
    const matchedLane = matchLaneForSessionId(clean)
    if (matchedLane) {
      if ($laneDeckAutoHidden.get()) $laneDeckAutoHidden.set(false)
      if ($selectedLoopLane.get() !== matchedLane) {
        $selectedLoopLane.set(matchedLane)
        void fetchLoopView(matchedLane, { silent: true })
      }
      emitLaneDeckChanged()
      return
    }
    const nonLane = $nonLaneSessionIds.get() || {}
    if (nonLane[plain] || nonLane[clean] || $laneSessionsHydrated.get()) {
      if ($laneDeckMode.get() !== 'portfolio') {
        $laneDeckAutoHidden.set(true)
        emitLaneDeckChanged()
      }
    }
    if (!nonLane[plain] && !nonLane[clean] && knownLaneSpecs().length > 0) {
      void resolveUnknownSessionLane(clean)
    }
  }

  const hydrateThreeColumnAfterLoops = async () => {
    await fetchLaneSessions({ silent: true })
    const focusedSid = str(host.state.focusedStoredSessionId?.get?.() || '').trim()
    let focusedLane = focusedSid ? matchLaneForSessionId(focusedSid) : ''
    if (focusedSid && !focusedLane) {
      const plain = focusedSid.includes(':') ? focusedSid.split(':').pop() : focusedSid
      const nonLane = $nonLaneSessionIds.get() || {}
      if (!nonLane[plain] && !nonLane[focusedSid]) {
        focusedLane = await resolveUnknownSessionLane(focusedSid)
      }
    }
    const curSel = str($selectedLoopLane.get() || '').trim()
    if (focusedLane) {
      $laneDeckAutoHidden.set(false)
      if (curSel !== focusedLane) $selectedLoopLane.set(focusedLane)
      if (!$loopViewByLane.get()?.[focusedLane]) void fetchLoopView(focusedLane, { silent: true })
      return
    }
    if (!curSel) {
      const rows = buildSidebarLaneRows({
        loopsData: $loopsData.get(),
        loopsGateway: $loopsGateway.get(),
        attention: $attention.get(),
        asksHealthy: $asksHealthy.get(),
        matchLoopForEntry
      })
      if (rows.length > 0) {
        $selectedLoopLane.set(rows[0].lane)
        void fetchLoopView(rows[0].lane, { silent: true })
      }
    }
  }

  const setLaneDeckOpen = val => {
    const next = Boolean(val)
    $laneDeckOpen.set(next)
    if (next) $laneDeckAutoHidden.set(false)
    ctx.storage?.set?.('laneDeckOpen', next)
    if (next) {
      host.undismissPane?.(LANE_DECK_PANE_ID)
      host.revealPane?.(LANE_DECK_PANE_ID)
    }
    emitLaneDeckChanged()
  }

  const toggleLaneDeck = () => setLaneDeckOpen(!$laneDeckOpen.get() || $laneDeckAutoHidden.get())

  const toggleIdeaDetails = ideaKey => {
    const key = str(ideaKey).trim()
    if (!key) return
    const cur = $expandedIdeaDetails.get() || {}
    $expandedIdeaDetails.set({ ...cur, [key]: !cur[key] })
  }

  const toggleLaneMilestone = milestoneKey => {
    const key = str(milestoneKey).trim()
    if (!key) return
    const cur = $expandedLaneMilestones.get() || {}
    $expandedLaneMilestones.set({ ...cur, [key]: !cur[key] })
  }

  const openLaneHumanSession = async (sessionId, { fallbackExitRoute = true } = {}) => {
    const sid = str(sessionId).trim()
    const gw = str($loopsGateway.get() || routedGateway()).trim() || LOCAL
    if (sid && typeof host.openSession === 'function') {
      const route = routeFor({ gateway: gw, profile: 'default' }, routedGateway(), host.state.gateways?.get?.() ?? [])
      try {
        await host.openSession(sid, route ? { route } : {})
        const curPath = currentHashPath()
        if (curPath === LOOPS_PATH || curPath === ATTENTION_PATH || curPath === ROLE_LOG_PATH) {
          host.navigate?.(`/${sid}`)
        }
        return true
      } catch (e) {
        log('openLaneHumanSession fallback', sid, str(e?.message || e))
      }
    }
    if (fallbackExitRoute) {
      const curPath = currentHashPath()
      if (curPath === LOOPS_PATH || curPath === ATTENTION_PATH || curPath === ROLE_LOG_PATH) {
        const back = str($lastSessionRoute.get() || '/').trim() || '/'
        host.navigate?.(back)
      }
    }
    return false
  }

  const ensureLaneSessionInflight = new Map()
  const ensureLaneHumanSession = async laneKey => {
    const key = str(laneKey).trim()
    if (!key) return ''
    if (ensureLaneSessionInflight.has(key)) return ensureLaneSessionInflight.get(key)
    const job = (async () => {
      try {
        const spec = knownLaneSpecs().find(sp => sp.lane === key) || null
        const res = await ctx.rest(`/lanes/${encodeURIComponent(key)}/ensure-session`, loopsRestOpts({
          method: 'POST',
          timeoutMs: 15_000,
          body: {
            ...(spec?.repoPath ? { repo_path: spec.repoPath } : {}),
            ...(spec?.title ? { title: spec.title } : {})
          }
        }))
        const sid = str(res?.session_id || '').trim()
        if (!sid) return ''
        const title = str(res?.title || '').trim() || `repopt: ${key}`
        const prev = $laneSessionsByLane.get() || {}
        const prevBucket = prev[key] || { primarySessionId: '', primaryTitle: '', threads: [] }
        const threadRow = {
          id: sid,
          title,
          isRepoptPrimary: /^repopt:/i.test(title),
          lastActive: Date.now() / 1000,
          unread: false,
          running: false
        }
        const nextThreads = [
          threadRow,
          ...(Array.isArray(prevBucket.threads) ? prevBucket.threads.filter(t => t.id !== sid) : [])
        ]
        $laneSessionsByLane.set({
          ...prev,
          [key]: {
            primarySessionId: sid,
            primaryTitle: title,
            threads: nextThreads
          }
        })
        probedLaneThreads.set(sid, { lane: key, threadRow })
        emitLaneDeckChanged()
        return sid
      } catch (e) {
        log('ensureLaneHumanSession error', key, str(e?.message || e))
        return ''
      } finally {
        ensureLaneSessionInflight.delete(key)
      }
    })()
    ensureLaneSessionInflight.set(key, job)
    return job
  }

  const resolvePrimaryLaneSessionId = async (laneKey, { autoCreate = false } = {}) => {
    let map = $laneSessionsByLane.get() || {}
    if (str(map[laneKey]?.primarySessionId).trim()) return str(map[laneKey].primarySessionId).trim()
    map = await fetchLaneSessions({ silent: true })
    const fetched = str(map?.[laneKey]?.primarySessionId || '').trim()
    if (fetched) return fetched
    if (autoCreate) return ensureLaneHumanSession(laneKey)
    return ''
  }

  // Discussion only prepares a draft in the standing human chat. It must not
  // answer the ask, release a hold, or submit a worker turn as a side effect.
  const discussInLaneChat = async entry => {
    if (!entry) return false
    try {
      if (typeof host.composer?.setDraft !== 'function') throw new Error('Chat drafts are not available in this Desktop version')
      const raw = entry.raw || entry
      const card = raw.card || {}
      const cardId = str(entry.card_id || card.id || raw.id).trim()
      const owner = str(entry.owning_session_id || raw.owning_session_id || card.owning_session_id || entry.session_id).trim()
      let lane = str(entry.lane || raw.lane || raw.context?.lane || card.lane || matchLoopForEntry(entry)?.lane).trim() || matchLaneForSessionId(owner)
      if (!lane) lane = await resolveUnknownSessionLane(owner)
      const isStandingLaneChat = row => {
        if (isSyntheticOrAutomatedSession(row)) return false
        const source = str(row.source).trim().toLowerCase()
        const created = str(row.created_source || row.metadata?.created_source).trim().toLowerCase()
        if ((source === 'local' || !source ? created : source) !== 'desktop') return false
        const target = str(row.title).match(/^repopt:\s*(.+)$/i)?.[1]
        if (!target) return false

        const classified = classifyLaneSessionRow(row)
        const expectedLane = lane || classified?.matchedLane
        const spec = knownLaneSpecs().find(sp => sp.lane === expectedLane)
        return Boolean(expectedLane && [expectedLane, spec?.title].filter(Boolean).some(t => laneTitleKey(t) === laneTitleKey(target)))
      }
      let sid = ''
      if (owner && !isSyntheticOrAutomatedSession({ id: owner })) {
        let res
        try {
          res = await callDesktopCoreApi(`/api/sessions/${encodeURIComponent(owner)}`)
        } catch (e) {
          if (!/404|not found/i.test(str(e?.message || e))) throw e
        }
        const row = res?.session || res
        if (isStandingLaneChat(row)) {
          const classified = classifyLaneSessionRow(row)
          if (classified?.matchedLane && (!lane || classified.matchedLane === lane)) {
            lane = classified.matchedLane
            sid = owner
          }
        }
      }
      if (!lane) throw new Error('Cannot determine this card’s lane')
      if (!sid) {
        sid = await ensureLaneHumanSession(lane)
        if (sid) {
          // Older gateways can still return a cwd-only secondary thread.
          // Verify the actual session before opening it or replacing its draft.
          const res = await callDesktopCoreApi(`/api/sessions/${encodeURIComponent(sid)}`)
          if (!isStandingLaneChat(res?.session || res)) throw new Error('The lane chat is not a standing Desktop repopt session')
        }
      }
      if (!sid) throw new Error('Could not find or create the lane chat')
      if (!await openLaneHumanSession(sid, { fallbackExitRoute: false })) throw new Error('Could not open lane chat')
      const askId = str(entry.ask_id || raw.ask_id || raw.ask?.id).trim()
      const question = str(entry.question || raw.ask?.question || raw.question || entry.summary || '').trim().slice(0, 1200)
      const prompt = [
        `Discuss card ${cardId || '(unlinked ask)'} in lane ${lane}: ${str(entry.title || card.title || raw.title).slice(0, 240)}`,
        askId ? `Ask: ${askId}` : '',
        question ? `Question/context: ${question}` : '',
        'Help me discuss the options before deciding. Do not release or dispatch this card until I explicitly ask.'
      ].filter(Boolean).join('\n')
      if (!await host.composer.setDraft(sid, prompt)) throw new Error('Lane chat opened but its composer is not ready; please try Discuss in Lane Chat again')
      host.composer.focus?.(sid)
      return true
    } catch (e) {
      host.notifyError?.(e, 'Could not discuss in lane chat')
      return false
    }
  }

  /** Three-Column Lane Selection: focuses/opens human Lane Chat in Middle Column + opens Lane Deck in Right Column. */
  const selectSidebarLane = (lane, { openChat = true, tab = null } = {}) => {
    const laneKey = str(lane).trim()
    if (!laneKey) { openLaneDeckPortfolio(); return }
    $selectedLoopLane.set(laneKey)
    $loopsMode.set('detail')
    $laneDeckMode.set('detail')
    if (tab) setLaneDeckSection(tab, true)
    $laneDeckAutoHidden.set(false)
    setLaneDeckOpen(true)
    void fetchLoopView(laneKey)
    if (openChat) {
      const cachedSid = str($laneSessionsByLane.get()?.[laneKey]?.primarySessionId || '').trim()
      if (cachedSid) {
        void openLaneHumanSession(cachedSid)
      } else {
        // Immediately exit /loops, /attention, or /role-log back to chat, then open (or lazily create) repopt: <Repo> session
        const curPath = currentHashPath()
        if (curPath === LOOPS_PATH || curPath === ATTENTION_PATH || curPath === ROLE_LOG_PATH) {
          host.navigate?.(str($lastSessionRoute.get() || '/').trim() || '/')
        }
        void resolvePrimaryLaneSessionId(laneKey, { autoCreate: true }).then(sid => {
          if (sid && $selectedLoopLane.get() === laneKey) void openLaneHumanSession(sid, { fallbackExitRoute: false })
        })
      }
    }
  }

  /** Opens All-Lanes Fleet Matrix in the Right Column without hijacking Middle Chat into #/loops. */
  const openLaneDeckPortfolio = () => {
    $loopsMode.set('portfolio')
    $laneDeckMode.set('portfolio')
    $laneDeckAutoHidden.set(false)
    setLaneDeckOpen(true)
    const curPath = currentHashPath()
    if (curPath === LOOPS_PATH || curPath === ROLE_LOG_PATH) {
      host.navigate?.(str($lastSessionRoute.get() || '/').trim() || '/')
    }
    void fetchLoops({ silent: true })
  }

  const ROLE_TO_DIAL_KEY = {
    accelerate: 'accelerate',
    scout: 'discover',
    builder: 'build',
    judge: 'judge',
    retro_probes: 'retro_hygiene',
    retro: 'retro_hygiene'
  }

  const mapRoleOptionToLevel = (role, optionLabel) => {
    const opt = str(optionLabel).trim().toLowerCase()
    if (!opt || opt === 'off' || opt === 'paused') return { level: 'off', limitUsd: null }
    if (role === 'critic_promoter') {
      if (opt.includes('ask')) return { level: 'low', limitUsd: 'ask_all' }
      if (opt.includes('30')) return { level: 'high', limitUsd: 30 }
      if (opt.includes('15')) return { level: 'med', limitUsd: 15 }
      return { level: 'low', limitUsd: 5 }
    }
    if (role === 'vetter') {
      if (opt.includes('conserv')) return { level: 'low', limitUsd: 'ask_all' }
      if (opt.includes('auton')) return { level: 'high', limitUsd: 30 }
      return { level: 'med', limitUsd: 15 }
    }
    if (['2h', '6h·10%', 'floor', 'specs', '40c·4h', 'low'].includes(opt)) return { level: 'low', limitUsd: null }
    if (['1h', '2h·20%', 'steady', 'risk-tier', '25c·2h', 'med'].includes(opt)) return { level: 'med', limitUsd: null }
    if (['30m', '30m·30%', 'burst', 'every pr', '15c·1h', 'high'].includes(opt)) return { level: 'high', limitUsd: null }
    return { level: 'med', limitUsd: null }
  }

  const setLaneRoleFrequency = async (lane, role, optionLabel, { ttlSeconds = null } = {}) => {
    const laneKey = str(lane).trim()
    const roleKey = str(role).trim()
    const opt = str(optionLabel).trim()
    if (!laneKey || !roleKey || !opt) return null
    const ovKey = `${laneKey}:${roleKey}`
    const prevOv = $localRoleOverrides.get() || {}
    $localRoleOverrides.set({ ...prevOv, [ovKey]: opt })
    const { level, limitUsd } = mapRoleOptionToLevel(roleKey, opt)
    $loopActionBusy.set(`role-freq:${ovKey}`)
    try {
      try {
        const dialKeyForApi = ROLE_TO_DIAL_KEY[roleKey]
        const ttlInt = ttlSeconds != null && Number(ttlSeconds) > 0 ? Math.round(Number(ttlSeconds)) : null
        const apiBody = (roleKey === 'critic_promoter' || roleKey === 'vetter')
          ? {
              approval_overrides: {
                [roleKey]: {
                  limit_usd: limitUsd === 'ask_all' ? 'ask_all' : Number(limitUsd || 5),
                  ...(ttlInt ? { ttl_seconds: ttlInt } : {})
                }
              }
            }
          : {
              dials: { [dialKeyForApi || 'build']: level },
              ...(ttlInt ? { ttl_seconds: ttlInt } : {})
            }
        const res = await ctx.rest(`/lanes/${encodeURIComponent(laneKey)}/role-frequency`, loopsRestOpts({
          method: 'PUT',
          timeoutMs: 25_000,
          body: apiBody
        }))
        void Promise.allSettled([
          fetchLoopView(laneKey, { campaign: $selectedLoopCampaign.get(), silent: true }),
          fetchLoops({ silent: true })
        ])
        return res
      } catch (err) {
        if (!/404|405|not found/i.test(str(err?.message || err))) throw err
      }
      // Fallback to live /loops/lanes/{lane}/role-policy (and governor pause/resume symmetry when builder changes, without clobbering max_concurrent_runs to 0)
      const ld = $loopsData.get() || {}
      const lp = (Array.isArray(ld.loops) ? ld.loops : []).find(l => str(l.lane) === laneKey) || {}
      const curState = resolveRolePolicyState(lp.role_policy, lp.effective_role_policy, ld.role_policy_presets)
      if (roleKey === 'builder') {
        const curThrotMap = $localThrottleOverrides.get() || {}
        const curThrot = curThrotMap[laneKey] || null
        if (level === 'off') {
          const pauseEntry = { token: ++throttleOvSeq, mode: 'pause', paused: true }
          $localThrottleOverrides.set({
            ...curThrotMap,
            [laneKey]: pauseEntry
          })
          await updateLoopGovernor(laneKey, { paused: true, reason: 'role_builder_paused' })
        } else {
          const wasPaused = Boolean(curThrot?.paused)
            || Boolean(lp.paused)
            || str(lp.status).toLowerCase() === 'paused'
            || str(curState.dials?.build).toLowerCase() === 'off'
          if (wasPaused) {
            const nextMap = { ...curThrotMap }
            delete nextMap[laneKey]
            $localThrottleOverrides.set(nextMap)
            await updateLoopGovernor(laneKey, {
              paused: false,
              ...(level === 'high' ? { max_concurrent_runs: Math.max(16, Number(lp.max_concurrent_runs) || 16), ttl_seconds: Number(ttlSeconds) || 7200 } : {}),
              reason: 'role_builder_resumed'
            })
          }
        }
      }
      const dialKey = ROLE_TO_DIAL_KEY[roleKey]
      if (dialKey) {
        const nextDials = { ...curState.dials, [dialKey]: level }
        return await updateLaneRolePolicy(laneKey, {
          dials: nextDials,
          ...(ttlSeconds ? { ttl_seconds: Number(ttlSeconds) } : {})
        })
      }
      return { ok: true, local: true }
    } catch (e) {
      $localRoleOverrides.set(prevOv)
      host.notifyError?.(e, `Could not update ${roleKey} frequency`)
      // Reconcile with server state in case CP committed the update before the response timed out.
      void Promise.allSettled([
        fetchLoopView(laneKey, { campaign: $selectedLoopCampaign.get(), silent: true }),
        fetchLoops({ silent: true })
      ])
      return null
    } finally {
      $loopActionBusy.set('')
    }
  }

  const setLaneThrottle = async (lane, { mode = 'pin', maxConcurrentRuns = null, paused = false, ttlSeconds = null, restoreCap = null } = {}) => {
    const laneKey = str(lane).trim()
    if (!laneKey) return null
    cancelThrottleSlider(laneKey)
    const prevOv = $localThrottleOverrides.get() || {}
    let nextCap = maxConcurrentRuns != null ? Number(maxConcurrentRuns) : undefined
    let nextPaused = Boolean(paused)
    let nextTtl = ttlSeconds != null && Number(ttlSeconds) > 0 ? Number(ttlSeconds) : null
    let reason = 'operator_governor'
    let actor = undefined
    if (mode === 'auto') {
      nextCap = restoreCap != null && Number(restoreCap) > 0 ? Number(restoreCap) : undefined
      nextPaused = false
      nextTtl = null
      reason = 'operator_auto_elastic'
      actor = 'repopt:saturate-restore'
    } else if (mode === 'pause') {
      nextCap = undefined
      nextPaused = true
      reason = 'operator_pause'
    } else if (mode === 'resume') {
      nextCap = undefined
      nextPaused = false
      reason = 'operator_resume'
    } else if (mode === 'burst') {
      nextCap = nextCap != null && nextCap > 0 ? nextCap : 20
      nextPaused = false
      nextTtl = nextTtl || 7200
      reason = 'operator_burst_2h'
    } else if (mode === 'override_ci') {
      nextCap = restoreCap != null && Number(restoreCap) > 0 ? Number(restoreCap) : (nextCap || 12)
      nextPaused = false
      nextTtl = nextTtl || 7200
      reason = 'operator_override_ci_guard'
    }
    const myToken = beginLaneControl(laneKey)
    $localThrottleOverrides.set({
      ...prevOv,
      [laneKey]: { token: myToken, mode, ...(nextCap !== undefined ? { cap: nextCap } : {}), paused: nextPaused, ttlSeconds: nextTtl }
    })
    const payload = {
      mode,
      ...(actor ? { actor } : {}),
      ...(nextCap !== undefined ? { max_concurrent_runs: nextCap } : {}),
      ...(mode === 'auto' ? { clear_max_concurrent_runs: true } : {}),
      paused: nextPaused,
      ...(nextTtl ? { ttl_seconds: nextTtl } : {}),
      reason
    }
    const clearInflightThrottleOverride = () => {
      const cur = $localThrottleOverrides.get() || {}
      if (cur[laneKey]?.token === myToken) {
        const cleaned = { ...cur }
        delete cleaned[laneKey]
        $localThrottleOverrides.set(cleaned)
      }
    }
    $loopActionBusy.set(`throttle:${laneKey}`)
    try {
      try {
        const apiMode = (mode === 'auto' || mode === 'resume' || mode === 'elastic')
          ? 'elastic'
          : mode === 'pause' || mode === 'paused'
            ? 'paused'
            : mode === 'burst'
              ? 'burst'
              : (mode === 'override_ci' || mode === 'override_ci_guard')
                ? 'override_ci_guard'
                : 'pinned'
        const validTtls = new Set([7200, 21600, 86400])
        const normTtl = apiMode === 'elastic'
          ? null
          : (nextTtl != null && validTtls.has(Math.round(Number(nextTtl)))
              ? Math.round(Number(nextTtl))
              : (apiMode === 'burst' ? 7200 : null))
        const normCap = apiMode === 'elastic'
          ? null
          : apiMode === 'paused'
            ? 0
            : Math.max(0, Math.round(Number(nextCap ?? 8)))
        const apiPayload = {
          mode: apiMode,
          max_concurrent_runs: normCap,
          ttl_seconds: normTtl
        }
        const res = await ctx.rest(`/lanes/${encodeURIComponent(laneKey)}/throttle`, loopsRestOpts({
          method: 'PUT',
          timeoutMs: 12_000,
          body: apiPayload
        }))
        acknowledgeLaneControl(laneKey, res, myToken)
        void Promise.allSettled([
          fetchLoopView(laneKey, { campaign: $selectedLoopCampaign.get(), silent: true }),
          fetchLoops({ silent: true })
        ])
        clearInflightThrottleOverride()
        return res
      } catch (err) {
        if (!/404|405|not found/i.test(str(err?.message || err))) throw err
      }
      const res = await updateLoopGovernor(laneKey, payload, myToken)
      clearInflightThrottleOverride()
      return res
    } catch (e) {
      clearInflightThrottleOverride()
      host.notifyError?.(e, 'Could not update lane throttle')
      return null
    } finally {
      if (laneWriteTokens.get(laneKey) === myToken && [`throttle:${laneKey}`, `governor:${laneKey}`].includes($loopActionBusy.get())) $loopActionBusy.set('')
    }
  }

  const pendingThrottleSliders = new Map()
  const cancelThrottleSlider = lane => {
    const pending = pendingThrottleSliders.get(lane)
    if (pending) clearTimeout(pending.timer)
    pendingThrottleSliders.delete(lane)
  }
  const scheduleThrottleSlider = (lane, payload) => {
    cancelThrottleSlider(lane)
    const commit = () => {
      pendingThrottleSliders.delete(lane)
      void setLaneThrottle(lane, payload)
    }
    pendingThrottleSliders.set(lane, { timer: setTimeout(commit, 250) })
  }

  const toApiLogRole = roleKey => {
    const r = str(roleKey).trim().toLowerCase()
    if (r === 'retro_probes' || r === 'retro_hygiene') return 'retro'
    if (r === 'critic_promoter') return 'promoter'
    if (['accelerate', 'scout', 'retro', 'probes', 'critic', 'promoter', 'builder', 'judge', 'vetter', 'all'].includes(r)) return r
    return 'all'
  }

  const normalizeLogEntries = entries => {
    const arr = Array.isArray(entries) ? entries : []
    return arr.filter(e => e && typeof e === 'object' && str(e.text).trim()).map((e, idx) => ({
      id: `entry-${idx}`,
      role: e.kind === 'tool' || e.kind === 'mutation' ? 'tool_call' : 'assistant',
      timestamp: e.at || null,
      text: str(e.text).length > 1600 ? `${str(e.text).slice(0, 1600)}…` : str(e.text)
    }))
  }

  const triggerLaneRole = async (lane, role) => {
    const laneKey = str(lane).trim()
    const roleKey = str(role).trim().toLowerCase()
    if (!laneKey || !roleKey) return null
    $loopActionBusy.set(`trigger-role:${laneKey}:${roleKey}`)
    try {
      const apiTriggerRole = (roleKey === 'retro_probes' || roleKey === 'retro_hygiene') ? 'retro' : roleKey
      if (['accelerate', 'scout', 'retro', 'probes'].includes(apiTriggerRole)) {
        try {
          const res = await ctx.rest(`/lanes/${encodeURIComponent(laneKey)}/trigger-role`, loopsRestOpts({
            method: 'POST',
            timeoutMs: 25_000,
            body: { role: apiTriggerRole, idempotency_key: uuid() }
          }))
          await Promise.allSettled([
            fetchLoopView(laneKey, { campaign: $selectedLoopCampaign.get(), silent: true }),
            fetchLoops({ silent: true, force: true })
          ])
          host.notify?.({ kind: 'success', message: `Triggered ${apiTriggerRole} on ${laneKey}` })
          return res
        } catch (err) {
          if (!/404|405|not found/i.test(str(err?.message || err))) throw err
        }
      }
      if (roleKey === 'accelerate') return await triggerLaneGuardian(laneKey, 'accelerate')
      if (roleKey === 'retro' || roleKey === 'retro_probes' || roleKey === 'retro_hygiene') return await triggerLaneGuardian(laneKey, 'retro')
      if (roleKey === 'judge' || roleKey === 'vetter') return await runLoopDoctor({ lane: laneKey, run_probes: true })
      return await saturateLoops({ lane: laneKey })
    } catch (e) {
      host.notifyError?.(e, `Could not trigger ${roleKey}`)
      return null
    } finally {
      $loopActionBusy.set('')
    }
  }

  const normalizeTranscriptMessages = rawMsgs => {
    const arr = Array.isArray(rawMsgs) ? rawMsgs : []
    const out = []
    for (const m of arr) {
      if (!m || typeof m !== 'object') continue
      const role = str(m.role || 'assistant').toLowerCase()
      if (role === 'system') continue
      const content = str(m.content || m.text || '').trim()
      const tcs = Array.isArray(m.tool_calls) ? m.tool_calls : []
      if (tcs.length > 0) {
        const callSummary = tcs.map(tc => {
          const fn = str(tc?.function?.name || tc?.name || 'tool')
          let argPreview = str(tc?.function?.arguments || '')
          try {
            const parsed = JSON.parse(argPreview)
            argPreview = str(parsed.command || parsed.query || parsed.path || argPreview)
          } catch {}
          return `${fn}: ${firstLine(argPreview).slice(0, 140)}`
        }).join('\n')
        out.push({
          id: str(m.id || m.message_uid || out.length),
          role: 'tool_call',
          timestamp: m.timestamp || null,
          text: content ? `${content}\n${callSummary}` : callSummary
        })
        continue
      }
      if (!content) continue
      out.push({
        id: str(m.id || m.message_uid || out.length),
        role,
        timestamp: m.timestamp || null,
        text: content.length > 1600 ? `${content.slice(0, 1600)}…` : content
      })
    }
    return out
  }

  const fetchRunTranscript = async (laneKey, runObj, roleKey = 'all') => {
    if (!runObj) return []
    if (Array.isArray(runObj.entries) && runObj.entries.length > 0) {
      return normalizeLogEntries(runObj.entries)
    }
    if (Array.isArray(runObj.messages) && runObj.messages.length > 0) {
      return normalizeTranscriptMessages(runObj.messages)
    }
    const sid = str(runObj.session_id || runObj.working_session_id || '').trim()
    const apiLogRole = toApiLogRole(roleKey || runObj.role || 'all')
    if (sid) {
      try {
        const qs = new URLSearchParams({ role: apiLogRole, session_id: sid, limit: '80' })
        const res = await ctx.rest(`/lanes/${encodeURIComponent(laneKey)}/role-logs?${qs.toString()}`, loopsRestOpts({ timeoutMs: 10_000 }))
        if (Array.isArray(res?.entries) && res.entries.length > 0) return normalizeLogEntries(res.entries)
        if (Array.isArray(res?.messages) && res.messages.length > 0) return normalizeTranscriptMessages(res.messages)
        if (Array.isArray(res?.transcript) && res.transcript.length > 0) return normalizeTranscriptMessages(res.transcript)
      } catch {}
    }
    if (sid) {
      try {
        const res = await callDesktopCoreApi(`/api/sessions/${encodeURIComponent(sid)}/messages?limit=40`, { timeoutMs: 10_000 })
        if (Array.isArray(res?.messages) && res.messages.length > 0) return normalizeTranscriptMessages(res.messages)
      } catch {}
    }
    const fallbackLines = [
      runObj.title ? `Task: ${runObj.title}` : '',
      runObj.status ? `Status: ${runObj.status}${runObj.worker_id ? ` · worker: ${runObj.worker_id}` : ''}` : '',
      runObj.summary ? `Summary: ${runObj.summary}` : '',
      runObj.numerical_summary ? `Metrics: ${JSON.stringify(runObj.numerical_summary)}` : ''
    ].filter(Boolean)
    return fallbackLines.length > 0
      ? [{ id: 'summary', role: 'assistant', timestamp: runObj.started_at || runObj.at || null, text: fallbackLines.join('\n') }]
      : [{ id: 'empty', role: 'assistant', timestamp: null, text: 'No transcript turns recorded yet for this run.' }]
  }

  const openRoleSessionLogs = async (lane, role, { runId = null, wide = false, label = '' } = {}) => {
    const laneKey = str(lane || $selectedLoopLane.get() || '').trim()
    const roleKey = str(role || 'builder').trim()
    if (!laneKey) return null
    const roleTitle = str(label || roleKey).trim()
    $roleLogInspector.set({
      lane: laneKey,
      role: roleKey,
      label: roleTitle,
      loading: true,
      error: '',
      runs: [],
      selectedRunId: runId,
      transcriptByRun: {}
    })
    if (wide) host.navigate?.(ROLE_LOG_PATH)
    else setLaneDeckSection('ops', true)
    try {
      let runs = []
      let initialEntriesBySession = {}
      const apiLogRole = toApiLogRole(roleKey)
      try {
        const res = await ctx.rest(`/lanes/${encodeURIComponent(laneKey)}/role-logs?role=${encodeURIComponent(apiLogRole)}&limit=80`, loopsRestOpts({ timeoutMs: 10_000 }))
        if (Array.isArray(res?.runs)) runs = res.runs
        else if (Array.isArray(res?.items)) runs = res.items
        if (res?.session_id && Array.isArray(res?.entries) && res.entries.length > 0) {
          initialEntriesBySession[str(res.session_id)] = normalizeLogEntries(res.entries)
        }
      } catch (err) {
        if (!/404|405|not found/i.test(str(err?.message || err))) {
          log('role-logs endpoint fallback', str(err?.message || err))
        }
      }
      if (!runs.length) {
        const vw = $loopViewByLane.get()?.[laneKey] || {}
        const tl = Array.isArray(vw.role_timeline) ? vw.role_timeline : []
        const roleRow = tl.find(r => str(r?.role) === roleKey) || null
        const ticks = Array.isArray(roleRow?.ticks_12h) ? roleRow.ticks_12h : []
        const activeCards = Array.isArray(vw.active) ? vw.active : []
        for (const t of [...ticks].reverse()) {
          const rid = str(t.run_id || t.session_id || t.card_id || `tick-${t.at}`).trim()
          const cardMatch = activeCards.find(c => str(c.card_id) === str(t.card_id) || str(c.lease?.run_id || '') === rid) || null
          runs.push({
            id: rid,
            run_id: str(t.run_id || ''),
            session_id: str(t.session_id || cardMatch?.working_session_id || (t.card_id ? `card_sess_${t.card_id}` : '')),
            card_id: str(t.card_id || cardMatch?.card_id || ''),
            title: str(t.title || cardMatch?.title || `${roleTitle} run`),
            status: str(t.status || 'done'),
            started_at: t.at || null,
            numerical_summary: t.numerical_summary || null
          })
        }
        // Also discover recent cron/automated sessions for this lane from /api/sessions
        try {
          const sessRes = await callDesktopCoreApi('/api/sessions?limit=35', { timeoutMs: 8_000 })
          const allSess = Array.isArray(sessRes?.sessions) ? sessRes.sessions : []
          for (const s of allSess) {
            const stitle = str(s?.title || '').trim()
            const scwd = str(s?.cwd || '').trim().replace(/\/+$/, '')
            const sid = str(s?.id || '').trim()
            if (!sid) continue
            const matchesLane = stitle.toLowerCase().includes(`repo-manager-${laneKey.toLowerCase()}`)
              || scwd.endsWith(`/${laneKey}`)
            const isAutoOrCron = Boolean(s?.automated) || str(s?.source || '') === 'cron' || /^repo-manager-/i.test(stitle)
            if (matchesLane && isAutoOrCron && !runs.some(r => r.session_id === sid || r.id === sid)) {
              runs.push({
                id: sid,
                run_id: sid,
                session_id: sid,
                title: stitle || `repo-manager-${laneKey}`,
                status: str(s?.outcome?.kind || 'done'),
                started_at: s?.started_at || s?.last_active || null,
                summary: str(s?.preview || '').slice(0, 220)
              })
            }
          }
        } catch {}
      }
      const chosenId = (runId && runs.some(r => str(r.id || r.run_id || r.session_id) === str(runId)))
        ? str(runId)
        : str(runs[0]?.id || runs[0]?.run_id || runs[0]?.session_id || '')
      const chosenRun = runs.find(r => str(r.id || r.run_id || r.session_id) === chosenId) || runs[0] || null
      const chosenSid = str(chosenRun?.session_id || '')
      const transcript = (chosenSid && initialEntriesBySession[chosenSid])
        ? initialEntriesBySession[chosenSid]
        : (chosenRun ? await fetchRunTranscript(laneKey, chosenRun, roleKey) : [])
      const nextState = {
        lane: laneKey,
        role: roleKey,
        label: roleTitle,
        loading: false,
        error: '',
        runs,
        selectedRunId: chosenId || null,
        transcriptByRun: chosenId ? { [chosenId]: transcript } : {}
      }
      $roleLogInspector.set(nextState)
      return nextState
    } catch (e) {
      $roleLogInspector.set({
        lane: laneKey,
        role: roleKey,
        label: roleTitle,
        loading: false,
        error: str(e?.message || e),
        runs: [],
        selectedRunId: null,
        transcriptByRun: {}
      })
      return null
    }
  }

  const selectRoleSessionRun = async runId => {
    const cur = $roleLogInspector.get()
    const rid = str(runId).trim()
    if (!cur || !rid) return
    if (cur.transcriptByRun?.[rid]) {
      $roleLogInspector.set({ ...cur, selectedRunId: rid })
      return
    }
    $roleLogInspector.set({ ...cur, selectedRunId: rid, loading: true })
    const runObj = (cur.runs || []).find(r => str(r.id || r.run_id || r.session_id) === rid) || null
    const transcript = await fetchRunTranscript(cur.lane, runObj, cur.role)
    const latest = $roleLogInspector.get()
    if (!latest || latest.lane !== cur.lane || latest.role !== cur.role) return
    $roleLogInspector.set({
      ...latest,
      loading: false,
      selectedRunId: rid,
      transcriptByRun: { ...(latest.transcriptByRun || {}), [rid]: transcript }
    })
  }

  const closeRoleSessionLogs = () => {
    $roleLogInspector.set(null)
    if (currentHashPath() === ROLE_LOG_PATH) {
      host.navigate?.(str($lastSessionRoute.get() || '/').trim() || '/')
    }
  }

  const openRoleLogWide = () => {
    if (!$roleLogInspector.get()) return
    host.navigate?.(ROLE_LOG_PATH)
  }

  const returnFromRoleLogToChat = () => {
    const cur = $roleLogInspector.get()
    const laneKey = str(cur?.lane || $selectedLoopLane.get() || '').trim()
    const cachedSid = laneKey ? str($laneSessionsByLane.get()?.[laneKey]?.primarySessionId || '').trim() : ''
    if (cachedSid) {
      void openLaneHumanSession(cachedSid)
      return
    }
    host.navigate?.(str($lastSessionRoute.get() || '/').trim() || '/')
  }

  const matchLoopForEntry = entry => {
    if (!entry) return null
    const raw = entry.raw && typeof entry.raw === 'object' ? entry.raw : {}
    const ctxObj = raw.context && typeof raw.context === 'object' ? raw.context : {}
    const meta = raw.metadata && typeof raw.metadata === 'object' ? raw.metadata : {}
    const sid = str(entry.session_id || '')
    const inboxMatch = sid.match(/(?:^|:)project_inbox_(.+)$/)
    const inboxLane = inboxMatch ? inboxMatch[1] : ''
    const cardObj = raw.card && typeof raw.card === 'object' ? raw.card : {}
    const explicitLane = str(raw.lane || ctxObj.lane || meta.lane || cardObj.lane || inboxLane).trim()
    const ld = $loopsData.get() || {}
    const loops = Array.isArray(ld.loops) ? ld.loops : []
    const extraLanes = [
      ...(Array.isArray(ld.project_role_mixes) ? ld.project_role_mixes : []),
      ...(Array.isArray(ld.lanes_without_loop) ? ld.lanes_without_loop : [])
    ]
    let loop = explicitLane
      ? loops.find(l => str(l.lane).toLowerCase() === explicitLane.toLowerCase()) || null
      : null
    let matchedExtra = !loop && explicitLane
      ? extraLanes.find(l => str(l.lane || l.name).toLowerCase() === explicitLane.toLowerCase()) || null
      : null
    if (!loop && !matchedExtra && entry.origin) {
      const origLower = str(entry.origin).toLowerCase()
      loop = loops.find(l => {
        const ln = str(l.lane).toLowerCase()
        const rn = str(l.repo_name || l.name).toLowerCase()
        return (ln && origLower.includes(ln)) || (rn && origLower.includes(rn))
      }) || null
      if (!loop) {
        matchedExtra = extraLanes.find(l => {
          const ln = str(l.lane || l.name).toLowerCase()
          const tl = str(l.title).toLowerCase()
          return (ln && origLower.includes(ln)) || (tl && origLower.includes(tl))
        }) || null
      }
    }
    const lane = explicitLane || str(loop?.lane || matchedExtra?.lane || matchedExtra?.name).trim()
    if (!lane) return null
    const view = $loopViewByLane.get()?.[lane] || null
    const cid = str(entry.card_id).trim()
    const cards = Array.isArray(view?.telemetry?.cards) ? view.telemetry.cards : []
    const dagNodes = Array.isArray(view?.telemetry?.dagNodes) ? view.telemetry.dagNodes : []
    const cardMatch = cid ? (cards.find(c => str(c.id || c.card_id) === cid) || dagNodes.find(n => str(n.card_id || n.cardId || n.id || n.key) === cid) || null) : null
    const nextGate = view?.telemetry?.nextFanoutGate || loop?.next_gate || null
    const gateIds = nextGate ? [nextGate.nodeKey, nextGate.cardId, nextGate.card_id, nextGate.key, nextGate.id].map(v => str(v)).filter(Boolean) : []
    const gateMatch = nextGate && cid && gateIds.includes(cid) ? nextGate : null
    const specs = normalizeLoopSpecs(view)
    const rawSpecBase = str(raw.spec_file).trim().split('/').pop()
    const specMatch = specs.find(s =>
      (cid && str(s.card_id) === cid) ||
      (rawSpecBase && (str(s.basename) === rawSpecBase || str(s.file || s.path) === str(raw.spec_file))) ||
      (entry.title && str(s.title) && str(entry.title).toLowerCase().includes(str(s.title).toLowerCase()))
    ) || null
    const specSections = raw.spec_sections || ctxObj.spec_guide || specMatch?.sections || null
    const tier = raw.waterfall_tier || ctxObj.waterfall_tier || meta.waterfall_tier || cardMatch?.tier || null
    const fanout = gateMatch?.downstreamCount ?? gateMatch?.unblocks ?? cardMatch?.unblocks ?? cardMatch?.fanout ?? raw.fanout ?? ctxObj.fanout ?? null
    return { lane, loop, view, cardMatch, gateMatch, specMatch, specSections, tier, fanout }
  }

  const openInAttention = uid => {
    if (uid) {
      const cat = $category.get()
      const found = $attention.get().find(e => e.uid === uid)
      if (found && cat !== 'all' && found.category !== cat) $category.set('all')
      $selectedUid.set(uid)
    }
    host.navigate?.(ATTENTION_PATH)
  }

  const archive = async item => {
    $busy.set(item.session_id)
    $items.set($items.get().filter(i => i !== item))
    try {
      await ctx.rest(itemPath(item, 'archive'), restOpts(item, routedGateway(), { method: 'POST' }))
    } catch (e) {
      host.notifyError?.(e, 'Could not archive inbox message')
    } finally {
      $busy.set('')
      void refresh()
    }
  }

  const accept = async item => {
    $busy.set(item.session_id)
    try {
      const r = await ctx.rest(itemPath(item, 'accept'), restOpts(item, routedGateway(), { method: 'POST' }))
      const prompt = str((r && r.accept_prompt) || item.accept_prompt)
      $items.set($items.get().filter(i => i !== item))
      await submitPrompt(item, prompt)
    } catch (e) {
      host.notifyError?.(e, 'Could not start inbox proposal')
    } finally {
      $busy.set('')
      void refresh()
    }
  }

  const holdRetainUntilSettled = (route, sessionId, rpcProfile, release) => {
    if (typeof release !== 'function') return
    const key = `${route.connectionId}:${rpcProfile}:${sessionId}:${Date.now()}:${uuid()}`
    let released = false
    let attempts = 0
    const finish = () => {
      if (released) return
      released = true
      const entry = retainHolders.get(key)
      if (entry) {
        clearTimeout(entry.timer)
        retainHolders.delete(key)
      }
      try { release() } catch {}
    }
    const pollMs = Number(ctx.retainPollMs) > 0 ? Number(ctx.retainPollMs) : 2_000
    const maxAttempts = Number(ctx.retainMaxPolls) > 0 ? Number(ctx.retainMaxPolls) : 45
    const check = async () => {
      if (released) return
      attempts++
      let st = null
      try {
        st = await host.requestProfile(route, 'session.resume', { session_id: sessionId, profile: rpcProfile, lazy: true, omit_messages: true }, 10_000)
      } catch {}
      if ((st && !st.running) || attempts >= maxAttempts) {
        finish()
        return
      }
      const nextTimer = setTimeout(() => { void check() }, pollMs)
      nextTimer.unref?.()
      retainHolders.set(key, { timer: nextTimer, release: finish })
    }
    const timer = setTimeout(() => { void check() }, pollMs)
    timer.unref?.()
    retainHolders.set(key, { timer, release: finish })
  }

  const retryBudgetMs =
    Number.isFinite(Number(ctx?.gatewayRetryBudgetMs)) && Number(ctx.gatewayRetryBudgetMs) >= 0
      ? Number(ctx.gatewayRetryBudgetMs)
      : GATEWAY_RETRY_BUDGET_MS
  const retryDelaysMs =
    Array.isArray(ctx?.gatewayRetryDelaysMs) && ctx.gatewayRetryDelaysMs.length > 0
      ? ctx.gatewayRetryDelaysMs
      : GATEWAY_RETRY_DELAYS_MS

  const waitForGatewayReconnect = (delayMs, { isCancelled = null, usePrimaryState = true } = {}) => {
    if (isCancelled?.()) return Promise.resolve(false)
    const ms = Math.max(0, Number(delayMs) || 0)
    return new Promise(resolve => {
      let settled = false
      let timer = null
      let unsub = null
      const finish = ok => {
        if (settled) return
        settled = true
        if (timer) clearTimeout(timer)
        if (typeof unsub === 'function') {
          try { unsub() } catch {}
        }
        resolve(ok)
      }
      if (
        usePrimaryState &&
        host.state?.gateway?.get?.() !== 'open' &&
        typeof host.state?.gateway?.listen === 'function'
      ) {
        try {
          unsub = host.state.gateway.listen(state => {
            if (state === 'open') finish(!isCancelled?.())
          })
        } catch {}
      }
      timer = setTimeout(() => finish(!isCancelled?.()), ms)
      timer?.unref?.()
    })
  }

  const withGatewayRetry = async (fn, { isCancelled = null, usePrimaryState = true, onRetry = null } = {}) => {
    const deadline = Date.now() + retryBudgetMs
    let attempt = 0
    while (true) {
      if (isCancelled?.()) return { cancelled: true, value: undefined }
      try {
        const value = await fn(attempt)
        return { cancelled: false, value }
      } catch (err) {
        if (isCancelled?.()) return { cancelled: true, value: undefined }
        const remaining = deadline - Date.now()
        if (!isTransientGatewayError(err) || remaining <= 0) throw err
        const baseDelay = retryDelaysMs[Math.min(attempt, retryDelaysMs.length - 1)]
        const waitMs = Math.max(0, Math.min(baseDelay, remaining))
        attempt += 1
        onRetry?.(err, attempt)
        await waitForGatewayReconnect(waitMs, { isCancelled, usePrimaryState })
      }
    }
  }

  const submitSessionPrompt = async ({
    target,
    sessionId,
    promptText,
    changeErrorMessage = 'Active gateway or profile changed before prompt submission',
    isCancelled = null,
    onRetry = null,
    onRuntimeId = null,
    onBeforeSubmit = null,
    onSubmitted = null
  }) => {
    const routed = routedGateway()
    const route = routeFor(target, routed, host.state.gateways?.get?.() ?? [])
    const profile = target?.profile || 'default'
    const primaryProfile = host.state.profile?.get?.() || 'default'
    const matchesPrimary = !route || (route.connectionId === routed && profile === primaryProfile)
    const submissionId = createSubmissionId()

    const runResumeAndSubmit = async (rpc, rpcProfile, check = null) => {
      check?.()
      const attached = await rpc('session.resume', { session_id: sessionId, profile: rpcProfile, lazy: true, omit_messages: true }, 30000)
      if (isCancelled?.()) return null
      check?.()
      const runtimeSid = str(attached?.session_id || sessionId).trim() || sessionId
      onRuntimeId?.(runtimeSid)
      if (isCancelled?.()) return null
      onBeforeSubmit?.(runtimeSid)
      await rpc('prompt.submit', { session_id: runtimeSid, text: promptText, profile: rpcProfile, submission_id: submissionId }, 30000)
      onSubmitted?.(runtimeSid)
      return runtimeSid
    }

    if (matchesPrimary && typeof host.request === 'function') {
      const checkPrimary = () => {
        if (routedGateway() !== routed || (host.state.profile?.get?.() || 'default') !== primaryProfile) {
          throw new Error(changeErrorMessage)
        }
      }
      const res = await withGatewayRetry(
        () => runResumeAndSubmit((m, p, t) => host.request(m, p, t), profile, checkPrimary),
        { isCancelled, usePrimaryState: true, onRetry }
      )
      return { handled: true, cancelled: res.cancelled, runtimeSid: res.cancelled ? null : res.value }
    }
    if (route && typeof host.requestProfile === 'function') {
      const rpcProfile = route.targetProfile || route.profile || profile
      const res = await withGatewayRetry(async () => {
        const release = typeof host.retainProfile === 'function' ? await host.retainProfile(route) : null
        let submitted = false
        try {
          if (isCancelled?.()) return null
          const runtimeSid = await runResumeAndSubmit((m, p, t) => host.requestProfile(route, m, p, t), rpcProfile)
          if (!runtimeSid) return null
          submitted = true
          holdRetainUntilSettled(route, sessionId, rpcProfile, release)
          return runtimeSid
        } finally {
          if (!submitted && typeof release === 'function') release()
        }
      }, { isCancelled, usePrimaryState: false, onRetry })
      return { handled: true, cancelled: res.cancelled, runtimeSid: res.cancelled ? null : res.value }
    }
    return { handled: false, cancelled: Boolean(isCancelled?.()), runtimeSid: null }
  }

  const submitPrompt = async (item, prompt) => {
    if (!prompt || !item || !item.session_id) return
    if (host.composer?.submit?.(item.session_id, prompt)) return
    const res = await submitSessionPrompt({
      target: item,
      sessionId: item.session_id,
      promptText: prompt
    })
    if (res.handled) return
    await host.composer?.setDraft?.(item.session_id, prompt)
    host.notify?.({ kind: 'info', message: 'Proposal placed in the composer — press Enter to run it.' })
  }

  const leave = (item, next) => {
    if (next) return open(next)
    if (ctx.openNextSession?.(item.session_id)) return
    void ctx.runAction?.('session.new')
  }

  const confirmFn = msg => {
    const c = typeof globalThis.confirm === 'function' ? globalThis.confirm : null
    return c ? c(msg) : true
  }

  // Run one of the item's card-type actions. Returns false when cancelled.
  const act = async (item, action, input) => {
    if (action && action.kind === 'junk') {
      $busy.set(item.session_id)
      $items.set($items.get().filter(i => i !== item))
      try {
        await ctx.rest(itemPath(item, 'junk'), restOpts(item, routedGateway(), { method: 'POST' }))
        return true
      } catch (e) {
        host.notifyError?.(e, 'Could not mark inbox message as junk')
        return false
      } finally {
        $busy.set('')
        void refresh()
      }
    }
    const next = nextItemAfter($items.get(), item)
    const wasFocused = host.state.focusedStoredSessionId?.get?.() === item.session_id
    if (!action || action.kind === 'archive') {
      const done = archive(item)
      if (wasFocused) leave(item, next)
      return done.then(() => true)
    }
    if (action.confirm && !confirmFn(str(action.confirm))) return false
    $busy.set(item.session_id)
    try {
      const body = input == null ? { action: action.id } : { action: action.id, input: str(input) }
      const r = await ctx.rest(itemPath(item, 'act'), restOpts(item, routedGateway(), { method: 'POST', body }))
      if (r && r.keep_in_inbox === true) {
        const mergedCount = Number(r.riff_count) || (Number(item.riff_count) || 0) + 1
        const lastPrompt = str(r.last_riff_prompt || input || '')
        const baseUpdatedAt = toUnixSec(r.updated_at ?? item.updated_at)
        localRiffs.set(item.session_id, { drafting: true, riff_count: mergedCount, last_riff_prompt: lastPrompt, baseUpdatedAt })
        $items.set($items.get().map(i => (i === item || (i.session_id === item.session_id && i.gateway === item.gateway)
          ? { ...i, ...r, gateway: item.gateway, profile: item.profile || 'default', drafting: true, riff_count: mergedCount, last_riff_prompt: lastPrompt }
          : i)))
        if (action.kind === 'prompt' && r.prompt) await submitPrompt(item, str(r.prompt))
        return true
      }
      $items.set($items.get().filter(i => i !== item))
      const stillFocused = wasFocused && host.state.focusedStoredSessionId?.get?.() === item.session_id
      if (action.kind === 'prompt') await submitPrompt(item, str(r && r.prompt))
      else if (stillFocused) {
        const now = $items.get().filter(i => i.session_id !== item.session_id)
        leave(item, (next && now.find(i => i.session_id === next.session_id)) || now[0] || null)
      }
      if (action.kind === 'task' && r && r.outcome_task) host.notify?.({ kind: 'success', message: `Queued ${str(r.outcome_task)}` })
      return true
    } catch (e) {
      host.notifyError?.(e, `Could not ${str(action.label || action.id).toLowerCase()} inbox message`)
      return false
    } finally {
      $busy.set('')
      void refresh()
    }
  }

  // ── Attention Inbox actions ─────────────────────────────────────────────

  const stopVerifyAsk = uid => {
    const t = verifyTimers.get(uid)
    if (t) {
      clearInterval(t)
      verifyTimers.delete(uid)
    }
    const cur = $verifying.get()
    if (cur[uid]) {
      const next = { ...cur }
      delete next[uid]
      $verifying.set(next)
    }
  }

  /** Optimistically remove an ask while executing an action; roll back and notify if it fails or stays red. */
  const runOptimisticAskAction = async (entry, fn, errorTitle) => {
    const profileQ = entry.profile && entry.profile !== 'default' ? `?profile=${encodeURIComponent(entry.profile)}` : ''
    const dedupe = askDedupeKey(entry.raw || entry)
    const entryGw = entry.gateway || entry.raw?.gateway || null
    stopVerifyAsk(entry.uid)
    advanceSelectionFrom(entry.uid)
    const prevAsks = $asks.get()
    pendingAskDismissals.set(dedupe, { minPass: Infinity, gateway: entryGw })
    $asks.set(prevAsks.filter(a => askDedupeKey(a) !== dedupe && a !== entry.raw))
    if ($nuanceDraft.get()?.uid === entry.uid) $nuanceDraft.set(null)
    $busy.set(entry.uid)
    try {
      const ok = await fn({ profileQ, prevAsks })
      if (ok) {
        pendingAskDismissals.set(dedupe, { minPass: readGen + 1, gateway: entryGw })
        const selLane = str($selectedLoopLane.get() || '').trim()
        if ($laneDeckOpen.get() && selLane) void fetchLoopView(selLane, { silent: true })
      } else {
        pendingAskDismissals.delete(dedupe)
      }
      return ok
    } catch (e) {
      pendingAskDismissals.delete(dedupe)
      $asks.set(prevAsks)
      host.notifyError?.(e, errorTitle)
      return false
    } finally {
      $busy.set('')
      void refresh()
    }
  }

  /** Return true when the server response indicates this ask/hold is still open/active on the card. */
  const askRemainsActiveInResponse = (entry, res) => {
    const payload = res?.result && typeof res.result === 'object' ? res.result : res
    const returnedSession = payload?.session
    const returnedCard = payload?.card
    if (Array.isArray(returnedSession?.asks)) {
      if (entry.ask_id) {
        return returnedSession.asks.some(a => a && a.id === entry.ask_id && (a.state == null || a.state === 'open'))
      }
      if (entry.card_id) {
        return returnedSession.asks.some(a => a && a.card_id === entry.card_id && (a.state == null || a.state === 'open'))
      }
    }
    if (Array.isArray(returnedCard?.holds)) {
      return entry.ask_id
        ? returnedCard.holds.some(h => h && h.state !== 'cleared' && h.ask_id === entry.ask_id)
        : returnedCard.holds.some(h => h && h.state !== 'cleared' && h.clear_authority === 'human')
    }
    return !entry.ask_id && Boolean(returnedCard && returnedCard.red === true && returnedCard.status === 'blocked')
  }

  /** Submit `/decide` without optimistic-state wrapping (shared by `decideAsk` and `unblockAskNow` 404 fallback). */
  const submitDecide = async (entry, choice, { profileQ, prevAsks }) => {
    const c = choice || entry.recommended || {}
    const explicitNuance = Boolean(c.isNuance)
    const choiceId = explicitNuance
      ? 'answer'
      : str(c.choice_id || (c.id === 'open_nuance' || c.id === 'open_discuss' ? 'answer' : c.id) || entry.recommended?.choice_id || 'answer').trim() || 'approve'
    const rawAction = explicitNuance
      ? 'answer'
      : str(c.choice_action ?? c.action ?? entry.recommended?.choice_action ?? entry.recommended?.action ?? '').trim().toLowerCase()
    const mappedAction = rawAction === 'open_nuance' || rawAction === 'open_discuss' ? 'answer' : rawAction
    const choiceAction = VALID_CHOICE_ACTIONS.has(mappedAction) ? mappedAction : undefined
    const answerText = str(c.answerText ?? c.answer_text ?? c.label ?? entry.recommended?.label ?? '')
    const session = str(entry.session_id || (entry.card_id ? `card:${entry.card_id}` : 'inbox'))

    const body = {
      session,
      ...(entry.ask_id ? { askId: entry.ask_id, ask_id: entry.ask_id } : {}),
      ...(entry.card_id ? { cardId: entry.card_id, card_id: entry.card_id } : {}),
      choiceId,
      choice_id: choiceId,
      ...(choiceAction ? { choiceAction, choice_action: choiceAction } : {}),
      answerText,
      answer_text: answerText,
      idempotencyKey: uuid()
    }
    const res = await ctx.rest(`/decide${profileQ}`, restOpts(entry, routedGateway(), { method: 'POST', body }))
    if (askRemainsActiveInResponse(entry, res)) {
      $asks.set(prevAsks)
      host.notifyError?.(new Error('Card remains blocked waiting on human input after submitting decision.'), 'Decision did not clear ask')
      return false
    }
    return true
  }

  /** Decide an Aurora ask inline via `POST /decide` on the owning gateway. */
  const decideAsk = async (entry, choice = null) => {
    if (!entry) return false
    const c = choice || entry.recommended || {}
    if ((c.action === 'open_nuance' || c.action === 'open_discuss') && c.answerText == null && c.answer_text == null) {
      openDiscuss(entry)
      return true
    }
    return runOptimisticAskAction(entry, opts => submitDecide(entry, choice, opts), 'Could not submit decision')
  }

  /** Explicit "Done → Unblock Now": calls `POST /decide` when bound to an ask, or `POST /card-action { action: 'release' }` for a card hold. */
  const unblockAskNow = async entry => {
    if (!entry) return false
    if (entry.ask_id || !entry.card_id) {
      const ok = await decideAsk(entry, entry.recommended || { id: 'approve', action: 'release', label: 'Verified & done' })
      if (ok) host.notify?.({ kind: 'success', message: '✓ Verified & unblocked' })
      return ok
    }
    return runOptimisticAskAction(entry, async opts => {
      try {
        const body = {
          cardId: entry.card_id,
          card_id: entry.card_id,
          action: 'release',
          ...(entry.session_id ? { session: entry.session_id } : {})
        }
        await ctx.rest(`/card-action${opts.profileQ}`, restOpts(entry, routedGateway(), { method: 'POST', body }))
        host.notify?.({ kind: 'success', message: '✓ Verified & unblocked' })
        return true
      } catch (e) {
        if (/404/.test(str(e && e.message ? e.message : e))) {
          const ok = await submitDecide(entry, { id: 'release', action: 'release', label: 'Release hold' }, opts)
          if (ok) host.notify?.({ kind: 'success', message: '✓ Verified & unblocked' })
          return ok
        }
        throw e
      }
    }, 'Could not release card hold')
  }

  /** Hands-On verification loop: copies command if present, optionally opens session, and polls refresh up to 24 ticks. */
  const startVerifyAsk = async (entry, { openSession = false } = {}) => {
    if (!entry) return false
    if (entry.command) {
      try {
        await ctx.os?.writeClipboard?.(entry.command)
      } catch {}
    }
    if (openSession) openWorkingSession(entry)
    stopVerifyAsk(entry.uid)
    const dedupe = askDedupeKey(entry.raw || entry)
    $verifying.set({ ...$verifying.get(), [entry.uid]: { active: true, ticks: 0, copied: !!entry.command } })

    const step = async () => {
      const st = $verifying.get()[entry.uid]
      if (!st || !st.active) return false
      const ticks = st.ticks + 1
      await refresh()
      const gw = entry.gateway || routedGateway()
      const healthy = $asksHealthy.get()[gw] === true
      const stillPresent = $asks.get().some(a => askDedupeKey(a) === dedupe)
      if (healthy && !stillPresent) {
        stopVerifyAsk(entry.uid)
        advanceSelectionFrom(entry.uid)
        host.notify?.({ kind: 'success', message: '✓ Verified & unblocked' })
        return true
      }
      if (ticks >= VERIFY_MAX_TICKS) {
        stopVerifyAsk(entry.uid)
        $verifying.set({ ...$verifying.get(), [entry.uid]: { active: false, ticks, timedOut: true } })
        return false
      }
      $verifying.set({ ...$verifying.get(), [entry.uid]: { ...st, ticks } })
      return false
    }

    const ms = Number(ctx.verifyIntervalMs) > 0 ? Number(ctx.verifyIntervalMs) : VERIFY_POLL_MS
    const timer = setInterval(() => { void step() }, ms)
    timer.unref?.()
    verifyTimers.set(entry.uid, timer)
    return true
  }

  /** Programmatic in-place draft revision (used by `discuss-dispatch --action __riff__`): keeps item inside Attention Inbox marked `drafting: true`. */
  const riffItem = async (entry, text) => {
    const trimmed = str(text).trim()
    if (!entry || !trimmed) return false
    const sid = entry.session_id
    if (!sid) return false

    $busy.set(sid)

    const raw = entry.raw || { session_id: sid, gateway: entry.gateway, profile: entry.profile }
    const nextCount = (Number(raw.riff_count) || 0) + 1
    const baseUpdatedAt = toUnixSec(raw.updated_at)
    localRiffs.set(sid, { drafting: true, riff_count: nextCount, last_riff_prompt: trimmed, baseUpdatedAt })

    if (entry.kind === 'inbox') {
      $items.set($items.get().map(i => (i.session_id === sid && i.gateway === entry.gateway
        ? { ...i, drafting: true, riff_count: nextCount, last_riff_prompt: trimmed }
        : i)))
    } else if (entry.kind === 'social_session') {
      $socialSessions.set($socialSessions.get().map(s => (s.session_id === sid && s.gateway === entry.gateway
        ? { ...s, drafting: true, riff_count: nextCount, last_riff_prompt: trimmed }
        : s)))
    }

    try {
      let prompt = trimmed
      try {
        const r = await ctx.rest(itemPath(raw, 'riff'), restOpts(raw, routedGateway(), { method: 'POST', body: { input: trimmed } }))
        if (r && typeof r === 'object') {
          if (r.prompt) prompt = str(r.prompt)
          const mergedCount = Number(r.riff_count) || nextCount
          const nextUpdatedAt = toUnixSec(r.updated_at ?? r.last_riff_at ?? raw.updated_at)
          localRiffs.set(sid, { drafting: r.drafting !== false, riff_count: mergedCount, last_riff_prompt: str(r.last_riff_prompt || trimmed), baseUpdatedAt: nextUpdatedAt })
          if (entry.kind === 'inbox') {
            $items.set($items.get().map(i => (i.session_id === sid && i.gateway === entry.gateway
              ? { ...i, ...r, gateway: entry.gateway, profile: i.profile || 'default', drafting: r.drafting !== false, riff_count: mergedCount, last_riff_prompt: str(r.last_riff_prompt || trimmed) }
              : i)))
          } else if (entry.kind === 'social_session') {
            $socialSessions.set($socialSessions.get().map(s => (s.session_id === sid && s.gateway === entry.gateway
              ? { ...s, ...r, gateway: entry.gateway, profile: s.profile || 'default', drafting: r.drafting !== false, riff_count: mergedCount, last_riff_prompt: str(r.last_riff_prompt || trimmed) }
              : s)))
          }
        }
      } catch (e) {
        if (entry.kind === 'inbox' || !/404/.test(str(e && e.message ? e.message : e))) throw e
      }
      await submitPrompt({ ...raw, session_id: sid, gateway: entry.gateway || raw.gateway, profile: entry.profile || raw.profile || 'default' }, prompt)
      return true
    } catch (e) {
      localRiffs.delete(sid)
      if (entry.kind === 'inbox') {
        $items.set($items.get().map(i => (i.session_id === sid && i.gateway === entry.gateway
          ? { ...i, drafting: !!raw.drafting, riff_count: raw.riff_count, last_riff_prompt: raw.last_riff_prompt }
          : i)))
      } else if (entry.kind === 'social_session') {
        $socialSessions.set($socialSessions.get().map(s => (s.session_id === sid && s.gateway === entry.gateway
          ? { ...s, drafting: !!raw.drafting, riff_count: raw.riff_count, last_riff_prompt: raw.riff_count ? raw.last_riff_prompt : undefined }
          : s)))
      }
      $selectedUid.set(entry.uid)
      host.notifyError?.(e, 'Could not send revision to Hermes')
      return false
    } finally {
      $busy.set('')
    }
  }

  /** 5-second Undo Toast on live social publish: optimistically hides card, dispatches `act(..., { confirm: false })` after 5s unless cancelled. */
  const schedulePublishWithUndo = (entry, action, input, opts = {}) => {
    if (!entry || !entry.raw || !action) return null
    const delayMs = Number(opts.delayMs ?? ctx.undoDelayMs ?? UNDO_PUBLISH_MS)
    const toastId = uuid()
    const curDraft = $nuanceDraft.get()
    const savedDraft = curDraft && curDraft.uid === entry.uid
      ? curDraft
      : (input != null ? { uid: entry.uid, mode: 'edit', value: str(input), action } : null)
    advanceSelectionFrom(entry.uid)
    hiddenUndoUids.add(entry.uid)
    if (curDraft && curDraft.uid === entry.uid) $nuanceDraft.set(null)
    syncAttention()

    const execute = async () => {
      const rec = undoTimers.get(toastId)
      if (!rec) return false
      clearTimeout(rec.timer)
      undoTimers.delete(toastId)
      $undoQueue.set($undoQueue.get().filter(u => u.id !== toastId))
      const ok = await act(entry.raw, { ...action, confirm: false }, input)
      hiddenUndoUids.delete(entry.uid)
      syncAttention()
      if (!ok) {
        $selectedUid.set(entry.uid)
        if (rec.savedDraft) $nuanceDraft.set(rec.savedDraft)
      }
      return ok
    }

    const timer = setTimeout(() => { void execute() }, delayMs)
    timer.unref?.()
    undoTimers.set(toastId, { timer, execute, entry, savedDraft })
    $undoQueue.set([
      ...$undoQueue.get(),
      {
        id: toastId,
        uid: entry.uid,
        title: entry.title,
        label: `Publishing reply in ${Math.max(1, Math.round(delayMs / 1000))}s…`,
        action,
        input
      }
    ])
    return toastId
  }

  const undoPublish = toastId => {
    const rec = undoTimers.get(toastId)
    if (!rec) return false
    clearTimeout(rec.timer)
    undoTimers.delete(toastId)
    hiddenUndoUids.delete(rec.entry.uid)
    $undoQueue.set($undoQueue.get().filter(u => u.id !== toastId))
    syncAttention()
    $selectedUid.set(rec.entry.uid)
    if (rec.savedDraft) $nuanceDraft.set(rec.savedDraft)
    return true
  }

  const flushPublishNow = async toastId => {
    const rec = undoTimers.get(toastId)
    if (!rec) return false
    return rec.execute()
  }

  /** Background transcript hydration (`GET /peek?session=<peekSessionId>`) for weekly-drafts fallback & discussion seed context. */
  const peekKeyFor = entry => `${entry.gateway || LOCAL}:${entry.profile || 'default'}:${entry.peekSessionId || entry.workerSessionId || entry.session_id || ''}`

  const fetchPeek = async entry => {
    if (!entry) return []
    const sid = str(entry.peekSessionId || entry.workerSessionId || entry.session_id).trim()
    if (!sid) return []
    const key = peekKeyFor(entry)
    $peekLoading.set({ ...$peekLoading.get(), [key]: true })
    try {
      const p = entry.profile && entry.profile !== 'default' ? `&profile=${encodeURIComponent(entry.profile)}` : ''
      const r = await ctx.rest(`/peek?session=${encodeURIComponent(sid)}${p}`, restOpts(entry, routedGateway(), { timeoutMs: 8000 }))
      const msgs = Array.isArray(r?.messages)
        ? r.messages
        : Array.isArray(r?.peek_messages)
          ? r.peek_messages
          : Array.isArray(r)
            ? r
            : []
      $peekCache.set({ ...$peekCache.get(), [key]: msgs })
      return msgs
    } catch {
      return []
    } finally {
      const next = { ...$peekLoading.get() }
      delete next[key]
      $peekLoading.set(next)
    }
  }

  const openInlineInput = (entry, mode, explicitAction = null) => {
    if (!entry) return
    if (mode === 'edit' && entry.raw) {
      const editAct =
        explicitAction ||
        (Array.isArray(entry.raw.actions) && entry.raw.actions.find(a => a && a.input && (a.id === 'edit' || a.input.field))) ||
        { id: 'edit', label: 'Edit & Post', kind: 'resolve', input: { field: 'text', multiline: true, max: 280 } }
      const initialVal = inputDefault(entry.raw, editAct, $selected.get()) || str(entry.raw.fields?.text || selectedOption(entry.raw, $selected.get())?.text || '')
      $nuanceDraft.set({ uid: entry.uid, mode: 'edit', value: initialVal, action: editAct })
      return
    }
    openDiscuss(entry)
  }

  const runAttentionAction = (entry, action) => {
    if (!entry || !entry.raw || !action) return
    if (action.input) {
      openInlineInput(entry, 'edit', action)
    } else if (isLiveSocialPublishAction(entry, action)) {
      schedulePublishWithUndo(entry, action)
    } else {
      void act(entry.raw, action)
    }
  }

  const setCategory = cat => {
    $category.set(cat || 'all')
  }

  const archiveHotkey = ({ sessionId, isFocused, openNextSession }) => {
    const items = $items.get()
    const item = itemFor(items, sessionId)
    if (!item) return false
    const next = nextItemAfter(items, item)
    void archive(item)
    if (isFocused) {
      if (next) open(next)
      else openNextSession?.()
    }
    return true
  }

  const setOnAttentionRoute = active => {
    const next = Boolean(active)
    if ($onAttentionRoute.get() !== next) $onAttentionRoute.set(next)
    if (next) {
      if ($currentRoutePath.get() !== ATTENTION_PATH) $currentRoutePath.set(ATTENTION_PATH)
    } else if (currentHashPath() !== ATTENTION_PATH) {
      syncRouteState()
    }
  }

  const select = (sid, n) => {
    if (!sid || !n) return
    $selected.set({ ...$selected.get(), [sid]: n })
  }

  // ── Per-card vetting badge actions ────────────────────────────────────────

  const cardVettingInFlight = new Set()
  const fetchCardVetting = async cardId => {
    const cid = str(cardId).trim()
    if (!cid || cardVettingInFlight.has(cid)) return null
    cardVettingInFlight.add(cid)
    const cur = $cardVettingCache.get() || {}
    $cardVettingCache.set({ ...cur, [cid]: { ...(cur[cid] || {}), loading: true, error: null } })
    try {
      const res = await ctx.rest(`/vetting/history?card_id=${encodeURIComponent(cid)}&limit=10&include_failed=false`, { timeoutMs: 8000 })
      const runs = Array.isArray(res) ? res : (Array.isArray(res?.runs) ? res.runs : (Array.isArray(res?.items) ? res.items : []))
      $cardVettingCache.set({ ...($cardVettingCache.get() || {}), [cid]: { loading: false, runs, error: null } })
      return runs
    } catch (e) {
      $cardVettingCache.set({
        ...($cardVettingCache.get() || {}),
        [cid]: { loading: false, runs: [], error: str(e && e.message ? e.message : e) }
      })
      return null
    } finally {
      cardVettingInFlight.delete(cid)
    }
  }

  const toggleCardVettingExpanded = uid => {
    const key = str(uid).trim()
    if (!key) return
    const cur = $cardVettingExpanded.get() || {}
    $cardVettingExpanded.set({ ...cur, [key]: !cur[key] })
  }

  // ── Per-card inline discussion actions & streaming ────────────────────────

  const discussTurnControl = new Map() // scopeKey -> { seq: number, phase: 'idle' | 'preparing' | 'submitted', cancelled: boolean }
  const consumedActionNonces = new Set()

  const bumpDiscussSeq = (scopeKey, phase = 'idle') => {
    const prev = discussTurnControl.get(scopeKey)?.seq || 0
    const next = prev + 1
    discussTurnControl.set(scopeKey, { seq: next, phase, cancelled: false })
    return next
  }

  const isDiscussSeqCurrent = (scopeKey, expectedSeq) => {
    const cur = discussTurnControl.get(scopeKey)
    if (!cur) return expectedSeq === 0
    return cur.seq === expectedSeq && !cur.cancelled
  }

  const knownDiscussSessionId = entry => {
    if (!entry) return ''
    const sk = discussScopeKey(entry)
    const inThread = sk ? str($discussThreads.get()?.[sk]?.sessionId).trim() : ''
    if (inThread) return inThread
    const tkey = discussTargetKey(entry)
    const gw = str(entry.gateway || LOCAL)
    return tkey ? str($discussionsByGw.get()?.[gw]?.[tkey]).trim() : ''
  }

  const patchDiscussThread = (scopeKey, patch) => {
    if (!scopeKey) return null
    const all = $discussThreads.get() || {}
    const prev = all[scopeKey] || {
      sessionId: '',
      runtimeId: '',
      loaded: false,
      loading: false,
      running: false,
      interrupting: false,
      streamingText: '',
      activeTool: null,
      error: null,
      totalAssistantCount: 0,
      lastAssistantId: null,
      messages: []
    }
    const next = { ...prev, ...(typeof patch === 'function' ? patch(prev) : patch) }
    $discussThreads.set({ ...all, [scopeKey]: next })
    return next
  }

  const stopDiscussPoll = scopeKey => {
    const t = discussPollTimers.get(scopeKey)
    if (t) {
      clearInterval(t)
      discussPollTimers.delete(scopeKey)
    }
  }

  const buildDiscussContext = entry => {
    const pKey = peekKeyFor(entry)
    const peekMsgs = $peekCache.get()?.[pKey] || entry.peekMessages || []
    const cachedVet = entry.card_id ? $cardVettingCache.get()?.[entry.card_id] : null
    const vetInfo = extractCardVettingInfo(entry, cachedVet?.runs)
    return {
      kind: entry.kind,
      category: entry.category,
      archetype: entry.archetypeLabel,
      origin: entry.origin,
      impact: entry.impact,
      title: entry.title,
      ask_id: entry.ask_id || null,
      card_id: entry.card_id || null,
      inbox_session_id: entry.kind === 'inbox' ? entry.session_id : null,
      session_id: entry.session_id || null,
      worker_session_id: entry.workerSessionId || null,
      peek_session_id: entry.peekSessionId || null,
      cwd: entry.raw?.cwd || entry.raw?.session_cwd || null,
      recommended: entry.recommended || null,
      choices: Array.isArray(entry.choices) ? entry.choices : [],
      actions: Array.isArray(entry.raw?.actions) ? entry.raw.actions : [],
      step_instructions: entry.stepInstructions || '',
      step_list: Array.isArray(entry.stepList) ? entry.stepList : [],
      action_question: entry.actionQuestion || '',
      command: entry.command || '',
      situation: entry.situation || '',
      tried: entry.tried || '',
      if_skipped: entry.ifSkipped || '',
      vetter: vetInfo
        ? {
            passes: vetInfo.passes,
            vettedBy: vetInfo.vettedBy,
            escalationCategory: vetInfo.escalationCategory,
            whyNotDecided: vetInfo.whyNotDecided
          }
        : null,
      peek_messages: Array.isArray(peekMsgs) ? peekMsgs.slice(-6) : []
    }
  }

  const computeAssistantWatermark = (r, msgs) => {
    const asstMsgs = (Array.isArray(msgs) ? msgs : []).filter(m => m && str(m.role).toLowerCase() === 'assistant')
    const count = r && Number.isFinite(Number(r.assistant_count)) ? Number(r.assistant_count) : asstMsgs.length
    const lastId = r && r.last_assistant_id != null
      ? str(r.last_assistant_id)
      : (asstMsgs.length && asstMsgs[asstMsgs.length - 1].id != null ? str(asstMsgs[asstMsgs.length - 1].id) : null)
    return { count, lastId }
  }

  const consumePendingDiscussAction = async (entry, tkey, pendingAction) => {
    if (!pendingAction || typeof pendingAction !== 'object') return
    const nonce = str(pendingAction.nonce).trim()
    const actId = str(pendingAction.action).trim()
    if (!nonce || !actId || consumedActionNonces.has(nonce)) return
    consumedActionNonces.add(nonce)
    const p = entry.profile && entry.profile !== 'default' ? `?profile=${encodeURIComponent(entry.profile)}` : ''
    let ack
    try {
      ack = await ctx.rest(`/discuss/ack-action${p}`, restOpts(entry, routedGateway(), {
        method: 'POST',
        timeoutMs: 8000,
        body: { target_key: tkey, nonce }
      }))
    } catch {
      consumedActionNonces.delete(nonce)
      return
    }
    if (!ack || ack.cleared !== true) return
    const liveEntry = ($attention.get() || []).find(e => e.uid === entry.uid) || entry
    const inputVal = pendingAction.input != null ? str(pendingAction.input) : undefined
    if (actId === '__riff__') {
      if (str(inputVal || '').trim()) void riffItem(liveEntry, str(inputVal))
      return
    }
    if (!liveEntry.raw) return
    if (actId === 'do_it' && (!Array.isArray(liveEntry.raw.actions) || !liveEntry.raw.actions.some(a => a && a.id === 'do_it'))) {
      void accept(liveEntry.raw)
      return
    }
    const matched = barActions(liveEntry.raw).find(a => a && a.id === actId) || { id: actId, label: actId, kind: 'prompt' }
    void act(liveEntry.raw, matched, inputVal)
  }

  const attachHydratedRunningDiscussion = (entry, scopeKey, sessionId, baselineAsstCount, baselineLastAsstId) => {
    const seq = bumpDiscussSeq(scopeKey, 'submitted')
    startDiscussPoll(entry, scopeKey, seq, baselineAsstCount, baselineLastAsstId)
    const routed = routedGateway()
    const route = routeFor(entry, routed, host.state.gateways?.get?.() ?? [])
    const profile = entry.profile || 'default'
    const primaryProfile = host.state.profile?.get?.() || 'default'
    const matchesPrimary = !route || (route.connectionId === routed && profile === primaryProfile)
    if (matchesPrimary && typeof host.request === 'function') {
      void host.request('session.resume', { session_id: sessionId, profile, lazy: true, omit_messages: true }, 15000)
        .then(attached => {
          if (!isDiscussSeqCurrent(scopeKey, seq)) return
          if (routedGateway() !== routed || (host.state.profile?.get?.() || 'default') !== primaryProfile) return
          const runtimeSid = str(attached?.session_id || sessionId).trim() || sessionId
          sessionToDiscussScope.set(runtimeSid, { scopeKey, entry })
          patchDiscussThread(scopeKey, { runtimeId: runtimeSid })
        })
        .catch(() => {})
    } else if (route && typeof host.requestProfile === 'function') {
      const rpcProfile = route.targetProfile || route.profile || profile
      void host.requestProfile(route, 'session.resume', { session_id: sessionId, profile: rpcProfile, lazy: true, omit_messages: true }, 15000)
        .then(attached => {
          if (!isDiscussSeqCurrent(scopeKey, seq)) return
          const runtimeSid = str(attached?.session_id || sessionId).trim() || sessionId
          sessionToDiscussScope.set(runtimeSid, { scopeKey, entry })
          patchDiscussThread(scopeKey, { runtimeId: runtimeSid })
        })
        .catch(() => {})
    }
  }

  const fetchDiscuss = async (entry, { silent = false, expectedSeq = null } = {}) => {
    if (!entry) return null
    const tkey = discussTargetKey(entry)
    const sk = discussScopeKey(entry)
    if (!tkey || !sk) return null
    const reqSeq = expectedSeq != null ? expectedSeq : (discussTurnControl.get(sk)?.seq || 0)
    if (!silent) patchDiscussThread(sk, { loading: true, error: null })
    try {
      const p = entry.profile && entry.profile !== 'default' ? `&profile=${encodeURIComponent(entry.profile)}` : ''
      const r = await ctx.rest(`/discuss?target_key=${encodeURIComponent(tkey)}${p}`, restOpts(entry, routedGateway(), { timeoutMs: 8000 }))
      if (r && r.pending_action) {
        void consumePendingDiscussAction(entry, tkey, r.pending_action)
      }
      if (!isDiscussSeqCurrent(sk, reqSeq)) return null
      if (r && r.found && r.session_id) {
        const sid = str(r.session_id).trim()
        sessionToDiscussScope.set(sid, { scopeKey: sk, entry })
        const gw = str(entry.gateway || LOCAL)
        const gwMap = $discussionsByGw.get()?.[gw] || {}
        if (gwMap[tkey] !== sid) {
          $discussionsByGw.set({ ...($discussionsByGw.get() || {}), [gw]: { ...gwMap, [tkey]: sid } })
        }
        const serverMsgs = Array.isArray(r.messages) ? r.messages : []
        const wm = computeAssistantWatermark(r, serverMsgs)
        let shouldAttachRunning = false
        patchDiscussThread(sk, prev => {
          const wasIdle = !prev.running
          if (wasIdle && r.running && !discussPollTimers.has(sk)) {
            shouldAttachRunning = true
          }
          // Guard against a stale post-message.complete refresh clobbering a freshly-streamed reply
          // when the server hasn't persisted the new assistant turn yet.
          const prevAsstCount = Number(prev.totalAssistantCount) || 0
          const isStaleBehindStream =
            !prev.running &&
            Array.isArray(prev.messages) &&
            prev.messages.length > 0 &&
            wm.count < prevAsstCount
          return {
            sessionId: sid,
            loaded: true,
            loading: false,
            totalAssistantCount: isStaleBehindStream ? prevAsstCount : wm.count,
            lastAssistantId: isStaleBehindStream ? prev.lastAssistantId : wm.lastId,
            messages: (prev.running || isStaleBehindStream) ? prev.messages : serverMsgs,
            running: prev.running ? true : Boolean(r.running)
          }
        })
        if (shouldAttachRunning) {
          attachHydratedRunningDiscussion(entry, sk, sid, wm.count, wm.lastId)
        }
        return r
      }
      patchDiscussThread(sk, { loaded: true, loading: false })
      return r
    } catch (e) {
      if (isDiscussSeqCurrent(sk, reqSeq) && !silent) {
        patchDiscussThread(sk, { loading: false, error: str(e && e.message ? e.message : e) })
      }
      return null
    }
  }

  const startDiscussPoll = (entry, scopeKey, expectedSeq, baselineAssistantCount, baselineLastAssistantId = null) => {
    stopDiscussPoll(scopeKey)
    let ticks = 0
    const pollMs = Number(ctx.discussPollMs) > 0 ? Number(ctx.discussPollMs) : 2_000
    const maxTicks = Number(ctx.discussMaxPolls) > 0 ? Number(ctx.discussMaxPolls) : 90
    const step = async () => {
      if (!isDiscussSeqCurrent(scopeKey, expectedSeq)) {
        stopDiscussPoll(scopeKey)
        return
      }
      const cur = $discussThreads.get()?.[scopeKey]
      if (!cur || !cur.running) {
        stopDiscussPoll(scopeKey)
        return
      }
      ticks++
      const r = await fetchDiscuss(entry, { silent: true, expectedSeq })
      if (!isDiscussSeqCurrent(scopeKey, expectedSeq)) return
      if (r && r.found && Array.isArray(r.messages)) {
        const wm = computeAssistantWatermark(r, r.messages)
        const hasNewReply =
          wm.count > baselineAssistantCount ||
          (wm.lastId != null && wm.lastId !== baselineLastAssistantId)
        if (!r.running && hasNewReply) {
          stopDiscussPoll(scopeKey)
          discussTurnControl.set(scopeKey, { seq: expectedSeq, phase: 'idle', cancelled: false })
          patchDiscussThread(scopeKey, {
            messages: r.messages,
            totalAssistantCount: wm.count,
            lastAssistantId: wm.lastId,
            running: false,
            interrupting: false,
            streamingText: '',
            activeTool: null,
            error: null
          })
          void refresh()
          return
        }
      }
      if (ticks >= maxTicks && (!r || !r.running)) {
        stopDiscussPoll(scopeKey)
        discussTurnControl.set(scopeKey, { seq: expectedSeq, phase: 'idle', cancelled: false })
        patchDiscussThread(scopeKey, { running: false, interrupting: false, activeTool: null })
      }
    }
    const timer = setInterval(() => { void step() }, pollMs)
    timer.unref?.()
    discussPollTimers.set(scopeKey, timer)
  }

  const submitDiscussPrompt = async (entry, scopeKey, sessionId, promptText, expectedSeq) => {
    const isCancelled = () => !isDiscussSeqCurrent(scopeKey, expectedSeq)
    const res = await submitSessionPrompt({
      target: entry,
      sessionId,
      promptText,
      changeErrorMessage: 'Active gateway or profile changed before discussion prompt submission',
      isCancelled,
      onRetry: () => {
        if (isCancelled()) return
        discussTurnControl.set(scopeKey, { seq: expectedSeq, phase: 'preparing', cancelled: false })
        patchDiscussThread(scopeKey, { reconnecting: true })
      },
      onRuntimeId: runtimeSid => {
        sessionToDiscussScope.set(runtimeSid, { scopeKey, entry })
        patchDiscussThread(scopeKey, { runtimeId: runtimeSid })
      },
      onBeforeSubmit: () => {
        discussTurnControl.set(scopeKey, { seq: expectedSeq, phase: 'submitted', cancelled: false })
      },
      onSubmitted: () => {
        patchDiscussThread(scopeKey, { reconnecting: false })
      }
    })
    if (res.handled) return res.cancelled ? null : res.runtimeSid
    if (isCancelled()) return null
    const sent = host.composer?.submit?.(sessionId, promptText)
    if (sent) {
      discussTurnControl.set(scopeKey, { seq: expectedSeq, phase: 'submitted', cancelled: false })
      patchDiscussThread(scopeKey, { reconnecting: false })
      return sessionId
    }
    throw new Error('Gateway prompt submission unavailable on this connection')
  }

  const setDiscussDraft = (uid, value) => {
    if (!uid) return
    $discussDrafts.set({ ...($discussDrafts.get() || {}), [uid]: str(value) })
  }

  const focusDiscussInput = (rootEl, uid) => {
    const scope = rootEl && typeof rootEl.querySelector === 'function'
      ? rootEl
      : (typeof document !== 'undefined' && typeof document.querySelector === 'function' ? document : null)
    if (!scope) return
    const sel = uid
      ? `[data-slot="attention-discuss-input"][data-uid="${String(uid).replace(/"/g, '\\"')}"]`
      : '[data-slot="attention-discuss-input"]'
    const input = scope.querySelector(sel) || (!uid && rootEl ? scope.querySelector('[data-slot="attention-discuss-input"]') : null)
    input?.focus?.()
  }

  const openDiscuss = (entry, rootEl = null) => {
    if (!entry) return
    const curMap = $discussOpen.get() || {}
    if (curMap[entry.uid] !== true) {
      $discussOpen.set({ ...curMap, [entry.uid]: true })
    }
    if (knownDiscussSessionId(entry)) {
      const sk = discussScopeKey(entry)
      const curThread = sk ? $discussThreads.get()?.[sk] : null
      if (!curThread || (!curThread.loaded && !curThread.loading)) {
        void fetchDiscuss(entry)
      }
    }
    focusDiscussInput(rootEl, entry.uid)
    if (typeof setTimeout === 'function') {
      const t = setTimeout(() => focusDiscussInput(rootEl, entry.uid), 0)
      t?.unref?.()
    }
  }

  const toggleDiscuss = entry => {
    if (!entry) return
    const curMap = $discussOpen.get() || {}
    const hasExisting = Boolean(knownDiscussSessionId(entry))
    const currentlyOpen = curMap[entry.uid] !== undefined ? Boolean(curMap[entry.uid]) : true
    const next = !currentlyOpen
    $discussOpen.set({ ...curMap, [entry.uid]: next })
    if (next && hasExisting) {
      const sk = discussScopeKey(entry)
      const curThread = sk ? $discussThreads.get()?.[sk] : null
      if (!curThread || (!curThread.loaded && !curThread.loading)) {
        void fetchDiscuss(entry)
      }
    }
  }

  const sendDiscussMessage = async (entry, explicitText = null) => {
    if (!entry) return false
    const raw = explicitText != null ? str(explicitText) : str($discussDrafts.get()?.[entry.uid] || '')
    const trimmed = raw.trim()
    if (!trimmed) return false
    const tkey = discussTargetKey(entry)
    const sk = discussScopeKey(entry)
    if (!tkey || !sk) return false

    const turnSeq = bumpDiscussSeq(sk, 'preparing')
    $discussOpen.set({ ...($discussOpen.get() || {}), [entry.uid]: true })
    setDiscussDraft(entry.uid, '')

    const curThread = $discussThreads.get()?.[sk]
    const prevMsgs = Array.isArray(curThread?.messages) ? curThread.messages : []
    const baselineAsstCount = curThread && Number.isFinite(Number(curThread.totalAssistantCount))
      ? Number(curThread.totalAssistantCount)
      : prevMsgs.filter(m => m && str(m.role).toLowerCase() === 'assistant').length
    const baselineLastAsstId = curThread?.lastAssistantId ?? null
    const userMsg = { role: 'user', content: trimmed, created_at: Math.floor(Date.now() / 1000), optimistic: true }
    patchDiscussThread(sk, {
      loaded: true,
      running: true,
      reconnecting: false,
      interrupting: false,
      streamingText: '',
      activeTool: null,
      error: null,
      messages: [...prevMsgs, userMsg]
    })

    try {
      let sid = knownDiscussSessionId(entry)
      let startAsstCount = baselineAsstCount
      let startLastAsstId = baselineLastAsstId
      if (!sid) {
        const p = entry.profile && entry.profile !== 'default' ? `?profile=${encodeURIComponent(entry.profile)}` : ''
        const routed = routedGateway()
        const restRes = await withGatewayRetry(
          () => ctx.rest(`/discuss${p}`, restOpts(entry, routed, {
            method: 'POST',
            timeoutMs: 12000,
            body: {
              target_key: tkey,
              title: entry.title,
              context: buildDiscussContext(entry)
            }
          })),
          {
            isCancelled: () => !isDiscussSeqCurrent(sk, turnSeq),
            usePrimaryState: !entry.gateway || entry.gateway === routed,
            onRetry: () => {
              if (isDiscussSeqCurrent(sk, turnSeq)) {
                patchDiscussThread(sk, { reconnecting: true })
              }
            }
          }
        )
        if (restRes.cancelled || !isDiscussSeqCurrent(sk, turnSeq)) return false
        const ensured = restRes.value
        sid = str(ensured?.session_id).trim()
        if (!sid) throw new Error('Could not create discussion session')
        const gw = str(entry.gateway || LOCAL)
        const gwMap = $discussionsByGw.get()?.[gw] || {}
        $discussionsByGw.set({ ...($discussionsByGw.get() || {}), [gw]: { ...gwMap, [tkey]: sid } })
        const ensuredMsgs = Array.isArray(ensured?.messages) ? ensured.messages : []
        const wm = computeAssistantWatermark(ensured, ensuredMsgs)
        startAsstCount = wm.count
        startLastAsstId = wm.lastId
        const initMsgs = ensuredMsgs.length ? [...ensuredMsgs, userMsg] : [...prevMsgs, userMsg]
        patchDiscussThread(sk, {
          sessionId: sid,
          reconnecting: false,
          totalAssistantCount: wm.count,
          lastAssistantId: wm.lastId,
          messages: initMsgs
        })
      }
      if (!isDiscussSeqCurrent(sk, turnSeq)) return false
      sessionToDiscussScope.set(sid, { scopeKey: sk, entry })
      const runtimeSid = await submitDiscussPrompt(entry, sk, sid, trimmed, turnSeq)
      if (!runtimeSid || !isDiscussSeqCurrent(sk, turnSeq)) return false
      startDiscussPoll(entry, sk, turnSeq, startAsstCount, startLastAsstId)
      return true
    } catch (e) {
      if (!isDiscussSeqCurrent(sk, turnSeq)) return false
      stopDiscussPoll(sk)
      discussTurnControl.set(sk, { seq: turnSeq, phase: 'idle', cancelled: false })
      setDiscussDraft(entry.uid, trimmed)
      patchDiscussThread(sk, {
        running: false,
        reconnecting: false,
        interrupting: false,
        streamingText: '',
        activeTool: null,
        error: str(e && e.message ? e.message : e),
        messages: prevMsgs
      })
      host.notifyError?.(e, 'Could not send discussion message')
      return false
    }
  }

  const stopDiscussTurn = async entry => {
    if (!entry) return false
    const sk = discussScopeKey(entry)
    if (!sk) return false
    const cur = $discussThreads.get()?.[sk] || null
    const ctrl = discussTurnControl.get(sk)

    // If still awaiting session creation or session.resume before prompt.submit, cancel locally before submit fires!
    if (ctrl && ctrl.phase === 'preparing') {
      discussTurnControl.set(sk, { seq: ctrl.seq + 1, phase: 'idle', cancelled: true })
      stopDiscussPoll(sk)
      const pendingOpt = (cur?.messages || []).findLast?.(m => m && m.optimistic && m.role === 'user')
        || [...(cur?.messages || [])].reverse().find(m => m && m.optimistic && m.role === 'user')
      if (pendingOpt && !str($discussDrafts.get()?.[entry.uid] || '').trim()) {
        setDiscussDraft(entry.uid, pendingOpt.content)
      }
      patchDiscussThread(sk, prev => ({
        running: false,
        reconnecting: false,
        interrupting: false,
        streamingText: '',
        activeTool: null,
        error: null,
        messages: (prev.messages || []).filter(m => !m.optimistic)
      }))
      return true
    }

    const targetSid = str(cur?.runtimeId || cur?.sessionId || knownDiscussSessionId(entry)).trim()
    if (!targetSid) {
      const err = new Error('No active discussion session to interrupt')
      patchDiscussThread(sk, { error: err.message })
      host.notifyError?.(err, 'Could not stop discussion turn')
      return false
    }

    const routed = routedGateway()
    const route = routeFor(entry, routed, host.state.gateways?.get?.() ?? [])
    const profile = entry.profile || 'default'
    const primaryProfile = host.state.profile?.get?.() || 'default'
    const matchesPrimary = !route || (route.connectionId === routed && profile === primaryProfile)

    patchDiscussThread(sk, { interrupting: true, error: null })
    try {
      if (matchesPrimary && typeof host.request === 'function') {
        await host.request('session.interrupt', { session_id: targetSid, profile }, 10000)
      } else if (route && typeof host.requestProfile === 'function') {
        await host.requestProfile(route, 'session.interrupt', { session_id: targetSid, profile: route.targetProfile || route.profile || profile }, 10000)
      } else {
        throw new Error('Session interrupt unavailable on this connection')
      }
      discussTurnControl.set(sk, { seq: (ctrl?.seq || 0) + 1, phase: 'idle', cancelled: true })
      stopDiscussPoll(sk)
      patchDiscussThread(sk, prev => {
        const partial = str(prev.streamingText).trim()
        const cleanMsgs = (prev.messages || []).map(m => (m.optimistic ? { role: m.role, content: m.content, created_at: m.created_at } : m))
        const msgs = partial
          ? [...cleanMsgs, { role: 'assistant', content: `${partial} *(stopped)*`, created_at: Math.floor(Date.now() / 1000) }]
          : cleanMsgs
        return { running: false, interrupting: false, streamingText: '', activeTool: null, error: null, messages: msgs }
      })
      return true
    } catch (e) {
      // Keep running=true and poll alive so monitoring continues and Stop remains retryable!
      patchDiscussThread(sk, {
        interrupting: false,
        error: str(e && e.message ? e.message : e)
      })
      host.notifyError?.(e, 'Could not stop discussion turn')
      return false
    }
  }

  const openDiscussSession = entry => {
    const sid = knownDiscussSessionId(entry)
    if (!sid) return
    const route = routeFor(entry, routedGateway(), host.state.gateways?.get?.() ?? [])
    void host.openSession?.(sid, route ? { route } : {})?.catch?.(e => host.notifyError?.(e, 'Could not open discussion chat'))
  }

  const dismissResolvedEntry = entry => {
    if (!entry) return
    manualDismissUids.add(entry.uid)
    const cur = { ...($resolvedInDiscuss.get() || {}) }
    delete cur[entry.uid]
    $resolvedInDiscuss.set(cur)
    advanceSelectionFrom(entry.uid)
    syncAttention()
  }

  const onGatewayEvent = ev => {
    if (!ev || typeof ev !== 'object') return
    const evSid = str(ev.session_id || ev.payload?.session_id).trim()
    if (!evSid) return
    const hit = sessionToDiscussScope.get(evSid)
    if (!hit) return
    const { scopeKey, entry } = hit
    const type = str(ev.type).trim()
    const p = ev.payload && typeof ev.payload === 'object' ? ev.payload : {}

    if (type === 'message.start') {
      patchDiscussThread(scopeKey, { running: true, error: null })
    } else if (type === 'message.delta') {
      const chunk = str(p.text || p.delta || '')
      if (!chunk) return
      patchDiscussThread(scopeKey, prev => ({
        running: true,
        activeTool: null,
        error: null,
        streamingText: `${str(prev.streamingText || '')}${chunk}`
      }))
    } else if (type === 'message.interim') {
      const interim = str(p.text || '')
      patchDiscussThread(scopeKey, prev => {
        const curTxt = str(prev.streamingText || '')
        const base = !p.already_streamed && interim ? `${curTxt}${interim}` : curTxt
        const sep = base && !base.endsWith('\n\n') ? `${base}\n\n` : base
        return { running: true, streamingText: sep }
      })
    } else if (type === 'tool.start' || type === 'tool.generating') {
      const toolName = str(p.name || p.tool || 'tool').trim()
      patchDiscussThread(scopeKey, { running: true, activeTool: toolName })
    } else if (type === 'tool.complete') {
      patchDiscussThread(scopeKey, { activeTool: null })
    } else if (type === 'message.complete') {
      stopDiscussPoll(scopeKey)
      const doneSeq = bumpDiscussSeq(scopeKey, 'idle')
      const finalTxt = str(p.text || '').trim()
      patchDiscussThread(scopeKey, prev => {
        const reply = finalTxt || str(prev.streamingText || '').trim()
        const cleanMsgs = (prev.messages || []).map(m => (m.optimistic ? { role: m.role, content: m.content, created_at: m.created_at } : m))
        const nextMsgs = reply
          ? [...cleanMsgs, { role: 'assistant', content: reply, created_at: Math.floor(Date.now() / 1000) }]
          : cleanMsgs
        return {
          running: false,
          interrupting: false,
          streamingText: '',
          activeTool: null,
          totalAssistantCount: (Number(prev.totalAssistantCount) || 0) + (reply ? 1 : 0),
          messages: nextMsgs
        }
      })
      void fetchDiscuss(entry, { silent: true, expectedSeq: doneSeq })
      void refresh()
    } else if (type === 'turn.error' || type === 'session.error' || type === 'error') {
      stopDiscussPoll(scopeKey)
      bumpDiscussSeq(scopeKey, 'idle')
      patchDiscussThread(scopeKey, {
        running: false,
        interrupting: false,
        activeTool: null,
        error: str(p.message || p.error || 'Agent turn failed')
      })
    }
  }

  const dispose = () => {
    storeDisposed = true
    for (const lane of pendingThrottleSliders.keys()) cancelThrottleSlider(lane)
    if (flushTimer) {
      clearTimeout(flushTimer)
      flushTimer = null
    }
    for (const { timer } of undoTimers.values()) clearTimeout(timer)
    undoTimers.clear()
    for (const timer of verifyTimers.values()) clearInterval(timer)
    verifyTimers.clear()
    for (const timer of discussPollTimers.values()) clearInterval(timer)
    discussPollTimers.clear()
    discussTurnControl.clear()
    consumedActionNonces.clear()
    sessionToDiscussScope.clear()
    for (const timer of specRefreshTimers.values()) clearTimeout(timer)
    specRefreshTimers.clear()
    specRefreshPendingLanes.clear()
    inFlightSpecKeys.clear()
    inFlightSpecByLane.clear()
    for (const { timer, release } of [...retainHolders.values()]) {
      clearTimeout(timer)
      try { release() } catch {}
    }
    retainHolders.clear()
  }

  const store = {
    $items,
    $asks,
    $asksHealthy,
    $asksMeta,
    $socialSessions,
    $attention,
    $selectedUid,
    $category,
    $peekCache,
    $peekLoading,
    $nuanceDraft,
    $verifying,
    $undoQueue,
    $discussionsByGw,
    $discussOpen,
    $discussThreads,
    $discussDrafts,
    $resolvedInDiscuss,
    $onAttentionRoute,
    $onLoopsRoute,
    $onRoleLogRoute,
    $currentRoutePath,
    $lastSessionRoute,
    $drawerCollapsed,
    $lanesOpen,
    $laneDeckOpen,
    $laneDeckAutoHidden,
    $laneDeckMode,
    $laneDeckSections,
    setLaneDeckSection,
    toggleLaneDeckSection,
    $throttleDrawerOpen,
    $laneDeckWaitingScope,
    $laneSessionsByLane,
    $roleLogInspector,
    $localRoleOverrides,
    $localThrottleOverrides,
    $loopsData,
    $loopsWindow,
    $loopsGateway,
    $loopsLoading,
    $loopsError,
    $loopsMode,
    $selectedLoopLane,
    $selectedLoopCampaign,
    $selectedLoopTab,
    $selectedDagKey,
    $explorerGroupFilter,
    $setupRepoPath,
    $loopViewByLane,
    $loopViewLoading,
    $loopViewError,
    $loopViewErrorByLane,
    $loopActionBusy,
    $decidedSpecFiles,
    $setupPreview,
    $setupPreviewLoading,
    $setupPreviewError,
    $busy,
    $selected,
    refresh,
    refreshGateway,
    onChanged,
    onPanelChanged,
    onGatewayEvent,
    onShow,
    open,
    openWorkingSession,
    discussInLaneChat,
    openCardWorkingSession,
    openInAttention,
    openInboxTab,
    setDrawerCollapsed,
    selectFromDrawer,
    setOnLoopsRoute,
    fetchLoops,
    setLoopsWindow,
    fetchLoopView,
    updateLoopGovernor,
    updateLaneRolePolicy,
    updateLaneGuardian,
    triggerLaneGuardian,
    applyGuardianSuggestion,
    dismissGuardianSuggestion,
    previewLoopBootstrap,
    runLoopBootstrap,
    submitLoopIdea,
    runLoopDoctor,
    submitSpecDecision,
    $expandedIdeaDetails,
    toggleIdeaDetails,
    $expandedLaneMilestones,
    toggleLaneMilestone,
    saturateLoops,
    openLoopsPortfolio,
    openLoopDetail,
    openLoopSetup,
    fetchLaneSessions,
    knownLaneSpecs,
    focusedSessionMatchesLoopsGateway,
    emitLaneDeckChanged,
    matchLaneForSessionId,
    syncFocusedSessionLane,
    selectSidebarLane,
    openLaneDeckPortfolio,
    openLaneHumanSession,
    setLaneDeckOpen,
    toggleLaneDeck,
    setLaneRoleFrequency,
    setLaneThrottle,
    scheduleThrottleSlider,
    cancelThrottleSlider,
    triggerLaneRole,
    openRoleSessionLogs,
    selectRoleSessionRun,
    closeRoleSessionLogs,
    openRoleLogWide,
    returnFromRoleLogToChat,
    setLanesOpen,
    toggleLanesOpen,
    matchLoopForEntry,
    syncRouteState,
    markRead,
    archive,
    archiveHotkey,
    accept,
    act,
    decideAsk,
    unblockAskNow,
    startVerifyAsk,
    stopVerifyAsk,
    riffItem,
    schedulePublishWithUndo,
    undoPublish,
    flushPublishNow,
    fetchPeek,
    peekKeyFor,
    knownDiscussSessionId,
    fetchDiscuss,
    openDiscuss,
    toggleDiscuss,
    setDiscussDraft,
    sendDiscussMessage,
    stopDiscussTurn,
    openDiscussSession,
    dismissResolvedEntry,
    openInlineInput,
    runAttentionAction,
    setCategory,
    setOnAttentionRoute,
    select,
    $cardVettingCache,
    $cardVettingExpanded,
    fetchCardVetting,
    toggleCardVettingExpanded,
    dispose
  }
  return store
}

const BTN =
  'inline-flex h-6 shrink-0 items-center gap-1 whitespace-nowrap rounded-md border border-(--border) px-2 text-[0.75rem] transition-colors hover:bg-(--chrome-action-hover) disabled:opacity-50'

const ACCENT = { background: 'var(--accent)', color: 'var(--accent-foreground, white)', borderColor: 'var(--accent)' }
const WRAP_BTN_STYLE = {
  height: 'auto',
  minHeight: 24,
  maxWidth: '100%',
  flexShrink: 1,
  whiteSpace: 'normal',
  textAlign: 'left',
  lineHeight: 1.3,
  padding: '3px 9px',
  overflowWrap: 'anywhere'
}

export const hintAria = h => h.replace('⌥', 'Alt+').replace('⌘⇧', 'Meta+Shift+').replace('Ctrl+', 'Control+').replace('⏎', 'Enter')

// ── Social Card Thread View ─────────────────────────────────────────────────

const C = {
  muted: 'var(--ui-text-tertiary, var(--muted-foreground))',
  border: 'var(--border)',
  accent: 'var(--accent)',
  target: '#f0b429'
}
const SC = {
  card: { maxWidth: 680, margin: '4px 0 8px', fontSize: '0.875rem', lineHeight: 1.45, userSelect: 'text', WebkitUserSelect: 'text' },
  head: { display: 'flex', gap: 6, alignItems: 'baseline', fontSize: '0.75rem', color: C.muted, marginBottom: 8 },
  kind: { color: 'var(--foreground)', fontWeight: 600 },
  summary: { margin: '0 0 10px' },
  label: { fontSize: '0.6875rem', textTransform: 'uppercase', letterSpacing: '0.07em', color: C.muted, marginRight: 8 },
  chat: { display: 'flex', flexDirection: 'column', gap: 8, padding: 12, border: `1px solid ${C.border}`, borderRadius: 12 },
  fold: { alignSelf: 'center', font: 'inherit', fontSize: '0.75rem', color: C.muted, background: 'none', border: `1px dashed ${C.border}`, borderRadius: 12, padding: '2px 12px', cursor: 'pointer' },
  row: me => ({ display: 'flex', gap: 8, maxWidth: '84%', alignSelf: me ? 'flex-end' : 'flex-start' }),
  av: me => ({ flex: 'none', width: 24, height: 24, borderRadius: '50%', display: 'grid', placeItems: 'center', fontSize: '0.6875rem', fontWeight: 700, background: me ? C.accent : 'color-mix(in srgb, var(--foreground) 14%, transparent)', color: me ? 'var(--accent-foreground, white)' : 'var(--foreground)' }),
  bubble: (me, target, draft) => ({
    padding: '6px 11px',
    borderRadius: me ? '14px 14px 4px 14px' : '14px 14px 14px 4px',
    border: draft ? `1px dashed ${C.accent}` : `1px solid ${target ? C.target : me ? 'color-mix(in srgb, var(--accent) 45%, transparent)' : C.border}`,
    boxShadow: target ? `inset 0 0 0 1px ${C.target}` : undefined,
    background: draft ? 'transparent' : me ? 'color-mix(in srgb, var(--accent) 16%, transparent)' : 'color-mix(in srgb, var(--foreground) 5%, transparent)',
    whiteSpace: 'pre-wrap',
    overflowWrap: 'anywhere'
  }),
  bh: { display: 'flex', gap: 8, alignItems: 'center', fontSize: '0.6875rem', color: C.muted, marginBottom: 2 },
  link: { marginLeft: 'auto', color: C.muted, textDecoration: 'none' },
  sec: { margin: '14px 0 6px', fontSize: '0.6875rem', letterSpacing: '0.07em', textTransform: 'uppercase', color: C.muted },
  opt: on => ({ display: 'flex', width: '100%', gap: 10, alignItems: 'flex-start', textAlign: 'left', font: 'inherit', color: 'inherit', border: `1px solid ${on ? C.accent : C.border}`, background: on ? 'color-mix(in srgb, var(--accent) 8%, transparent)' : 'transparent', borderRadius: 10, padding: '8px 12px', cursor: 'pointer', marginBottom: 6, userSelect: 'text', WebkitUserSelect: 'text' }),
  num: on => ({ flex: 'none', width: 20, height: 20, borderRadius: '50%', display: 'grid', placeItems: 'center', fontSize: '0.6875rem', border: `1px solid ${on ? C.accent : C.muted}`, background: on ? C.accent : 'transparent', color: on ? 'var(--accent-foreground, white)' : C.muted }),
  angle: on => ({ display: 'block', fontSize: '0.75rem', fontWeight: 600, color: on ? C.accent : C.muted }),
  count: { flex: 'none', fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
  why: { marginTop: 12, borderTop: `1px solid ${C.border}`, paddingTop: 8, fontSize: '0.75rem', color: C.muted }
}

const initial = a => (str(a).replace(/^@/, '')[0] || '?').toUpperCase()
const shortHandle = a => str(a).replace(/\.bsky\.social$/, '')

function Turn({ turn, draft, count }) {
  const me = turn.self || draft
  const who = draft ? 'You · draft, not posted' : me ? 'You' : shortHandle(turn.author)
  return jsxs('div', {
    'data-slot': draft ? 'social-draft' : 'social-turn',
    'data-target': turn.target ? 'true' : undefined,
    style: SC.row(me),
    children: [
      me ? null : jsx('span', { style: SC.av(false), 'aria-hidden': true, children: initial(turn.author) }),
      jsxs('div', {
        style: SC.bubble(me, turn.target, draft),
        children: [
          jsxs('div', {
            style: SC.bh,
            children: [
              jsx('span', { children: who }),
              turn.target ? jsx('span', { style: { color: C.target }, children: 'replying to this' }) : null,
              turn.url ? jsx('a', { href: turn.url, target: '_blank', rel: 'noopener noreferrer', style: SC.link, title: 'Open post', children: '↗' }) : null,
              count ? jsx('span', { 'data-slot': 'social-count', style: { ...SC.link, fontVariantNumeric: 'tabular-nums' }, children: count }) : null
            ]
          }),
          jsx('div', { 'data-slot': 'social-text', children: turn.text })
        ]
      })
    ]
  })
}

export function SocialCardView({ item, selected, onSelect, maxChars }) {
  const [unfold, setUnfold] = useState(false)
  const turns = parseThread(item) || []
  const f = item.fields || {}
  const { folded, shown } = foldTurns(turns)
  const opts = socialOptions(item)
  const sel = selectedOption(item, selected)
  const specs = item.field_specs || {}
  const maxFor = n => maxChars || (specs[`option_${n}`] && specs[`option_${n}`].max) || (specs.text && specs.text.max) || 0
  const sources = parseSources(f.sources)
  const target = turns.find(t => t.target) || turns[turns.length - 1]
  const children = [
    jsxs('div', {
      style: SC.head,
      children: [
        jsx('span', { style: SC.kind, children: kindLabel(item) }),
        target && !target.self ? jsx('span', { children: `· ${shortHandle(target.author)}` }) : null,
        jsx('span', { style: { marginLeft: 'auto' }, children: ago(item.created_at) })
      ]
    }),
    f.summary ? jsxs('p', { 'data-slot': 'social-summary', style: SC.summary, children: [jsx('span', { style: SC.label, children: 'Thread' }), f.summary] }) : null,
    jsxs('div', {
      style: SC.chat,
      children: [
        folded.length
          ? jsx('button', { type: 'button', 'data-slot': 'social-fold', style: SC.fold, onClick: () => setUnfold(!unfold), children: unfold ? 'Hide earlier posts' : `Show ${folded.length} earlier post${folded.length === 1 ? '' : 's'}` })
          : null,
        ...(unfold ? folded : []).map((t, i) => jsx(Turn, { turn: t }, `f${i}`)),
        ...shown.map((t, i) => jsx(Turn, { turn: t }, `s${i}`)),
        sel ? jsx(Turn, { turn: { self: true, text: sel.text }, draft: true, count: opts.length === 1 ? counterText(sel.text, maxFor(sel.n)) : '' }, 'draft') : null
      ]
    }),
    opts.length > 1
      ? jsxs('div', {
          'data-slot': 'social-options',
          children: [
            jsx('div', { style: SC.sec, children: 'Pick a reply' }),
            ...opts.map(o => {
              const on = sel && sel.n === o.n
              return jsxs('button', {
                type: 'button',
                'data-slot': 'social-option',
                'data-option': String(o.n),
                'aria-pressed': on ? 'true' : 'false',
                style: SC.opt(on),
                onClick: e => {
                  if (hasSelectionWithin(e)) return
                  onSelect && onSelect(o.n)
                },
                children: [
                  jsx('span', { style: SC.num(on), children: String(o.n) }),
                  jsxs('span', { style: { flex: 1 }, children: [o.angle ? jsx('span', { style: SC.angle(on), children: o.angle }) : null, jsx('span', { children: o.text })] }),
                  jsx('span', { style: SC.count, children: counterText(o.text, maxFor(o.n)) })
                ]
              }, o.n)
            })
          ]
        })
      : null,
    f.grounding || sources.length
      ? jsxs('details', {
          'data-slot': 'social-why',
          style: SC.why,
          children: [
            jsx('summary', { style: { cursor: 'pointer', color: 'var(--foreground)' }, children: 'Why this reply' }),
            f.grounding ? jsx('p', { style: { margin: '6px 0 0', whiteSpace: 'pre-wrap' }, children: f.grounding }) : null,
            sources.length
              ? jsx('p', {
                  style: { margin: '6px 0 0' },
                  children: sources.map((x, i) =>
                    x.url
                      ? jsx('a', { href: x.url, target: '_blank', rel: 'noopener noreferrer', style: { color: C.accent, marginRight: 12 }, children: x.label }, i)
                      : jsx('span', { style: { marginRight: 12 }, children: x.label }, i)
                  )
                })
              : null
          ]
        })
      : null
  ]
  return jsx('div', {
    'data-slot': 'social-card',
    'data-selectable-text': 'true',
    tabIndex: -1,
    onKeyDown: onScopedSelectAllKeyDown,
    style: { ...SC.card, outline: 'none' },
    children
  })
}

/** Read-only fallback for historical transcripts stored with `::social-card{session="..."}`. */
export function LegacySocialCard({ ctx, attrs, sessionId }) {
  const sid = str(sessionId || attrs?.session).trim()
  const [item, setItem] = useState(null)
  useEffect(() => {
    if (!sid) return
    let cancelled = false
    ;(async () => {
      const routed = routedGateway()
      for (const gw of gatewayIds()) {
        try {
          const r = await ctx.rest(`/items/${encodeURIComponent(sid)}`, gw === routed ? { timeoutMs: 8000 } : { connectionId: gw, timeoutMs: 8000 })
          if (r && r.session_id) {
            if (!cancelled) setItem(r)
            return
          }
        } catch {}
      }
      if (!cancelled) setItem({ missing: true })
    })()
    return () => { cancelled = true }
  }, [sid])
  if (!item || item.missing || !parseThread(item)) {
    return jsx('div', {
      'data-slot': 'social-card-missing',
      style: { fontSize: '0.75rem', color: C.muted },
      children: item?.missing ? 'Card details unavailable.' : sid ? 'Loading card…' : 'Card details unavailable.'
    })
  }
  return jsx(SocialCardView, { item, selected: {} })
}

// ── Full-Page Unified Attention Inbox (`/attention`) ────────────────────────

const CAT_ACCENT = {
  tweets: '#0ea5e9',
  decisions: '#8b5cf6',
  handson: '#f59e0b',
  proposals: '#10b981'
}

const AI_STYLES = {
  page: {
    display: 'flex',
    flexDirection: 'column',
    height: '100%',
    minHeight: 0,
    width: '100%',
    color: 'var(--foreground)',
    background: 'var(--background, transparent)',
    fontSize: '0.8125rem',
    lineHeight: 1.45,
    outline: 'none'
  },
  topBar: {
    display: 'flex',
    flexWrap: 'wrap',
    alignItems: 'center',
    gap: 8,
    padding: '8px 16px',
    borderBottom: `1px solid ${C.border}`
  },
  filterBar: {
    display: 'inline-flex',
    flexWrap: 'wrap',
    alignItems: 'center',
    gap: 5
  },
  pillBtn: active => ({
    display: 'inline-flex',
    alignItems: 'center',
    gap: 5,
    height: 24,
    padding: '0 9px',
    borderRadius: 999,
    fontSize: '0.75rem',
    fontWeight: active ? 600 : 500,
    cursor: 'pointer',
    border: `1px solid ${active ? C.accent : C.border}`,
    background: active ? 'color-mix(in srgb, var(--accent) 14%, transparent)' : 'transparent',
    color: active ? 'var(--foreground)' : C.muted
  }),
  splitWrap: {
    display: 'grid',
    gridTemplateColumns: 'clamp(230px, 32%, 340px) minmax(0, 1fr)',
    flex: 1,
    minHeight: 0,
    overflow: 'hidden'
  },
  queueCol: {
    borderRight: `1px solid ${C.border}`,
    overflowY: 'auto',
    minHeight: 0,
    display: 'flex',
    flexDirection: 'column'
  },
  stageCol: {
    overflowY: 'auto',
    minHeight: 0,
    padding: '20px 24px'
  },
  card: {
    width: '100%',
    maxWidth: 780,
    border: `1px solid ${C.border}`,
    borderRadius: 12,
    padding: '16px 18px',
    background: 'color-mix(in srgb, var(--foreground) 2%, transparent)',
    display: 'flex',
    flexDirection: 'column',
    gap: 12,
    overflowWrap: 'anywhere',
    userSelect: 'text',
    WebkitUserSelect: 'text'
  },
  recommended: {
    padding: '10px 12px',
    borderRadius: 10,
    border: `1px solid color-mix(in srgb, var(--accent) 55%, ${C.border})`,
    background: 'color-mix(in srgb, var(--accent) 9%, transparent)',
    display: 'flex',
    flexDirection: 'column',
    gap: 4
  },
  brief: {
    display: 'grid',
    gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))',
    gap: 12,
    padding: 0
  },
  briefCol: {
    minWidth: 0,
    overflowWrap: 'anywhere'
  },
  briefLabel: {
    fontSize: '0.6875rem',
    fontWeight: 600,
    textTransform: 'uppercase',
    letterSpacing: '0.06em',
    color: C.muted,
    marginBottom: 3
  }
}

function parseTweetPreviewPosts(entry) {
  const raw = entry.raw || {}
  const f = raw.fields || {}
  if (str(raw.type) === 'x-post-thread' || f.posts || f.thread_posts) {
    const src = str(f.posts || f.thread_posts || f.text || '')
    try {
      const parsed = JSON.parse(src)
      if (Array.isArray(parsed) && parsed.length) return parsed.map(x => str(typeof x === 'object' ? x.text : x)).filter(Boolean)
    } catch {}
    const split = src.split(/\n{2,}|\n---\n/).map(s => s.trim()).filter(Boolean)
    if (split.length > 1) return split
  }
  const single = str(f.text || f.option_1 || entry.latestAssistantText || raw.body || '').trim()
  return single ? [single] : []
}

export function isWeeklyDraftsItem(item) {
  if (!item || typeof item !== 'object') return false
  const t = str(item.type).trim().toLowerCase()
  if (t === 'x-weekly-drafts') return true
  const f = item.fields || {}
  return Boolean(f.drafts)
}

function splitThreadParts(text) {
  const lines = str(text).replace(/\r\n/g, '\n').split('\n')
  const parts = []
  let cur = null
  for (const line of lines) {
    const m = line.match(/^\s*(\d+\/(?:\d+)?)\s+(.*)$/)
    if (m) {
      if (cur !== null) parts.push(cur.trim())
      cur = `${m[1]} ${m[2]}`
    } else if (cur !== null) {
      cur += (line ? `\n${line}` : '\n')
    }
  }
  if (cur !== null) parts.push(cur.trim())
  return parts.length >= 2 ? parts : []
}

export function parseWeeklyDrafts(entry, peekMessages = []) {
  const raw = entry?.raw || {}
  const f = raw.fields || {}

  // 1. Structured JSON `fields.drafts` (future cards)
  if (f.drafts) {
    let parsed = null
    if (Array.isArray(f.drafts)) parsed = f.drafts
    else {
      try {
        const j = JSON.parse(str(f.drafts))
        if (Array.isArray(j)) parsed = j
      } catch {}
    }
    if (parsed && parsed.length) {
      const drafts = parsed
        .map((d, idx) => {
          if (!d || typeof d !== 'object') return null
          const id = str(d.id || `#${idx + 1}`).trim()
          const text = str(d.text || '').trim()
          if (!text) return null
          const metaParts = [str(d.slot).trim(), str(d.topic).trim()].filter(Boolean)
          const meta = str(d.meta || d.header || metaParts.join(' · ')).trim()
          const parts = splitThreadParts(text)
          const isThread = Boolean(d.isThread || d.thread || /\bthread\b/i.test(meta) || parts.length >= 2)
          const hasWarning = Boolean(d.warn || d.hasWarning || meta.includes('⚠') || text.includes('⚠'))
          return { index: idx + 1, id, meta, text, isThread, parts, hasWarning }
        })
        .filter(Boolean)
      if (drafts.length) return { intro: str(f.intro || '').trim(), notes: str(f.notes || '').trim(), drafts }
    }
  }

  // 2. Numbered markdown body (existing & text-based x-weekly-drafts cards)
  const msgs = Array.isArray(peekMessages) && peekMessages.length ? peekMessages : (entry?.peekMessages || [])
  let fromPeek = ''
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i]
    if (m && str(m.role).toLowerCase() === 'assistant' && str(m.content || m.text).trim()) {
      fromPeek = str(m.content || m.text).trim()
      break
    }
  }
  const source = str(raw.body || fromPeek || entry?.latestAssistantText || '').replace(/\r\n/g, '\n').trim()
  if (!source) return { intro: '', notes: '', drafts: [] }

  // Strip trailing card actions footer `_X weekly drafts from ..._`
  const cleaned = source
    .replace(/\n+_[^\n]*Actions:\s*\*\*[\s\S]*$/i, '')
    .replace(/^\*\*[^*\n]+\*\*\s*\n+/, '')
    .trim()

  const lines = cleaned.split('\n')
  const introLines = []
  const notesLines = []
  const rawItems = []
  let cur = null
  let inNotes = false

  let prevBlank = true
  let structuredHeaders = false

  for (const line of lines) {
    if (/^Notes:\s*/i.test(line)) {
      inNotes = true
      notesLines.push(line)
      continue
    }
    if (inNotes) {
      notesLines.push(line)
      continue
    }
    const itemMatch = line.match(/^(\d+)\.\s+(.+?)\s*$/)
    if (itemMatch) {
      const hdrCandidate = itemMatch[2].replace(/\*\*/g, '').trim()
      const looksLikeQueueHeader = /^[A-Za-z]{1,6}-[A-Za-z0-9]+\b/.test(hdrCandidate) || hdrCandidate.includes('·')
      const isNewDraft = !cur || prevBlank || (structuredHeaders ? looksLikeQueueHeader : false)
      if (isNewDraft) {
        if (!cur && looksLikeQueueHeader) structuredHeaders = true
        if (cur) rawItems.push(cur)
        cur = { index: Number(itemMatch[1]), header: hdrCandidate, bodyLines: [] }
        prevBlank = false
        continue
      }
    }
    if (cur) cur.bodyLines.push(line)
    else introLines.push(line)
    prevBlank = !line.trim()
  }
  if (cur) rawItems.push(cur)

  const drafts = rawItems
    .map(it => {
      const hdr = it.header
      const idMatch = hdr.match(/^([A-Za-z]{1,6}-?[A-Za-z0-9]+)\s*(?:[·—–:-]\s*(.*))?$/)
      const id = idMatch ? idMatch[1].trim() : `#${it.index}`
      const meta = idMatch ? str(idMatch[2] || '').trim() : hdr
      const text = it.bodyLines.join('\n').trim()
      const parts = splitThreadParts(text)
      const isThread = /\bthread\b/i.test(hdr) || parts.length >= 2
      const hasWarning = hdr.includes('⚠') || text.includes('⚠')
      return { index: it.index, id, meta, text, isThread, parts, hasWarning }
    })
    .filter(d => d.text || d.meta)

  return {
    intro: introLines.join('\n').trim(),
    notes: notesLines.join('\n').trim(),
    drafts
  }
}

export function buildWeeklyDecisionsInput(drafts, decisions, week) {
  const approveIds = []
  const killIds = []
  const changeItems = []
  const undecidedIds = []

  for (const d of drafts) {
    const dec = decisions?.[d.id]
    if (dec?.choice === 'yes') approveIds.push(d.id)
    else if (dec?.choice === 'no') killIds.push(d.id)
    else if (dec?.choice === 'change') changeItems.push({ id: d.id, note: str(dec.note).trim() })
    else undecidedIds.push(d.id)
  }

  const lines = []
  if (approveIds.length) lines.push(`APPROVE (mark [x]): ${approveIds.join(', ')}`)
  if (killIds.length) lines.push(`KILL (mark [-]): ${killIds.join(', ')}`)
  if (changeItems.length) {
    lines.push('CHANGE (revise text, keep [ ]):')
    for (const c of changeItems) lines.push(`- ${c.id}: ${c.note}`)
  }
  if (undecidedIds.length) lines.push(`UNDECIDED (leave [ ] untouched): ${undecidedIds.join(', ')}`)

  const wk = str(week || '').trim()
  const keyLabel = wk ? `x-weekly-drafts:${wk}` : 'this weekly drafts card'
  if (changeItems.length === 0 && undecidedIds.length === 0) {
    lines.push(`All drafts are now decided — update QUEUE.md and do NOT re-post ${keyLabel}.`)
  } else {
    lines.push(`Re-post ${keyLabel} with only the remaining [ ] or revised drafts.`)
  }
  return lines.join('\n')
}

export function resolveWeeklyBatchSubmit(entry, drafts, decisions) {
  const actions = Array.isArray(entry?.raw?.actions) ? entry.raw.actions : []
  let yes = 0
  let no = 0
  let change = 0
  let undecided = 0
  let anyWarningApproved = false
  const missingChangeNotes = []

  for (const d of drafts) {
    const dec = decisions?.[d.id]
    if (dec?.choice === 'yes') {
      yes++
      if (d.hasWarning) anyWarningApproved = true
    } else if (dec?.choice === 'no') {
      no++
    } else if (dec?.choice === 'change') {
      change++
      if (!str(dec.note).trim()) missingChangeNotes.push(d.id)
    } else {
      undecided++
    }
  }

  const counts = { yes, no, change, undecided, total: drafts.length }
  const decidedCount = yes + no + change
  if (decidedCount === 0) {
    return { action: null, input: null, label: 'Select Yes / No / Change above', counts, missingChangeNotes }
  }

  const approveAllAct = actions.find(a => a && a.id === 'approve_all')
  const skipAllAct = actions.find(a => a && a.id === 'skip_all')
  const applyAct = actions.find(a => a && a.id === 'apply_decisions')
  const editAct = actions.find(a => a && a.id === 'edit')

  // Fast path: every draft is non-⚠ and marked Yes -> use approve_all task
  if (yes === drafts.length && no === 0 && change === 0 && !anyWarningApproved && approveAllAct) {
    return { action: approveAllAct, input: null, label: `Approve All (${yes})`, counts, missingChangeNotes }
  }
  // Fast path: every draft is marked No -> use skip_all task
  if (no === drafts.length && yes === 0 && change === 0 && skipAllAct) {
    return { action: skipAllAct, input: null, label: `Skip All (${no})`, counts, missingChangeNotes }
  }

  const targetAction = applyAct || editAct || null
  const week = str(entry?.raw?.fields?.week || '')
  const input = buildWeeklyDecisionsInput(drafts, decisions, week)

  const summaryParts = []
  if (yes) summaryParts.push(`${yes} Yes`)
  if (no) summaryParts.push(`${no} No`)
  if (change) summaryParts.push(`${change} Change`)
  const label = `Apply Decisions (${summaryParts.join(', ')})`

  return { action: targetAction, input, label, counts, missingChangeNotes }
}

const WEEKLY_CHOICES = [
  { id: 'yes', label: '✓ Yes', short: 'Yes', color: '#22c55e', tint: 5 },
  { id: 'no', label: '✕ No', short: 'No', color: '#ef4444', tint: 4 },
  { id: 'change', label: '✎ Change', short: 'Change', color: '#f59e0b', tint: 5 }
]
const WEEKLY_CHOICE_MAP = Object.fromEntries(WEEKLY_CHOICES.map(c => [c.id, c]))

function WeeklyDraftsBatchView({ store, entry, peekMessages, isPeekLoading, disabled, primary, secondaryActions }) {
  const [decisions, setDecisions] = useState({})
  const [autoPeekedUid, setAutoPeekedUid] = useState('')

  useEffect(() => {
    setDecisions({})
  }, [entry.uid, entry.updated_at])

  const { intro, notes, drafts } = parseWeeklyDrafts(entry, peekMessages)

  useEffect(() => {
    if (drafts.length === 0 && !isPeekLoading && autoPeekedUid !== entry.uid) {
      setAutoPeekedUid(entry.uid)
      void store.fetchPeek(entry)
    }
  }, [entry.uid, drafts.length, isPeekLoading, autoPeekedUid])

  const setChoice = (draftId, choice) => {
    setDecisions(prev => {
      const cur = prev[draftId]
      if (cur && cur.choice === choice) {
        const next = { ...prev }
        delete next[draftId]
        return next
      }
      return { ...prev, [draftId]: { choice, note: cur?.note || '' } }
    })
  }

  const setChangeNote = (draftId, note) =>
    setDecisions(prev => ({ ...prev, [draftId]: { choice: 'change', note } }))

  const markAll = choice => {
    const next = {}
    for (const d of drafts) {
      if (choice === 'yes' && d.hasWarning) continue
      next[d.id] = { choice, note: '' }
    }
    setDecisions(next)
  }

  const plan = resolveWeeklyBatchSubmit(entry, drafts, decisions)
  const { counts, missingChangeNotes } = plan
  const decidedCount = counts.yes + counts.no + counts.change
  const hasSelection = decidedCount > 0
  const canSubmitSelection = !disabled && !!plan.action && hasSelection && missingChangeNotes.length === 0

  const renderUnifiedBar = () =>
    jsxs('div', {
      'data-slot': 'weekly-submit-bar',
      style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8, paddingTop: 4 },
      children: [
        hasSelection
          ? jsx('button', {
              type: 'button',
              className: BTN,
              'data-action': 'weekly-submit',
              style: canSubmitSelection ? ACCENT : undefined,
              disabled: !canSubmitSelection,
              onClick: () => {
                if (canSubmitSelection && plan.action) void store.act(entry.raw, plan.action, plan.input)
              },
              children: plan.label
            })
          : primary
            ? jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'publish-primary',
                style: ACCENT,
                disabled,
                onClick: () => store.runAttentionAction(entry, primary),
                children: `${primary.label} (⏎)`
              })
            : null,
        ...(secondaryActions || []).map(actItem =>
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': `tweet-${actItem.id}`,
            disabled,
            onClick: () => store.runAttentionAction(entry, actItem),
            children: actItem.label
          }, actItem.id)
        ),
        jsx('button', {
          type: 'button',
          className: BTN,
          'data-action': 'junk-item',
          disabled,
          onClick: () => void store.act(entry.raw, JUNK),
          children: 'Junk (Mute Poster)'
        }),
        jsx('button', {
          type: 'button',
          className: BTN,
          'data-action': 'archive-item',
          disabled,
          onClick: () => void store.act(entry.raw, ARCHIVE),
          children: 'Archive (⌘⇧A)'
        }),
        missingChangeNotes.length > 0
          ? jsx('span', {
              'data-slot': 'weekly-change-warning',
              style: { fontSize: '0.75rem', color: '#f59e0b' },
              children: `Add a change note for ${missingChangeNotes.join(', ')} to submit.`
            })
          : null
      ]
    })

  if (drafts.length === 0) {
    return jsxs('div', {
      'data-slot': 'weekly-drafts-batch',
      style: { display: 'flex', flexDirection: 'column', gap: 10 },
      children: [
        jsx('div', {
          'data-slot': 'weekly-drafts-empty',
          style: { padding: '12px 14px', borderRadius: 10, border: `1px solid ${C.border}`, fontSize: '0.8125rem', color: C.muted },
          children: isPeekLoading
            ? 'Loading weekly drafts…'
            : 'No individual drafts found in this card yet. Click the origin link above or ask Hermes below to inspect.'
        }),
        renderUnifiedBar()
      ]
    })
  }

  return jsxs('div', {
    'data-slot': 'weekly-drafts-batch',
    style: { display: 'flex', flexDirection: 'column', gap: 10 },
    children: [
      intro ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: intro }) : null,
      jsxs('div', {
        'data-slot': 'weekly-drafts-toolbar',
        style: {
          display: 'flex',
          flexWrap: 'wrap',
          alignItems: 'center',
          gap: 8,
          padding: '8px 12px',
          borderRadius: 10,
          border: `1px solid ${C.border}`,
          background: 'color-mix(in srgb, var(--foreground) 3%, transparent)',
          fontSize: '0.75rem'
        },
        children: [
          jsx('span', { style: { fontWeight: 600 }, children: `${counts.total} drafts` }),
          ...WEEKLY_CHOICES.map(c =>
            counts[c.id] ? jsx('span', { style: { color: c.color, fontWeight: 600 }, children: `· ${counts[c.id]} ${c.short}` }, c.id) : null
          ),
          counts.undecided ? jsx('span', { style: { color: C.muted }, children: `· ${counts.undecided} undecided` }) : null,
          jsxs('div', {
            style: { marginLeft: 'auto', display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
            children: [
              jsx('button', { type: 'button', className: BTN, 'data-action': 'weekly-all-yes', disabled, onClick: () => markAll('yes'), children: 'All Yes' }),
              jsx('button', { type: 'button', className: BTN, 'data-action': 'weekly-all-no', disabled, onClick: () => markAll('no'), children: 'All No' }),
              hasSelection
                ? jsx('button', { type: 'button', className: BTN, 'data-action': 'weekly-clear', disabled, onClick: () => setDecisions({}), children: 'Clear' })
                : null
            ]
          })
        ]
      }),
      jsxs('div', {
        'data-slot': 'weekly-drafts-list',
        style: { display: 'flex', flexDirection: 'column', gap: 8 },
        children: drafts.map(d => {
          const dec = decisions[d.id] || null
          const choice = dec?.choice || null
          const meta = WEEKLY_CHOICE_MAP[choice] || null
          const border = meta ? meta.color : C.border
          return jsxs('div', {
            'data-slot': 'weekly-draft-row',
            'data-draft-id': d.id,
            'data-choice': choice || 'undecided',
            style: {
              display: 'flex',
              flexDirection: 'column',
              gap: 6,
              padding: '10px 12px',
              borderRadius: 10,
              border: `1px solid ${border}`,
              borderLeft: `3px solid ${border}`,
              background: meta ? `color-mix(in srgb, ${meta.color} ${meta.tint}%, transparent)` : 'transparent',
              opacity: choice === 'no' ? 0.72 : 1
            },
            children: [
              jsxs('div', {
                style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
                children: [
                  jsx('span', {
                    style: {
                      fontFamily: 'monospace',
                      fontWeight: 700,
                      fontSize: '0.75rem',
                      padding: '1px 6px',
                      borderRadius: 5,
                      background: 'color-mix(in srgb, var(--foreground) 8%, transparent)'
                    },
                    children: d.id
                  }),
                  d.meta ? jsx('span', { style: { fontSize: '0.75rem', color: C.muted }, children: d.meta }) : null,
                  d.isThread
                    ? jsx('span', {
                        style: { fontSize: '0.65rem', fontWeight: 600, padding: '1px 5px', borderRadius: 4, border: `1px solid ${C.border}`, color: C.muted },
                        children: `${d.parts.length || 'Multi'}-part thread`
                      })
                    : jsx('span', {
                        style: { fontSize: '0.6875rem', color: charCount(d.text) > 280 ? '#ef4444' : C.muted, fontVariantNumeric: 'tabular-nums' },
                        children: counterText(d.text, 280)
                      }),
                  d.hasWarning
                    ? jsx('span', { style: { fontSize: '0.6875rem', fontWeight: 700, color: '#f59e0b' }, children: '⚠ review carefully' })
                    : null,
                  jsxs('div', {
                    style: { marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 4 },
                    children: WEEKLY_CHOICES.map(c => {
                      const active = choice === c.id
                      return jsx('button', {
                        type: 'button',
                        'data-action': `draft-${c.id}`,
                        'aria-pressed': active ? 'true' : 'false',
                        style: {
                          padding: '3px 9px',
                          borderRadius: 6,
                          border: `1px solid ${active ? c.color : C.border}`,
                          background: active ? `color-mix(in srgb, ${c.color} 16%, transparent)` : 'transparent',
                          color: active ? c.color : C.muted,
                          fontSize: '0.72rem',
                          fontWeight: active ? 700 : 500,
                          cursor: 'pointer'
                        },
                        disabled,
                        onClick: () => setChoice(d.id, c.id),
                        children: c.label
                      }, c.id)
                    })
                  })
                ]
              }),
              d.parts && d.parts.length >= 2
                ? jsxs('div', {
                    style: { display: 'flex', flexDirection: 'column', gap: 6, fontSize: '0.8125rem', lineHeight: 1.45 },
                    children: d.parts.map((part, pIdx) =>
                      jsxs('div', {
                        style: {
                          whiteSpace: 'pre-wrap',
                          paddingBottom: pIdx < d.parts.length - 1 ? 6 : 0,
                          borderBottom: pIdx < d.parts.length - 1 ? `1px dashed ${C.border}` : 0
                        },
                        children: [
                          jsx('div', { children: part }),
                          jsx('div', {
                            style: { fontSize: '0.6875rem', color: charCount(part) > 280 ? '#ef4444' : C.muted, marginTop: 2, fontVariantNumeric: 'tabular-nums' },
                            children: counterText(part, 280)
                          })
                        ]
                      }, pIdx)
                    )
                  })
                : jsx('div', { style: { whiteSpace: 'pre-wrap', fontSize: '0.8125rem', lineHeight: 1.45 }, children: d.text }),
              choice === 'change'
                ? jsx('input', {
                    type: 'text',
                    autoFocus: true,
                    'data-slot': 'weekly-change-input',
                    'data-draft-id': d.id,
                    value: str(dec?.note || ''),
                    placeholder: `What should change in ${d.id}? (e.g. shorter, drop second sentence, or paste new wording)`,
                    className: 'h-7 w-full rounded-md border border-(--border) bg-transparent px-2 text-[0.8125rem] outline-none focus:border-(--accent)',
                    onChange: e => setChangeNote(d.id, e.target.value)
                  })
                : null
            ]
          }, d.id)
        })
      }),
      notes ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted, whiteSpace: 'pre-wrap' }, children: notes }) : null,
      renderUnifiedBar()
    ]
  })
}

export function AttentionQueueRow({ entry, active, discussStatus = null, onSelect }) {
  const color = CAT_ACCENT[entry.category] || C.accent
  return jsxs('button', {
    type: 'button',
    'data-slot': 'attention-queue-row',
    'data-uid': entry.uid,
    'aria-selected': active ? 'true' : 'false',
    onClick: onSelect,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 4,
      width: '100%',
      textAlign: 'left',
      padding: '11px 14px',
      border: 0,
      borderBottom: `1px solid ${C.border}`,
      borderLeft: `3px solid ${active ? color : 'transparent'}`,
      background: active ? 'color-mix(in srgb, var(--accent) 10%, transparent)' : 'transparent',
      color: 'inherit',
      cursor: 'pointer'
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.6875rem', color: C.muted },
        children: [
          jsx('span', {
            style: { color: entry.resolvedByAgent ? '#22c55e' : color, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.04em' },
            children: entry.resolvedByAgent ? `${entry.archetypeLabel} · Resolved` : entry.archetypeLabel
          }),
          discussStatus
            ? jsx('span', {
                'data-slot': 'attention-queue-discuss-pill',
                style: {
                  color: discussStatus === 'running' ? C.accent : C.muted,
                  fontWeight: discussStatus === 'running' ? 600 : 500,
                  fontSize: '0.65rem'
                },
                children: discussStatus === 'running' ? '· Thinking…' : '· Discussed'
              })
            : null,
          jsx('span', { style: { marginLeft: 'auto', fontVariantNumeric: 'tabular-nums' }, children: ago(entry.updated_at || entry.created_at) })
        ]
      }),
      jsx('div', {
        style: { fontWeight: entry.unread || entry.kind === 'ask' ? 600 : 500, fontSize: '0.8125rem', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
        children: entry.title
      }),
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.6875rem', color: C.muted },
        children: [
          jsx('span', { style: { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: 1 }, children: entry.origin }),
          jsx('span', {
            style: {
              padding: '1px 6px',
              borderRadius: 999,
              border: `1px solid ${C.border}`,
              fontSize: '0.65rem',
              whiteSpace: 'nowrap'
            },
            children: entry.impact
          })
        ]
      })
    ]
  })
}

function DiscussMarkdown({ content }) {
  const txt = str(content)
  const Md = sdk.Streamdown
  if (Md && (typeof Md === 'function' || typeof Md === 'object')) {
    return jsx('div', {
      'data-slot': 'attention-discuss-markdown',
      style: { fontSize: '0.8125rem', lineHeight: 1.5, overflowWrap: 'anywhere' },
      children: jsx(Md, { children: txt })
    })
  }
  return jsx('div', {
    'data-slot': 'attention-discuss-markdown',
    style: { whiteSpace: 'pre-wrap', fontSize: '0.8125rem', lineHeight: 1.5, overflowWrap: 'anywhere' },
    children: txt
  })
}

export function AttentionDiscussSection({ store, entry }) {
  const discussionsByGw = useValue(store.$discussionsByGw)
  const discussOpenMap = useValue(store.$discussOpen)
  const discussThreadsMap = useValue(store.$discussThreads)
  const discussDraftsMap = useValue(store.$discussDrafts)

  const tkey = entry ? discussTargetKey(entry) : ''
  const sk = entry ? discussScopeKey(entry) : ''
  const gw = entry ? str(entry.gateway || LOCAL) : LOCAL
  const thread = (sk && discussThreadsMap[sk]) || null
  const knownSid = entry ? str(thread?.sessionId || discussionsByGw?.[gw]?.[tkey] || '').trim() : ''
  const isOpen = entry ? (discussOpenMap[entry.uid] !== undefined ? Boolean(discussOpenMap[entry.uid]) : true) : false
  const draftValue = entry ? str(discussDraftsMap[entry.uid] || '') : ''
  const messages = Array.isArray(thread?.messages) ? thread.messages : []
  const running = Boolean(thread?.running)
  const reconnecting = Boolean(thread?.reconnecting)
  const streamingText = str(thread?.streamingText || '')
  const activeTool = str(thread?.activeTool || '').trim()
  const errorText = str(thread?.error || '').trim()

  useEffect(() => {
    if (!entry || !isOpen || !knownSid) return
    if (!thread || (!thread.loaded && !thread.loading)) {
      void store.fetchDiscuss(entry)
    }
  }, [entry?.uid, knownSid, isOpen])

  useEffect(() => {
    if (!entry || !isOpen) return
    const reg = host.registerHostedSession
    if (typeof reg !== 'function') return
    const storedSessionId = str(knownSid || '').trim() || null
    const runtimeId = str(thread?.runtimeId || '').trim() || null
    if (!storedSessionId && !runtimeId) return
    return reg({
      runtimeId,
      storedSessionId,
      profile: str(entry?.profile || '').trim() || 'default'
    })
  }, [entry?.uid, isOpen, knownSid, thread?.runtimeId, entry?.profile])

  if (!entry) return null

  const draftLines = draftValue.includes('\n') ? Math.min(5, draftValue.split('\n').length) : 1
  const hasThreadActivity =
    messages.length > 0 || running || Boolean(knownSid) || Boolean(thread?.loading) || Boolean(errorText)

  const composerRow = jsxs('div', {
    'data-slot': 'attention-discuss-composer',
    style: { display: 'flex', flexWrap: 'wrap', alignItems: 'flex-end', gap: 8 },
    children: [
      jsx('textarea', {
        rows: draftLines,
        'data-slot': 'attention-discuss-input',
        'data-uid': entry.uid,
        value: draftValue,
        placeholder:
          entry.category === 'tweets'
            ? 'Ask Hermes to revise this draft, check context, or post… (d / r)'
            : entry.category === 'proposals'
              ? 'Discuss this proposal, ask for changes, or tell Hermes what to run… (d / r)'
              : 'Ask about this decision, inspect PRs/logs, or tell Hermes what to decide… (d / r)',
        style: {
          flex: '1 1 200px',
          minWidth: 0,
          minHeight: 28,
          resize: 'vertical',
          borderRadius: 6,
          border: `1px solid ${C.border}`,
          background: 'transparent',
          padding: '4px 9px',
          fontSize: '0.8125rem',
          lineHeight: 1.38,
          color: 'var(--foreground)',
          fontFamily: 'inherit',
          outline: 'none'
        },
        onChange: e => store.setDiscussDraft(entry.uid, e.target.value),
        onKeyDown: e => {
          if (e.key === 'Escape') {
            e.preventDefault()
            e.currentTarget?.blur?.()
            const page = e.currentTarget?.closest?.('[data-slot="attention-inbox-page"]')
            page?.focus?.()
          } else if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
            e.preventDefault()
            if (str(draftValue).trim() && !running) {
              void store.sendDiscussMessage(entry)
            }
          }
        }
      }),
      jsxs('div', {
        style: { marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 6 },
        children: [
          running
            ? jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'stop-discuss',
                disabled: Boolean(thread?.interrupting),
                onClick: () => void store.stopDiscussTurn(entry),
                children: thread?.interrupting ? 'Stopping…' : 'Stop'
              })
            : null,
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'send-discuss',
            style: ACCENT,
            disabled: running || !str(draftValue).trim(),
            onClick: () => void store.sendDiscussMessage(entry),
            children: 'Send'
          })
        ]
      })
    ]
  })

  const isCompact = !hasThreadActivity && isOpen

  return jsxs('section', {
    'data-slot': 'attention-discuss',
    'data-uid': entry.uid,
    'data-compact': isCompact ? 'true' : undefined,
    'data-running': running ? 'true' : 'false',
    style: isCompact
      ? {
          paddingTop: 8,
          borderTop: `1px solid ${C.border}`,
          display: 'flex',
          flexDirection: 'column',
          gap: 6
        }
      : {
          marginTop: 2,
          padding: '10px 12px',
          borderRadius: 10,
          border: `1px solid ${running ? C.accent : C.border}`,
          background: 'color-mix(in srgb, var(--foreground) 3%, transparent)',
          display: 'flex',
          flexDirection: 'column',
          gap: 8
        },
    children: [
      isCompact
        ? null
        : jsxs('div', {
            'data-slot': 'attention-discuss-header',
            'data-ui-chrome': 'true',
            style: {
              display: 'flex',
              flexWrap: 'wrap',
              alignItems: 'center',
              gap: 8,
              fontSize: '0.75rem',
              color: C.muted,
              userSelect: 'none',
              WebkitUserSelect: 'none'
            },
            children: [
          jsx('strong', {
            style: { color: 'var(--foreground)', fontSize: '0.75rem', fontWeight: 650 },
            children: 'Discuss with Hermes'
          }),
          messages.length > 0
            ? jsx('span', {
                'data-slot': 'attention-discuss-count',
                style: {
                  padding: '1px 6px',
                  borderRadius: 999,
                  border: `1px solid ${C.border}`,
                  fontSize: '0.6875rem',
                  fontVariantNumeric: 'tabular-nums'
                },
                children: `${messages.length} msg${messages.length === 1 ? '' : 's'}`
              })
            : jsx('span', {
                style: { fontSize: '0.6875rem' },
                children:
                  entry.category === 'tweets'
                    ? '· Revise drafts in-place, check context, or tell Hermes what to post'
                    : entry.category === 'proposals'
                      ? '· Discuss this proposal, revise in-place, or tell Hermes what to run'
                      : '· Talk through trade-offs, inspect PRs/logs, or tell Hermes what to decide'
              }),
          running
            ? jsx('span', {
                'data-slot': 'attention-discuss-status',
                style: { color: C.accent, fontWeight: 600, fontSize: '0.6875rem' },
                children: reconnecting ? '· Reconnecting to gateway…' : activeTool ? `· Running ${activeTool}…` : '· Thinking…'
              })
            : null,
          jsxs('div', {
            style: { marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 6 },
            children: [
              knownSid
                ? jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'open-discuss-chat',
                    style: { padding: '2px 7px', fontSize: '0.6875rem' },
                    onClick: () => store.openDiscussSession(entry),
                    children: 'Open in Chat ↗'
                  })
                : null,
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'toggle-discuss',
                'aria-expanded': isOpen ? 'true' : 'false',
                'aria-keyshortcuts': 'd r',
                style: { padding: '2px 7px', fontSize: '0.6875rem' },
                onClick: () => store.toggleDiscuss(entry),
                children: isOpen ? 'Hide' : 'Discuss (d / r)'
              })
            ]
          })
        ]
      }),

      isOpen
        ? jsxs('div', {
            'data-slot': 'attention-discuss-body',
            style: { display: 'flex', flexDirection: 'column', gap: 8 },
            children: [
              thread?.loading && !messages.length
                ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: 'Loading discussion…' })
                : null,

              messages.length > 0 || running
                ? jsxs('div', {
                    'data-slot': 'attention-discuss-messages',
                    style: {
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 8,
                      maxHeight: 340,
                      overflowY: 'auto',
                      paddingRight: 2
                    },
                    children: [
                      ...messages.map((msg, idx) => {
                        const isUser = str(msg.role).toLowerCase() === 'user'
                        return jsxs('div', {
                          'data-slot': 'attention-discuss-message',
                          'data-role': isUser ? 'user' : 'assistant',
                          style: {
                            padding: '8px 10px',
                            borderRadius: 8,
                            border: `1px solid ${isUser ? 'color-mix(in srgb, var(--accent) 42%, var(--border))' : C.border}`,
                            background: isUser
                              ? 'color-mix(in srgb, var(--accent) 8%, transparent)'
                              : 'color-mix(in srgb, var(--foreground) 3%, transparent)',
                            display: 'flex',
                            flexDirection: 'column',
                            gap: 3
                          },
                          children: [
                            jsx('div', {
                              style: {
                                fontWeight: 650,
                                fontSize: '0.6875rem',
                                color: isUser ? C.accent : C.muted,
                                textTransform: 'uppercase',
                                letterSpacing: '0.03em'
                              },
                              children: isUser ? 'You' : 'Hermes'
                            }),
                            isUser
                              ? jsx('div', {
                                  style: { whiteSpace: 'pre-wrap', fontSize: '0.8125rem', lineHeight: 1.45, overflowWrap: 'anywhere' },
                                  children: str(msg.content)
                                })
                              : jsx(DiscussMarkdown, { content: msg.content })
                          ]
                        }, idx)
                      }),
                      running
                        ? jsxs('div', {
                            'data-slot': 'attention-discuss-stream',
                            style: {
                              padding: '8px 10px',
                              borderRadius: 8,
                              border: `1px dashed ${C.accent}`,
                              background: 'color-mix(in srgb, var(--foreground) 3%, transparent)',
                              display: 'flex',
                              flexDirection: 'column',
                              gap: 4
                            },
                            children: [
                              jsxs('div', {
                                style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.6875rem', fontWeight: 650, color: C.accent, textTransform: 'uppercase', letterSpacing: '0.03em' },
                                children: [
                                  jsx('span', { children: 'Hermes' }),
                                  jsx('span', {
                                    'data-slot': 'attention-discuss-tool-pill',
                                    style: { fontWeight: 500, textTransform: 'none', letterSpacing: 'normal', color: C.muted },
                                    children: activeTool ? `· running ${activeTool}…` : '· thinking…'
                                  })
                                ]
                              }),
                              streamingText
                                ? jsx(DiscussMarkdown, { content: streamingText })
                                : null
                            ]
                          })
                        : null
                    ]
                  })
                : null,

              errorText
                ? jsx('div', {
                    'data-slot': 'attention-discuss-error',
                    style: { padding: '6px 9px', borderRadius: 6, border: '1px solid #ef4444', color: '#ef4444', fontSize: '0.75rem' },
                    children: errorText
                  })
                : null,

              composerRow
            ]
          })
        : null
    ]
  })
}

export function AttentionCardDetail({ store, entry, isActive = true }) {
  const busy = useValue(store.$busy)
  const selected = useValue(store.$selected)
  const peekCacheMap = useValue(store.$peekCache)
  const peekLoadingMap = useValue(store.$peekLoading)
  const nuanceDraft = useValue(store.$nuanceDraft)
  const verifyingMap = useValue(store.$verifying)

  if (!entry) return null
  const disabled = Boolean(entry.resolvedByAgent) || busy === entry.uid || busy === entry.session_id
  const workingSid = str(entry.workerSessionId || entry.session_id).trim()
  const peekKey = store.peekKeyFor(entry)
  const peekMessages = peekCacheMap[peekKey] || entry.peekMessages || []
  const isPeekLoading = !!peekLoadingMap[peekKey]
  const draft = nuanceDraft && nuanceDraft.uid === entry.uid ? nuanceDraft : null
  const verifyState = verifyingMap[entry.uid] || null
  const badgeColor = CAT_ACCENT[entry.category] || C.accent
  const hasChoices = entry.kind === 'ask' && Array.isArray(entry.choices) && entry.choices.length > 0
  const showTopRecommended = entry.kind === 'inbox'
  const showIfSkipped = Boolean(entry.ifSkipped && !isBoilerplateIfSkipped(entry.ifSkipped))

  // Plain render helper: share editor chrome without introducing a remounting component.
  const renderEditDraft = ({ slot, rows, max, over, empty, action, label, submit }) => jsxs('div', {
    'data-slot': slot,
    style: { display: 'flex', flexDirection: 'column', gap: 6, padding: '10px 12px', borderRadius: 10, border: `1px solid ${C.accent}` },
    children: [
      jsx('textarea', {
        rows,
        autoFocus: true,
        'data-slot': 'attention-edit-textarea',
        value: str(draft.value),
        className: 'w-full resize-y rounded-md border border-(--border) bg-transparent px-2 py-1 text-[0.8125rem] outline-none focus:border-(--accent)',
        onChange: e => store.$nuanceDraft.set({ ...draft, value: e.target.value }),
        onKeyDown: e => {
          if (e.key === 'Escape') {
            e.preventDefault()
            store.$nuanceDraft.set(null)
          } else if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !over && !empty) {
            e.preventDefault()
            submit()
          }
        }
      }),
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 8 },
        children: [
          jsx('span', {
            'data-slot': 'attention-edit-count',
            style: { flex: 1, fontSize: '0.75rem', fontVariantNumeric: 'tabular-nums', color: over ? 'var(--destructive, #e5484d)' : C.muted },
            children: counterText(draft.value, max)
          }),
          jsx('button', {
            type: 'button', className: BTN,
            onClick: () => store.$nuanceDraft.set(null), children: 'Cancel'
          }),
          jsx('button', {
            type: 'button', className: BTN, 'data-action': action, style: ACCENT,
            disabled: disabled || !!over || empty,
            onClick: submit, children: label
          })
        ]
      })
    ]
  })

  // Build category-specific interactive body
  let interactiveBody = null
  if (entry.kind === 'ask') {
    const shortcutsActive = Boolean(isActive && !entry.resolvedByAgent)
    const choiceButtons = hasChoices
      ? jsxs('div', {
          'data-slot': 'attention-ask-choices',
          style: { display: 'flex', flexDirection: 'column', gap: 8 },
          children: [
            jsxs('div', {
              'data-slot': 'attention-ask-choices-header',
              'data-ui-chrome': 'true',
              style: {
                display: 'flex',
                flexWrap: 'wrap',
                alignItems: 'center',
                gap: 8,
                userSelect: 'none',
                WebkitUserSelect: 'none'
              },
              children: [
                jsx('span', {
                  style: { ...AI_STYLES.briefLabel, marginBottom: 0 },
                  children: entry.choices.length === 1 ? 'Option' : `Options (${entry.choices.length})`
                }),
                shortcutsActive
                  ? jsx('span', {
                      style: { marginLeft: 'auto', fontSize: '0.6875rem', color: C.muted },
                      children:
                        entry.category === 'handson'
                          ? (entry.choices.length >= 2
                              ? `${IS_MAC ? '⌥' : 'Alt+'}1–${Math.min(entry.choices.length, 9)} choose`
                              : `${IS_MAC ? '⌥' : 'Alt+'}1 choose`)
                          : entry.choices.length >= 2
                            ? `⏎ recommended · ${IS_MAC ? '⌥' : 'Alt+'}1–${Math.min(entry.choices.length, 9)} choose`
                            : '⏎ choose'
                    })
                  : null
              ]
            }),
            ...(() => {
              const recChoiceId = str(entry.recommended?.choice_id || '').trim()
              let recChoiceIdx = recChoiceId ? entry.choices.findIndex(c => c.id === recChoiceId) : -1
              if (recChoiceIdx < 0) recChoiceIdx = entry.choices.findIndex(c => Boolean(c.recommended))
              if (recChoiceIdx < 0 && entry.recommended?.id) recChoiceIdx = entry.choices.findIndex(c => c.id === entry.recommended.id)
              return entry.choices.map((choice, idx) => {
                const isRec = idx === recChoiceIdx
                const recUsesEnter = isRec && entry.category !== 'handson'
                const shortcutHint = !shortcutsActive
                  ? ''
                  : recUsesEnter
                    ? '⏎'
                    : idx < 9
                      ? (IS_MAC ? `⌥${idx + 1}` : `Alt+${idx + 1}`)
                      : ''
                const rawRecWhy = str(entry.recommended?.why || '').trim()
                const recWhyNorm = rawRecWhy.toLowerCase()
                const isDupOrGenericRecWhy =
                  !rawRecWhy ||
                  recWhyNorm === str(choice.consequence).trim().toLowerCase() ||
                  recWhyNorm === str(entry.title).trim().toLowerCase() ||
                  /^(?:recommended (?:default )?(?:action|option)|required human step|hold \([^)]+\) requires human action)\b/i.test(rawRecWhy) ||
                  (rawRecWhy.length >= 16 &&
                    (str(entry.situation).toLowerCase().includes(recWhyNorm) ||
                      str(entry.tried).toLowerCase().includes(recWhyNorm)))
                const recReasonLines = []
                if (isRec && (entry.isExtensionRecommended || entry.whyExtendOverAlternatives)) {
                  const extText = str(entry.whyExtendOverAlternatives || rawRecWhy).trim()
                  if (extText) recReasonLines.push(`Why extend vs alternatives: ${extText}`)
                  if (
                    choice.reason &&
                    choice.reason.toLowerCase() !== str(choice.consequence).toLowerCase() &&
                    choice.reason.toLowerCase() !== extText.toLowerCase()
                  ) {
                    recReasonLines.push(`Why: ${choice.reason}`)
                  }
                } else {
                  if (choice.reason && choice.reason.toLowerCase() !== str(choice.consequence).toLowerCase()) {
                    recReasonLines.push(`Why: ${choice.reason}`)
                  }
                  if (
                    isRec &&
                    !isDupOrGenericRecWhy &&
                    (!choice.reason || recWhyNorm !== choice.reason.trim().toLowerCase())
                  ) {
                    recReasonLines.push(`Why: ${rawRecWhy}`)
                  }
                }
                const recWhyCandidate = recReasonLines.join('\n')
                const showWhatChangesInChoice = isRec && Boolean(entry.whatChanges || entry.isExtensionRecommended)

                return jsxs('div', {
                'data-slot': 'attention-ask-choice',
                'data-choice-id': choice.id,
                'data-recommended': isRec ? 'true' : undefined,
                style: {
                  display: 'grid',
                  gridTemplateColumns: '22px minmax(0, 1fr) auto',
                  columnGap: 12,
                  alignItems: 'start',
                  padding: '11px 14px',
                  borderRadius: 10,
                  border: `1px solid ${isRec ? `color-mix(in srgb, var(--accent) 55%, ${C.border})` : C.border}`,
                  borderLeft: isRec ? `3px solid ${C.accent}` : `1px solid ${C.border}`,
                  background: isRec
                    ? 'color-mix(in srgb, var(--accent) 7%, transparent)'
                    : 'color-mix(in srgb, var(--foreground) 2%, transparent)'
                },
                children: [
                  jsx('span', {
                    'data-slot': 'attention-choice-index',
                    'data-ui-chrome': 'true',
                    'aria-hidden': 'true',
                    style: {
                      width: 22,
                      height: 22,
                      marginTop: 1,
                      borderRadius: 999,
                      display: 'grid',
                      placeItems: 'center',
                      fontSize: '0.6875rem',
                      fontWeight: isRec ? 700 : 600,
                      fontVariantNumeric: 'tabular-nums',
                      border: `1px solid ${isRec ? C.accent : C.border}`,
                      background: isRec ? C.accent : 'color-mix(in srgb, var(--foreground) 7%, transparent)',
                      color: isRec ? 'var(--accent-foreground, white)' : C.muted,
                      userSelect: 'none',
                      WebkitUserSelect: 'none'
                    },
                    children: String(idx + 1)
                  }),
                  jsxs('div', {
                    style: { minWidth: 0, overflowWrap: 'anywhere' },
                    children: [
                      jsxs('div', {
                        'data-slot': 'attention-choice-label',
                        style: {
                          fontWeight: 600,
                          fontSize: '0.84375rem',
                          lineHeight: 1.4,
                          color: 'var(--foreground)',
                          overflowWrap: 'anywhere'
                        },
                        children: [
                          jsx('span', { style: { marginRight: isRec || choice.cost_estimate ? 6 : 0 }, children: choice.label }),
                          isRec
                            ? jsx('span', {
                                'data-ui-chrome': 'true',
                                style: {
                                  display: 'inline-block',
                                  verticalAlign: 'baseline',
                                  marginRight: choice.cost_estimate ? 6 : 0,
                                  padding: '1px 7px',
                                  borderRadius: 999,
                                  fontSize: '0.6875rem',
                                  fontWeight: 600,
                                  lineHeight: 1.35,
                                  whiteSpace: 'nowrap',
                                  color: C.accent,
                                  border: `1px solid color-mix(in srgb, var(--accent) 45%, ${C.border})`,
                                  background: 'color-mix(in srgb, var(--accent) 12%, transparent)',
                                  userSelect: 'none',
                                  WebkitUserSelect: 'none'
                                },
                                children: 'Recommended'
                              })
                            : null,
                          choice.cost_estimate
                            ? jsx('span', {
                                'data-slot': 'attention-choice-cost',
                                style: {
                                  display: 'inline-block',
                                  verticalAlign: 'baseline',
                                  padding: '1px 6px',
                                  borderRadius: 999,
                                  fontSize: '0.6875rem',
                                  fontWeight: 500,
                                  lineHeight: 1.35,
                                  whiteSpace: 'nowrap',
                                  color: C.muted,
                                  border: `1px solid ${C.border}`
                                },
                                children: choice.cost_estimate
                              })
                            : null
                        ]
                      }),
                      choice.consequence
                        ? jsx('div', {
                            'data-slot': 'attention-choice-consequence',
                            style: {
                              marginTop: 4,
                              fontSize: '0.78125rem',
                              lineHeight: 1.45,
                              color: C.muted,
                              whiteSpace: 'pre-wrap',
                              overflowWrap: 'anywhere'
                            },
                            children: choice.consequence
                          })
                        : null,
                      recWhyCandidate
                        ? jsx('div', {
                            'data-slot': 'attention-choice-reason',
                            style: {
                              marginTop: 3,
                              fontSize: '0.75rem',
                              lineHeight: 1.4,
                              color: C.accent,
                              whiteSpace: 'pre-wrap',
                              overflowWrap: 'anywhere'
                            },
                            children: recWhyCandidate
                          })
                        : null,
                      showWhatChangesInChoice
                        ? jsxs('div', {
                            'data-slot': 'attention-what-changes',
                            style: {
                              marginTop: 5,
                              paddingTop: 5,
                              borderTop: `1px dashed color-mix(in srgb, ${entry.whatChanges ? 'var(--accent)' : '#f59e0b'} 35%, ${C.border})`,
                              fontSize: '0.75rem',
                              lineHeight: 1.45,
                              overflowWrap: 'anywhere',
                              color: entry.whatChanges ? 'var(--foreground)' : '#f59e0b'
                            },
                            children: [
                              jsx('strong', { style: { fontWeight: 650 }, children: 'What’s different this time: ' }),
                              jsx('span', {
                                children:
                                  entry.whatChanges ||
                                  'Not specified — restarting without new guidance may repeat the previous run.'
                              })
                            ]
                          })
                        : null
                    ]
                  }),
                  jsxs('button', {
                    type: 'button',
                    className: BTN,
                    'data-slot': 'attention-choice-cta',
                    'data-action': `decide-${choice.id}`,
                    'aria-label': `Choose option ${idx + 1}: ${choice.label}`,
                    'aria-keyshortcuts': shortcutHint ? hintAria(shortcutHint) : undefined,
                    title: choice.label,
                    style: isRec
                      ? { ...ACCENT, height: 26, padding: '0 10px', fontWeight: 600, alignSelf: 'start' }
                      : { height: 26, padding: '0 10px', fontWeight: 500, alignSelf: 'start' },
                    disabled,
                    onClick: () => void store.decideAsk(entry, choice),
                    children: [
                      'Choose',
                      shortcutHint
                        ? jsx('kbd', {
                            style: {
                              marginLeft: 3,
                              fontFamily: 'inherit',
                              fontSize: '0.6875rem',
                              opacity: isRec ? 0.9 : 0.65
                            },
                            children: shortcutHint
                          })
                        : null
                    ]
                  })
                ]
              }, choice.id)
              })
            })()
          ]
        })
      : null

    const handsOnBox = entry.category === 'handson'
      ? jsxs('div', {
          'data-slot': 'attention-handson-box',
          style: { display: 'flex', flexDirection: 'column', gap: 8, padding: '10px 12px', borderRadius: 10, border: `1px solid ${C.border}` },
          children: [
            entry.command
              ? jsxs('div', {
                  style: { display: 'flex', alignItems: 'center', gap: 8 },
                  children: [
                    jsx('code', {
                      'data-slot': 'attention-handson-command',
                      style: { flex: 1, padding: '6px 10px', borderRadius: 6, background: 'color-mix(in srgb, var(--foreground) 7%, transparent)', fontFamily: 'monospace', fontSize: '0.75rem', overflowX: 'auto' },
                      children: entry.command
                    }),
                    jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'copy-command',
                      onClick: () => void store.startVerifyAsk(entry),
                      children: 'Copy'
                    })
                  ]
                })
              : null,
            verifyState && verifyState.active
              ? jsxs('div', {
                  'data-slot': 'attention-verify-status',
                  style: { display: 'flex', alignItems: 'center', gap: 8, fontSize: '0.75rem', color: '#f59e0b' },
                  children: [
                    jsx('span', { children: 'Polling for verification…' }),
                    jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'stop-verify',
                      onClick: () => store.stopVerifyAsk(entry.uid),
                      children: 'Stop'
                    })
                  ]
                })
              : null,
            jsxs('div', {
              style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 },
              children: [
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': 'verify-ask',
                  style: ACCENT,
                  disabled,
                  onClick: () => void store.startVerifyAsk(entry),
                  children: 'Run / Verify & Unblock (⏎)'
                }),
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': 'unblock-now',
                  disabled,
                  onClick: () => void store.unblockAskNow(entry),
                  children: 'Done → Unblock Now'
                })
              ]
            })
          ]
        })
      : null

    interactiveBody =
      choiceButtons || handsOnBox
        ? jsxs('div', {
            'data-slot': 'attention-actions',
            style: { display: 'flex', flexDirection: 'column', gap: 10 },
            children: [choiceButtons, handsOnBox]
          })
        : null
  } else if (entry.category === 'tweets') {
    const isWeeklyBatch = entry.kind === 'inbox' && isWeeklyDraftsItem(entry.raw)
    const hasThread = !isWeeklyBatch && entry.raw && Boolean(parseThread(entry.raw))
    const previewPosts = isWeeklyBatch || hasThread ? [] : parseTweetPreviewPosts(entry)
    const tweetBar = entry.kind === 'inbox' ? socialBarActions(entry.raw, selected) : []
    const primary = entry.kind === 'inbox' ? recommendedInboxAction(entry, selected) : null
    const secondaryTweetActions = tweetBar.filter(
      a => a && (!primary || a.id !== primary.id) && a.kind !== 'archive' && a.id !== 'edit' && (!isWeeklyBatch || a.id !== 'apply_decisions')
    )
    const editMax =
      (draft?.action?.input?.max) ||
      (entry.raw?.field_specs?.text?.max) ||
      (entry.raw?.field_specs?.option_1?.max) ||
      280
    const editOver = editMax && draft?.mode === 'edit' && charCount(draft.value) > editMax

    interactiveBody = jsxs('div', {
      'data-slot': 'attention-actions',
      style: { display: 'flex', flexDirection: 'column', gap: 10 },
      children: [
        entry.drafting
          ? jsx('div', {
              'data-slot': 'attention-drafting-banner',
              style: { padding: '8px 12px', borderRadius: 8, border: '1px dashed var(--accent)', color: 'var(--accent)', fontSize: '0.75rem', fontWeight: 500 },
              children: 'Hermes is drafting updated options in-place…'
            })
          : null,
        entry.lastRiffPrompt
          ? jsx('div', {
              'data-slot': 'attention-last-riff',
              style: { fontSize: '0.75rem', color: C.muted },
              children: `Prior riff: “${entry.lastRiffPrompt}”`
            })
          : null,
        isWeeklyBatch
          ? jsx(WeeklyDraftsBatchView, {
              store,
              entry,
              peekMessages,
              isPeekLoading,
              disabled,
              primary,
              secondaryActions: secondaryTweetActions
            })
          : hasThread
            ? jsx(SocialCardView, {
                item: entry.raw,
                selected,
                onSelect: n => store.select(entry.session_id, n)
              })
            : previewPosts.length
              ? jsxs('div', {
                  'data-slot': 'attention-tweet-preview',
                  style: { display: 'flex', flexDirection: 'column', gap: 8, padding: '10px 12px', borderRadius: 10, border: `1px solid ${C.border}` },
                  children: previewPosts.map((postText, idx) =>
                    jsxs('div', {
                      style: { whiteSpace: 'pre-wrap', paddingBottom: idx < previewPosts.length - 1 ? 8 : 0, borderBottom: idx < previewPosts.length - 1 ? `1px dashed ${C.border}` : 0 },
                      children: [
                        previewPosts.length > 1 ? jsx('div', { style: { fontSize: '0.6875rem', color: C.muted, marginBottom: 2 }, children: `Post ${idx + 1}/${previewPosts.length} · ${counterText(postText, editMax)}` }) : null,
                        jsx('div', { children: postText })
                      ]
                    }, idx)
                  )
                })
              : null,
        draft && draft.mode === 'edit'
          ? renderEditDraft({
              slot: 'attention-tweet-editor', rows: 4, max: editMax, over: editOver,
              empty: !str(draft.value).trim(), action: 'submit-tweet-edit', label: 'Post (5s Undo)',
              submit: () => {
                if (isLiveSocialPublishAction(entry, draft.action)) {
                  store.schedulePublishWithUndo(entry, draft.action, str(draft.value))
                } else if (entry.raw) {
                  void store.act(entry.raw, draft.action, str(draft.value)).then(ok => {
                    if (ok) store.$nuanceDraft.set(null)
                  })
                }
              }
            })
          : null,
        !isWeeklyBatch && (primary || secondaryTweetActions.length > 0 || entry.kind === 'inbox')
          ? jsxs('div', {
              style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 },
              children: [
                primary
                  ? jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'publish-primary',
                      style: { ...WRAP_BTN_STYLE, ...ACCENT },
                      disabled,
                      onClick: () => store.runAttentionAction(entry, primary),
                      children: `${primary.label} (⏎)`
                    })
                  : null,
                ...secondaryTweetActions.map(actItem =>
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': `tweet-${actItem.id}`,
                    style: WRAP_BTN_STYLE,
                    disabled,
                    onClick: () => store.runAttentionAction(entry, actItem),
                    children: actItem.label
                  }, actItem.id)
                ),
                entry.kind === 'inbox'
                  ? jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'edit-tweet',
                      disabled,
                      onClick: () => store.openInlineInput(entry, 'edit'),
                      children: 'Edit & Post (e)'
                    })
                  : null,
                entry.kind === 'inbox'
                  ? jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'junk-item',
                      disabled,
                      onClick: () => void store.act(entry.raw, JUNK),
                      children: 'Junk (Mute Poster)'
                    })
                  : null,
                entry.kind === 'inbox'
                  ? jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'archive-item',
                      disabled,
                      onClick: () => void store.act(entry.raw, ARCHIVE),
                      children: 'Archive (⌘⇧A)'
                    })
                  : null
              ]
            })
          : null
      ]
    })
  } else {
    // Proposals
    const actions = entry.raw ? barActions(entry.raw) : [ARCHIVE]
    const primary = (entry.raw ? recommendedInboxAction(entry, selected) : null) || actions[0] || ARCHIVE
    const others = actions.filter(a => a && (!primary || a.id !== primary.id) && a.kind !== 'archive')
    const previewText = str(entry.raw?.body || entry.raw?.accept_prompt || entry.situation).trim()
    const propEditMax = draft?.action?.input?.max || 4000
    const propEditOver = propEditMax && draft?.mode === 'edit' && charCount(draft.value) > propEditMax
    const propEditEmpty = draft?.action?.input?.required !== false && !str(draft?.value).trim()

    interactiveBody = jsxs('div', {
      'data-slot': 'attention-actions',
      style: { display: 'flex', flexDirection: 'column', gap: 10 },
      children: [
        previewText
          ? jsx('div', {
              'data-slot': 'attention-proposal-preview',
              style: { whiteSpace: 'pre-wrap', padding: '10px 12px', borderRadius: 10, border: `1px solid ${C.border}`, fontSize: '0.8125rem' },
              children: previewText
            })
          : null,
        draft && draft.mode === 'edit'
          ? renderEditDraft({
              slot: 'attention-proposal-editor', rows: 3, max: propEditMax, over: propEditOver,
              empty: propEditEmpty, action: 'submit-proposal-edit', label: str(draft.action?.label || 'Submit'),
              submit: () => {
                if (entry.raw && draft.action) {
                  void store.act(entry.raw, draft.action, str(draft.value)).then(ok => {
                    if (ok) store.$nuanceDraft.set(null)
                  })
                }
              }
            })
          : null,
        jsxs('div', {
          style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 },
          children: [
            jsx('button', {
              type: 'button',
              className: BTN,
              'data-action': 'accept-proposal',
              style: { ...WRAP_BTN_STYLE, ...ACCENT },
              disabled,
              onClick: () => store.runAttentionAction(entry, primary),
              children: `${primary.label || 'Accept Recommended'} (⏎)`
            }),
            ...others.map(actItem =>
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': `proposal-${actItem.id}`,
                style: WRAP_BTN_STYLE,
                disabled,
                onClick: () => store.runAttentionAction(entry, actItem),
                children: actItem.label
              }, actItem.id)
            ),
            jsx('button', {
              type: 'button',
              className: BTN,
              'data-action': 'junk-proposal',
              disabled,
              onClick: () => void store.act(entry.raw, JUNK),
              children: 'Junk (Mute Poster)'
            }),
            jsx('button', {
              type: 'button',
              className: BTN,
              'data-action': 'archive-proposal',
              disabled,
              onClick: () => void store.act(entry.raw, ARCHIVE),
              children: 'Archive (⌘⇧A)'
            })
          ]
        })
      ]
    })
  }

  return jsxs('article', {
    'data-slot': 'attention-card-detail',
    'data-selectable-text': 'true',
    'data-uid': entry.uid,
    'data-category': entry.category,
    style: AI_STYLES.card,
    children: [
      // 1. Header
      jsxs('header', {
        'data-slot': 'attention-card-header',
        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8, fontSize: '0.75rem', color: C.muted },
        children: [
          jsx('span', {
            'data-slot': 'attention-archetype',
            style: {
              padding: '2px 8px',
              borderRadius: 999,
              border: `1px solid ${badgeColor}`,
              color: badgeColor,
              fontWeight: 700,
              fontSize: '0.6875rem',
              textTransform: 'uppercase',
              letterSpacing: '0.04em'
            },
            children: entry.archetypeLabel
          }),
          entry.askSource
            ? jsx('span', {
                'data-slot': 'attention-source',
                'data-source': entry.askSource,
                title: entry.askSource === 'vetter'
                  ? 'Reviewed and escalated by Auto-Vetter'
                  : entry.askSource === 'system'
                    ? 'Generated by a deterministic Control Plane rule (not evaluated by an LLM)'
                    : 'Submitted by a Hermes worker agent',
                style: {
                  padding: '2px 7px',
                  borderRadius: 999,
                  border: `1px solid ${entry.askSource === 'vetter' ? '#a855f7' : entry.askSource === 'system' ? '#f59e0b' : C.border}`,
                  color: entry.askSource === 'vetter' ? '#c084fc' : entry.askSource === 'system' ? '#fbbf24' : C.muted,
                  fontWeight: 600,
                  fontSize: '0.65rem',
                  textTransform: 'uppercase',
                  letterSpacing: '0.04em'
                },
                children: entry.askSource === 'vetter' ? 'Vetter' : entry.askSource === 'system' ? 'System' : 'Worker'
              })
            : null,
          workingSid
            ? jsxs('a', {
                href: '#',
                'data-slot': 'attention-origin',
                'data-action': 'open-working-session',
                title: `Open working session (${workingSid})`,
                onClick: e => {
                  e?.preventDefault?.()
                  if (hasSelectionWithin(e)) return
                  store.openWorkingSession(entry)
                },
                style: { color: 'inherit', textDecoration: 'none', cursor: 'pointer' },
                children: [
                  entry.origin,
                  jsx('span', {
                    'data-ui-chrome': 'true',
                    'aria-hidden': 'true',
                    style: { marginLeft: 3, fontSize: '0.6875rem', opacity: 0.75 },
                    children: '↗'
                  })
                ]
              })
            : jsx('span', { 'data-slot': 'attention-origin', children: entry.origin }),
          ago(entry.updated_at || entry.created_at) ? jsx('span', { children: `· ${ago(entry.updated_at || entry.created_at)}` }) : null,
          jsxs('div', {
            style: { marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 6 },
            children: [
              workingSid
                ? jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'open-in-session',
                    title: `Open in Session (${workingSid})`,
                    style: { height: 22, padding: '0 8px', fontSize: '0.6875rem', color: C.muted },
                    onClick: () => store.openWorkingSession(entry),
                    children: 'Open in Session ↗'
                  })
                : null,
              entry.card_id
                ? jsx('button', {
                    type: 'button', className: BTN,
                    'data-action': 'discuss-in-lane-chat',
                    onClick: () => void store.discussInLaneChat?.(entry),
                    children: 'Discuss in Lane Chat'
                  })
                : null,
              jsx('span', {
                'data-slot': 'attention-impact',
                style: { padding: '1px 7px', borderRadius: 999, border: `1px solid ${C.border}`, fontSize: '0.6875rem' },
                children: entry.impact
              })
            ]
          })
        ]
      }),

      // Title
      jsx('h2', {
        style: { margin: 0, fontSize: '1.05rem', fontWeight: 650, lineHeight: 1.3 },
        children: entry.title
      }),

      // Per-card Auto-Vetter badge (if card was previously auto-vetted or escalated by Vetter)
      jsx(CardVettingBadge, { store, entry }),

      // Campaign & Loop Provenance Banner (when card/item belongs to a Repo or Campaign Loop)
      jsx(AttentionLoopProvenance, { store, entry }),

      // Resolved-in-discussion banner (keeps thread readable until stepping to next item)
      entry.resolvedByAgent
        ? jsxs('div', {
            'data-slot': 'attention-resolved-banner',
            style: {
              display: 'flex',
              alignItems: 'center',
              gap: 10,
              padding: '9px 12px',
              borderRadius: 10,
              border: '1px solid #22c55e',
              background: 'color-mix(in srgb, #22c55e 10%, transparent)',
              fontSize: '0.8125rem'
            },
            children: [
              jsx('span', {
                style: { fontWeight: 650, color: '#22c55e', flex: 1 },
                children: '✓ Resolved in discussion — review Hermes’s confirmation below or continue to the next item.'
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'dismiss-resolved-entry',
                style: ACCENT,
                onClick: () => store.dismissResolvedEntry(entry),
                children: 'Next item (⏎)'
              })
            ]
          })
        : null,

      // 2. ★ Recommended Callout (rendered only for Inbox proposal/social items; asks use option cards or inline Discuss)
      showTopRecommended
        ? jsxs('div', {
            'data-slot': 'attention-recommended',
            style: AI_STYLES.recommended,
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'flex-start', gap: 8, fontWeight: 650, fontSize: '0.8125rem' },
                children: [
                  jsx('span', {
                    style: { flex: 1, minWidth: 0, lineHeight: 1.4, overflowWrap: 'anywhere', color: C.accent },
                    children: `★ Recommended: ${entry.recommended.label}`
                  }),
                  jsx('kbd', {
                    style: { flexShrink: 0, marginLeft: 'auto', padding: '1px 6px', borderRadius: 4, border: `1px solid ${C.border}`, fontSize: '0.6875rem', color: C.muted },
                    children: '⏎'
                  })
                ]
              }),
              jsx('div', {
                'data-slot': 'attention-recommended-why',
                style: { fontSize: '0.78125rem', lineHeight: 1.45, color: C.muted, overflowWrap: 'anywhere' },
                children:
                  entry.isExtensionRecommended || entry.whyExtendOverAlternatives
                    ? `Why extend vs alternatives: ${entry.whyExtendOverAlternatives || entry.recommended.why}`
                    : `Why: ${entry.recommended.why}`
              }),
              entry.whatChanges || entry.isExtensionRecommended
                ? jsxs('div', {
                    'data-slot': 'attention-what-changes',
                    style: {
                      marginTop: 4,
                      paddingTop: 6,
                      borderTop: `1px dashed color-mix(in srgb, ${entry.whatChanges ? 'var(--accent)' : '#f59e0b'} 35%, ${C.border})`,
                      fontSize: '0.78125rem',
                      lineHeight: 1.45,
                      overflowWrap: 'anywhere',
                      color: entry.whatChanges ? 'var(--foreground)' : '#f59e0b'
                    },
                    children: [
                      jsx('strong', {
                        style: { fontWeight: 650 },
                        children: 'What’s different this time: '
                      }),
                      jsx('span', {
                        children:
                          entry.whatChanges ||
                          'Not specified — restarting without new guidance may repeat the previous run.'
                      })
                    ]
                  })
                : null
            ]
          })
        : null,

      // 2b. What You Need To Do (explicit steps, hands-on instructions, or actionable question)
      (Array.isArray(entry.stepList) && entry.stepList.length > 0) || entry.stepInstructions || entry.actionQuestion
        ? jsxs('section', {
            'data-slot': 'attention-user-steps',
            style: {
              padding: '10px 12px',
              borderRadius: 10,
              border: `1px solid color-mix(in srgb, ${entry.category === 'handson' ? '#f59e0b' : 'var(--accent)'} 38%, ${C.border})`,
              background: `color-mix(in srgb, ${entry.category === 'handson' ? '#f59e0b' : 'var(--accent)'} 7%, transparent)`,
              display: 'flex',
              flexDirection: 'column',
              gap: 6,
              fontSize: '0.8125rem',
              lineHeight: 1.45,
              overflowWrap: 'anywhere'
            },
            children: [
              jsx('div', {
                style: {
                  ...AI_STYLES.briefLabel,
                  color: entry.category === 'handson' ? '#f59e0b' : C.accent,
                  marginBottom: 0
                },
                children: entry.category === 'handson' || entry.stepInstructions ? 'What You Need To Do' : 'What’s Needed'
              }),
              Array.isArray(entry.stepList) && entry.stepList.length > 0
                ? jsx('ol', {
                    'data-slot': 'attention-user-steps-list',
                    style: {
                      margin: 0,
                      paddingLeft: 18,
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 4,
                      listStyleType: 'decimal'
                    },
                    children: entry.stepList.map((stepText, idx) =>
                      jsx('li', { style: { whiteSpace: 'pre-wrap' }, children: stepText }, idx)
                    )
                  })
                : jsx('div', {
                    'data-slot': 'attention-user-steps-text',
                    style: { whiteSpace: 'pre-wrap' },
                    children: entry.stepInstructions || entry.actionQuestion
                  })
            ]
          })
        : null,

      // 3. Context Brief
      jsxs('section', {
        'data-slot': 'attention-brief',
        style: {
          ...AI_STYLES.brief,
          gridTemplateColumns: entry.tried ? 'minmax(0, 1.2fr) minmax(0, 1fr)' : 'minmax(0, 1fr)',
          gap: 12,
          fontSize: '0.8125rem',
          lineHeight: 1.48
        },
        children: [
          jsxs('div', {
            style: AI_STYLES.briefCol,
            children: [
              jsx('div', { style: AI_STYLES.briefLabel, children: 'Situation' }),
              jsx('div', {
                style: { display: 'flex', flexDirection: 'column', gap: 4, whiteSpace: 'pre-wrap' },
                children: str(entry.situation).includes('\n')
                  ? str(entry.situation)
                      .split('\n')
                      .map(l => l.trim())
                      .filter(Boolean)
                      .map((line, i) => jsx('div', { children: line.startsWith('•') || line.startsWith('-') ? line : `• ${line}` }, i))
                  : entry.situation
              })
            ]
          }),
          entry.tried
            ? jsxs('div', {
                style: AI_STYLES.briefCol,
                children: [
                  jsx('div', { style: AI_STYLES.briefLabel, children: 'What Hermes Already Tried' }),
                  jsx('div', {
                    style: { display: 'flex', flexDirection: 'column', gap: 4, whiteSpace: 'pre-wrap' },
                    children: str(entry.tried).includes('\n')
                      ? str(entry.tried)
                          .split('\n')
                          .map(l => l.trim())
                          .filter(Boolean)
                          .map((line, i) => jsx('div', { children: line.startsWith('•') || line.startsWith('-') ? line : `• ${line}` }, i))
                      : entry.tried
                  })
                ]
              })
            : null,
          showIfSkipped
            ? jsxs('div', {
                'data-slot': 'attention-if-skipped',
                style: {
                  ...AI_STYLES.briefCol,
                  gridColumn: '1 / -1',
                  paddingTop: 6,
                  display: 'flex',
                  flexWrap: 'wrap',
                  alignItems: 'baseline',
                  gap: 6,
                  fontSize: '0.75rem',
                  color: C.muted
                },
                children: [
                  jsx('span', { style: { ...AI_STYLES.briefLabel, marginBottom: 0 }, children: 'If skipped:' }),
                  jsx('span', { style: { whiteSpace: 'pre-wrap' }, children: entry.ifSkipped })
                ]
              })
            : null
        ]
      }),

      // 4. Inline Interactive Body & Actions
      interactiveBody,

      // 4b. Inline Discussion Session (per-card hidden chat with Hermes)
      jsx(AttentionDiscussSection, { store, entry })
    ]
  })
}

export function AttentionUndoToast({ store }) {
  const queue = useValue(store.$undoQueue)
  if (!queue.length) return null
  return jsx('div', {
    'data-slot': 'attention-undo-toast',
    style: {
      position: 'fixed',
      right: 20,
      bottom: 20,
      zIndex: 50,
      display: 'flex',
      flexDirection: 'column',
      gap: 8
    },
    children: queue.map(item =>
      jsxs('div', {
        'data-slot': 'attention-undo-item',
        style: {
          display: 'flex',
          alignItems: 'center',
          gap: 10,
          padding: '10px 14px',
          borderRadius: 10,
          border: `1px solid ${C.accent}`,
          background: 'var(--background, #18181b)',
          color: 'var(--foreground)',
          boxShadow: '0 8px 24px rgba(0,0,0,0.28)',
          fontSize: '0.8125rem'
        },
        children: [
          jsx('span', { children: item.label }),
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'undo-publish',
            onClick: () => store.undoPublish(item.id),
            children: 'Undo'
          }),
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'send-now-publish',
            style: ACCENT,
            onClick: () => void store.flushPublishNow(item.id),
            children: 'Send Now'
          })
        ]
      }, item.id)
    )
  })
}

export function AttentionInboxPage({ store }) {
  const attention = useValue(store.$attention)
  const selectedUid = useValue(store.$selectedUid)
  const category = useValue(store.$category)
  const selected = useValue(store.$selected)
  const asksMeta = useValue(store.$asksMeta || FALLBACK_BOOL_ATOM)
  const discussionsByGw = useValue(store.$discussionsByGw)
  const discussThreadsMap = useValue(store.$discussThreads)
  const drawerVisAtom = (typeof host.paneVisibility === 'function' ? host.paneVisibility(NEEDS_YOU_DRAWER_PANE_ID) : null) || FALLBACK_BOOL_ATOM
  const drawerVisible = Boolean(useValue(drawerVisAtom))
  const drawerCollapsed = Boolean(useValue(store.$drawerCollapsed || FALLBACK_BOOL_ATOM))
  const singleStage = drawerVisible && !drawerCollapsed

  useEffect(() => {
    store.setOnAttentionRoute?.(true)
    return () => store.setOnAttentionRoute?.(false)
  }, [store])

  const counts = categoryCounts(attention)
  const nonEmptyCats = CATEGORIES.filter(
    cat => cat.id !== 'all' && ((counts[cat.id] || 0) > 0 || category === cat.id)
  )
  const showFilterBar = nonEmptyCats.length >= 2 || category !== 'all'
  const visibleCats = [CATEGORIES[0], ...nonEmptyCats]
  const filtered = category === 'all' ? attention : attention.filter(e => e.category === category)
  const activeEntry = filtered.find(e => e.uid === selectedUid) || filtered[0] || null

  const queueDiscussStatus = entry => {
    const sk = discussScopeKey(entry)
    const thread = sk ? discussThreadsMap?.[sk] : null
    if (thread?.running) return 'running'
    const tkey = discussTargetKey(entry)
    const gw = str(entry.gateway || LOCAL)
    if ((thread?.messages && thread.messages.length > 0) || discussionsByGw?.[gw]?.[tkey]) return 'discussed'
    return null
  }

  const onPageKeyDown = e => {
    if (!e || e.defaultPrevented) return
    if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && str(e.key).toLowerCase() === 'a' && !isEditable(e.target)) {
      if (selectAttentionStageText(e.currentTarget)) e.preventDefault()
      return
    }
    const altChoiceDigit = actionKeyDigit(e)
    if (altChoiceDigit && !isEditable(e.target) && keyCharAllowed(e, altChoiceDigit)) {
      if (activeEntry && !activeEntry.resolvedByAgent && activeEntry.kind === 'ask' && Array.isArray(activeEntry.choices)) {
        const picked = activeEntry.choices[altChoiceDigit - 1]
        if (picked) {
          e.preventDefault()
          const curBusy = store.$busy.get()
          if (curBusy !== activeEntry.uid && curBusy !== activeEntry.session_id) {
            void store.decideAsk(activeEntry, picked)
          }
          return
        }
      }
    }
    if (e.metaKey || e.ctrlKey || e.altKey) return
    if (isInteractiveTarget(e.target)) return
    if (!filtered.length) return
    const optDigit = optionKeyDigit(e)
    if (optDigit && activeEntry && !activeEntry.resolvedByAgent && activeEntry.category === 'tweets' && activeEntry.kind === 'inbox' && activeEntry.raw) {
      if (socialOptions(activeEntry.raw).some(o => o.n === optDigit)) {
        e.preventDefault()
        store.select(activeEntry.session_id, optDigit)
        return
      }
    }
    const idx = activeEntry ? filtered.findIndex(x => x.uid === activeEntry.uid) : 0
    if (e.key === 'j' || e.key === 'ArrowDown') {
      e.preventDefault()
      const next = filtered[Math.min(filtered.length - 1, idx + 1)]
      if (next) store.$selectedUid.set(next.uid)
    } else if (e.key === 'k' || e.key === 'ArrowUp') {
      e.preventDefault()
      const prev = filtered[Math.max(0, idx - 1)]
      if (prev) store.$selectedUid.set(prev.uid)
    } else if ((e.key === 'd' || e.key === 'r') && activeEntry) {
      e.preventDefault()
      store.openDiscuss(activeEntry, e.currentTarget)
    } else if (e.key === 'e' && activeEntry && !activeEntry.resolvedByAgent && activeEntry.category === 'tweets' && activeEntry.kind === 'inbox' && !isWeeklyDraftsItem(activeEntry.raw)) {
      e.preventDefault()
      store.openInlineInput(activeEntry, 'edit')
    } else if (e.key === 'Enter' && activeEntry) {
      e.preventDefault()
      if (activeEntry.resolvedByAgent) {
        store.dismissResolvedEntry(activeEntry)
        return
      }
      if (activeEntry.kind === 'ask') {
        if (activeEntry.category === 'handson') void store.startVerifyAsk(activeEntry)
        else if (Array.isArray(activeEntry.choices) && activeEntry.choices.length > 0) void store.decideAsk(activeEntry, activeEntry.recommended)
        else store.openDiscuss(activeEntry, e.currentTarget)
      } else if (activeEntry.category === 'tweets' && activeEntry.kind === 'inbox') {
        const primary = recommendedInboxAction(activeEntry, selected)
        if (primary) store.runAttentionAction(activeEntry, primary)
      } else if (activeEntry.category === 'tweets' && activeEntry.kind === 'social_session') {
        store.openDiscuss(activeEntry, e.currentTarget)
      } else if (activeEntry.raw) {
        const primary = recommendedInboxAction(activeEntry, selected)
        if (primary) store.runAttentionAction(activeEntry, primary)
      }
    }
  }

  return jsxs('div', {
    'data-slot': 'attention-inbox-page',
    tabIndex: -1,
    style: AI_STYLES.page,
    onKeyDown: onPageKeyDown,
    children: [
      // Single-row Top Header + inline non-zero Category Filter Pills
      jsxs('div', {
        'data-slot': 'attention-header',
        style: AI_STYLES.topBar,
        children: [
          jsx('span', { className: 'codicon codicon-inbox', style: { color: C.accent, fontSize: '0.95rem' }, 'aria-hidden': true }),
          jsx('h1', { style: { margin: 0, fontSize: '0.9375rem', fontWeight: 700, whiteSpace: 'nowrap' }, children: 'Attention Inbox' }),
          jsx('span', {
            'data-slot': 'attention-total-count',
            style: { fontSize: '0.75rem', color: C.muted, whiteSpace: 'nowrap' },
            children: counts.all ? `${counts.all} needing you` : 'All clear'
          }),
          showFilterBar
            ? jsx('div', {
                'data-slot': 'attention-filter-bar',
                style: { ...AI_STYLES.filterBar, marginLeft: 6 },
                children: visibleCats.map(cat => {
                  const active = category === cat.id
                  return jsxs('button', {
                    type: 'button',
                    'data-category': cat.id,
                    'aria-pressed': active ? 'true' : 'false',
                    style: AI_STYLES.pillBtn(active),
                    onClick: () => store.setCategory(cat.id),
                    children: [
                      jsx('span', { children: cat.id === 'all' ? 'All' : cat.label }),
                      jsx('span', {
                        'data-slot': `attention-count-${cat.id}`,
                        style: { fontVariantNumeric: 'tabular-nums', opacity: 0.8 },
                        children: String(counts[cat.id] ?? 0)
                      })
                    ]
                  }, cat.id)
                })
              })
            : null,
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'refresh-attention',
            'aria-label': 'Refresh',
            title: 'Refresh',
            style: { marginLeft: 'auto', padding: '0 7px' },
            onClick: () => void store.refresh(),
            children: '↻'
          })
        ]
      }),
      asksMeta?.stale
        ? jsx('div', {
            style: { padding: '6px 14px 0' },
            children: jsx(AsksStaleBanner, { asksMeta, onRetry: () => store.refresh() })
          })
        : null,

      // Main Body: Empty / Split Triage
      !filtered.length
        ? jsxs('div', {
            'data-slot': 'attention-empty',
            style: { flex: 1, display: 'grid', placeItems: 'center', padding: 32, textAlign: 'center', color: C.muted },
            children: [
              jsxs('div', {
                style: { display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 8 },
                children: [
                  jsx('div', { style: { fontSize: '0.95rem', fontWeight: 600, color: 'var(--foreground)' }, children: 'Nothing waiting on you right now' }),
                  jsx('div', { style: { fontSize: '0.8125rem' }, children: category === 'all' ? 'Workers, PRs, and social drafts are all clear.' : 'No items in this category.' }),
                  jsxs('div', {
                    style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'center', gap: 8, marginTop: 4 },
                    children: [
                      category !== 'all'
                        ? jsx('button', {
                            type: 'button',
                            className: BTN,
                            onClick: () => store.setCategory('all'),
                            children: 'Show All Needs You'
                          })
                        : null,
                      jsx('button', {
                        type: 'button',
                        className: BTN,
                        'data-action': 'browse-sessions',
                        onClick: () => {
                          host.revealPane?.(SESSIONS_PANE_ID)
                          host.navigate?.(store.$lastSessionRoute?.get?.() || '/')
                        },
                        children: 'Browse Sessions'
                      })
                    ]
                  })
                ]
              })
            ]
          })
        : singleStage
          ? jsx('div', {
              'data-slot': 'attention-single-stage',
              style: { flex: 1, minHeight: 0, overflow: 'auto', padding: '16px 22px 32px', maxWidth: 960, width: '100%', margin: '0 auto' },
              children: activeEntry ? jsx(AttentionCardDetail, { store, entry: activeEntry, isActive: true }) : null
            })
          : jsxs('div', {
              'data-slot': 'attention-split-view',
              style: AI_STYLES.splitWrap,
              children: [
                jsx('div', {
                  'data-slot': 'attention-queue',
                  style: AI_STYLES.queueCol,
                  children: filtered.map(entry =>
                    jsx(
                      AttentionQueueRow,
                      {
                        entry,
                        active: Boolean(activeEntry && activeEntry.uid === entry.uid),
                        discussStatus: queueDiscussStatus(entry),
                        onSelect: () => store.$selectedUid.set(entry.uid)
                      },
                      entry.uid
                    )
                  )
                }),
                jsx('div', {
                  'data-slot': 'attention-stage',
                  style: AI_STYLES.stageCol,
                  children: activeEntry ? jsx(AttentionCardDetail, { store, entry: activeEntry, isActive: true }) : null
                })
              ]
            }),

      // Bottom-Right Undo Toast
      jsx(AttentionUndoToast, { store })
    ]
  })
}

// ── Per-Card Vetting Badge ──────────────────────────────────────────────────

const VET_TONE_COLOR = {
  green: '#22c55e',
  blue: '#3b82f6',
  purple: '#a855f7',
  amber: '#f59e0b',
  red: '#ef4444',
  muted: 'var(--ui-text-secondary, #71717a)'
}

function vetBadgeStyle(tone) {
  const color = VET_TONE_COLOR[tone] || VET_TONE_COLOR.muted
  return {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 4,
    padding: '1px 7px',
    borderRadius: 999,
    border: `1px solid color-mix(in srgb, ${color} 45%, transparent)`,
    background: `color-mix(in srgb, ${color} 10%, transparent)`,
    color,
    fontSize: '0.6875rem',
    fontWeight: 600,
    lineHeight: 1.3,
    whiteSpace: 'nowrap'
  }
}

export function CardVettingBadge({ store, entry }) {
  const cacheMap = useValue(store.$cardVettingCache)
  const expandedMap = useValue(store.$cardVettingExpanded)
  const cardId = entry?.card_id || null
  const cached = cardId ? cacheMap[cardId] : null
  const inlineInfo = extractCardVettingInfo(entry, null)

  useEffect(() => {
    if (!cardId || cached || (inlineInfo && inlineInfo.whyNotDecided)) return
    void store.fetchCardVetting(cardId)
  }, [cardId])

  const info = extractCardVettingInfo(entry, cached?.runs)
  if (!info) return null

  const expanded = Boolean(expandedMap[entry.uid])
  const passLabel = info.passes >= 1 ? `Auto-vetted ${info.passes}×` : 'Auto-vetted'
  const passTone = info.passes >= 2 ? 'amber' : 'blue'

  return jsxs('div', {
    'data-slot': 'card-vetting-badge',
    'data-card-id': cardId || undefined,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 6,
      padding: expanded ? '8px 10px' : 0,
      borderRadius: 8,
      border: expanded ? `1px solid ${C.border}` : 0,
      background: expanded ? 'color-mix(in srgb, var(--foreground) 3%, transparent)' : 'transparent',
      fontSize: '0.75rem'
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
        children: [
          jsx('span', {
            'data-slot': 'card-vetting-passes',
            style: vetBadgeStyle(passTone),
            children: passLabel
          }),
          info.escalationCategory
            ? jsx('span', {
                'data-slot': 'card-vetting-category',
                style: vetBadgeStyle('amber'),
                children: info.escalationCategory.replace(/_/g, ' ')
              })
            : null,
          info.vettedBy
            ? jsx('span', {
                style: { fontSize: '0.6875rem', color: C.muted },
                children: `by ${info.vettedBy}`
              })
            : null,
          info.whyNotDecided
            ? jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'toggle-card-vetting-rationale',
                'aria-expanded': expanded ? 'true' : 'false',
                style: { marginLeft: 'auto', fontSize: '0.6875rem', padding: '1px 7px' },
                onClick: () => store.toggleCardVettingExpanded(entry.uid),
                children: expanded ? 'Hide Vetter rationale' : 'Vetter rationale ▾'
              })
            : null
        ]
      }),
      expanded && info.whyNotDecided
        ? jsx('div', {
            'data-slot': 'card-vetting-rationale',
            style: {
              paddingTop: 4,
              borderTop: `1px dashed ${C.border}`,
              color: C.muted,
              whiteSpace: 'pre-wrap',
              lineHeight: 1.4
            },
            children: info.whyNotDecided
          })
        : null
    ]
  })
}

export function TitlebarNavTabs({ store }) {
  const onLoopsRoute = useValue(store.$onLoopsRoute || FALLBACK_BOOL_ATOM)
  const currentRoutePath = useValue(store.$currentRoutePath || FALLBACK_BOOL_ATOM)
  const loopsData = useValue(store.$loopsData || EMPTY_LOOPS_ATOM)
  const laneDeckOpen = Boolean(useValue(store.$laneDeckOpen || FALLBACK_BOOL_ATOM))
  const laneDeckAutoHidden = Boolean(useValue(store.$laneDeckAutoHidden || FALLBACK_BOOL_ATOM))
  const selectedLane = useValue(store.$selectedLoopLane || FALLBACK_BOOL_ATOM)

  if (isAuxiliaryDesktopWindow() || isPortalShellActive()) return null

  const onLoops = Boolean(onLoopsRoute || currentRoutePath === LOOPS_PATH)
  const deckActive = Boolean(laneDeckOpen && !laneDeckAutoHidden && !onLoops)
  const loopsList = Array.isArray(loopsData?.loops) ? loopsData.loops : []
  const extraList = Array.isArray(loopsData?.lanes_without_loop) ? loopsData.lanes_without_loop : []
  const runningLoops = loopsList.reduce((acc, l) => acc + (Number(l?.running ?? l?.active_runs ?? 0) || 0), 0)
    + extraList.reduce((acc, l) => acc + (Number(l?.running ?? l?.active_runs ?? 0) || 0), 0)
  const loopsBadge = runningLoops > 0 ? `${runningLoops}↻` : loopsList.length > 0 ? `${loopsList.length}↻` : ''

  const pillStyle = active => ({
    display: 'inline-flex',
    alignItems: 'center',
    gap: 5,
    height: 22,
    padding: '0 9px',
    borderRadius: 6,
    fontSize: '0.75rem',
    fontWeight: active ? 600 : 500,
    lineHeight: 1,
    cursor: 'pointer',
    whiteSpace: 'nowrap',
    border: active
      ? `1px solid color-mix(in srgb, var(--foreground) 18%, ${C.border})`
      : `1px solid ${C.border}`,
    background: active ? 'color-mix(in srgb, var(--foreground) 10%, transparent)' : 'color-mix(in srgb, var(--foreground) 3%, transparent)',
    color: active ? 'var(--foreground)' : C.muted
  })

  return jsxs('div', {
    'data-slot': 'inbox-titlebar-nav',
    style: {
      display: 'inline-flex',
      alignItems: 'center',
      gap: 6,
      marginLeft: 6,
      WebkitAppRegion: 'no-drag'
    },
    children: [
      jsxs('button', {
        type: 'button',
        'data-slot': 'loops-nav-pill',
        'data-action': 'open-loops',
        'aria-pressed': onLoops ? 'true' : 'false',
        title: 'Repo & Campaign Loops (⌘⇧L)',
        style: pillStyle(onLoops),
        onPointerDown: e => e?.stopPropagation?.(),
        onClick: () => store.openLoopsPortfolio?.(),
        children: [
          jsx('span', { children: 'Loops' }),
          loopsBadge
            ? jsx('span', {
                'data-slot': 'loops-nav-badge',
                style: {
                  display: 'inline-flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  height: 15,
                  padding: '0 4px',
                  borderRadius: 999,
                  fontSize: '0.625rem',
                  fontWeight: 650,
                  fontVariantNumeric: 'tabular-nums',
                  background: runningLoops > 0 ? 'color-mix(in srgb, #22c55e 18%, transparent)' : 'color-mix(in srgb, var(--foreground) 8%, transparent)',
                  color: runningLoops > 0 ? '#22c55e' : C.muted
                },
                children: loopsBadge
              })
            : null
        ]
      }),
      loopsList.length > 0
        ? jsxs('button', {
            type: 'button',
            'data-slot': 'lane-deck-nav-pill',
            'data-action': 'toggle-lane-deck',
            'aria-pressed': deckActive ? 'true' : 'false',
            title: deckActive ? 'Hide Right-Column Lane Deck' : 'Show Right-Column Lane Deck (3-Column View)',
            style: pillStyle(deckActive),
            onPointerDown: e => e?.stopPropagation?.(),
            onClick: () => {
              if (onLoops) {
                store.selectSidebarLane?.(typeof selectedLane === 'string' && selectedLane ? selectedLane : loopsList[0]?.lane)
                return
              }
              store.toggleLaneDeck?.()
            },
            children: [
              jsx('span', { children: 'Lane Deck' }),
              typeof selectedLane === 'string' && selectedLane
                ? jsx('span', {
                    style: {
                      fontSize: '0.625rem',
                      fontWeight: 650,
                      color: deckActive ? 'var(--accent)' : C.muted
                    },
                    children: selectedLane
                  })
                : null
            ]
          })
        : null
    ]
  })
}

// ── Campaign & Loop Provenance Banner (inside AttentionCardDetail) ──────────

export function AttentionLoopProvenance({ store, entry }) {
  useValue(store.$loopsData || FALLBACK_BOOL_ATOM)
  useValue(store.$loopViewByLane || FALLBACK_BOOL_ATOM)
  const match = store.matchLoopForEntry?.(entry)
  if (!match || !match.lane) return null

  const specSections = Array.isArray(match.specSections)
    ? match.specSections
    : (match.specSections && typeof match.specSections === 'object'
        ? Object.entries(match.specSections).map(([k, v]) => ({ heading: k, text: str(v) }))
        : [])

  return jsxs('div', {
    'data-slot': 'attention-loop-provenance',
    'data-lane': match.lane,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 6,
      padding: '8px 10px',
      borderRadius: 9,
      border: `1px solid color-mix(in srgb, var(--accent) 32%, ${C.border})`,
      background: 'color-mix(in srgb, var(--accent) 6%, transparent)',
      fontSize: '0.75rem'
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
        children: [
          jsx('span', {
            'data-slot': 'provenance-lane-pill',
            style: {
              display: 'inline-flex',
              alignItems: 'center',
              gap: 4,
              padding: '1px 7px',
              borderRadius: 999,
              border: `1px solid color-mix(in srgb, var(--accent) 45%, transparent)`,
              color: C.accent,
              fontWeight: 650,
              fontSize: '0.6875rem'
            },
            children: `↻ ${match.lane} loop`
          }),
          match.tier
            ? jsx('span', {
                'data-slot': 'provenance-tier',
                style: { padding: '1px 6px', borderRadius: 999, border: `1px solid ${C.border}`, color: C.muted, fontSize: '0.6875rem' },
                children: `Waterfall ${str(match.tier)}`
              })
            : null,
          match.fanout != null && Number(match.fanout) > 0
            ? jsx('span', {
                'data-slot': 'provenance-fanout',
                style: {
                  padding: '1px 7px',
                  borderRadius: 999,
                  border: '1px solid color-mix(in srgb, #f59e0b 45%, transparent)',
                  background: 'color-mix(in srgb, #f59e0b 12%, transparent)',
                  color: '#f59e0b',
                  fontWeight: 650,
                  fontSize: '0.6875rem'
                },
                children: `Fan-Out Gate · unblocks ${match.fanout}`
              })
            : null,
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'inspect-in-loop',
            style: { marginLeft: 'auto', height: 22, padding: '0 8px', fontSize: '0.6875rem' },
            onClick: () => store.openLoopDetail?.(match.lane, match.cardMatch ? 'dag' : 'progress', { dagKey: match.cardMatch?.key || entry.card_id || null }),
            children: 'Inspect in Loop / DAG ↻'
          })
        ]
      }),
      specSections.length > 0
        ? jsxs('div', {
            'data-slot': 'provenance-spec-guide',
            style: {
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))',
              gap: 6,
              paddingTop: 6,
              borderTop: `1px dashed ${C.border}`
            },
            children: specSections.slice(0, 5).map((sec, idx) =>
              jsxs('div', {
                style: { display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 },
                children: [
                  jsx('span', { style: { fontSize: '0.65rem', fontWeight: 700, textTransform: 'uppercase', color: C.muted }, children: str(sec.heading || sec.title || `Section ${idx + 1}`) }),
                  jsx('span', { style: { fontSize: '0.72rem', color: 'var(--foreground)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: str(sec.text || sec.summary || '') })
                ]
              }, idx)
            )
          })
        : null
    ]
  })
}

// ── Sidebar Lanes Section (`sidebar.sections`) ──────────────────────────────

export const LANES_GRID_COLS = 'minmax(0, 1fr) 24px 24px 28px 26px 36px'

/** Compact unitless tok/m cell value (column header carries the `tok/m` unit). */
export function fmtLaneTokensPerMin(v) {
  const n = Number(v)
  if (!Number.isFinite(n) || n <= 0) return '—'
  if (n >= 999_500) return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, '')}M`
  if (n >= 100_000) return `${Math.round(n / 1000)}k`
  if (n >= 1000) return `${(n / 1000).toFixed(1).replace(/\.0$/, '')}k`
  if (n >= 1) return String(Math.round(n))
  return '<1'
}

const parseMaxCap = v => (v != null && v !== '' && typeof v !== 'boolean' && Number.isFinite(Number(v)) && Number(v) >= 0 ? Number(v) : null)

export function buildSidebarLaneRows({ loopsData, loopsGateway = '', attention = [], asksHealthy = {}, matchLoopForEntry = null } = {}) {
  const ld = loopsData && typeof loopsData === 'object' ? loopsData : {}
  const loops = Array.isArray(ld.loops) ? ld.loops : []
  const projectRoleMixes = Array.isArray(ld.project_role_mixes) ? ld.project_role_mixes : []
  const lanesWithoutLoop = Array.isArray(ld.lanes_without_loop) ? ld.lanes_without_loop : []
  const auroraLanesObj = ld.aurora_lanes && typeof ld.aurora_lanes === 'object' && !Array.isArray(ld.aurora_lanes)
    ? ld.aurora_lanes
    : {}

  const loopByLane = new Map(loops.map(l => [str(l.lane), l]))
  const projMixByLane = new Map(projectRoleMixes.map(p => [str(p.lane), p]))
  const extraByLane = new Map()
  for (const l of lanesWithoutLoop) {
    const ln = str(l?.lane || l?.name).trim()
    if (!ln || loopByLane.has(ln) || extraByLane.has(ln)) continue
    extraByLane.set(ln, l)
  }

  const liveNeedsYouByLane = new Map()
  const gwKey = str(loopsGateway).trim()
  const loopsGwAsksHealthy = gwKey
    ? Boolean(asksHealthy && typeof asksHealthy === 'object' && asksHealthy[gwKey] === true)
    : Boolean(asksHealthy && typeof asksHealthy === 'object' && Object.values(asksHealthy).some(Boolean))
  if (Array.isArray(attention)) {
    for (const entry of attention) {
      if (!entry || entry.resolvedByAgent) continue
      const matched = typeof matchLoopForEntry === 'function' ? matchLoopForEntry(entry) : null
      const raw = entry.raw && typeof entry.raw === 'object' ? entry.raw : {}
      const ctxObj = raw.context && typeof raw.context === 'object' ? raw.context : {}
      const ln = str(matched?.lane || raw.lane || ctxObj.lane).trim().toLowerCase()
      if (ln) liveNeedsYouByLane.set(ln, (liveNeedsYouByLane.get(ln) || 0) + 1)
    }
  }

  const isActiveUnlinked = (ln, l) => Boolean(l) && (
    (Number(l.running ?? l.active_runs ?? 0) || 0) > 0
    || (Number(l.ready ?? 0) || 0) > 0
    || (Number(l.scheduled ?? 0) || 0) > 0
    || (Number(l.blocked ?? 0) || 0) > 0
    || (Number(l.cb_tripped ?? 0) || 0) > 0
    || (Number(l.needs_you ?? 0) || 0) > 0
    || (liveNeedsYouByLane.get(ln.toLowerCase()) || 0) > 0
    || (Number(l.tokens_per_min ?? l.tokens_per_sec ?? 0) || 0) > 0
    || parseMaxCap(l.max_concurrent_runs) !== null
    || Boolean(l.paused)
    || l.status === 'paused'
  )

  const unlinkedCandidates = [...new Set([
    ...projectRoleMixes.map(p => str(p.lane).trim()),
    ...extraByLane.keys()
  ].filter(ln => ln && !loopByLane.has(ln)))]
  const activeUnlinkedNames = unlinkedCandidates.filter(
    ln => isActiveUnlinked(ln, extraByLane.get(ln)) || isActiveUnlinked(ln, projMixByLane.get(ln))
  )

  const laneOrder = [...new Set([
    ...loops.map(l => str(l.lane)),
    ...activeUnlinkedNames
  ].filter(Boolean))]

  const winHours = ld.window === '1h' ? 1 : ld.window === '1d' ? 24 : ld.window === '30d' ? 720 : 168

  const rows = laneOrder.map(lane => {
    const lp = loopByLane.get(lane) || null
    const pm = projMixByLane.get(lane) || null
    const al = extraByLane.get(lane) || (auroraLanesObj[lane] && typeof auroraLanesObj[lane] === 'object' ? auroraLanesObj[lane] : null)
    const saturation = (lp?.saturation && typeof lp.saturation === 'object' ? lp.saturation : null)
      || (pm?.saturation && typeof pm.saturation === 'object' ? pm.saturation : null)
      || (al?.saturation && typeof al.saturation === 'object' ? al.saturation : null)
    const rm = pm || (lp?.role_mix && typeof lp.role_mix === 'object' ? lp.role_mix : null) || (al?.role_mix && typeof al.role_mix === 'object' ? al.role_mix : null)
    const totals = rm?.totals || {}
    const rawTitle = str(lp?.title || lp?.repo_name || pm?.title || al?.title || lane).trim() || lane
    const title = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(rawTitle) ? rawTitle.split('/')[1] : rawTitle
    const running = Number(lp?.running ?? lp?.active_runs ?? al?.running ?? al?.active_runs ?? pm?.running ?? saturation?.running ?? 0) || 0
    const ready = Number(lp?.ready ?? al?.ready ?? pm?.ready ?? saturation?.ready ?? 0) || 0
    const scheduled = Number(lp?.scheduled ?? al?.scheduled ?? pm?.scheduled ?? 0) || 0
    const blocked = Number(lp?.blocked ?? al?.blocked ?? pm?.blocked ?? 0) || 0
    const rawOpenSum = running + ready + scheduled + blocked
    const explicitRem = lp?.remaining ?? al?.remaining ?? pm?.remaining
    const openTasks = explicitRem != null && Number.isFinite(Number(explicitRem)) && Number(explicitRem) >= 0
      ? Math.max(Number(explicitRem), rawOpenSum)
      : rawOpenSum
    const cbTripped = Number(lp?.cb_tripped ?? lp?.cbTrippedCount ?? al?.cb_tripped ?? pm?.cb_tripped ?? 0) || 0
    const maxSlots = parseMaxCap(lp?.max_concurrent_runs ?? al?.max_concurrent_runs ?? pm?.max_concurrent_runs ?? saturation?.cap)
    const missingLane = Boolean(lp) && (lp.status || lp.lane_status) === 'missing_lane'
    const isPaused = Boolean(lp?.paused ?? al?.paused ?? pm?.paused) || (lp?.status || lp?.lane_status || al?.status || pm?.status) === 'paused'
    const health = (lp?.health && typeof lp.health === 'object' ? lp.health : null)
      || (pm?.health && typeof pm.health === 'object' ? pm.health : null)
      || (al?.health && typeof al.health === 'object' ? al.health : null)
    const wm = health?.watch_main && typeof health.watch_main === 'object' ? health.watch_main : null
    const throttleReason = str(lp?.max_concurrent_runs_reason ?? al?.max_concurrent_runs_reason ?? pm?.max_concurrent_runs_reason).trim()
    const concAttr = describeConcurrencyAttribution({
      max_concurrent_runs: pm?.max_concurrent_runs ?? lp?.max_concurrent_runs ?? al?.max_concurrent_runs ?? maxSlots,
      max_concurrent_runs_set_by: pm?.max_concurrent_runs_set_by ?? lp?.max_concurrent_runs_set_by ?? al?.max_concurrent_runs_set_by ?? null,
      max_concurrent_runs_reason: pm?.max_concurrent_runs_reason ?? lp?.max_concurrent_runs_reason ?? al?.max_concurrent_runs_reason ?? null,
      max_concurrent_runs_expires_at: pm?.max_concurrent_runs_expires_at ?? lp?.max_concurrent_runs_expires_at ?? al?.max_concurrent_runs_expires_at ?? null
    }, saturation)
    const isThrottled = !missingLane && !isPaused && (
      Boolean(lp?.concurrency_capped ?? al?.concurrency_capped ?? pm?.concurrency_capped)
      || lp?.limiter?.kind === 'concurrency'
      || concAttr.kind === 'throttle'
      || (maxSlots !== null && (running > maxSlots || (maxSlots === 0 && (running > 0 || ready > 0)) || (running >= maxSlots && ready > 0)))
    )
    const isStuck = cbTripped > 0 || (!missingLane && !isPaused && running === 0 && blocked > 0)
    const isStarved = Boolean(saturation?.starved)
    const isBurstActive = concAttr.kind === 'burst'
    const isCiRed = !missingLane && isLaneMainCiRed({ watchMain: wm, saturation, concAttr })
    const floorVal = !missingLane && saturation && saturation.min_active_runs != null
      ? parseMaxCap(saturation.min_active_runs)
      : null
    const tier = lp && saturation?.tier ? str(saturation.tier).trim() : null
    const researchCap = lp && saturation && saturation.research_cap != null
      ? (Number(saturation.research_cap) || 0)
      : null
    const redMainResearchActive = Boolean(lp && researchCap !== null && researchCap > 0 && isCiRed)
    const backlog = saturation && (
      saturation.ideas_count != null
      || saturation.proposed_count != null
      || saturation.active_specs_count != null
    )
      ? {
          ideas: Number(saturation.ideas_count ?? 0) || 0,
          proposed: Number(saturation.proposed_count ?? 0) || 0,
          active: Number(saturation.active_specs_count ?? 0) || 0
        }
      : null
    const nextGate = lp?.next_gate && typeof lp.next_gate === 'object' ? lp.next_gate : null
    const hasHold = Boolean(nextGate?.hasHumanHold)
    const backendNeedsYou = Math.max(
      Number(lp?.needs_you ?? pm?.needs_you ?? al?.needs_you ?? 0) || 0,
      hasHold ? 1 : 0
    )
    const liveCount = liveNeedsYouByLane.get(lane.toLowerCase()) || 0
    const needsYou = loopsGwAsksHealthy
      ? liveCount
      : Math.max(liveCount, backendNeedsYou)

    const explicitTpm = lp?.tokens_per_min ?? pm?.tokens_per_min ?? al?.tokens_per_min
    const explicitTps = lp?.tokens_per_sec ?? pm?.tokens_per_sec ?? al?.tokens_per_sec
    let tokensPerMin = 0
    if (explicitTpm != null && Number.isFinite(Number(explicitTpm)) && Number(explicitTpm) >= 0) {
      tokensPerMin = Number(explicitTpm)
    } else if (explicitTps != null && Number.isFinite(Number(explicitTps)) && Number(explicitTps) >= 0) {
      tokensPerMin = Math.round(Number(explicitTps) * 60 * 10) / 10
    } else if (rm) {
      const pts = Array.isArray(rm.series) ? rm.series : []
      if (pts.length > 0 && pts[pts.length - 1] && typeof pts[pts.length - 1] === 'object') {
        const bucketMin = Math.max(1 / 60, (winHours * 60) / pts.length)
        const lastTok = Number(pts[pts.length - 1].tokens ?? 0) || 0
        if (lastTok > 0) tokensPerMin = Math.round((lastTok / bucketMin) * 10) / 10
      } else if ((Number(totals.tokens) || 0) > 0 && winHours > 0) {
        tokensPerMin = Math.round(((Number(totals.tokens) || 0) / (winHours * 60)) * 10) / 10
      }
    }

    return {
      lane,
      title,
      hasLoop: Boolean(lp),
      running,
      ready,
      scheduled,
      openTasks,
      maxSlots,
      blocked,
      cbTripped,
      saturation,
      concAttr,
      isStarved,
      isBurstActive,
      floorVal,
      tier,
      researchCap,
      redMainResearchActive,
      backlog,
      needsYou,
      tokensPerMin,
      tokensPerSec: Math.round((tokensPerMin / 60) * 10) / 10,
      totalTokens: Number(totals.tokens ?? 0) || 0,
      isPaused,
      isCiRed,
      isThrottled,
      throttleReason,
      isStuck
    }
  })

  rows.sort((a, b) => {
    if ((a.needsYou > 0) !== (b.needsYou > 0)) return a.needsYou > 0 ? -1 : 1
    if (b.needsYou !== a.needsYou) return b.needsYou - a.needsYou
    if (b.running !== a.running) return b.running - a.running
    if (a.isThrottled !== b.isThrottled) return a.isThrottled ? -1 : 1
    if (b.tokensPerMin !== a.tokensPerMin) return b.tokensPerMin - a.tokensPerMin
    if (b.blocked !== a.blocked) return b.blocked - a.blocked
    if (a.hasLoop !== b.hasLoop) return a.hasLoop ? -1 : 1
    if (b.totalTokens !== a.totalTokens) return b.totalTokens - a.totalTokens
    return a.lane.localeCompare(b.lane)
  })
  return rows
}

export function LanesSidebarSection({ store }) {
  const loopsData = useValue(store.$loopsData || EMPTY_LOOPS_ATOM)
  const loopsGateway = useValue(store.$loopsGateway || FALLBACK_BOOL_ATOM)
  const attention = useValue(store.$attention)
  const asksHealthy = useValue(store.$asksHealthy || FALLBACK_BOOL_ATOM)
  const asksMeta = useValue(store.$asksMeta || FALLBACK_BOOL_ATOM)
  const asksStale = Boolean(asksMeta && asksMeta.stale)
  const lanesOpen = Boolean(useValue(store.$lanesOpen || FALLBACK_BOOL_ATOM))
  const onLoopsRoute = useValue(store.$onLoopsRoute || FALLBACK_BOOL_ATOM)
  const currentRoutePath = useValue(store.$currentRoutePath || FALLBACK_BOOL_ATOM)
  const loopsMode = useValue(store.$loopsMode || FALLBACK_BOOL_ATOM)
  const selectedLane = useValue(store.$selectedLoopLane || FALLBACK_BOOL_ATOM)
  const actionBusy = useValue(store.$loopActionBusy || FALLBACK_BOOL_ATOM)
  const laneDeckOpen = Boolean(useValue(store.$laneDeckOpen || FALLBACK_BOOL_ATOM))
  const laneDeckAutoHidden = Boolean(useValue(store.$laneDeckAutoHidden || FALLBACK_BOOL_ATOM))
  const laneDeckMode = useValue(store.$laneDeckMode || FALLBACK_BOOL_ATOM)
  const focusedSid = useValue(host.state?.focusedStoredSessionId || FALLBACK_BOOL_ATOM)

  const rows = buildSidebarLaneRows({
    loopsData,
    loopsGateway: typeof loopsGateway === 'string' ? loopsGateway : '',
    attention,
    asksHealthy,
    matchLoopForEntry: store.matchLoopForEntry
  })
  if (!rows.length) return null

  const onLoops = Boolean(onLoopsRoute || currentRoutePath === LOOPS_PATH)
  const deckVisible = Boolean(laneDeckOpen && !laneDeckAutoHidden)
  const totalRunning = rows.reduce((s, r) => s + r.running, 0)
  const totalOpenTasks = rows.reduce((s, r) => s + r.openTasks, 0)
  const rowMaxSum = rows.reduce((s, r) => s + (!r.isPaused && r.maxSlots != null ? r.maxSlots : 0), 0)
  const cappedRunning = rows.reduce((s, r) => s + (!r.isPaused && r.maxSlots != null ? r.running : 0), 0)
  const uncappedRunning = rowMaxSum > 0 ? Math.max(0, totalRunning - cappedRunning) : 0
  const fleetCap = Number(loopsData?.fleet_saturation?.total_cap ?? 0) || 0
  const totalMaxSlots = rowMaxSum > 0 ? rowMaxSum : fleetCap
  const headerRunText = totalMaxSlots > 0
    ? (uncappedRunning > 0 ? `${cappedRunning}/${totalMaxSlots}↻ +${uncappedRunning}` : `${totalRunning}/${totalMaxSlots}↻`)
    : `${totalRunning}↻`
  const headerRunTitle = totalMaxSlots > 0
    ? (uncappedRunning > 0
        ? `${cappedRunning} running of ${totalMaxSlots} capped slots + ${uncappedRunning} uncapped (${totalRunning} total)`
        : `${totalRunning} running of ${totalMaxSlots} active max slots`)
    : `${totalRunning} running`
  const throttledCount = rows.filter(r => r.isThrottled).length
  const totalNeedsYou = rows.reduce((s, r) => s + r.needsYou, 0)
  const fleetStarved = Array.isArray(loopsData?.fleet_saturation?.starved_lanes)
    ? loopsData.fleet_saturation.starved_lanes.filter(Boolean)
    : rows.filter(r => r.hasLoop && r.isStarved).map(r => r.lane)

  const colHdrStyle = align => ({
    textAlign: align,
    fontSize: '0.575rem',
    fontWeight: 600,
    letterSpacing: '0.06em',
    textTransform: 'uppercase',
    color: 'var(--ui-text-tertiary, var(--muted-foreground))',
    lineHeight: 1.2,
    userSelect: 'none',
    whiteSpace: 'nowrap'
  })

  return jsxs('div', {
    'data-slot': 'sidebar-lanes-section',
    className: 'shrink-0 p-0 pb-1',
    children: [
      jsxs('div', {
        className: 'group/section flex shrink-0 items-center justify-between pb-1 pt-1.5',
        children: [
          jsxs('div', {
            style: { display: 'flex', minWidth: 0, alignItems: 'center', gap: 4 },
            children: [
              jsxs('button', {
                type: 'button',
                'data-slot': 'lanes-section-header',
                'data-action': 'open-loops-portfolio',
                'aria-pressed': (deckVisible && laneDeckMode === 'portfolio') || (onLoops && loopsMode === 'portfolio') ? 'true' : 'false',
                title: 'Show All Lanes Fleet Matrix in Right Column (keeps Middle Chat open)',
                onClick: () => (store.openLaneDeckPortfolio ? store.openLaneDeckPortfolio() : store.openLoopsPortfolio?.()),
                className: 'flex min-w-0 items-center gap-1.5 pl-2 bg-transparent text-left leading-none cursor-pointer',
                style: { border: 0, paddingRight: 2 },
                children: [
                  jsx('span', {
                    'aria-hidden': 'true',
                    className: 'dither inline-block size-2 shrink-0 rounded-[1px]',
                    style: { color: 'var(--theme-primary, var(--accent))' }
                  }),
                  jsx('span', {
                    className: 'shrink-0 text-[0.64rem] font-semibold uppercase tracking-[0.16em] text-(--theme-primary)',
                    children: 'Lanes'
                  }),
                  (totalRunning > 0 || totalMaxSlots > 0)
                    ? jsx('span', {
                        'data-slot': 'lanes-header-running',
                        title: headerRunTitle,
                        style: {
                          fontSize: '0.64rem',
                          fontWeight: 650,
                          color: totalRunning > 0 ? '#22c55e' : C.muted,
                          fontVariantNumeric: 'tabular-nums',
                          whiteSpace: 'nowrap'
                        },
                        children: headerRunText
                      })
                    : null,
                  totalOpenTasks > 0
                    ? jsx('span', {
                        'data-slot': 'lanes-header-total-tasks',
                        title: `${totalOpenTasks} total open task${totalOpenTasks === 1 ? '' : 's'} across all lanes`,
                        style: {
                          fontSize: '0.62rem',
                          fontWeight: 600,
                          color: C.muted,
                          fontVariantNumeric: 'tabular-nums',
                          whiteSpace: 'nowrap'
                        },
                        children: `· ${totalOpenTasks}`
                      })
                    : null,
                  throttledCount > 0
                    ? jsx('span', {
                        'data-slot': 'lanes-header-throttled',
                        title: `${throttledCount} lane${throttledCount === 1 ? '' : 's'} concurrency-throttled`,
                        style: {
                          padding: '1px 4px',
                          borderRadius: 4,
                          background: 'color-mix(in srgb, #f59e0b 16%, transparent)',
                          color: '#f59e0b',
                          fontSize: '0.58rem',
                          fontWeight: 700,
                          fontVariantNumeric: 'tabular-nums',
                          whiteSpace: 'nowrap'
                        },
                        children: `${throttledCount} throt`
                      })
                    : null
                ]
              }),
              totalNeedsYou > 0
                ? jsx('button', {
                    type: 'button',
                    'data-slot': 'lanes-header-needs-you',
                    'data-action': 'open-attention-from-lanes',
                    'data-stale': asksStale ? 'true' : undefined,
                    title: asksStale
                      ? `Cached snapshot (${fmtStaleAge(asksMeta?.lastSyncedAt) || 'stale'}) — ${totalNeedsYou} ask${totalNeedsYou === 1 ? '' : 's'} (not live)`
                      : `Open Attention Inbox — ${totalNeedsYou} ask${totalNeedsYou === 1 ? '' : 's'} needing you (⌘⇧I)`,
                    onClick: e => {
                      e?.stopPropagation?.()
                      store.openInboxTab?.()
                    },
                    style: {
                      border: 0,
                      padding: '1px 5px',
                      borderRadius: 999,
                      background: asksStale
                        ? 'color-mix(in srgb, #f59e0b 18%, transparent)'
                        : 'color-mix(in srgb, #ef4444 18%, transparent)',
                      color: asksStale ? '#f59e0b' : '#ef4444',
                      fontSize: '0.6rem',
                      fontWeight: 700,
                      fontVariantNumeric: 'tabular-nums',
                      whiteSpace: 'nowrap',
                      lineHeight: 1.2,
                      cursor: 'pointer'
                    },
                    children: asksStale
                      ? `${totalNeedsYou} ask${totalNeedsYou === 1 ? '' : 's'} (stale)`
                      : `${totalNeedsYou} ask${totalNeedsYou === 1 ? '' : 's'}`
                  })
                : null
            ]
          }),
          jsxs('div', {
            style: { display: 'inline-flex', alignItems: 'center', gap: 3, flexShrink: 0 },
            children: [
              fleetStarved.length > 0
                ? jsx('button', {
                    type: 'button',
                    'data-slot': 'lanes-header-saturate',
                    'data-action': 'saturate-fleet',
                    title: `Refill ${fleetStarved.length} lane${fleetStarved.length === 1 ? '' : 's'} below activity floor (${fleetStarved.join(', ')})`,
                    disabled: Boolean(actionBusy),
                    onClick: e => {
                      e?.stopPropagation?.()
                      void store.saturateLoops?.()
                    },
                    style: {
                      padding: '0 5px',
                      borderRadius: 4,
                      border: '1px solid color-mix(in srgb, var(--foreground) 14%, transparent)',
                      background: 'transparent',
                      color: '#f59e0b',
                      fontSize: '0.58rem',
                      fontWeight: 600,
                      fontVariantNumeric: 'tabular-nums',
                      cursor: actionBusy ? 'default' : 'pointer',
                      whiteSpace: 'nowrap',
                      lineHeight: 1.4
                    },
                    children: actionBusy === 'saturate:all' ? 'Saturating…' : 'Saturate'
                  })
                : null,
              jsx('button', {
                type: 'button',
                'data-slot': 'lanes-section-toggle',
                'data-action': 'toggle-lanes-section',
                'aria-label': lanesOpen ? 'Collapse Lanes' : 'Expand Lanes',
                'aria-expanded': lanesOpen ? 'true' : 'false',
                title: lanesOpen ? 'Collapse Lanes list' : 'Expand Lanes list',
                onClick: e => {
                  e?.stopPropagation?.()
                  store.toggleLanesOpen?.()
                },
                className: 'grid size-5 shrink-0 place-items-center rounded text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground cursor-pointer',
                style: { border: 0, background: 'transparent', fontSize: '0.6875rem', marginRight: 2 },
                children: lanesOpen ? '▾' : '▸'
              })
            ]
          })
        ]
      }),
      lanesOpen
        ? jsxs('div', {
            'data-slot': 'lanes-section-list',
            className: 'scrollbar-fade flex max-h-72 flex-col gap-px overflow-x-hidden overflow-y-auto overscroll-contain pb-1.75 compact:max-h-none compact:overflow-visible',
            children: [
              jsxs('div', {
                'data-slot': 'lanes-column-headers',
                'aria-hidden': 'true',
                style: {
                  display: 'grid',
                  gridTemplateColumns: LANES_GRID_COLS,
                  columnGap: 5,
                  alignItems: 'center',
                  padding: '1px 8px 3px'
                },
                children: [
                  jsx('span', { style: { ...colHdrStyle('left'), paddingLeft: 14 }, children: 'lane' }),
                  jsx('span', { style: colHdrStyle('right'), title: 'Running processes now', children: 'run' }),
                  jsx('span', { style: colHdrStyle('right'), title: 'Max concurrent slots', children: 'max' }),
                  jsx('span', { style: colHdrStyle('right'), title: 'Total open tasks (running + ready + scheduled + blocked)', children: 'tot' }),
                  jsx('span', { style: colHdrStyle('right'), title: 'Cards waiting for human input', children: 'asks' }),
                  jsx('span', { style: colHdrStyle('right'), title: 'Tokens per minute', children: 'tok/m' })
                ]
              }),
              ...rows.map(row => {
                const tpmCell = fmtLaneTokensPerMin(row.tokensPerMin)
                const focusedLane = typeof focusedSid === 'string' && focusedSid && store.matchLaneForSessionId
                  ? store.matchLaneForSessionId(focusedSid)
                  : ''
                const active = Boolean(
                  (selectedLane === row.lane && ((deckVisible && laneDeckMode !== 'portfolio') || (onLoops && loopsMode === 'detail')))
                  || (!onLoops && laneDeckMode !== 'portfolio' && focusedLane === row.lane)
                )
                const blkCount = Math.max(row.blocked, row.cbTripped)
                const dotColor = (row.needsYou > 0 || row.isCiRed)
                  ? '#ef4444'
                  : (row.isThrottled || row.isPaused || row.isStuck)
                    ? '#f59e0b'
                    : row.running > 0
                      ? '#22c55e'
                      : 'var(--ui-text-quaternary, rgba(255,255,255,0.28))'
                const utilPct = row.maxSlots != null && row.maxSlots > 0
                  ? Math.round((row.running / row.maxSlots) * 100)
                  : null
                const tipParts = [
                  row.title,
                  row.isCiRed ? 'main CI red' : null,
                  row.maxSlots != null
                    ? `${row.running}/${row.maxSlots} running${utilPct !== null ? ` (${utilPct}%)` : ''}`
                    : `${row.running} running`,
                  row.openTasks > 0 ? `${row.openTasks} total open task${row.openTasks === 1 ? '' : 's'}` : null,
                  (!row.isPaused && row.running === 0 && row.ready === 0 && (row.scheduled || 0) === 0) ? 'no tasks running or scheduled' : null,
                  row.floorVal !== null ? `floor ${row.floorVal} (${row.running}+${row.ready})` : null,
                  row.tier ? `tier: ${row.tier}` : null,
                  row.researchCap !== null
                    ? `R:${row.researchCap}${row.redMainResearchActive ? ' (red-main active)' : ''}`
                    : null,
                  row.backlog ? `backlog ${row.backlog.ideas}/${row.backlog.proposed}/${row.backlog.active}` : null,
                  row.concAttr && row.concAttr.kind !== 'default' ? row.concAttr.tooltip : null,
                  row.needsYou > 0 ? `${row.needsYou} needing your input` : null,
                  row.isThrottled ? `throttled${row.throttleReason ? `: ${row.throttleReason}` : ''}` : null,
                  blkCount > 0 ? `${blkCount} blocked${row.cbTripped > 0 ? ` (${row.cbTripped} CB tripped)` : ''}` : null,
                  row.tokensPerMin > 0 ? `${tpmCell} tok/m` : null,
                  row.isPaused ? 'paused' : null
                ].filter(Boolean)

                const cellNumStyle = (color, weight = 400, opacity = 1) => ({
                  textAlign: 'right',
                  fontSize: '0.6875rem',
                  fontWeight: weight,
                  fontVariantNumeric: 'tabular-nums',
                  color,
                  opacity,
                  whiteSpace: 'nowrap',
                  lineHeight: 1.2
                })

                const mainRow = jsxs(
                  'button',
                  {
                    type: 'button',
                    'data-slot': 'lane-table-row',
                    'data-lane': row.lane,
                    'data-active': active ? 'true' : undefined,
                    'data-ci-red': row.isCiRed ? 'true' : undefined,
                    'data-throttled': row.isThrottled ? 'true' : undefined,
                    'data-burst': row.isBurstActive ? 'true' : undefined,
                    'data-needs-you': row.needsYou > 0 ? 'true' : undefined,
                    title: tipParts.join(' · '),
                    onClick: () => (store.selectSidebarLane ? store.selectSidebarLane(row.lane) : store.openLoopDetail?.(row.lane, 'progress')),
                    className: `group/contrib-row w-full min-h-[1.625rem] rounded-md pl-2 pr-2 bg-transparent text-left cursor-pointer hover:bg-(--chrome-action-hover) focus-visible:bg-(--chrome-action-hover) focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring/40${active ? ' bg-(--ui-control-active-background,var(--chrome-action-hover))' : ''}`,
                    style: {
                      display: 'grid',
                      gridTemplateColumns: LANES_GRID_COLS,
                      columnGap: 5,
                      alignItems: 'center',
                      border: 0,
                      ...(active
                        ? {
                            background: 'var(--ui-control-active-background, color-mix(in srgb, var(--accent) 16%, transparent))',
                            boxShadow: 'inset 2px 0 0 var(--theme-primary, var(--accent))'
                          }
                        : {})
                    },
                    children: [
                      jsxs('span', {
                        'data-slot': 'lane-col-name',
                        style: { display: 'flex', alignItems: 'center', gap: 5, minWidth: 0 },
                        children: [
                          jsx('span', {
                            'data-slot': 'lane-row-dot',
                            'aria-hidden': 'true',
                            style: {
                              width: 5,
                              height: 5,
                              borderRadius: 999,
                              flexShrink: 0,
                              marginLeft: 1,
                              marginRight: 2,
                              background: dotColor
                            }
                          }),
                          jsx('span', {
                            className: `min-w-0 truncate text-[0.8125rem] leading-[1.35] group-hover/contrib-row:text-foreground${row.needsYou > 0 || active ? ' font-semibold text-foreground' : ' text-(--ui-text-secondary)'}`,
                            children: row.title
                          }),
                          row.isCiRed
                            ? jsx('span', {
                                'data-slot': 'lane-row-ci-red',
                                title: 'Main branch CI is red',
                                style: {
                                  flexShrink: 0,
                                  padding: '0 3px',
                                  borderRadius: 3,
                                  background: 'color-mix(in srgb, #ef4444 12%, transparent)',
                                  color: '#ef4444',
                                  fontWeight: 650,
                                  fontSize: '0.56rem',
                                  lineHeight: 1.35,
                                  letterSpacing: '0.02em'
                                },
                                children: 'CI'
                              })
                            : null,
                          row.isBurstActive
                            ? jsx('span', {
                                'data-slot': 'lane-row-burst',
                                title: row.concAttr?.tooltip || (row.concAttr?.restoreCap != null && row.maxSlots != null ? `BURST ${row.concAttr.restoreCap}→${row.maxSlots}` : 'Elastic burst active'),
                                style: {
                                  flexShrink: 0,
                                  padding: '0 3px',
                                  borderRadius: 3,
                                  background: 'color-mix(in srgb, #06b6d4 10%, transparent)',
                                  color: '#06b6d4',
                                  fontWeight: 650,
                                  fontSize: '0.56rem',
                                  fontVariantNumeric: 'tabular-nums',
                                  lineHeight: 1.35
                                },
                                children: row.concAttr?.restoreCap != null && row.maxSlots != null
                                  ? `${row.concAttr.restoreCap}→${row.maxSlots}`
                                  : '↑'
                              })
                            : null,
                          row.isThrottled
                            ? jsx('span', {
                                'data-slot': 'lane-row-throttled',
                                style: {
                                  flexShrink: 0,
                                  color: '#f59e0b',
                                  opacity: 0.9,
                                  fontWeight: 600,
                                  fontSize: '0.575rem',
                                  lineHeight: 1.35
                                },
                                children: 'throt'
                              })
                            : row.isPaused
                              ? jsx('span', {
                                  'data-slot': 'lane-row-paused',
                                  style: {
                                    flexShrink: 0,
                                    color: '#f59e0b',
                                    opacity: 0.85,
                                    fontWeight: 600,
                                    fontSize: '0.58rem'
                                  },
                                  children: 'pause'
                                })
                              : null
                        ]
                      }),
                      jsx('span', {
                        'data-slot': 'lane-col-run',
                        style: row.running > 0
                          ? cellNumStyle(row.isThrottled ? '#f59e0b' : '#22c55e', 650, 1)
                          : cellNumStyle(C.muted, 400, 0.45),
                        children: String(row.running)
                      }),
                      jsx('span', {
                        'data-slot': 'lane-col-max',
                        style: row.isThrottled
                          ? cellNumStyle('#f59e0b', 700, 1)
                          : row.isBurstActive
                            ? cellNumStyle('#06b6d4', 700, 1)
                            : cellNumStyle(C.muted, 400, row.maxSlots != null ? 0.85 : 0.4),
                        children: row.maxSlots != null ? String(row.maxSlots) : '—'
                      }),
                      jsx('span', {
                        'data-slot': 'lane-col-total',
                        style: row.openTasks > 0
                          ? cellNumStyle('var(--ui-text-secondary, var(--foreground))', 500, 0.92)
                          : cellNumStyle(C.muted, 400, 0.4),
                        children: String(row.openTasks)
                      }),
                      jsx('span', {
                        'data-slot': 'lane-col-asks',
                        style: row.needsYou > 0
                          ? cellNumStyle(asksStale ? '#f59e0b' : '#ef4444', 700, asksStale ? 0.85 : 1)
                          : cellNumStyle(C.muted, 400, 0.4),
                        children: row.needsYou > 0 ? String(row.needsYou) : '—'
                      }),
                      jsx('span', {
                        'data-slot': 'lane-col-tpm',
                        style: row.tokensPerMin > 0
                          ? cellNumStyle('var(--ui-text-secondary, var(--foreground))', 400, 0.92)
                          : cellNumStyle(C.muted, 400, 0.4),
                        children: tpmCell
                      })
                    ]
                  },
                  row.lane
                )
                return mainRow
              })
            ]
          })
        : null
    ]
  })
}

// ── Horizontal Mail Top-Drawer (`inbox:needs-you-drawer`) ───────────────────

const DRAWER_CAT_LABELS = {
  all: 'All',
  decisions: 'Decisions & PRs',
  proposals: 'Proposals',
  handson: 'Hands-On',
  tweets: 'Tweets'
}

export function HorizontalMailDrawer({ store }) {
  const attention = useValue(store.$attention)
  const selectedUid = useValue(store.$selectedUid)
  const category = useValue(store.$category)
  const selected = useValue(store.$selected)
  const collapsed = Boolean(useValue(store.$drawerCollapsed || FALLBACK_BOOL_ATOM))
  useValue(store.$loopsData || EMPTY_LOOPS_ATOM)

  const counts = categoryCounts(attention)
  const filtered = category === 'all' ? attention : attention.filter(e => e.category === category)
  const activeEntry = filtered.find(e => e.uid === selectedUid) || filtered[0] || null

  const quickAct = (e, entry) => {
    e?.stopPropagation?.()
    if (!entry) return
    if (entry.resolvedByAgent) {
      store.dismissResolvedEntry?.(entry)
      return
    }
    if (entry.kind === 'ask') {
      if (entry.category === 'handson') void store.startVerifyAsk?.(entry)
      else if (Array.isArray(entry.choices) && entry.choices.length > 0 && entry.recommended) void store.decideAsk?.(entry, entry.recommended)
      else store.selectFromDrawer?.(entry.uid)
      return
    }
    if (entry.raw) {
      const primary = recommendedInboxAction(entry, selected)
      if (primary) {
        store.runAttentionAction?.(entry, primary)
        return
      }
    }
    store.selectFromDrawer?.(entry.uid)
  }

  const onDrawerKeyDown = e => {
    if (!e || e.defaultPrevented) return
    if (e.metaKey || e.ctrlKey || e.altKey || isInteractiveTarget(e.target)) return
    if (!filtered.length) return
    const idx = activeEntry ? filtered.findIndex(x => x.uid === activeEntry.uid) : 0
    if (e.key === 'j' || e.key === 'ArrowDown') {
      e.preventDefault()
      const next = filtered[Math.min(filtered.length - 1, idx + 1)]
      if (next) store.$selectedUid.set(next.uid)
    } else if (e.key === 'k' || e.key === 'ArrowUp') {
      e.preventDefault()
      const prev = filtered[Math.max(0, idx - 1)]
      if (prev) store.$selectedUid.set(prev.uid)
    } else if (e.key === 'Enter' && activeEntry) {
      e.preventDefault()
      store.selectFromDrawer?.(activeEntry.uid)
    }
  }

  if (collapsed) {
    return jsxs('div', {
      'data-slot': 'horizontal-mail-drawer',
      'data-collapsed': 'true',
      style: {
        display: 'flex',
        alignItems: 'center',
        gap: 8,
        height: 30,
        padding: '0 12px',
        borderBottom: `1px solid ${C.border}`,
        background: 'var(--background, transparent)',
        fontSize: '0.75rem'
      },
      children: [
        jsxs('button', {
          type: 'button',
          'data-action': 'drawer-expand',
          onClick: () => store.setDrawerCollapsed?.(false),
          style: {
            display: 'inline-flex',
            alignItems: 'center',
            gap: 6,
            border: 0,
            background: 'transparent',
            color: 'var(--foreground)',
            fontWeight: 600,
            fontSize: '0.75rem',
            cursor: 'pointer',
            padding: 0
          },
          children: [
            jsx('span', { children: '▸ Needs You' }),
            jsx('span', {
              'data-slot': 'drawer-count-badge',
              style: {
                padding: '0 6px',
                borderRadius: 999,
                background: counts.all > 0 ? C.accent : 'color-mix(in srgb, var(--foreground) 10%, transparent)',
                color: counts.all > 0 ? 'var(--accent-foreground, white)' : C.muted,
                fontSize: '0.65rem',
                fontWeight: 700,
                fontVariantNumeric: 'tabular-nums'
              },
              children: String(counts.all || 0)
            })
          ]
        }),
        jsx('span', { style: { color: C.muted, fontSize: '0.7rem' }, children: counts.all ? 'Click to expand mail queue' : 'All clear' })
      ]
    })
  }

  const drawerCategories = ['all', 'decisions', 'proposals', 'handson', 'tweets'].filter(
    catId => catId === 'all' || (counts[catId] ?? 0) > 0 || category === catId
  )

  return jsxs('div', {
    'data-slot': 'horizontal-mail-drawer',
    'data-collapsed': 'false',
    tabIndex: -1,
    onKeyDown: onDrawerKeyDown,
    style: {
      display: 'flex',
      flexDirection: 'column',
      height: '100%',
      minHeight: 0,
      background: 'var(--background, transparent)',
      borderBottom: `1px solid ${C.border}`,
      overflow: 'hidden'
    },
    children: [
      // Drawer Header + Inline Category Filter Pills + Hide Control
      jsxs('div', {
        'data-slot': 'horizontal-mail-header',
        style: {
          display: 'flex',
          alignItems: 'center',
          gap: 6,
          padding: '5px 10px',
          borderBottom: `1px solid ${C.border}`,
          flexShrink: 0,
          overflowX: 'auto'
        },
        children: [
          jsx('button', {
            type: 'button',
            'data-action': 'drawer-collapse-title',
            onClick: () => store.setDrawerCollapsed?.(true),
            style: {
              display: 'inline-flex',
              alignItems: 'center',
              gap: 4,
              border: 0,
              background: 'transparent',
              color: 'var(--foreground)',
              fontWeight: 650,
              fontSize: '0.75rem',
              cursor: 'pointer',
              padding: 0,
              whiteSpace: 'nowrap',
              flexShrink: 0
            },
            children: '▾ Needs You'
          }),
          jsx('span', {
            'data-slot': 'drawer-count-badge',
            style: {
              padding: '0 6px',
              borderRadius: 999,
              background: counts.all > 0 ? C.accent : 'color-mix(in srgb, var(--foreground) 10%, transparent)',
              color: counts.all > 0 ? 'var(--accent-foreground, white)' : C.muted,
              fontSize: '0.65rem',
              fontWeight: 700,
              fontVariantNumeric: 'tabular-nums'
            },
            children: String(counts.all || 0)
          }),
          jsx('div', {
            'data-slot': 'drawer-filter-pills',
            style: { display: 'inline-flex', alignItems: 'center', gap: 4 },
            children: drawerCategories.map(catId => {
              const c = counts[catId] ?? 0
              const active = category === catId
              return jsxs('button', {
                type: 'button',
                'data-drawer-category': catId,
                'aria-pressed': active ? 'true' : 'false',
                onClick: () => store.setCategory?.(catId),
                style: {
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 4,
                  height: 20,
                  padding: '0 7px',
                  borderRadius: 999,
                  border: `1px solid ${active ? C.accent : C.border}`,
                  background: active ? 'color-mix(in srgb, var(--accent) 14%, transparent)' : 'transparent',
                  color: active ? 'var(--foreground)' : C.muted,
                  fontSize: '0.6875rem',
                  fontWeight: active ? 650 : 500,
                  cursor: 'pointer',
                  whiteSpace: 'nowrap'
                },
                children: [
                  jsx('span', { children: DRAWER_CAT_LABELS[catId] || catId }),
                  c > 0 ? jsx('span', { style: { opacity: 0.78, fontVariantNumeric: 'tabular-nums' }, children: String(c) }) : null
                ]
              }, catId)
            })
          }),
          jsx('div', {
            style: { marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 4, flexShrink: 0 },
            children: jsx('button', {
              type: 'button',
              className: BTN,
              'data-action': 'drawer-collapse',
              title: 'Hide drawer',
              style: { height: 20, padding: '0 6px', fontSize: '0.65rem', color: C.muted },
              onClick: () => store.setDrawerCollapsed?.(true),
              children: 'Hide'
            })
          })
        ]
      }),

      // Horizontal Mail Rows
      !filtered.length
        ? jsxs('div', {
            'data-slot': 'horizontal-mail-empty',
            style: {
              flex: 1,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              gap: 10,
              padding: 12,
              fontSize: '0.78rem',
              color: C.muted
            },
            children: [
              jsx('span', { children: 'All clear — nothing waiting on you right now.' }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'drawer-open-loops',
                style: { height: 22, padding: '0 8px', fontSize: '0.7rem' },
                onClick: () => store.openLoopsPortfolio?.(),
                children: 'View Loops ↻'
              })
            ]
          })
        : jsx('div', {
            'data-slot': 'horizontal-mail-list',
            role: 'listbox',
            'aria-label': 'Needs You mail list',
            style: { flex: 1, minHeight: 0, overflowY: 'auto' },
            children: filtered.map(entry => {
              const active = Boolean(activeEntry && activeEntry.uid === entry.uid)
              const color = CAT_ACCENT[entry.category] || C.accent
              const loopMatch = store.matchLoopForEntry?.(entry)
              const fanoutTag = loopMatch?.fanout ? `Unblocks ${loopMatch.fanout}` : entry.impact
              const unread = Boolean(entry.unread || entry.kind === 'ask')
              return jsxs('div', {
                role: 'option',
                'data-slot': 'horizontal-mail-row',
                'data-uid': entry.uid,
                'aria-selected': active ? 'true' : 'false',
                onClick: () => store.selectFromDrawer?.(entry.uid),
                style: {
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                  padding: '6px 12px',
                  borderBottom: `1px solid color-mix(in srgb, ${C.border} 65%, transparent)`,
                  borderLeft: `3px solid ${active ? color : 'transparent'}`,
                  cursor: 'pointer',
                  fontSize: '0.78125rem'
                },
                children: [
                  jsx('span', {
                    'data-slot': 'mail-unread-dot',
                    style: {
                      width: 7,
                      height: 7,
                      borderRadius: '50%',
                      flexShrink: 0,
                      background: entry.resolvedByAgent ? '#22c55e' : unread ? color : 'transparent',
                      border: unread ? 'none' : `1px solid ${C.border}`
                    }
                  }),
                  jsx('span', {
                    'data-slot': 'mail-origin',
                    style: {
                      flexShrink: 0,
                      maxWidth: 185,
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap',
                      fontSize: '0.6875rem',
                      color: C.muted
                    },
                    children: `${entry.origin || 'Hermes'} · ${entry.archetypeLabel}`
                  }),
                  jsx('span', {
                    'data-slot': 'mail-title',
                    style: {
                      flex: 1,
                      minWidth: 0,
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap',
                      fontWeight: unread ? 600 : 450,
                      color: 'var(--foreground)'
                    },
                    children: entry.title
                  }),
                  fanoutTag
                    ? jsx('span', {
                        'data-slot': 'mail-impact',
                        style: {
                          flexShrink: 0,
                          padding: '1px 6px',
                          borderRadius: 999,
                          border: `1px solid ${loopMatch?.fanout ? 'color-mix(in srgb, #f59e0b 45%, transparent)' : C.border}`,
                          color: loopMatch?.fanout ? '#f59e0b' : C.muted,
                          fontSize: '0.65rem',
                          whiteSpace: 'nowrap'
                        },
                        children: fanoutTag
                      })
                    : null,
                  jsx('span', {
                    'data-slot': 'mail-age',
                    style: { flexShrink: 0, fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums', minWidth: 28, textAlign: 'right' },
                    children: ago(entry.updated_at || entry.created_at)
                  }),
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'mail-quick-action',
                    title: 'Quick action (⏎)',
                    style: { flexShrink: 0, height: 20, padding: '0 6px', fontSize: '0.6875rem' },
                    onClick: e => quickAct(e, entry),
                    children: '⏎'
                  })
                ]
              }, entry.uid)
            })
          })
    ]
  })
}

// ── Unified Repo & Campaign Progress / Loops Page (`/loops`) ────────────────

const LOOP_STATUS_COLOR = {
  done: '#22c55e',
  settled: '#22c55e',
  running: '#3b82f6',
  in_progress: '#3b82f6',
  ready: '#06b6d4',
  scheduled: '#a855f7',
  ci: '#a855f7',
  merge_queue: '#a855f7',
  blocked: '#f59e0b',
  triage: '#f59e0b',
  dep_gated: '#71717a',
  failed: '#ef4444',
  pass: '#22c55e',
  warn: '#f59e0b',
  fail: '#ef4444'
}

function loopToneColor(status) {
  return LOOP_STATUS_COLOR[str(status).toLowerCase()] || C.muted
}

export const ROLE_COLOR_MAP = {
  builder: '#3b82f6',
  vetter: '#a855f7',
  shepherd: '#06b6d4',
  judge: '#f59e0b',
  scout: '#22c55e',
  critic: '#ec4899',
  promoter: '#14b8a6',
  intake: '#6366f1',
  manager: '#6366f1',
  accelerate: '#f97316',
  retro: '#10b981'
}

export function roleColor(role) {
  return ROLE_COLOR_MAP[str(role).toLowerCase()] || '#71717a'
}

function fmtRoleMinutes(mins) {
  const m = Number(mins) || 0
  if (m >= 600) return `${Math.round(m / 60)}h`
  if (m >= 60) return `${(m / 60).toFixed(1)}h`
  if (m > 0) return `${Math.round(m)}m`
  return '0m'
}

function fmtRoleTokens(tok) {
  const t = Number(tok) || 0
  if (t >= 1_000_000) return `${(t / 1_000_000).toFixed(1)}M`
  if (t >= 1_000) return `${Math.round(t / 1_000)}K`
  return String(Math.round(t))
}

function roleMetricVal(row, metric) {
  if (!row || typeof row !== 'object') return 0
  if (metric === 'tokens') return Number(row.tokens ?? ((Number(row.input_tokens) || 0) + (Number(row.output_tokens) || 0))) || 0
  if (metric === 'cost') return Number(row.cost_usd ?? row.costUsd ?? 0) || 0
  return Number(row.active_minutes ?? row.activeMinutes ?? 0) || 0
}

function roleMetricPct(row, metric, totalVal = 0) {
  if (!row || typeof row !== 'object') return 0
  if (metric === 'tokens' && Number.isFinite(Number(row.tokens_pct))) return Number(row.tokens_pct)
  if (metric === 'cost' && Number.isFinite(Number(row.cost_pct))) return Number(row.cost_pct)
  if (metric === 'time' && Number.isFinite(Number(row.time_pct))) return Number(row.time_pct)
  if (totalVal > 0) return Math.round((roleMetricVal(row, metric) / totalVal) * 1000) / 10
  return 0
}

function RoleMixSparkline({ series = [], metric = 'time', color = '#3b82f6', width = 92, height = 22 }) {
  const pts = Array.isArray(series) ? series : []
  if (pts.length < 2) return null
  const padX = 2
  const padY = 2
  const innerW = width - padX * 2
  const innerH = height - padY * 2
  const vals = pts.map(p => Math.max(0, roleMetricVal(p, metric)))
  const maxV = Math.max(...vals, 0)
  const toX = i => padX + (i / (pts.length - 1)) * innerW
  const toY = v => (maxV > 0 ? padY + innerH - (v / maxV) * innerH : height - padY)
  const linePts = vals.map((v, i) => `${toX(i).toFixed(1)},${toY(v).toFixed(1)}`).join(' ')
  const areaPts = `${padX},${height - padY} ${linePts} ${toX(pts.length - 1).toFixed(1)},${height - padY}`
  return jsxs('svg', {
    'data-slot': 'role-mix-sparkline',
    'data-metric': metric,
    viewBox: `0 0 ${width} ${height}`,
    style: { width, height, display: 'block', flexShrink: 0 },
    children: [
      maxV > 0 ? jsx('polygon', { fill: color, fillOpacity: 0.16, points: areaPts }) : null,
      jsx('polyline', { fill: 'none', stroke: color, strokeWidth: 1.6, strokeOpacity: maxV > 0 ? 0.95 : 0.35, points: linePts })
    ]
  })
}

function RoleMixPanel({
  roleMix,
  metric = 'time',
  onMetricChange,
  title = 'Work Mix by Role (7d)',
  minimized = false,
  onToggleMinimized = null,
  windowLabel = '7d'
}) {
  const rows = Array.isArray(roleMix?.by_role) ? roleMix.by_role : []
  if (!rows.length) return null
  const totalMetric = rows.reduce((s, r) => s + roleMetricVal(r, metric), 0)
  const totals = roleMix?.totals || {}
  const sorted = [...rows].sort((a, b) => roleMetricVal(b, metric) - roleMetricVal(a, metric))
  const activeRows = sorted.filter(r => (Number(r.runs) || 0) > 0 || roleMetricVal(r, metric) > 0)
  const displayRows = activeRows.length ? activeRows : sorted
  const fullTooltip = displayRows
    .map(r => `${str(r.role)} ${roleMetricPct(r, metric, totalMetric).toFixed(1)}% (${fmtRoleMinutes(r.active_minutes)}, ${fmtRoleTokens(r.tokens)} tok, $${(Number(r.cost_usd) || 0).toFixed(2)})`)
    .join('\n')

  if (minimized) {
    const topInline = displayRows.slice(0, 4)
    return jsxs('div', {
      'data-slot': 'loops-role-mix-panel',
      'data-minimized': 'true',
      style: {
        display: 'flex',
        alignItems: 'center',
        gap: 10,
        padding: '7px 12px',
        borderRadius: 10,
        border: `1px solid ${C.border}`,
        background: 'color-mix(in srgb, var(--foreground) 2%, transparent)',
        fontSize: '0.74rem',
        fontVariantNumeric: 'tabular-nums',
        overflow: 'hidden'
      },
      children: [
        jsxs('button', {
          type: 'button',
          'data-action': 'toggle-role-mix-minimize',
          'aria-expanded': 'false',
          onClick: () => onToggleMinimized?.(),
          style: {
            display: 'inline-flex',
            alignItems: 'center',
            gap: 5,
            background: 'transparent',
            border: 'none',
            padding: 0,
            color: 'var(--foreground)',
            fontWeight: 700,
            fontSize: '0.78rem',
            cursor: 'pointer',
            whiteSpace: 'nowrap',
            flexShrink: 0
          },
          children: [
            jsx('span', { style: { color: C.muted, fontSize: '0.72rem' }, children: '▸' }),
            jsx('span', { children: title })
          ]
        }),
        jsxs('div', {
          'data-slot': 'role-mix-stacked-bar',
          title: fullTooltip,
          style: { display: 'flex', flex: '0 1 160px', minWidth: 72, height: 7, borderRadius: 999, overflow: 'hidden', background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', gap: 1 },
          children: displayRows.map(r => {
            const pct = roleMetricPct(r, metric, totalMetric)
            if (pct <= 0) return null
            return jsx('div', {
              title: `${str(r.role)}: ${pct.toFixed(1)}%`,
              style: { width: `${pct}%`, minWidth: 2, height: '100%', background: roleColor(r.role) }
            }, str(r.role))
          })
        }),
        jsx('div', {
          'data-slot': 'role-mix-inline-summary',
          title: fullTooltip,
          style: { display: 'inline-flex', alignItems: 'center', gap: 8, color: C.muted, fontSize: '0.7rem', overflow: 'hidden', whiteSpace: 'nowrap', textOverflow: 'ellipsis', flex: 1, minWidth: 0 },
          children: topInline.map(r => {
            const pct = roleMetricPct(r, metric, totalMetric)
            const pctStr = pct >= 10 ? `${Math.round(pct)}%` : `${pct.toFixed(1)}%`
            return jsxs('span', {
              style: { display: 'inline-flex', alignItems: 'center', gap: 4, flexShrink: 0 },
              children: [
                jsx('span', { style: { width: 6, height: 6, borderRadius: '50%', background: roleColor(r.role) } }),
                jsx('span', { children: `${str(r.role)} ${pctStr}` })
              ]
            }, str(r.role))
          })
        }),
        jsx('span', {
          style: { fontSize: '0.7rem', color: C.muted, whiteSpace: 'nowrap', flexShrink: 0 },
          children: `${fmtRoleMinutes(totals.active_minutes)} · ${fmtRoleTokens(totals.tokens)} tok · $${(Number(totals.cost_usd) || 0).toFixed(2)} · ${Number(totals.runs) || 0} runs`
        })
      ]
    })
  }

  return jsxs('div', {
    'data-slot': 'loops-role-mix-panel',
    'data-minimized': 'false',
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 10,
      padding: 12,
      borderRadius: 10,
      border: `1px solid ${C.border}`,
      background: 'color-mix(in srgb, var(--foreground) 2%, transparent)'
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 8 },
        children: [
          onToggleMinimized
            ? jsxs('button', {
                type: 'button',
                'data-action': 'toggle-role-mix-minimize',
                'aria-expanded': 'true',
                onClick: () => onToggleMinimized?.(),
                style: {
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 5,
                  background: 'transparent',
                  border: 'none',
                  padding: 0,
                  color: 'var(--foreground)',
                  fontWeight: 700,
                  fontSize: '0.82rem',
                  cursor: 'pointer'
                },
                children: [
                  jsx('span', { style: { color: C.muted, fontSize: '0.72rem' }, children: '▾' }),
                  jsx('span', { children: title })
                ]
              })
            : jsx('strong', { style: { fontSize: '0.82rem' }, children: title }),
          jsx('span', {
            style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
            children: `${fmtRoleMinutes(totals.active_minutes)} · ${fmtRoleTokens(totals.tokens)} tok · $${(Number(totals.cost_usd) || 0).toFixed(2)} · ${Number(totals.runs) || 0} runs`
          }),
          jsxs('div', {
            style: { marginLeft: 'auto', display: 'inline-flex', gap: 4 },
            children: [
              { id: 'time', label: 'Time' },
              { id: 'tokens', label: 'Tokens' },
              { id: 'cost', label: 'Cost' }
            ].map(opt =>
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-role-metric': opt.id,
                'aria-pressed': metric === opt.id ? 'true' : 'false',
                style: {
                  height: 22,
                  padding: '0 8px',
                  fontSize: '0.7rem',
                  ...(metric === opt.id ? ACCENT : {})
                },
                onClick: () => onMetricChange?.(opt.id),
                children: opt.label
              }, opt.id)
            )
          })
        ]
      }),

      // Stacked proportional bar
      jsxs('div', {
        'data-slot': 'role-mix-stacked-bar',
        title: fullTooltip,
        style: { display: 'flex', height: 8, borderRadius: 999, overflow: 'hidden', background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', gap: 1 },
        children: displayRows.map(r => {
          const pct = roleMetricPct(r, metric, totalMetric)
          if (pct <= 0) return null
          return jsx('div', {
            title: `${str(r.role)}: ${pct.toFixed(1)}%`,
            style: { width: `${pct}%`, minWidth: 3, height: '100%', background: roleColor(r.role) }
          }, str(r.role))
        })
      }),

      // Per-role grid with consistent columns (Role | Share | Bar | Trend | Time | Tokens | Cost | Runs)
      (() => {
        const ROLE_GRID_COLS = 'minmax(110px, 1fr) 52px 96px 96px 64px 86px 76px 74px'
        return jsx('div', {
          style: { overflowX: 'auto' },
          children: jsxs('div', {
            'data-slot': 'role-mix-grid',
            style: { display: 'flex', flexDirection: 'column', minWidth: 640 },
            children: [
              jsxs('div', {
                'data-slot': 'role-mix-header',
                style: {
                  display: 'grid',
                  gridTemplateColumns: ROLE_GRID_COLS,
                  alignItems: 'center',
                  columnGap: 10,
                  padding: '2px 0 6px',
                  borderBottom: `1px solid ${C.border}`,
                  fontSize: '0.65rem',
                  fontWeight: 650,
                  textTransform: 'uppercase',
                  letterSpacing: '0.03em',
                  color: C.muted
                },
                children: [
                  jsx('span', { children: 'Role' }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Share' }),
                  jsx('span', { children: 'Bar' }),
                  jsx('span', { children: `${windowLabel} Trend` }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Time' }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Tokens' }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Cost' }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Runs' })
                ]
              }),
              ...displayRows.map(r => {
                const rName = str(r.role)
                const col = roleColor(rName)
                const pct = roleMetricPct(r, metric, totalMetric)
                const hasSpark = Array.isArray(r.series) && r.series.length >= 2
                return jsxs('div', {
                  'data-slot': 'role-mix-row',
                  'data-role': rName,
                  style: {
                    display: 'grid',
                    gridTemplateColumns: ROLE_GRID_COLS,
                    alignItems: 'center',
                    columnGap: 10,
                    padding: '6px 0',
                    borderBottom: `1px solid color-mix(in srgb, ${C.border} 45%, transparent)`,
                    fontSize: '0.75rem',
                    fontVariantNumeric: 'tabular-nums'
                  },
                  children: [
                    jsxs('div', {
                      style: { display: 'inline-flex', alignItems: 'center', gap: 6, minWidth: 0 },
                      children: [
                        jsx('span', { style: { width: 8, height: 8, borderRadius: '50%', background: col, flexShrink: 0 } }),
                        jsx('span', { style: { fontWeight: 650, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: rName })
                      ]
                    }),
                    jsx('span', {
                      'data-slot': 'role-mix-pct',
                      style: { textAlign: 'right', fontWeight: 700, color: pct > 0 ? 'var(--foreground)' : C.muted },
                      children: `${pct.toFixed(1)}%`
                    }),
                    jsx('div', {
                      style: { width: '100%', height: 6, borderRadius: 999, overflow: 'hidden', background: 'color-mix(in srgb, var(--foreground) 10%, transparent)' },
                      children: jsx('div', { style: { width: `${Math.min(100, pct)}%`, height: '100%', background: col } })
                    }),
                    hasSpark
                      ? jsx(RoleMixSparkline, { series: r.series, metric, color: col, width: 92, height: 22 })
                      : jsx('span', { style: { width: 92, fontSize: '0.65rem', color: C.muted, textAlign: 'center' }, children: '—' }),
                    jsx('span', { style: { textAlign: 'right', fontSize: '0.72rem', color: metric === 'time' ? 'var(--foreground)' : C.muted, fontWeight: metric === 'time' ? 650 : 400, whiteSpace: 'nowrap' }, children: fmtRoleMinutes(r.active_minutes) }),
                    jsx('span', { style: { textAlign: 'right', fontSize: '0.72rem', color: metric === 'tokens' ? 'var(--foreground)' : C.muted, fontWeight: metric === 'tokens' ? 650 : 400, whiteSpace: 'nowrap' }, children: `${fmtRoleTokens(r.tokens)} tok` }),
                    jsx('span', { style: { textAlign: 'right', fontSize: '0.72rem', color: metric === 'cost' ? 'var(--foreground)' : C.muted, fontWeight: metric === 'cost' ? 650 : 400, whiteSpace: 'nowrap' }, children: `$${(Number(r.cost_usd) || 0).toFixed(2)}` }),
                    jsx('span', { style: { textAlign: 'right', fontSize: '0.72rem', color: C.muted, whiteSpace: 'nowrap' }, children: `${Number(r.runs) || 0} runs` })
                  ]
                }, rName)
              })
            ]
          })
        })
      })()
    ]
  })
}

export const ROLE_POLICY_PRESETS = [
  {
    id: 'blitz_build',
    label: 'Blitz',
    dials: { build: 'high', accelerate: 'high', retro_hygiene: 'med', judge: 'low', discover: 'off' }
  },
  {
    id: 'balanced',
    label: 'Balanced',
    dials: { build: 'med', accelerate: 'med', retro_hygiene: 'med', judge: 'med', discover: 'low' }
  },
  {
    id: 'harden_simplify',
    label: 'Harden',
    dials: { build: 'med', accelerate: 'med', retro_hygiene: 'high', judge: 'high', discover: 'off' }
  },
  {
    id: 'explore_ideate',
    label: 'Explore',
    dials: { build: 'med', accelerate: 'med', retro_hygiene: 'med', judge: 'med', discover: 'high' }
  }
]

export const ROLE_POLICY_DIALS = [
  { key: 'build', label: 'Build', hint: 'Feature & bugfix builder dispatch share & throughput' },
  { key: 'accelerate', label: 'Accelerate', hint: 'Critical-path unblocking, CI/MQ triage & graph speed' },
  { key: 'retro_hygiene', label: 'Retro & Hygiene', hint: 'Commit cadence (Off/15/10/5) + session-gotchas' },
  { key: 'judge', label: 'Judge', hint: 'Independent verification, vet & adversarial review depth' },
  { key: 'discover', label: 'Discover', hint: 'New-feature scouts & proposals cap (0/10/20/30%)' }
]

export const ROLE_POLICY_LEVELS = [
  { id: 'off', label: 'Off' },
  { id: 'low', label: 'Low' },
  { id: 'med', label: 'Med' },
  { id: 'high', label: 'High' }
]

export const ROLE_POLICY_TTLS = [
  { id: '', label: 'Always', seconds: null },
  { id: '21600', label: '6h', seconds: 21600 },
  { id: '86400', label: '24h', seconds: 86400 },
  { id: '259200', label: '72h', seconds: 259200 }
]

const ROLE_POLICY_PRESET_BY_ID = Object.fromEntries(ROLE_POLICY_PRESETS.map(p => [p.id, p]))
const DEFAULT_ROLE_POLICY_DIALS = ROLE_POLICY_PRESET_BY_ID.balanced.dials

function formatPresetLabel(id) {
  const known = ROLE_POLICY_PRESET_BY_ID[id]?.label
  if (known) return known
  return str(id)
    .split(/[_-]+/)
    .filter(Boolean)
    .map(w => w.charAt(0).toUpperCase() + w.slice(1))
    .join(' ') || id
}

function normalizePresetDials(rawDials) {
  if (!rawDials || typeof rawDials !== 'object') return null
  const out = { ...DEFAULT_ROLE_POLICY_DIALS }
  let matchedAny = false
  for (const d of ROLE_POLICY_DIALS) {
    const lv = str(rawDials[d.key] || '').trim().toLowerCase()
    if (lv === 'off' || lv === 'low' || lv === 'med' || lv === 'high') {
      out[d.key] = lv
      matchedAny = true
    }
  }
  return matchedAny ? out : null
}

export function normalizeRolePolicyPresets(rawPresets) {
  if (!rawPresets || typeof rawPresets !== 'object') return ROLE_POLICY_PRESETS
  const out = []
  const seen = new Set()
  if (Array.isArray(rawPresets)) {
    for (const item of rawPresets) {
      if (!item || typeof item !== 'object') continue
      const id = str(item.id || item.name || '').trim().toLowerCase()
      if (!id || id === 'custom' || seen.has(id)) continue
      const dials = normalizePresetDials(item.dials || item)
      if (!dials) continue
      seen.add(id)
      out.push({ id, label: str(item.label || '').trim() || formatPresetLabel(id), dials })
    }
  } else {
    for (const [rawId, val] of Object.entries(rawPresets)) {
      const id = str(rawId || '').trim().toLowerCase()
      if (!id || id === 'custom' || seen.has(id) || !val || typeof val !== 'object') continue
      const dials = normalizePresetDials(val.dials && typeof val.dials === 'object' ? val.dials : val)
      if (!dials) continue
      seen.add(id)
      out.push({ id, label: str(val.label || '').trim() || formatPresetLabel(id), dials })
    }
  }
  return out.length > 0 ? out : ROLE_POLICY_PRESETS
}

function matchRolePolicyPreset(dials, presets = ROLE_POLICY_PRESETS) {
  const list = normalizeRolePolicyPresets(presets)
  for (const preset of list) {
    if (ROLE_POLICY_DIALS.every(d => str(dials?.[d.key] || 'med').toLowerCase() === preset.dials[d.key])) {
      return preset.id
    }
  }
  return null
}

export function resolveRolePolicyState(policy, effectivePolicy, presets = null) {
  const presetList = normalizeRolePolicyPresets(presets)
  const presetById = Object.fromEntries(presetList.map(p => [p.id, p]))
  const defaultDials = presetById.balanced?.dials || DEFAULT_ROLE_POLICY_DIALS
  const src = (effectivePolicy && typeof effectivePolicy === 'object')
    ? effectivePolicy
    : ((policy && typeof policy === 'object') ? policy : null)
  const rawPreset = str(src?.preset || '').trim().toLowerCase()
  const basePreset = presetById[rawPreset] || null
  const mergedDials = {
    ...defaultDials,
    ...(basePreset ? basePreset.dials : {})
  }
  if (src?.dials && typeof src.dials === 'object') {
    for (const d of ROLE_POLICY_DIALS) {
      const lv = str(src.dials[d.key] || '').trim().toLowerCase()
      if (lv === 'off' || lv === 'low' || lv === 'med' || lv === 'high') {
        mergedDials[d.key] = lv
      }
    }
  }
  const matchedPreset = matchRolePolicyPreset(mergedDials, presetList)
  const hasExplicit = Boolean(policy && typeof policy === 'object' && (policy.preset || (policy.dials && Object.keys(policy.dials).length)))
  const isCustom = Boolean(src) && (rawPreset === 'custom' || !matchedPreset || (basePreset && matchedPreset !== basePreset.id))
  const activePreset = isCustom ? 'custom' : (matchedPreset || rawPreset || 'balanced')
  return {
    activePreset,
    dials: mergedDials,
    isCustom,
    hasExplicit
  }
}

function fmtPolicyExpiry(expiresAt) {
  const raw = str(expiresAt).trim()
  if (!raw) return ''
  const ms = Date.parse(raw)
  if (!Number.isFinite(ms)) return raw
  const remMin = Math.round((ms - Date.now()) / 60000)
  if (remMin <= 0) return 'expired'
  if (remMin < 60) return `${remMin}m left`
  const remH = Math.round(remMin / 60)
  if (remH < 48) return `${remH}h left`
  return `${Math.round(remH / 24)}d left`
}

export function isHumanConcurrencyPin(item) {
  if (!item || typeof item !== 'object') return false
  if (item.max_concurrent_runs == null) return false
  const setBy = str(item.max_concurrent_runs_set_by).trim()
  if (!setBy) return false
  const lower = setBy.toLowerCase()
  if (lower.startsWith('repopt:') || lower.startsWith('repo-manager:')) return false
  return true
}

export function parseConcurrencyRestoreCap(reason) {
  const m = /\[restore_cap=(\d+)\]/.exec(str(reason))
  if (!m) return null
  const n = Number(m[1])
  return Number.isFinite(n) && n >= 0 ? n : null
}

const _SATURATION_TIER_SPECS = {
  fix_main: ['#ef4444', 'Tier 1 (fix_main): Red main CI — repair card + read-only research_cap slots active'],
  burst_build: ['#06b6d4', 'Tier 2a (burst_build): Elastic burst capacity active while fleet is under-utilized'],
  decompose: ['#3b82f6', 'Tier 2b (decompose): Decomposing active specs to replenish ready buffer'],
  promote: ['#a855f7', 'Tier 3 (promote): Critic/promoter triage of ideas & proposed specs'],
  ideate_research: ['#10b981', 'Tier 4 (ideate_research): Rotating-lens scout research & ideation'],
  ideate: ['#10b981', 'Starved lane ideation & research refill'],
  build: [C.muted, 'Steady-state builder execution'],
  idle: [C.muted, 'Idle / within activity floor'],
  paused: ['#f59e0b', 'Lane paused']
}

export function saturationTierMeta(tier) {
  const key = str(tier).trim()
  if (!key) return null
  const spec = _SATURATION_TIER_SPECS[key]
  return {
    tier: key,
    label: key,
    color: spec ? spec[0] : C.muted,
    description: spec ? spec[1] : `Saturation tier: ${key}`
  }
}

// Parse a typed lane concurrency limit. Returns a positive integer, or null when
// the text is empty/invalid (no limit is applied; lanes default to unlimited).
export function parseLaneCapInput(value) {
  const t = str(value).trim()
  if (!/^\d+$/.test(t)) return null
  const n = Number(t)
  return Number.isSafeInteger(n) && n >= 1 ? n : null
}

export function isLaneMainCiRed({ watchMain = null, saturation = null, concAttr = null, mainState = '' } = {}) {
  const state = str(watchMain?.main_state || mainState || saturation?.main_state || '').trim().toLowerCase()
  return (
    state === 'red'
    || concAttr?.kind === 'throttle'
    || Boolean(saturation?.red_main_research_active)
    || str(saturation?.tier).trim().toLowerCase() === 'fix_main'
  )
}

export function describeConcurrencyAttribution(item, saturation = null) {
  const cap = parseMaxCap(item?.max_concurrent_runs ?? saturation?.cap)
  const setBy = str(item?.max_concurrent_runs_set_by ?? saturation?.set_by ?? '').trim()
  const reason = str(item?.max_concurrent_runs_reason ?? saturation?.set_reason ?? '').trim()
  const expiresAt = str(item?.max_concurrent_runs_expires_at ?? '').trim()
  const restoreCap = parseMaxCap(saturation?.restore_cap) ?? parseConcurrencyRestoreCap(reason)
  const humanPin = isHumanConcurrencyPin({ max_concurrent_runs: cap, max_concurrent_runs_set_by: setBy })
  const lowerActor = setBy.toLowerCase()
  const isRedMainThrottle = /red_main_cap/i.test(reason) || (lowerActor === 'repopt:watch-main' && !/restore|green/i.test(reason))
  const isRestored = lowerActor === 'repopt:saturate-restore' || (lowerActor === 'repopt:watch-main' && /restore|green/i.test(reason))
  const burstByActor = lowerActor === 'repopt:saturate' || /saturation_burst/i.test(reason)
  const burstFromSat = Boolean(saturation?.burst_active) && !setBy && !isRedMainThrottle && !isRestored
  const burstActive = !humanPin && !isRedMainThrottle && !isRestored && (burstByActor || burstFromSat) && (restoreCap === null || cap === null || cap > restoreCap)
  const mk = (kind, color, badgeLabel, tipLines, actorOverride = setBy, isBurst = false, emptyTip = '') => ({
    kind, cap, setBy: actorOverride, reason, expiresAt, restoreCap, burstActive: isBurst, color, badgeLabel,
    tooltip: tipLines.length ? tipLines.filter(Boolean).join(' · ') : emptyTip
  })

  if (humanPin) {
    return mk('human', '#f59e0b', `Human ceiling: ${cap} (${setBy})`, [
      `Human ceiling: max_concurrent_runs=${cap} pinned by ${setBy}`,
      reason ? `Reason: ${reason}` : '',
      expiresAt ? `Expires: ${expiresAt}` : 'No TTL (persists until cleared)',
      'repopt:saturate elastic burst & watch-main auto-throttle defer to human ceilings'
    ])
  }
  if (isRedMainThrottle) {
    return mk('throttle', '#ef4444', `CI Guard${cap !== null ? ` ${cap}` : ''}${restoreCap !== null ? ` [restore_cap=${restoreCap}]` : ''}`, [
      'Red-main CI throttle by repopt:watch-main',
      cap !== null ? `cap=${cap}` : '',
      restoreCap !== null ? `[restore_cap=${restoreCap}] (restores on green main)` : '',
      reason ? `reason=${reason}` : ''
    ], setBy || 'repopt:watch-main')
  }
  if (isRestored) {
    return mk('restored', C.muted, cap !== null ? `Restored cap ${cap}` : 'Restored cap', [
      lowerActor === 'repopt:watch-main'
        ? 'Restored after green main by repopt:watch-main'
        : 'Restored from elastic burst by repopt:saturate-restore',
      cap !== null ? `cap=${cap}` : '',
      reason ? `reason=${reason}` : ''
    ])
  }
  if (burstActive) {
    return mk('burst', '#06b6d4', restoreCap !== null && cap !== null ? `BURST ${restoreCap}→${cap} [restore_cap=${restoreCap}]` : 'BURST · repopt:saturate', [
      'Elastic burst by repopt:saturate',
      cap !== null ? `cap=${cap}` : '',
      restoreCap !== null ? `[restore_cap=${restoreCap}] (steps down to ${restoreCap} at ≥85% fleet utilization)` : '',
      saturation?.tier ? `tier=${str(saturation.tier)}` : '',
      reason ? `reason=${reason}` : ''
    ], setBy || 'repopt:saturate', true)
  }
  return mk('default', C.muted, '', cap !== null ? [
    `Max concurrency ceiling: ${cap}`,
    setBy ? `set by ${setBy}` : '',
    restoreCap !== null ? `[restore_cap=${restoreCap}]` : '',
    reason || ''
  ] : [], setBy, false, 'Uncapped concurrency')
}

function renderSaturationPills({
  isDetail = false,
  lane = '',
  hasLoop = true,
  missingLane = false,
  isPaused = false,
  running = 0,
  ready = 0,
  hasMaxCap = false,
  maxCap = 0,
  utilPct = null,
  showUtilPill = false,
  isStarved = false,
  isBurstActive = false,
  concAttr = null,
  tierMeta = null,
  floorVal = null,
  researchCapVal = null,
  isRedMain = false,
  hasBacklog = false,
  saturation = null,
  refillBusy = false,
  actionBusy = '',
  onRefill = null
}) {
  const pfx = isDetail ? 'detail' : 'loop'
  const laneAttr = isDetail ? {} : { 'data-lane': lane }
  const tokenBase = {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 3,
    fontSize: '0.63rem',
    fontVariantNumeric: 'tabular-nums',
    whiteSpace: 'nowrap',
    lineHeight: 1.35
  }
  const bIdeas = Number(saturation?.ideas_count ?? 0) || 0
  const bProp = Number(saturation?.proposed_count ?? 0) || 0
  const bAct = Number(saturation?.active_specs_count ?? 0) || 0

  return [
    isStarved && hasLoop && !missingLane
      ? jsx('button', {
          type: 'button',
          className: BTN,
          'data-slot': `${pfx}-refill-btn`,
          'data-action': 'refill-lane',
          'data-lane': lane,
          title: isDetail ? `Run repopt saturate for ${lane}` : `Refill ${lane} via repopt saturate`,
          disabled: Boolean(actionBusy),
          onClick: e => {
            e?.stopPropagation?.()
            void onRefill?.()
          },
          style: {
            height: 16,
            padding: '0 6px',
            borderRadius: 4,
            fontSize: '0.6rem',
            fontWeight: 600,
            whiteSpace: 'nowrap',
            border: '1px solid color-mix(in srgb, var(--foreground) 16%, transparent)',
            background: 'transparent',
            color: 'var(--theme-primary, var(--accent))'
          },
          children: refillBusy ? 'Refilling…' : 'Refill'
        }, 'refill')
      : null,
    !isDetail && isBurstActive
      ? jsx('span', {
          'data-slot': 'loop-burst-pill',
          'data-lane': lane,
          'data-restore-cap': concAttr?.restoreCap != null ? String(concAttr.restoreCap) : undefined,
          title: concAttr?.tooltip || '',
          style: { ...tokenBase, padding: '0 4px', borderRadius: 4, background: 'color-mix(in srgb, #06b6d4 10%, transparent)', color: '#06b6d4', fontWeight: 650 },
          children: concAttr?.restoreCap != null && hasMaxCap ? `BURST ${concAttr.restoreCap}→${maxCap}` : 'BURST'
        }, 'burst')
      : null,
    showUtilPill
      ? jsx('span', {
          'data-slot': `${pfx}-utilization-pill`,
          ...laneAttr,
          title: `Aurora lane utilization: ${running} / ${maxCap} active (${utilPct ?? 0}%)`,
          style: { ...tokenBase, color: running > 0 ? '#22c55e' : C.muted, fontWeight: 550 },
          children: `${running}/${maxCap} (${utilPct ?? 0}%)`
        }, 'util')
      : null,
    tierMeta
      ? jsx('span', {
          'data-slot': `${pfx}-tier-pill`,
          ...laneAttr,
          'data-tier': tierMeta.tier,
          title: tierMeta.description,
          style: {
            ...tokenBase,
            color: tierMeta.tier === 'fix_main' ? '#ef4444' : C.muted,
            fontWeight: tierMeta.tier === 'fix_main' ? 650 : 500
          },
          children: isDetail ? `tier: ${tierMeta.label}` : tierMeta.label
        }, 'tier')
      : null,
    floorVal !== null
      ? jsx('span', {
          'data-slot': `${pfx}-floor-pill`,
          ...laneAttr,
          'data-floor-met': isStarved ? 'false' : 'true',
          title: `Activity floor: ${running} running + ${ready} ready ${isStarved ? '<' : '≥'} floor ${floorVal}`,
          style: { ...tokenBase, color: C.muted, fontWeight: 500 },
          children: `floor ${floorVal}`
        }, 'floor')
      : null,
    researchCapVal !== null
      ? jsx('span', {
          'data-slot': `${pfx}-research-cap-pill`,
          ...laneAttr,
          'data-red-main': isRedMain ? 'true' : 'false',
          title: isRedMain
            ? `Read-only research slots kept active while main is red (up to ${researchCapVal} non-merging promote/scout cards)`
            : `Read-only research slot cap: ${researchCapVal}`,
          style: {
            ...tokenBase,
            padding: isRedMain && researchCapVal > 0 ? '0 4px' : 0,
            borderRadius: isRedMain && researchCapVal > 0 ? 4 : 0,
            background: isRedMain && researchCapVal > 0 ? 'color-mix(in srgb, #14b8a6 10%, transparent)' : 'transparent',
            color: isRedMain && researchCapVal > 0 ? '#14b8a6' : C.muted,
            fontWeight: isRedMain && researchCapVal > 0 ? 650 : 500
          },
          children: isDetail && isRedMain && researchCapVal > 0 ? `R:${researchCapVal} · red-main active` : `R:${researchCapVal}`
        }, 'rcap')
      : null,
    hasBacklog
      ? jsx('span', {
          'data-slot': `${pfx}-backlog-pill`,
          ...laneAttr,
          ...(isDetail ? {} : { 'data-ideas': String(bIdeas), 'data-proposed': String(bProp), 'data-active-specs': String(bAct) }),
          title: `Backlog depth (ideas / proposed / active): ${bIdeas} ideas / ${bProp} proposed specs / ${bAct} active specs`,
          style: { ...tokenBase, color: C.muted, fontWeight: 500 },
          children: `backlog ${bIdeas}/${bProp}/${bAct}`
        }, 'backlog')
      : null
  ]
}

const GUARDIAN_MODE_LABELS = { auto: 'Auto', advise: 'Advise', off: 'Off' }

export function summarizeLaneGuardian(laneObj) {
  const src = (laneObj && typeof laneObj === 'object')
    ? ((laneObj.guardian && typeof laneObj.guardian === 'object' && ('guardian_mode' in laneObj.guardian || 'guardian_state' in laneObj.guardian))
        ? laneObj.guardian
        : ((laneObj.lane_summary && typeof laneObj.lane_summary === 'object' && ('guardian_mode' in laneObj.lane_summary || 'guardian_state' in laneObj.lane_summary))
            ? laneObj.lane_summary
            : laneObj))
    : {}
  const rawMode = str(src?.guardian_mode || 'advise').trim().toLowerCase()
  const mode = (rawMode === 'off' || rawMode === 'advise' || rawMode === 'auto') ? rawMode : 'advise'
  const state = (src?.guardian_state && typeof src.guardian_state === 'object') ? src.guardian_state : {}

  const rawAnomalies = Array.isArray(state.anomalies) ? state.anomalies : []
  const anomalies = rawAnomalies.filter(a => a && typeof a === 'object')

  const rawSuggestions = Array.isArray(state.pending_suggestions)
    ? state.pending_suggestions
    : (Array.isArray(state.suggestions) ? state.suggestions : [])
  const suggestions = rawSuggestions.filter(s => {
    if (!s || typeof s !== 'object') return false
    const st = str(s.status).trim().toLowerCase()
    return st !== 'applied' && st !== 'dismissed'
  })

  const rawActions = Array.isArray(state.recent_actions)
    ? state.recent_actions
    : (Array.isArray(state.actions) ? state.actions : [])
  const recentActions = rawActions.filter(a => a && typeof a === 'object')

  const retroObj = (state.retro_meter && typeof state.retro_meter === 'object')
    ? state.retro_meter
    : ((state.retro && typeof state.retro === 'object') ? state.retro : {})

  const activeAccelerateCardId = str(
    state.active_accelerate_card_id ?? state.activeAccelerateCardId ?? retroObj.active_accelerate_card_id ?? ''
  ).trim() || null
  const activeRetroCardId = str(
    state.active_retro_card_id ?? state.activeRetroCardId ?? retroObj.active_retro_card_id ?? ''
  ).trim() || null

  const retroCommits = Number(
    state.retro_commits ?? state.commits_since_retro ?? state.settled_since_retro ?? retroObj.commits_since_retro ?? retroObj.commits ?? retroObj.settled ?? 0
  ) || 0
  const retroCommitThreshold = Number(
    state.retro_commit_threshold ?? state.commit_threshold ?? retroObj.commit_threshold ?? retroObj.settled_threshold ?? 15
  ) || 15
  const retroFriction = Number(
    state.retro_friction ?? state.friction_events ?? state.friction_since_retro ?? retroObj.friction_runs_24h ?? retroObj.friction ?? 0
  ) || 0
  const retroFrictionThreshold = Number(
    state.retro_friction_threshold ?? state.friction_threshold ?? retroObj.friction_threshold ?? 4
  ) || 4

  const rawStatus = str(state.status || '').trim().toLowerCase()
  const status = rawStatus === 'accelerating' || rawStatus === 'retro_running'
    ? rawStatus
    : (activeAccelerateCardId ? 'accelerating' : (activeRetroCardId ? 'retro_running' : (rawStatus || 'healthy')))

  const anomalyCount = anomalies.length
  const suggestionCount = suggestions.length

  let label = 'Healthy'
  let tone = 'ok'
  if (mode === 'off') {
    label = 'Guardian off'
    tone = 'muted'
  } else if (status === 'accelerating') {
    label = 'Accelerating'
    tone = 'info'
  } else if (status === 'retro_running') {
    label = 'Retro running'
    tone = 'info'
  } else if (anomalyCount > 0 || suggestionCount > 0) {
    const n = Math.max(anomalyCount, suggestionCount)
    label = `${n} drag signal${n === 1 ? '' : 's'}`
    tone = 'warn'
  }

  return {
    mode,
    status,
    label,
    tone,
    anomalyCount,
    suggestionCount,
    retroCommits,
    retroCommitThreshold,
    retroFriction,
    retroFrictionThreshold,
    anomalies,
    suggestions,
    recentActions,
    activeAccelerateCardId,
    activeRetroCardId
  }
}

function guardianToneColor(tone) {
  if (tone === 'warn') return '#f59e0b'
  if (tone === 'info') return '#3b82f6'
  if (tone === 'muted') return C.muted
  return '#22c55e'
}

export function LaneGuardianPill({ lane = '', guardian = null, summary = null, compact = false }) {
  const s = summary || summarizeLaneGuardian(guardian)
  const color = guardianToneColor(s.tone)
  const modeTag = GUARDIAN_MODE_LABELS[s.mode] || 'Advise'
  const laneKey = str(lane).trim()
  const isAlert = s.tone === 'warn' || s.tone === 'info'
  if (compact) {
    const compactLabel = s.tone === 'ok'
      ? 'guardian ok'
      : (s.tone === 'muted'
          ? 'guardian off'
          : s.label.replace(/ drag signals?$/, ' drag'))
    return jsxs('span', {
      'data-testid': 'lane-guardian-pill',
      'data-slot': 'lane-guardian-pill',
      'data-lane': laneKey || undefined,
      'data-guardian-mode': s.mode,
      'data-guardian-tone': s.tone,
      title: `Lane Guardian: ${s.label} (${modeTag})`,
      style: {
        display: 'inline-flex',
        alignItems: 'center',
        gap: 4,
        color: isAlert ? color : C.muted,
        opacity: s.tone === 'muted' ? 0.65 : 1,
        fontSize: '0.63rem',
        fontWeight: isAlert ? 600 : 500,
        fontVariantNumeric: 'tabular-nums',
        whiteSpace: 'nowrap',
        lineHeight: 1.35
      },
      children: [
        jsx('span', { style: { width: 4.5, height: 4.5, borderRadius: '50%', background: color, opacity: isAlert ? 1 : 0.65, flexShrink: 0 } }),
        jsx('span', { children: compactLabel })
      ]
    })
  }
  return jsxs('span', {
    'data-testid': 'lane-guardian-pill',
    'data-slot': 'lane-guardian-pill',
    'data-lane': laneKey || undefined,
    'data-guardian-mode': s.mode,
    'data-guardian-tone': s.tone,
    title: `Lane Guardian: ${s.label} (${modeTag})`,
    style: {
      display: 'inline-flex',
      alignItems: 'center',
      gap: 4,
      padding: '1px 7px',
      borderRadius: 999,
      border: `1px solid color-mix(in srgb, ${color} ${isAlert ? 38 : 24}%, transparent)`,
      background: `color-mix(in srgb, ${color} ${isAlert ? 9 : 5}%, transparent)`,
      color: isAlert ? color : C.muted,
      fontSize: '0.63rem',
      fontWeight: isAlert ? 650 : 550,
      fontVariantNumeric: 'tabular-nums',
      whiteSpace: 'nowrap'
    },
    children: [
      jsx('span', { style: { width: 5, height: 5, borderRadius: '50%', background: color, flexShrink: 0 } }),
      jsx('span', { children: s.label }),
      jsx('span', {
        style: {
          opacity: 0.72,
          paddingLeft: 3,
          borderLeft: `1px solid color-mix(in srgb, ${color} 28%, transparent)`,
          fontSize: '0.6rem',
          fontWeight: 550
        },
        children: modeTag
      })
    ]
  })
}

export function LaneGuardianPanel({
  lane,
  guardian = null,
  busy = '',
  onUpdateMode,
  onTrigger,
  onApplySuggestion,
  onDismissSuggestion
}) {
  const laneKey = str(lane).trim()
  const s = summarizeLaneGuardian(guardian)
  const isBusy = Boolean(busy) && str(busy).startsWith('guardian')
  const accelDisabled = isBusy || s.status === 'accelerating' || Boolean(s.activeAccelerateCardId)
  const retroDisabled = isBusy || s.status === 'retro_running' || Boolean(s.activeRetroCardId)
  const commitPct = Math.min(100, Math.round((s.retroCommits / Math.max(1, s.retroCommitThreshold)) * 100))
  const frictionPct = Math.min(100, Math.round((s.retroFriction / Math.max(1, s.retroFrictionThreshold)) * 100))
  const recentList = s.recentActions.slice(0, 5)
  const modes = [
    { id: 'auto', label: 'Auto' },
    { id: 'advise', label: 'Advise' },
    { id: 'off', label: 'Off' }
  ]

  return jsxs('div', {
    'data-testid': 'lane-guardian-panel',
    'data-slot': 'lane-guardian-panel',
    'data-lane': laneKey,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 7,
      padding: '8px 10px',
      borderRadius: 8,
      border: `1px solid ${C.border}`,
      background: 'color-mix(in srgb, var(--foreground) 2%, transparent)',
      fontSize: '0.73rem'
    },
    children: [
      // Header: Title + Status Pill + Mode Segmented Control + Trigger Buttons
      jsxs('div', {
        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
        children: [
          jsx('span', {
            style: { fontSize: '0.7rem', fontWeight: 700, color: C.muted, textTransform: 'uppercase', letterSpacing: '0.03em' },
            children: 'Lane Guardian'
          }),
          jsx(LaneGuardianPill, { lane: laneKey, summary: s }),
          jsxs('div', {
            'data-slot': 'guardian-mode-control',
            role: 'group',
            'aria-label': `Guardian mode for ${laneKey}`,
            style: {
              display: 'inline-flex',
              alignItems: 'center',
              gap: 2,
              padding: 2,
              borderRadius: 6,
              border: `1px solid ${C.border}`,
              background: 'color-mix(in srgb, var(--foreground) 3%, transparent)'
            },
            children: modes.map(m => {
              const selected = s.mode === m.id
              return jsx('button', {
                type: 'button',
                className: BTN,
                disabled: isBusy,
                'data-action': 'guardian-mode',
                'data-mode': m.id,
                'data-lane': laneKey,
                'aria-pressed': selected ? 'true' : 'false',
                style: {
                  height: 20,
                  padding: '0 7px',
                  fontSize: '0.66rem',
                  border: 'none',
                  borderRadius: 4,
                  ...(selected ? ACCENT : { background: 'transparent', color: C.muted })
                },
                onClick: () => { if (!selected) void onUpdateMode?.(laneKey, { guardian_mode: m.id }) },
                children: m.label
              }, m.id)
            })
          }),
          jsxs('div', {
            style: { marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 5 },
            children: [
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-testid': 'guardian-trigger-accelerate',
                'data-action': 'guardian-trigger-accelerate',
                'data-lane': laneKey,
                disabled: accelDisabled,
                onClick: () => void onTrigger?.(laneKey, 'accelerate'),
                style: { height: 22, padding: '0 8px', fontSize: '0.68rem', opacity: accelDisabled ? 0.55 : 1 },
                children: s.status === 'accelerating' ? 'Accelerating…' : 'Accelerate now'
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-testid': 'guardian-trigger-retro',
                'data-action': 'guardian-trigger-retro',
                'data-lane': laneKey,
                disabled: retroDisabled,
                onClick: () => void onTrigger?.(laneKey, 'retro'),
                style: { height: 22, padding: '0 8px', fontSize: '0.68rem', opacity: retroDisabled ? 0.55 : 1 },
                children: s.status === 'retro_running' ? 'Retro running…' : 'Retro now'
              })
            ]
          })
        ]
      }),

      // Retro Trigger Meter
      jsxs('div', {
        'data-slot': 'guardian-retro-meter',
        style: { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 8, fontSize: '0.68rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
        children: [
          jsx('span', {
            children: `Retro: ${s.retroCommits} / ${s.retroCommitThreshold} settled · ${s.retroFriction} / ${s.retroFrictionThreshold} friction`
          }),
          jsxs('div', {
            style: { display: 'inline-flex', alignItems: 'center', gap: 4, flex: '1 1 120px', maxWidth: 200 },
            children: [
              jsx('div', {
                title: `Settled: ${s.retroCommits}/${s.retroCommitThreshold}`,
                style: { flex: 1, height: 4, borderRadius: 999, background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', overflow: 'hidden' },
                children: jsx('div', { style: { width: `${commitPct}%`, height: '100%', background: commitPct >= 100 ? '#f59e0b' : '#10b981' } })
              }),
              jsx('div', {
                title: `Friction: ${s.retroFriction}/${s.retroFrictionThreshold}`,
                style: { flex: 1, height: 4, borderRadius: 999, background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', overflow: 'hidden' },
                children: jsx('div', { style: { width: `${frictionPct}%`, height: '100%', background: frictionPct >= 100 ? '#ef4444' : '#f59e0b' } })
              })
            ]
          })
        ]
      }),
      // Active Anomalies (Bottlenecks)
      s.anomalies.length > 0
        ? jsxs('div', {
            'data-slot': 'guardian-anomalies',
            style: { display: 'flex', flexDirection: 'column', gap: 4 },
            children: [
              jsx('span', { style: { fontSize: '0.65rem', fontWeight: 650, color: '#f59e0b', textTransform: 'uppercase' }, children: `Bottlenecks (${s.anomalies.length})` }),
              ...s.anomalies.map((a, idx) => {
                const fanout = Number(a.fanout ?? a.downstream_count ?? 0) || 0
                const blocker = str(a.root_blocker ?? a.card_id ?? a.blocker ?? '').trim()
                const textLabel = str(a.summary || a.title || a.message || a.kind || 'Drag signal')
                return jsxs('div', {
                  'data-slot': 'guardian-anomaly-item',
                  style: {
                    display: 'flex',
                    alignItems: 'center',
                    gap: 6,
                    flexWrap: 'wrap',
                    padding: '4px 7px',
                    borderRadius: 6,
                    border: '1px solid color-mix(in srgb, #f59e0b 40%, transparent)',
                    background: 'color-mix(in srgb, #f59e0b 8%, transparent)',
                    fontSize: '0.7rem'
                  },
                  children: [
                    jsx('span', { style: { flex: 1, minWidth: 0 }, children: textLabel }),
                    blocker ? jsx('code', { style: { fontSize: '0.64rem', color: C.muted }, children: blocker }) : null,
                    fanout > 0
                      ? jsx('span', {
                          style: { padding: '0 5px', borderRadius: 999, border: '1px solid color-mix(in srgb, #f59e0b 55%, transparent)', color: '#f59e0b', fontSize: '0.62rem', fontWeight: 700 },
                          children: `fanout ${fanout}`
                        })
                      : null
                  ]
                }, str(a.id || idx))
              })
            ]
          })
        : null,
      // Pending Suggestions
      s.suggestions.length > 0
        ? jsxs('div', {
            'data-slot': 'guardian-suggestions',
            style: { display: 'flex', flexDirection: 'column', gap: 4 },
            children: [
              jsx('span', { style: { fontSize: '0.65rem', fontWeight: 650, color: C.muted, textTransform: 'uppercase' }, children: `Pending Suggestions (${s.suggestions.length})` }),
              ...s.suggestions.map((sg, idx) => {
                const sid = str(sg.id || sg.suggestion_id || `s-${idx}`)
                const isManual = str(sg.action || sg.kind || '').toLowerCase() === 'manual' || sg.manual === true || sg.auto_applicable === false
                const titleTxt = str(sg.summary || sg.title || sg.description || sid)
                return jsxs('div', {
                  'data-slot': 'guardian-suggestion-item',
                  'data-suggestion-id': sid,
                  style: {
                    display: 'flex',
                    alignItems: 'center',
                    gap: 6,
                    flexWrap: 'wrap',
                    padding: '4px 7px',
                    borderRadius: 6,
                    border: `1px solid ${C.border}`,
                    background: 'color-mix(in srgb, var(--foreground) 3%, transparent)',
                    fontSize: '0.7rem'
                  },
                  children: [
                    jsx('span', { style: { flex: 1, minWidth: 0 }, children: titleTxt }),
                    !isManual
                      ? jsx('button', {
                          type: 'button',
                          className: BTN,
                          'data-action': 'guardian-apply-suggestion',
                          'data-suggestion-id': sid,
                          'data-lane': laneKey,
                          disabled: isBusy,
                          onClick: () => void onApplySuggestion?.(laneKey, sid),
                          style: { ...ACCENT, height: 20, padding: '0 7px', fontSize: '0.65rem' },
                          children: 'Apply'
                        })
                      : null,
                    jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'guardian-dismiss-suggestion',
                      'data-suggestion-id': sid,
                      'data-lane': laneKey,
                      disabled: isBusy,
                      onClick: () => void onDismissSuggestion?.(laneKey, sid),
                      style: { height: 20, padding: '0 7px', fontSize: '0.65rem', color: C.muted },
                      children: 'Dismiss'
                    })
                  ]
                }, sid)
              })
            ]
          })
        : null,
      // Recent Guardian Actions (last 5)
      recentList.length > 0
        ? jsxs('div', {
            'data-slot': 'guardian-recent-actions',
            style: { display: 'flex', flexDirection: 'column', gap: 3, paddingTop: 2, borderTop: `1px solid color-mix(in srgb, ${C.border} 50%, transparent)` },
            children: [
              jsx('span', { style: { fontSize: '0.63rem', fontWeight: 650, color: C.muted, textTransform: 'uppercase' }, children: 'Recent Actions' }),
              ...recentList.map((act, idx) => {
                const outcome = str(act.outcome || act.status || 'ok').trim().toLowerCase()
                const outColor = outcome === 'failed' || outcome === 'error' ? '#ef4444' : (outcome === 'skipped' || outcome === 'dismissed' ? C.muted : '#22c55e')
                const ts = str(act.at || act.timestamp || act.created_at || '').trim()
                return jsxs('div', {
                  'data-slot': 'guardian-recent-action-item',
                  style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.67rem', color: C.muted },
                  children: [
                    jsx('span', { style: { flex: 1, color: 'var(--foreground)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: str(act.summary || act.title || act.action || 'Action') }),
                    ts ? jsx('span', { style: { fontSize: '0.62rem', fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap' }, children: ts }) : null,
                    jsx('span', {
                      style: {
                        padding: '0 5px',
                        borderRadius: 999,
                        border: `1px solid color-mix(in srgb, ${outColor} 50%, transparent)`,
                        color: outColor,
                        fontSize: '0.6rem',
                        fontWeight: 650,
                        whiteSpace: 'nowrap'
                      },
                      children: outcome
                    })
                  ]
                }, str(act.id || idx))
              })
            ]
          })
        : null
    ]
  })
}
function fmtShortPinExpiry(expiresAt) {
  const raw = str(expiresAt).trim()
  if (!raw) return ''
  const ms = Date.parse(raw)
  if (!Number.isFinite(ms)) return raw
  const remMin = Math.round((ms - Date.now()) / 60000)
  if (remMin > 0 && remMin < 60) return `in ${remMin}m`
  if (remMin >= 60 && remMin < 48 * 60) return `in ${Math.round(remMin / 60)}h`
  if (remMin >= 48 * 60) return `in ${Math.round(remMin / 1440)}d`
  return new Date(ms).toISOString().slice(11, 16) + 'Z'
}
export function RolePolicyControlBar({
  lane,
  policy = null,
  effectivePolicy = null,
  setBy = null,
  setAt = null,
  expiresAt = null,
  presets = null,
  rolePolicyPresets = null,
  onSave,
  compact = false,
  defaultExpanded = false
}) {
  const laneKey = str(lane).trim()
  const [expanded, setExpanded] = useState(Boolean(defaultExpanded))
  const [ttlId, setTtlId] = useState('')
  const [optimistic, setOptimistic] = useState(null)
  const [saving, setSaving] = useState(false)
  const [errMsg, setErrMsg] = useState('')
  const presetList = normalizeRolePolicyPresets(presets ?? rolePolicyPresets)
  const defaultDials = presetList.find(p => p.id === 'balanced')?.dials || DEFAULT_ROLE_POLICY_DIALS
  const baseState = resolveRolePolicyState(policy, effectivePolicy, presetList)
  const activePreset = optimistic ? optimistic.activePreset : baseState.activePreset
  const activeDials = optimistic ? optimistic.dials : baseState.dials
  const isCustom = optimistic ? optimistic.isCustom : baseState.isCustom
  const hasExplicit = optimistic ? !optimistic.cleared : baseState.hasExplicit
  const expiryTxt = optimistic?.cleared ? '' : fmtPolicyExpiry(expiresAt)
  const currentTtlSeconds = () => {
    const found = ROLE_POLICY_TTLS.find(t => t.id === ttlId)
    return found ? found.seconds : null
  }
  const commitPolicy = async (nextOptimistic, payload) => {
    if (!laneKey || typeof onSave !== 'function' || saving) return
    setOptimistic(nextOptimistic)
    setSaving(true)
    setErrMsg('')
    try {
      await onSave(laneKey, payload)
      setOptimistic(null)
    } catch (e) {
      setOptimistic(null)
      setErrMsg(str(e?.message || e || 'Failed to save role policy'))
    } finally {
      setSaving(false)
    }
  }
  const handlePresetClick = presetObj => {
    const nextDials = { ...presetObj.dials }
    const ttlSeconds = currentTtlSeconds()
    const payload = {
      preset: presetObj.id,
      ...(ttlSeconds ? { ttl_seconds: ttlSeconds } : {})
    }
    void commitPolicy(
      { activePreset: presetObj.id, dials: nextDials, isCustom: false, cleared: false },
      payload
    )
  }
  const handleDialClick = (dialKey, levelId) => {
    const nextDials = { ...activeDials, [dialKey]: levelId }
    const matched = matchRolePolicyPreset(nextDials, presetList)
    const nextPreset = matched || 'custom'
    const ttlSeconds = currentTtlSeconds()
    const payload = {
      preset: nextPreset,
      dials: nextDials,
      ...(ttlSeconds ? { ttl_seconds: ttlSeconds } : {})
    }
    void commitPolicy(
      { activePreset: nextPreset, dials: nextDials, isCustom: !matched, cleared: false },
      payload
    )
  }
  const handleResetClick = () => {
    void commitPolicy(
      { activePreset: 'balanced', dials: { ...defaultDials }, isCustom: false, cleared: true },
      { clear: true }
    )
  }
  return jsxs('div', {
    'data-slot': 'role-policy-control-bar',
    'data-lane': laneKey,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 6,
      padding: compact ? '4px 0 2px' : '10px 12px',
      ...(compact
        ? {}
        : {
            borderRadius: 10,
            border: `1px solid ${C.border}`,
            background: 'color-mix(in srgb, var(--foreground) 2%, transparent)'
          })
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 6 },
        children: [
          jsx('span', {
            style: {
              fontSize: compact ? '0.64rem' : '0.72rem',
              fontWeight: 650,
              color: C.muted,
              textTransform: 'uppercase',
              letterSpacing: '0.03em'
            },
            children: 'Policy'
          }),
          jsxs('div', {
            'data-slot': 'role-policy-presets',
            style: {
              display: 'inline-flex',
              alignItems: 'center',
              gap: 2,
              padding: 2,
              borderRadius: 7,
              border: `1px solid ${C.border}`,
              background: 'color-mix(in srgb, var(--foreground) 3%, transparent)'
            },
            children: presetList.map(p => {
              const selected = !isCustom && activePreset === p.id
              return jsx('button', {
                type: 'button',
                className: BTN,
                disabled: saving,
                'data-action': 'role-policy-preset',
                'data-preset': p.id,
                'data-lane': laneKey,
                'aria-pressed': selected ? 'true' : 'false',
                title: `Set ${laneKey} role policy preset to ${p.label}`,
                style: {
                  height: 20,
                  padding: '0 7px',
                  fontSize: '0.66rem',
                  border: 'none',
                  borderRadius: 5,
                  opacity: saving ? 0.7 : 1,
                  ...(selected
                    ? ACCENT
                    : { background: 'transparent', color: C.muted })
                },
                onClick: () => handlePresetClick(p),
                children: p.label
              }, p.id)
            })
          }),
          isCustom
            ? jsx('span', {
                'data-slot': 'role-policy-custom-badge',
                style: {
                  padding: '1px 6px',
                  borderRadius: 999,
                  border: '1px solid #6366f1',
                  color: '#818cf8',
                  fontSize: '0.62rem',
                  fontWeight: 700
                },
                children: 'Custom'
              })
            : null,
          jsxs('select', {
            'data-slot': 'role-policy-ttl',
            'data-lane': laneKey,
            'aria-label': `Role policy TTL for ${laneKey}`,
            disabled: saving,
            value: ttlId,
            onChange: e => setTtlId(str(e?.target?.value ?? '')),
            style: {
              height: 22,
              padding: '0 6px',
              borderRadius: 6,
              border: `1px solid ${C.border}`,
              background: 'var(--background)',
              color: C.muted,
              fontSize: '0.66rem',
              cursor: 'pointer'
            },
            children: ROLE_POLICY_TTLS.map(t =>
              jsx('option', { value: t.id, children: t.label }, t.id || 'always')
            )
          }),
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'role-policy-tune-toggle',
            'data-lane': laneKey,
            'aria-expanded': expanded ? 'true' : 'false',
            style: {
              height: 22,
              padding: '0 7px',
              fontSize: '0.66rem',
              ...(expanded ? ACCENT : {})
            },
            onClick: () => setExpanded(v => !v),
            children: expanded ? 'Tune ▴' : 'Tune ▾'
          }),
          expiryTxt
            ? jsx('span', {
                'data-slot': 'role-policy-expiry',
                title: `Expires at ${str(expiresAt)}`,
                style: { fontSize: '0.64rem', color: C.muted },
                children: expiryTxt
              })
            : null,
          !compact && setBy
            ? jsx('span', {
                style: { fontSize: '0.64rem', color: C.muted },
                title: setAt ? `Updated ${str(setAt)}` : undefined,
                children: `by ${str(setBy)}`
              })
            : null,
          saving
            ? jsx('span', {
                'data-slot': 'role-policy-saving',
                style: { fontSize: '0.64rem', color: '#818cf8', fontWeight: 600 },
                children: 'Saving…'
              })
            : null,
          errMsg
            ? jsx('span', {
                'data-slot': 'role-policy-error',
                role: 'alert',
                style: { fontSize: '0.66rem', color: '#ef4444' },
                children: errMsg
              })
            : null
        ]
      }),
      expanded
        ? jsxs('div', {
            'data-slot': 'role-policy-dials-panel',
            'data-lane': laneKey,
            style: {
              display: 'flex',
              flexDirection: 'column',
              gap: 8,
              padding: '8px 10px',
              borderRadius: 8,
              border: `1px solid color-mix(in srgb, ${C.border} 80%, transparent)`,
              background: 'color-mix(in srgb, var(--foreground) 3%, transparent)'
            },
            children: [
              jsx('div', {
                style: {
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(168px, 1fr))',
                  gap: 8
                },
                children: ROLE_POLICY_DIALS.map(dial => {
                  const curLv = activeDials[dial.key] || 'med'
                  return jsxs('div', {
                    'data-slot': 'role-policy-dial',
                    'data-dial': dial.key,
                    title: `${dial.label}: ${dial.hint}`,
                    style: {
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 4,
                      padding: '6px 8px',
                      borderRadius: 7,
                      border: `1px solid color-mix(in srgb, ${C.border} 70%, transparent)`,
                      background: 'color-mix(in srgb, var(--background) 65%, transparent)'
                    },
                    children: [
                      jsx('span', { style: { fontSize: '0.7rem', fontWeight: 650 }, children: dial.label }),
                      jsxs('div', {
                        style: { display: 'inline-flex', gap: 2 },
                        children: ROLE_POLICY_LEVELS.map(lv => {
                          const isSel = curLv === lv.id
                          return jsx('button', {
                            type: 'button',
                            className: BTN,
                            disabled: saving,
                            'data-action': 'role-policy-dial-level',
                            'data-lane': laneKey,
                            'data-dial': dial.key,
                            'data-level': lv.id,
                            'aria-pressed': isSel ? 'true' : 'false',
                            style: {
                              flex: 1,
                              height: 20,
                              padding: '0 4px',
                              fontSize: '0.64rem',
                              ...(isSel ? ACCENT : { color: C.muted })
                            },
                            onClick: () => handleDialClick(dial.key, lv.id),
                            children: lv.label
                          }, lv.id)
                        })
                      }),
                      jsx('span', {
                        'data-slot': 'role-policy-dial-hint',
                        style: { fontSize: '0.62rem', color: C.muted, lineHeight: 1.25 },
                        children: dial.hint
                      })
                    ]
                  }, dial.key)
                })
              }),
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
                children: [
                  jsx('span', {
                    style: { fontSize: '0.64rem', color: C.muted },
                    children: hasExplicit ? 'Active lane override' : 'Using default balanced policy'
                  }),
                  jsx('button', {
                    type: 'button',
                    'data-action': 'role-policy-reset',
                    'data-lane': laneKey,
                    disabled: saving,
                    onClick: handleResetClick,
                    style: {
                      background: 'transparent',
                      border: 'none',
                      padding: 0,
                      fontSize: '0.66rem',
                      color: C.muted,
                      textDecoration: 'underline',
                      cursor: saving ? 'default' : 'pointer'
                    },
                    children: 'Reset to Default'
                  })
                ]
              })
            ]
          })
        : null
    ]
  })
}
function fmtRoiPct(val) {
  const n = Number(val)
  if (!Number.isFinite(n)) return '0'
  const rounded = Math.round(n * 10) / 10
  return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1)
}
function buildRoleRoiItems(roleRoi) {
  if (!roleRoi || typeof roleRoi !== 'object') return []
  const items = []
  // 1. Judge catch rate (only when reviews_total > 0)
  const judge = roleRoi.judge && typeof roleRoi.judge === 'object' ? roleRoi.judge : null
  if (judge) {
    const reviews = Number(judge.reviews_total ?? judge.reviews ?? 0) || 0
    if (reviews > 0) {
      const revisions = Number(judge.revisions ?? judge.revisions_requested ?? judge.revisions_caught ?? judge.caught ?? 0) || 0
      const catchRateRaw = judge.catch_rate_pct
      const catchRate = catchRateRaw != null && Number.isFinite(Number(catchRateRaw))
        ? Number(catchRateRaw)
        : (revisions / reviews) * 100
      const tone = revisions > 0 ? '#a78bfa' : C.muted
      items.push({
        kind: 'judge',
        tone,
        title: `Judge requested revisions on ${revisions} of ${reviews} reviews (${fmtRoiPct(catchRate)}%)`,
        content: `Judge catch: ${fmtRoiPct(catchRate)}% (${revisions}/${reviews})`
      })
    }
  }
  // 2. Retro net LOC delta & cards done
  const retro = roleRoi.retro && typeof roleRoi.retro === 'object' ? roleRoi.retro : null
  if (retro) {
    const cardsDone = Number(retro.cards_done ?? retro.completed ?? retro.runs_done ?? 0) || 0
    const netLocRaw = retro.net_loc_delta
    const hasNetLoc = netLocRaw != null && Number.isFinite(Number(netLocRaw))
    const netLoc = hasNetLoc ? Math.round(Number(netLocRaw)) : null
    if (hasNetLoc || cardsDone > 0) {
      let tone = C.muted
      if (hasNetLoc && netLoc < 0) tone = '#10b981'
      else if (hasNetLoc && netLoc > 0) tone = '#f59e0b'
      const locStr = hasNetLoc ? `${netLoc > 0 ? '+' : ''}${netLoc} LOC` : null
      const content = locStr != null
        ? (cardsDone > 0 || retro.cards_done != null ? `Retro: ${locStr} · ${cardsDone} done` : `Retro: ${locStr}`)
        : `Retro: ${cardsDone} done`
      items.push({
        kind: 'retro',
        tone,
        title: locStr != null
          ? `Retro net code delta ${locStr} across ${cardsDone} completed cards`
          : `Retro completed ${cardsDone} cards`,
        content
      })
    }
  }
  // 3. Scout / Proposals and/or 24h Friction delta
  const scout = (roleRoi.scout && typeof roleRoi.scout === 'object')
    ? roleRoi.scout
    : ((roleRoi.proposals && typeof roleRoi.proposals === 'object') ? roleRoi.proposals : null)
  let proposalPart = null
  if (scout) {
    const total = Number(scout.proposals_total ?? scout.total ?? 0) || 0
    if (total > 0) {
      const shipped = Number(scout.proposals_shipped ?? scout.shipped ?? 0) || 0
      const shipRateRaw = scout.ship_rate_pct
      const shipRate = shipRateRaw != null && Number.isFinite(Number(shipRateRaw))
        ? Number(shipRateRaw)
        : (shipped / total) * 100
      const tone = shipRate >= 50 ? '#10b981' : (shipped > 0 ? '#06b6d4' : C.muted)
      proposalPart = {
        tone,
        text: `Proposals: ${shipped}/${total} (${fmtRoiPct(shipRate)}%)`,
        title: `${shipped} of ${total} proposals shipped (${fmtRoiPct(shipRate)}%)`
      }
    }
  }
  const friction = (roleRoi.friction && typeof roleRoi.friction === 'object')
    ? roleRoi.friction
    : ((roleRoi.accelerate && typeof roleRoi.accelerate === 'object')
        ? roleRoi.accelerate
        : scout)
  let frictionPart = null
  if (friction) {
    const curRaw = friction.friction_runs_24h ?? friction.current_24h ?? friction.cur_24h ?? friction.current ?? friction.friction_24h ?? friction.cur
    const prevRaw = friction.friction_runs_prev_24h ?? friction.previous_24h ?? friction.prev_24h ?? friction.previous ?? friction.prev
    const deltaRaw = friction.friction_delta_pct ?? friction.delta_pct ?? friction.change_pct ?? friction.delta
    const hasCur = curRaw != null && Number.isFinite(Number(curRaw))
    const cur = hasCur ? Number(curRaw) : null
    const hasDelta = deltaRaw != null && Number.isFinite(Number(deltaRaw))
    const delta = hasDelta
      ? Number(deltaRaw)
      : (hasCur && prevRaw != null && Number.isFinite(Number(prevRaw)) && Number(prevRaw) > 0
          ? ((cur - Number(prevRaw)) / Number(prevRaw)) * 100
          : null)
    if (hasCur && (cur > 0 || delta != null)) {
      let tone = C.muted
      if (delta != null && delta < 0) tone = '#10b981'
      else if (delta != null && delta >= 25) tone = '#ef4444'
      else if (delta != null && delta > 0) tone = '#f59e0b'
      const deltaTxt = delta != null ? ` (${delta > 0 ? '+' : ''}${fmtRoiPct(delta)}%)` : ''
      frictionPart = {
        tone,
        text: `24h friction: ${cur}${deltaTxt}`,
        title: `24h friction count ${cur}${deltaTxt}`
      }
    }
  }
  if (proposalPart && frictionPart) {
    items.push({
      kind: 'scout-friction',
      tone: frictionPart.tone !== C.muted ? frictionPart.tone : proposalPart.tone,
      title: `${proposalPart.title} · ${frictionPart.title}`,
      content: [
        jsx('span', { 'data-roi-part': 'proposals', style: { color: proposalPart.tone }, children: proposalPart.text }, 'proposals'),
        jsx('span', { style: { color: C.muted, opacity: 0.65, margin: '0 4px' }, children: '·' }, 'sep'),
        jsx('span', { 'data-roi-part': 'friction', style: { color: frictionPart.tone }, children: frictionPart.text }, 'friction')
      ]
    })
  } else if (proposalPart) {
    items.push({
      kind: 'scout',
      tone: proposalPart.tone,
      title: proposalPart.title,
      content: proposalPart.text
    })
  } else if (frictionPart) {
    items.push({
      kind: 'friction',
      tone: frictionPart.tone,
      title: frictionPart.title,
      content: frictionPart.text
    })
  }
  return items
}
export function RoleRoiStrip({ roleRoi = null, compact = false }) {
  const items = buildRoleRoiItems(roleRoi)
  if (!items.length) return null
  return jsxs('div', {
    'data-slot': 'role-roi-strip',
    style: {
      display: 'flex',
      alignItems: 'center',
      flexWrap: 'wrap',
      gap: compact ? 5 : 6,
      fontVariantNumeric: 'tabular-nums'
    },
    children: items.map(item => {
      const isMuted = item.tone === C.muted
      return jsx('span', {
        'data-slot': 'role-roi-pill',
        'data-roi-kind': item.kind,
        title: item.title,
        style: {
          display: 'inline-flex',
          alignItems: 'center',
          padding: compact ? '1px 7px' : '2px 9px',
          borderRadius: 999,
          fontSize: compact ? '0.66rem' : '0.72rem',
          fontWeight: 600,
          lineHeight: 1.4,
          whiteSpace: 'nowrap',
          color: item.tone,
          border: `1px solid ${isMuted ? C.border : `color-mix(in srgb, ${item.tone} 42%, ${C.border})`}`,
          background: isMuted
            ? 'color-mix(in srgb, var(--foreground) 3%, transparent)'
            : `color-mix(in srgb, ${item.tone} 10%, transparent)`
        },
        children: item.content
      }, item.kind)
    })
  })
}
function LoopsBurnChart({ series = [], mode = 'burn', height = 76 }) {
  const pts = Array.isArray(series) ? series : []
  const W = 900
  const H = Math.max(64, Number(height) || 76)
  const padL = 12
  const padR = 10
  const padT = 8
  const padB = 10
  const innerW = W - padL - padR
  const innerH = H - padT - padB
  if (!pts.length) {
    return jsx('div', {
      'data-slot': 'loops-burn-chart-empty',
      style: { padding: 10, textAlign: 'center', fontSize: '0.74rem', color: C.muted, border: `1px dashed ${C.border}`, borderRadius: 6 },
      children: 'No burnup / velocity series yet for this loop.'
    })
  }
  if (mode === 'velocity') {
    const maxV = Math.max(1, ...pts.map(p => Number(p.closedWindow ?? p.velocity ?? p.delta ?? p.settled_12h ?? 0) || 0))
    const barW = Math.max(6, Math.floor(innerW / pts.length) - 4)
    return jsxs('svg', {
      'data-slot': 'loops-burn-svg',
      'data-mode': 'velocity',
      viewBox: `0 0 ${W} ${H}`,
      preserveAspectRatio: 'none',
      style: { width: '100%', height: H, display: 'block' },
      children: [
        jsx('line', { x1: padL, y1: H - padB, x2: W - padR, y2: H - padB, stroke: 'currentColor', strokeOpacity: 0.2 }),
        ...pts.map((p, i) => {
          const val = Number(p.closedWindow ?? p.velocity ?? p.delta ?? p.settled_12h ?? 0) || 0
          const added = Number(p.addedWindow ?? 0) || 0
          const bh = Math.round((val / maxV) * innerH)
          const x = padL + Math.round((i / pts.length) * innerW) + 2
          const y = H - padB - bh
          return jsxs('g', {
            children: [
              jsx('rect', { x, y, width: barW, height: Math.max(2, bh), rx: 3, fill: '#3b82f6', fillOpacity: 0.85 }),
              jsx('title', { children: `${str(p.label || p.ts || i)}: ${val} closed${added ? ` / +${added} added` : ''}` })
            ]
          }, i)
        })
      ]
    })
  }
  const ptScope = p => Number(p.scope ?? p.total ?? 0) || 0
  const ptDone = p => Number(p.done ?? p.settled ?? 0) || 0
  const ptRem = p => Number(p.rem ?? p.remaining ?? Math.max(0, ptScope(p) - ptDone(p))) || 0
  const maxY = Math.max(1, ...pts.map(p => Math.max(ptScope(p), ptDone(p), ptRem(p))))
  const toX = i => padL + (pts.length <= 1 ? innerW / 2 : (i / (pts.length - 1)) * innerW)
  const toY = v => padT + innerH - (Math.max(0, Number(v) || 0) / maxY) * innerH
  const settledLine = pts.map((p, i) => `${toX(i).toFixed(1)},${toY(ptDone(p)).toFixed(1)}`).join(' ')
  const remainingLine = pts.map((p, i) => `${toX(i).toFixed(1)},${toY(ptRem(p)).toFixed(1)}`).join(' ')
  const areaPts = `${toX(0).toFixed(1)},${H - padB} ${settledLine} ${toX(pts.length - 1).toFixed(1)},${H - padB}`
  return jsxs('svg', {
    'data-slot': 'loops-burn-svg',
    'data-mode': 'burn',
    viewBox: `0 0 ${W} ${H}`,
    preserveAspectRatio: 'none',
    style: { width: '100%', height: H, display: 'block' },
    children: [
      jsx('line', { x1: padL, y1: H - padB, x2: W - padR, y2: H - padB, stroke: 'currentColor', strokeOpacity: 0.2 }),
      jsx('polygon', { fill: '#22c55e', fillOpacity: 0.08, points: areaPts }),
      jsx('polyline', { fill: 'none', stroke: '#22c55e', strokeWidth: 2, vectorEffect: 'non-scaling-stroke', points: settledLine }),
      jsx('polyline', { fill: 'none', stroke: '#f59e0b', strokeWidth: 1.8, strokeDasharray: '4 3', vectorEffect: 'non-scaling-stroke', points: remainingLine })
    ]
  })
}
const extractPrNum = obj => {
  const p = obj?.pr ?? obj?.pr_number ?? null
  if (p == null) return null
  if (typeof p === 'object') return p.number ?? p.pr_number ?? p.id ?? null
  return p
}
const LOOP_WINDOW_MS = {
  '1h': 3_600_000,
  '1d': 86_400_000,
  '7d': 7 * 86_400_000,
  '30d': 30 * 86_400_000
}
export function filterBurnSeriesByWindow(series, win = '7d') {
  const pts = Array.isArray(series) ? series : []
  if (pts.length < 2) return pts
  const windowMs = LOOP_WINDOW_MS[str(win)]
  if (!windowMs) return pts
  const isValidT = v => (typeof v === 'number' || (typeof v === 'string' && v.trim() !== '')) && Number.isFinite(Number(v))
  const stamped = pts
    .filter(p => p && typeof p === 'object' && isValidT(p.t))
    .sort((a, b) => Number(a.t) - Number(b.t))
  if (stamped.length < 2) return pts
  const latestT = Number(stamped[stamped.length - 1].t)
  const cutoff = latestT - windowMs
  const inWin = stamped.filter(p => Number(p.t) >= cutoff)
  if (inWin.length >= 2) return inWin
  const before = stamped.filter(p => Number(p.t) < cutoff)
  if (inWin.length === 1 && before.length >= 1) return [before[before.length - 1], inWin[0]]
  return stamped.slice(-2)
}
function LoopsMiniSparkline({ series = [], windowLabel = '' }) {
  const pts = Array.isArray(series) ? series : []
  if (pts.length < 2) return null
  const W = 240
  const H = 40
  const padX = 4
  const padY = 4
  const innerW = W - padX * 2
  const innerH = H - padY * 2
  const ptScope = p => Number(p.scope ?? p.total ?? 0) || 0
  const ptDone = p => Number(p.done ?? p.settled ?? 0) || 0
  const ptRem = p => Number(p.rem ?? p.remaining ?? Math.max(0, ptScope(p) - ptDone(p))) || 0
  const maxY = Math.max(1, ...pts.map(p => Math.max(ptScope(p), ptDone(p), ptRem(p))))
  const toX = i => padX + (i / (pts.length - 1)) * innerW
  const toY = v => padY + innerH - (Math.max(0, Number(v) || 0) / maxY) * innerH
  const donePts = pts.map((p, i) => `${toX(i).toFixed(1)},${toY(ptDone(p)).toFixed(1)}`).join(' ')
  const remPts = pts.map((p, i) => `${toX(i).toFixed(1)},${toY(ptRem(p)).toFixed(1)}`).join(' ')
  const areaPts = `${padX},${H - padY} ${donePts} ${toX(pts.length - 1).toFixed(1)},${H - padY}`
  return jsxs('svg', {
    'data-slot': 'loop-mini-sparkline',
    'data-window': windowLabel || undefined,
    viewBox: `0 0 ${W} ${H}`,
    style: { width: '100%', height: 40, display: 'block' },
    children: [
      jsx('polygon', { fill: '#22c55e', fillOpacity: 0.1, points: areaPts }),
      jsx('polyline', { fill: 'none', stroke: '#f59e0b', strokeWidth: 1.3, strokeOpacity: 0.75, strokeDasharray: '3 2', points: remPts }),
      jsx('polyline', { fill: 'none', stroke: '#22c55e', strokeWidth: 1.8, points: donePts })
    ]
  })
}
// Display-only waiting evidence: never turn a blocked status into a stuck graph.
export function waitingGraphBadge(card, view = {}) {
  if (card?.panel_bucket ? card.panel_bucket !== 'waiting' : !['blocked', 'waiting', 'scheduled', 'todo', 'ready'].includes(str(card?.st ?? card?.status))) return null
  if (card?.effectively_deferred === true || card?.is_deferred === true) return null
  if (card?.transitively_stuck === false) return { state: 'active', label: 'Waiting · active graph' }
  if (card?.transitively_stuck !== true) return null
  const id = str(card.id || card.card_id)
  const nodes = Array.isArray(view.telemetry?.dagNodes) ? view.telemetry.dagNodes : []
  const byKey = new Map(nodes.map(n => [str(n.key || n.id || n.card_id), n]))
  const roots = Array.isArray(view.telemetry?.rootBlockers) ? view.telemetry.rootBlockers : []
  const rootKeys = new Map(roots.map(r => [str(r.nodeKey ?? r.cardId ?? r.id ?? r.key ?? r.card_id), r]))
  const start = nodes.find(n => str(n.card_id || n.id || n.key) === id || n.cardIds?.includes(id))
  const pending = start ? [...(start.deps || start.depends_on || [])] : []
  const seen = new Set(), labels = []
  for (let i = 0; pending.length && i < 80; i++) {
    const k = str(pending.shift())
    if (seen.has(k)) continue
    seen.add(k)
    if (rootKeys.has(k)) {
      const root = rootKeys.get(k)
      const rootId = str(root.cardId ?? root.card_id ?? root.id ?? k)
      const count = root.transitiveUnblocks ?? root.fanout ?? root.downstreamCount ?? root.unblocks
      labels.push(`${rootId}${Number.isInteger(count) && count >= 0 ? ` · blast radius ${count}` : ''}`)
    } else {
      const node = byKey.get(k)
      pending.push(...(node?.deps || node?.depends_on || []))
    }
  }
  return { state: 'stuck', label: `Waiting · behind stuck root${labels.length ? ': ' + labels.join('; ') : ' (root unavailable)'}` }
}
export function WaitingGraphBadge({ card, view }) {
  const badge = waitingGraphBadge(card, view)
  return badge ? jsx('span', {
    'data-slot': 'waiting-graph-badge', 'data-waiting-state': badge.state,
    style: { color: badge.state === 'stuck' ? '#f59e0b' : C.muted, fontSize: '0.7rem', whiteSpace: 'normal' },
    children: badge.label
  }) : null
}
function buildDagCardMap(view) {
  const map = new Map()
  const cards = Array.isArray(view?.telemetry?.cards) ? view.telemetry.cards : []
  for (const c of cards) {
    const cid = str(c?.id || c?.card_id)
    if (cid) map.set(cid, c)
  }
  return map
}
function resolveDagNodeCard(node, cardById) {
  if (!node || !cardById) return null
  const candidates = [
    ...(Array.isArray(node.cardIds) ? node.cardIds : []),
    node.card_id,
    node.id,
    node.key
  ]
  for (const raw of candidates) {
    const cid = str(raw)
    if (cid && cardById.has(cid)) return cardById.get(cid)
  }
  return null
}
function resolveDagNodeStatus(node, cardById, fallback = 'queued') {
  const direct = str(node?.status || node?.st).trim()
  if (direct) return direct
  const card = resolveDagNodeCard(node, cardById)
  const fromCard = str(card?.st || card?.status).trim()
  return fromCard || fallback
}
function LoopsDagView({ store, view, lane }) {
  const selectedKey = useValue(store.$selectedDagKey)
  const attention = useValue(store.$attention)
  const nodes = Array.isArray(view?.telemetry?.dagNodes) ? view.telemetry.dagNodes : []
  const cardById = buildDagCardMap(view)
  if (!nodes.length) {
    return jsx('div', {
      'data-slot': 'loops-tab-dag',
      style: { padding: 24, textAlign: 'center', color: C.muted, fontSize: '0.8125rem', border: `1px dashed ${C.border}`, borderRadius: 10 },
      children: 'No DAG dependency nodes reported for this loop yet.'
    })
  }
  const byKey = new Map(nodes.map(n => [str(n.key || n.id || n.card_id), n]))
  const colMap = new Map()
  for (const n of nodes) {
    const col = Number.isFinite(Number(n.depth ?? n.col)) ? Number(n.depth ?? n.col) : 0
    if (!colMap.has(col)) colMap.set(col, [])
    colMap.get(col).push(n)
  }
  const cols = [...colMap.keys()].sort((a, b) => a - b)
  const nodeW = 164
  const nodeH = 44
  const colGap = 216
  const rowGap = 62
  const pos = new Map()
  let maxRows = 1
  cols.forEach((col, ci) => {
    const list = colMap.get(col) || []
    maxRows = Math.max(maxRows, list.length)
    list.forEach((n, ri) => {
      const k = str(n.key || n.id || n.card_id)
      pos.set(k, { x: 20 + ci * colGap, y: 20 + ri * rowGap })
    })
  })
  const svgW = Math.max(540, cols.length * colGap + 40)
  const svgH = Math.max(200, maxRows * rowGap + 40)
  const edges = []
  const parentsOf = new Map()
  const childrenOf = new Map()
  for (const n of nodes) {
    const k = str(n.key || n.id || n.card_id)
    const deps = Array.isArray(n.deps) ? n.deps : (Array.isArray(n.depends_on) ? n.depends_on : [])
    for (const d of deps) {
      const dk = str(d)
      if (!byKey.has(dk)) continue
      edges.push({ from: dk, to: k })
      if (!parentsOf.has(k)) parentsOf.set(k, new Set())
      parentsOf.get(k).add(dk)
      if (!childrenOf.has(dk)) childrenOf.set(dk, new Set())
      childrenOf.get(dk).add(k)
    }
  }
  const upstream = new Set()
  const downstream = new Set()
  if (selectedKey && byKey.has(selectedKey)) {
    const walk = (start, map, out) => {
      const q = [start]
      while (q.length) {
        const cur = q.shift()
        for (const nxt of (map.get(cur) || [])) {
          if (!out.has(nxt)) { out.add(nxt); q.push(nxt) }
        }
      }
    }
    walk(selectedKey, parentsOf, upstream)
    walk(selectedKey, childrenOf, downstream)
  }
  const selectedNode = selectedKey ? byKey.get(selectedKey) || null : null
  const selectedCard = resolveDagNodeCard(selectedNode, cardById)
  const selectedStatus = selectedNode ? resolveDagNodeStatus(selectedNode, cardById, 'unknown') : 'unknown'
  const matchingAsk = selectedNode
    ? attention.find(e => e.card_id && str(e.card_id) === str(selectedNode.card_id || selectedNode.cardIds?.[0] || selectedNode.id || selectedNode.key))
    : null
  return jsxs('div', {
    'data-slot': 'loops-tab-dag',
    style: { display: 'flex', flexDirection: 'column', gap: 12 },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 8, fontSize: '0.75rem', color: C.muted },
        children: [
          jsx('span', { children: `${nodes.length} nodes · ${edges.length} edges — click a node to highlight upstream & downstream blast radius` }),
          selectedNode
            ? jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'dag-reset',
                style: { marginLeft: 'auto', height: 22, padding: '0 8px', fontSize: '0.7rem' },
                onClick: () => store.$selectedDagKey.set(null),
                children: 'Reset Selection'
              })
            : null
        ]
      }),
      jsx('div', {
        style: { overflow: 'auto', border: `1px solid ${C.border}`, borderRadius: 10, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)' },
        children: jsxs('svg', {
          'data-slot': 'loops-dag-svg',
          viewBox: `0 0 ${svgW} ${svgH}`,
          style: { width: svgW, height: svgH, display: 'block' },
          children: [
            ...edges.map((e, idx) => {
              const p1 = pos.get(e.from)
              const p2 = pos.get(e.to)
              if (!p1 || !p2) return null
              const x1 = p1.x + nodeW
              const y1 = p1.y + nodeH / 2
              const x2 = p2.x
              const y2 = p2.y + nodeH / 2
              const cx = (x1 + x2) / 2
              const lit = !selectedNode || ((e.from === selectedKey || upstream.has(e.from) || downstream.has(e.from)) && (e.to === selectedKey || upstream.has(e.to) || downstream.has(e.to)))
              return jsx('path', {
                d: `M ${x1} ${y1} C ${cx} ${y1}, ${cx} ${y2}, ${x2} ${y2}`,
                fill: 'none',
                stroke: lit ? (selectedNode ? '#3b82f6' : 'currentColor') : 'currentColor',
                strokeOpacity: lit ? 0.65 : 0.14,
                strokeWidth: lit && selectedNode ? 2.2 : 1.4
              }, `edge-${idx}`)
            }),
            ...nodes.map(n => {
              const k = str(n.key || n.id || n.card_id)
              const p = pos.get(k)
              if (!p) return null
              const isSel = k === selectedKey
              const isUp = upstream.has(k)
              const isDown = downstream.has(k)
              const dimmed = Boolean(selectedNode && !isSel && !isUp && !isDown)
              const nodeStatus = resolveDagNodeStatus(n, cardById)
              const unblocksCount = Number(n.unblocks) || (childrenOf.get(k)?.size || 0)
              const tone = loopToneColor(nodeStatus)
              return jsxs('g', {
                'data-slot': 'dag-node',
                'data-node-key': k,
                'data-node-status': nodeStatus,
                'data-blast': isSel ? 'selected' : isUp ? 'upstream' : isDown ? 'downstream' : 'none',
                transform: `translate(${p.x}, ${p.y})`,
                style: { cursor: 'pointer', opacity: dimmed ? 0.28 : 1 },
                onClick: () => store.$selectedDagKey.set(isSel ? null : k),
                children: [
                  jsx('rect', {
                    width: nodeW,
                    height: nodeH,
                    rx: 7,
                    fill: isSel ? 'color-mix(in srgb, var(--accent) 18%, var(--background, #18181b))' : 'var(--background, #18181b)',
                    stroke: isSel ? '#3b82f6' : isDown ? '#f59e0b' : tone,
                    strokeWidth: isSel ? 2.2 : 1.2
                  }),
                  jsx('text', {
                    x: 10,
                    y: 18,
                    fill: 'currentColor',
                    fontSize: 11,
                    fontWeight: 600,
                    children: str(n.title || k).slice(0, 22)
                  }),
                  jsx('text', {
                    x: 10,
                    y: 34,
                    fill: tone,
                    fontSize: 9.5,
                    children: `${nodeStatus}${unblocksCount ? ` · unblocks ${unblocksCount}` : ''}`
                  })
                ]
              }, k)
            })
          ]
        })
      }),
      selectedNode
        ? jsxs('div', {
            'data-slot': 'loops-dag-inspector',
            style: {
              display: 'flex',
              flexWrap: 'wrap',
              alignItems: 'center',
              gap: 10,
              padding: '10px 12px',
              borderRadius: 10,
              border: `1px solid ${C.border}`,
              background: 'color-mix(in srgb, var(--foreground) 3%, transparent)',
              fontSize: '0.8rem'
            },
            children: [
              jsxs('div', {
                style: { flex: 1, minWidth: 200 },
                children: [
                  jsx('div', { style: { fontWeight: 650 }, children: str(selectedNode.title || selectedKey) }),
                  jsx('div', {
                    style: { fontSize: '0.72rem', color: C.muted, marginTop: 2 },
                    children: `Status: ${selectedStatus} · Upstream: ${upstream.size} · Downstream blast radius: ${downstream.size}`
                  })
                ]
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'dag-open-worker',
                onClick: () => void store.openCardWorkingSession?.({
                  cardId: selectedNode.card_id || selectedNode.cardIds?.[0] || selectedNode.id || selectedKey,
                  workerSessionId: selectedNode.worker_session_id || selectedCard?.worker_session_id || ''
                }),
                children: 'Worker Session ↗'
              }),
              jsx('button', {
                type: 'button', className: BTN,
                'data-action': 'dag-discuss-in-lane-chat',
                onClick: () => void store.discussInLaneChat?.({ ...selectedNode, lane, card_id: selectedNode.card_id || selectedNode.id || selectedKey }),
                children: 'Discuss in Lane Chat'
              }),
              matchingAsk
                ? jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'dag-open-inbox',
                    style: ACCENT,
                    onClick: () => store.openInAttention?.(matchingAsk.uid),
                    children: 'Inbox →'
                  })
                : null
            ]
          })
        : null
    ]
  })
}
export function LoopsPage({ store }) {
  const loopsData = useValue(store.$loopsData)
  const loopsWindow = useValue(store.$loopsWindow || EMPTY_LOOPS_ATOM)
  const loopsLoading = useValue(store.$loopsLoading)
  const loopsError = useValue(store.$loopsError)
  const mode = useValue(store.$loopsMode)
  const selectedLane = useValue(store.$selectedLoopLane)
  const selectedTab = useValue(store.$selectedLoopTab)
  const groupFilter = useValue(store.$explorerGroupFilter)
  const loopViewByLane = useValue(store.$loopViewByLane)
  const loopViewLoading = useValue(store.$loopViewLoading)
  const loopViewError = useValue(store.$loopViewError)
  const actionBusy = useValue(store.$loopActionBusy)
  const decidedSpecs = useValue(store.$decidedSpecFiles || FALLBACK_BOOL_ATOM) || {}
  const setupRepoPath = useValue(store.$setupRepoPath)
  const setupPreview = useValue(store.$setupPreview)
  const setupPreviewLoading = useValue(store.$setupPreviewLoading)
  const setupPreviewError = useValue(store.$setupPreviewError)
  const attention = useValue(store.$attention)
  const [etaMode, setEtaMode] = useState('rolling') // 'burst' | 'rolling'
  const [addSoak, setAddSoak] = useState(false)
  const [chartMode, setChartMode] = useState('burn') // 'burn' | 'velocity'
  const [showManagerLog, setShowManagerLog] = useState(false)
  const [showIdeaModal, setShowIdeaModal] = useState(false)
  const [ideaTitle, setIdeaTitle] = useState('')
  const [ideaPriority, setIdeaPriority] = useState('P2')
  const [ideaCreateIssue, setIdeaCreateIssue] = useState(false)
  const [explorerStatus, setExplorerStatus] = useState('all')
  const [explorerQuery, setExplorerQuery] = useState('')
  const [setupLaneInput, setSetupLaneInput] = useState('')
  const [setupMergeMode, setSetupMergeMode] = useState('pr')
  const [setupRepoFilter, setSetupRepoFilter] = useState('')
  const [roleMetric, setRoleMetric] = useState('time') // 'time' | 'tokens' | 'cost'
  const [roleMixMinimized, setRoleMixMinimized] = useState(true)
  const [healthBannerMinimized, setHealthBannerMinimized] = useState(true)
  const [expandedProjects, setExpandedProjects] = useState({})
  useEffect(() => {
    store.setOnLoopsRoute?.(true)
    if (!loopsData?.loops?.length && !loopsLoading) void store.fetchLoops?.({ silent: true })
    return () => store.setOnLoopsRoute?.(false)
  }, [store])
  const loops = Array.isArray(loopsData?.loops) ? loopsData.loops : []
  const portfolioWorkers = Array.isArray(loopsData?.workers) ? loopsData.workers : []
  const portfolioRoleMix = loopsData?.role_mix && typeof loopsData.role_mix === 'object' ? loopsData.role_mix : null
  const projectRoleMixes = Array.isArray(loopsData?.project_role_mixes) ? loopsData.project_role_mixes : []
  const rolePolicyPresets = loopsData?.role_policy_presets ?? loopsData?.rolePolicyPresets ?? null
  const unconfigured = Array.isArray(loopsData?.unconfigured_repos) ? loopsData.unconfigured_repos : []

  const systemHealth = loopsData?.system_health && typeof loopsData.system_health === 'object' ? loopsData.system_health : null
  const healthAlerts = Array.isArray(systemHealth?.alerts) ? systemHealth.alerts.filter(a => a && typeof a === 'object') : []
  const hasErrorAlert = healthAlerts.some(a => str(a.severity).toLowerCase() === 'error')
  const healthBannerTone = hasErrorAlert ? '#ef4444' : '#f59e0b'
  const healthBannerTitle = hasErrorAlert ? '⚠ System Health Alert' : '⚠ Loop Stall Warning'
  const healthBannerCountLabel = `${healthAlerts.length} ${healthAlerts.length === 1 ? 'issue' : 'issues'}`
  const healthBannerInlineSummary = healthAlerts.map(a => str(a.title || a.id || 'Health issue')).join(' · ')
  const healthBannerTooltip = healthAlerts
    .map(a => (a.detail ? `${str(a.title || a.id || 'Health issue')} — ${str(a.detail)}` : str(a.title || a.id || 'Health issue')))
    .join('\n')
  const toggleHealthBanner = () => setHealthBannerMinimized(v => !v)
  const renderHealthBanner = () => {
    if (healthAlerts.length === 0) return null
    const min = healthBannerMinimized
    return jsxs('div', {
      'data-slot': 'loops-health-banner',
      'data-severity': hasErrorAlert ? 'error' : 'warn',
      'data-minimized': min ? 'true' : 'false',
      role: 'alert',
      ...(min ? { title: healthBannerTooltip } : {}),
      onClick: () => {
        if (!min) {
          const sel = typeof globalThis.getSelection === 'function' ? String(globalThis.getSelection() || '') : ''
          if (sel) return
        }
        toggleHealthBanner()
      },
      style: {
        display: 'flex',
        ...(min ? { alignItems: 'center', gap: 8, padding: '7px 12px', overflow: 'hidden' } : { flexDirection: 'column', gap: 6, padding: '10px 12px' }),
        borderRadius: 10,
        border: `1px solid color-mix(in srgb, ${healthBannerTone} 55%, var(--border))`,
        background: `color-mix(in srgb, ${healthBannerTone} 10%, transparent)`,
        fontSize: '0.75rem',
        cursor: 'pointer',
        flexShrink: 0
      },
      children: [
        jsxs('button', {
          type: 'button',
          'data-action': 'toggle-health-banner',
          'aria-expanded': min ? 'false' : 'true',
          'aria-label': `${healthBannerTitle} (${healthBannerCountLabel}) — click to ${min ? 'expand' : 'collapse'}`,
          onClick: e => { e?.stopPropagation?.(); toggleHealthBanner() },
          style: {
            display: min ? 'inline-flex' : 'flex',
            ...(min ? { whiteSpace: 'nowrap', flexShrink: 0 } : { width: '100%', textAlign: 'left' }),
            alignItems: 'center',
            gap: 6,
            background: 'transparent',
            border: 'none',
            padding: 0,
            fontFamily: 'inherit',
            color: healthBannerTone,
            fontWeight: 700,
            fontSize: '0.75rem',
            cursor: 'pointer'
          },
          children: [
            jsx('span', { 'aria-hidden': 'true', style: { fontSize: '0.72rem', width: 10, flexShrink: 0 }, children: min ? '▸' : '▾' }),
            jsx('span', { children: healthBannerTitle }),
            jsx('span', {
              style: {
                fontSize: '0.66rem',
                fontWeight: 650,
                padding: '1px 7px',
                borderRadius: 999,
                border: `1px solid color-mix(in srgb, ${healthBannerTone} 50%, transparent)`,
                fontVariantNumeric: 'tabular-nums'
              },
              children: healthBannerCountLabel
            })
          ]
        }),
        min
          ? jsx('span', {
              'data-slot': 'loops-health-inline-summary',
              style: {
                flex: 1,
                minWidth: 0,
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
                color: C.muted,
                fontSize: '0.72rem'
              },
              children: healthBannerInlineSummary
            })
          : jsxs('div', {
              'data-slot': 'loops-health-alert-list',
              style: { display: 'flex', flexDirection: 'column', gap: 4 },
              children: healthAlerts.map((alert, idx) => {
                const isErr = str(alert.severity).toLowerCase() === 'error'
                const toneColor = isErr ? '#ef4444' : '#f59e0b'
                return jsxs('div', {
                  'data-slot': 'loops-health-alert-item',
                  'data-severity': isErr ? 'error' : 'warn',
                  'data-source': str(alert.source || 'system'),
                  style: { display: 'flex', alignItems: 'baseline', gap: 7, flexWrap: 'wrap', fontSize: '0.73rem' },
                  children: [
                    jsx('span', { style: { width: 6, height: 6, borderRadius: '50%', background: toneColor, flexShrink: 0, alignSelf: 'center' } }),
                    jsx('strong', { style: { color: toneColor, fontWeight: 650 }, children: str(alert.title || alert.id || 'Health issue') }),
                    alert.detail ? jsx('span', { style: { color: C.muted, wordBreak: 'break-word' }, children: `— ${str(alert.detail)}` }) : null
                  ]
                }, str(alert.id || idx))
              })
            })
      ]
    })
  }

  // ── 1-Click Repo Loop Setup Wizard (`mode === 'setup'`) ──────────────────
  if (mode === 'setup') {
    const suggestedLane = setupLaneInput || str(setupPreview?.suggested_lane || setupPreview?.lane || str(setupRepoPath).replace(/^.*\//, ''))
    const filesToCreate = Array.isArray(setupPreview?.files) ? setupPreview.files : []
    const q = setupRepoFilter.trim().toLowerCase()
    const filteredUnconfigured = q
      ? unconfigured.filter(r => `${str(r.repo_name || r.name)} ${str(r.repo_path || r.path)}`.toLowerCase().includes(q))
      : unconfigured
    return jsxs('div', {
      'data-slot': 'loops-page',
      'data-mode': 'setup',
      style: { display: 'flex', flexDirection: 'column', gap: 14, padding: '18px 22px', maxWidth: 820, margin: '0 auto', width: '100%', overflow: 'auto', height: '100%' },
      children: [
        jsxs('div', {
          style: { display: 'flex', alignItems: 'center', gap: 10 },
          children: [
            jsx('button', { type: 'button', className: BTN, 'data-action': 'loops-back-portfolio', onClick: () => store.openLoopsPortfolio?.(), children: '← Portfolio' }),
            jsx('h1', { style: { margin: 0, fontSize: '1.05rem', fontWeight: 700 }, children: 'Add / Configure Repo Loop' })
          ]
        }),
        renderHealthBanner(),
        jsxs('div', {
          'data-slot': 'loops-setup',
          style: { display: 'flex', flexDirection: 'column', gap: 12, padding: 14, borderRadius: 10, border: `1px solid ${C.border}` },
          children: [
            jsxs('div', {
              style: { display: 'flex', gap: 8, alignItems: 'center' },
              children: [
                jsx('input', {
                  type: 'text',
                  'data-slot': 'setup-repo-input',
                  value: setupRepoPath,
                  placeholder: '/path/to/repo',
                  onChange: e => store.$setupRepoPath.set(e.target.value),
                  style: { flex: 1, height: 30, padding: '0 10px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'transparent', color: 'var(--foreground)', fontSize: '0.8125rem' }
                }),
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': 'preview-loop-bootstrap',
                  disabled: setupPreviewLoading || !str(setupRepoPath).trim(),
                  onClick: () => void store.previewLoopBootstrap?.(setupRepoPath),
                  children: setupPreviewLoading ? 'Inspecting…' : 'Preview'
                })
              ]
            }),
            setupPreviewError ? jsx('div', { style: { color: '#ef4444', fontSize: '0.78rem' }, children: setupPreviewError }) : null,
            setupPreview
              ? jsxs('div', {
                  'data-slot': 'setup-preview-card',
                  style: { display: 'flex', flexDirection: 'column', gap: 8, padding: 10, borderRadius: 8, background: 'color-mix(in srgb, var(--foreground) 3%, transparent)', fontSize: '0.8rem' },
                  children: [
                    jsx('div', { style: { fontWeight: 650 }, children: `Detected: ${str(setupPreview.repo_name || suggestedLane)} (${str(setupPreview.stack || setupPreview.language || 'git repo')})` }),
                    filesToCreate.length > 0
                      ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: `Files to create: ${filesToCreate.join(', ')}` })
                      : null
                  ]
                })
              : null,
            jsxs('div', {
              style: { display: 'flex', flexWrap: 'wrap', gap: 10, alignItems: 'center' },
              children: [
                jsxs('label', {
                  style: { display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: '0.78rem' },
                  children: [
                    jsx('span', { style: { color: C.muted }, children: 'Lane:' }),
                    jsx('input', {
                      type: 'text',
                      'data-slot': 'setup-lane-input',
                      value: suggestedLane,
                      onChange: e => setSetupLaneInput(e.target.value),
                      style: { width: 160, height: 26, padding: '0 8px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'transparent', color: 'var(--foreground)', fontSize: '0.78rem' }
                    })
                  ]
                }),
                jsxs('label', {
                  style: { display: 'inline-flex', alignItems: 'center', gap: 6, fontSize: '0.78rem' },
                  children: [
                    jsx('span', { style: { color: C.muted }, children: 'Merge mode:' }),
                    jsxs('select', {
                      'data-slot': 'setup-merge-mode',
                      value: setupMergeMode,
                      onChange: e => setSetupMergeMode(e.target.value),
                      style: { height: 26, padding: '0 6px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'var(--background, #18181b)', color: 'var(--foreground)', fontSize: '0.78rem' },
                      children: [
                        jsx('option', { value: 'pr', children: 'PR' }),
                        jsx('option', { value: 'merge_queue', children: 'Merge Queue' })
                      ]
                    })
                  ]
                }),
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': 'confirm-loop-bootstrap',
                  style: { ...ACCENT, marginLeft: 'auto' },
                  disabled: actionBusy === 'bootstrap' || !str(setupRepoPath).trim(),
                  onClick: () => void store.runLoopBootstrap?.({ repo_path: setupRepoPath, lane: suggestedLane, merge_mode: setupMergeMode }),
                  children: actionBusy === 'bootstrap' ? 'Bootstrapping…' : 'Create & Start Repo Loop'
                })
              ]
            })
          ]
        }),
        unconfigured.length > 0
          ? jsxs('div', {
              'data-slot': 'loop-unconfigured-list',
              style: { display: 'flex', flexDirection: 'column', gap: 8 },
              children: [
                jsxs('div', {
                  style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
                  children: [
                    jsx('h2', { style: { margin: 0, fontSize: '0.85rem', fontWeight: 650, color: C.muted }, children: `Unconfigured Repos (${unconfigured.length})` }),
                    jsx('input', {
                      type: 'search',
                      'data-slot': 'setup-repo-filter',
                      value: setupRepoFilter,
                      placeholder: 'Filter repos…',
                      onChange: e => setSetupRepoFilter(e.target.value),
                      style: { width: 200, height: 26, padding: '0 8px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'transparent', color: 'var(--foreground)', fontSize: '0.75rem' }
                    })
                  ]
                }),
                ...filteredUnconfigured.map((repo, idx) => {
                  const rp = str(repo.repo_path || repo.path || '')
                  const subs = Array.isArray(repo.detected_subsystems) ? repo.detected_subsystems : []
                  return jsxs('div', {
                    'data-slot': 'unconfigured-repo-row',
                    style: { display: 'flex', alignItems: 'center', gap: 10, padding: '8px 12px', borderRadius: 8, border: `1px solid ${C.border}`, fontSize: '0.8rem' },
                    children: [
                      jsx('span', { style: { fontWeight: 600 }, children: str(repo.repo_name || repo.name || rp) }),
                      subs.length > 0
                        ? jsx('span', { style: { fontSize: '0.68rem', color: C.muted, padding: '1px 6px', borderRadius: 999, border: `1px solid ${C.border}` }, children: subs.join(', ') })
                        : null,
                      jsx('span', { style: { fontSize: '0.72rem', color: C.muted, flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: rp }),
                      jsx('button', {
                        type: 'button',
                        className: BTN,
                        'data-action': 'setup-repo-loop',
                        onClick: () => store.openLoopSetup?.(rp),
                        children: 'Configure →'
                      })
                    ]
                  }, rp || idx)
                })
              ]
            })
          : null
      ]
    })
  }

  // ── Per-Repo / Campaign Flight Deck (`mode === 'detail'`) ────────────────
  if (mode === 'detail' && selectedLane) {
    const view = loopViewByLane?.[selectedLane] || null
    const header = view?.header || {}
    const telemetry = view?.telemetry || {}
    const metrics = telemetry.metrics || {}
    const cardSt = c => str(c.st ?? c.status).toLowerCase()
    const cardMs = c => str(c.ms ?? c.group ?? c.milestone ?? '')
    const cardRc = c => Number(c.rc ?? c.run_count ?? c.runs ?? 0) || 0
    const cardMr = c => Math.max(1, Number(c.mr ?? c.max_runs ?? 5) || 5)
    const cardPr = extractPrNum
    const cardWait = c => str(c.wait?.note ?? c.wait_note ?? '')
    const cardWk = c => str(c.wk ?? c.worker ?? '')
    const fmtEta = v => {
      if (v == null || v === '') return '—'
      if (typeof v === 'number' && Number.isFinite(v)) return `${Number(v.toFixed(1))}d`
      return str(v)
    }

    const pipeline = header.pipeline && typeof header.pipeline === 'object' ? header.pipeline : {}
    const headerCounts = header.counts && typeof header.counts === 'object' ? header.counts : {}
    const allCards = Array.isArray(telemetry.cards) ? telemetry.cards : []
    const settled = Number(metrics.done ?? metrics.settled ?? header.done ?? header.settled ?? 0) || 0
    const running = Number(
      pipeline.running ??
      header.concurrency?.running ??
      header.concurrency?.active ??
      headerCounts.running ??
      metrics.running ??
      header.running ??
      0
    ) || 0
    const prCiCount = Number(
      pipeline.pr_ci ??
      metrics.pr_ci ??
      metrics.in_ci ??
      allCards.filter(c => ['ci', 'ci_waiting'].includes(cardSt(c)) || ['github_pr_checks', 'github_run'].includes(str(c.wait?.kind).toLowerCase())).length
    ) || 0
    const mqCount = Number(
      pipeline.merge_queue ??
      metrics.merge_queue ??
      allCards.filter(c => cardSt(c) === 'merge_queue' || str(c.wait?.kind).toLowerCase() === 'merge_queue').length
    ) || 0
    const inCiCount = Number(pipeline.in_ci_mq ?? metrics.in_ci_mq ?? (prCiCount + mqCount)) || 0
    const maxConc = Number(header.concurrency?.max ?? header.lane?.max_concurrent_runs ?? header.max_concurrent_runs ?? metrics.max_concurrent_runs ?? 4) || 4
    const total = Math.max(settled + running, Number(metrics.total ?? header.total ?? 0) || 0)
    const pct = total > 0 ? Math.round((settled / total) * 100) : 0
    const cbTripped = Number(metrics.cbTrippedCount ?? metrics.cb_tripped ?? 0) || 0
    const paused = Boolean(header.lane_paused ?? header.paused)
    const nextGate = telemetry.nextFanoutGate || null
    const nextGateKey = nextGate ? str(nextGate.nodeKey ?? nextGate.cardId ?? nextGate.key ?? nextGate.card_id ?? nextGate.id) : ''
    const nextGateUnblocks = nextGate ? (Number(nextGate.downstreamCount ?? nextGate.unblocks ?? 0) || 0) : 0
    const nextGateGroups = Array.isArray(nextGate?.unlockedGroups) ? nextGate.unlockedGroups : []
    const nextGateHumanHold = Boolean(nextGate?.hasHumanHold)
    const rootBlockers = Array.isArray(telemetry.rootBlockers) ? telemetry.rootBlockers : []
    const spineServices = Array.isArray(telemetry.spineServices) ? telemetry.spineServices : []
    const workers = Array.isArray(telemetry.workers) ? telemetry.workers : []
    const groups = Array.isArray(telemetry.groups) ? telemetry.groups : []
    const inFlight = Array.isArray(view?.active) && view.active.length ? view.active : allCards.filter(c => ['running', 'in_progress', 'blocked', 'ci', 'merge_queue'].includes(cardSt(c)))
    const kaizen = telemetry.kaizen || {}
    const waterfall = Array.isArray(kaizen.waterfall) ? kaizen.waterfall : []
    const probes = Array.isArray(kaizen.probes) ? kaizen.probes : []
    const specs = normalizeLoopSpecs(view)
    const ideas = Array.isArray(kaizen.ideas) ? kaizen.ideas : []

    const rolesRoi = telemetry.rolesAndRoi || {}
    const roiFunnel = rolesRoi.funnel || {}
    const fProposed = Number(roiFunnel.proposed ?? 0) || 0
    const fPassed = Number(roiFunnel.passed ?? 0) || 0
    const fKilled = Number(roiFunnel.rejected ?? 0) || 0
    const fAuto = Number(roiFunnel.auto_approved ?? 0) || 0
    const fInbox = Number(roiFunnel.inbox_escalated ?? 0) || 0
    const fShipped = Number(roiFunnel.shipped ?? 0) || 0
    const discoveryOverheadPct = Number(rolesRoi.discoveryOverheadPct ?? 0) || 0
    const discoveryTargetPct = Number(rolesRoi.discoveryTargetPct ?? 20) || 20
    const discoveryWithinBudget = discoveryOverheadPct <= discoveryTargetPct
    const popQuizCount = Number(rolesRoi.popQuizCount ?? 0) || 0
    const calItems = Array.isArray(rolesRoi.calibration) ? rolesRoi.calibration : []
    const calMedianRaw = rolesRoi.calibrationMedianRatio ?? null
    const settledWithP90 = calItems.filter(it => it.actual_cost_usd != null && it.cost_p90 != null)
    const calWithinP90Raw = settledWithP90.length > 0
      ? Math.round((settledWithP90.filter(it => Number(it.actual_cost_usd) <= Number(it.cost_p90)).length / settledWithP90.length) * 100)
      : null
    const roleRows = Array.isArray(rolesRoi.byRole) ? rolesRoi.byRole : []
    const scannerRows = Array.isArray(rolesRoi.byLens) ? rolesRoi.byLens : []

    const soakDays = Number(metrics.soakDays ?? metrics.soak_days ?? 2) || 2
    const baseEta = etaMode === 'burst'
      ? fmtEta(metrics.burstEtaDays ?? metrics.eta_burst)
      : fmtEta(metrics.rollingEtaDays ?? metrics.eta_rolling ?? metrics.eta)
    const etaDisplay = addSoak && baseEta !== '—' ? `${baseEta} + ${soakDays}d soak` : baseEta

    const filteredExplorerCards = allCards.filter(c => {
      const st = cardSt(c)
      if (explorerStatus === 'running' && !['running', 'in_progress'].includes(st)) return false
      if (explorerStatus === 'ci' && !['ci', 'merge_queue', 'ci_waiting'].includes(st)) return false
      if (explorerStatus === 'dep_gated' && !['dep_gated', 'blocked', 'waiting'].includes(st)) return false
      if (explorerStatus === 'done' && !['done', 'settled', 'completed'].includes(st)) return false
      if (groupFilter && groupFilter !== 'all' && cardMs(c) !== groupFilter) return false
      if (explorerQuery.trim()) {
        const q = explorerQuery.trim().toLowerCase()
        if (!`${str(c.title)} ${str(c.id || c.card_id)} ${cardMs(c)}`.toLowerCase().includes(q)) return false
      }
      return true
    })

    const subtabs = [
      { id: 'progress', label: 'Burndown & Tracks' },
      { id: 'dag', label: 'Critical-Path DAG' },
      { id: 'kaizen', label: 'Supply, Specs & Probes' },
      { id: 'explorer', label: 'Card Explorer' },
      { id: 'roles', label: 'Roles & ROI' }
    ]

    return jsxs('div', {
      'data-slot': 'loops-page',
      'data-mode': 'detail',
      'data-lane': selectedLane,
      style: { display: 'flex', flexDirection: 'column', gap: 6, padding: '8px 14px 16px', height: '100%', overflow: 'auto' },
      children: [
        // Top Switcher Bar
        jsxs('div', {
          'data-slot': 'loops-detail-topbar',
          style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
          children: [
            jsx('button', { type: 'button', className: BTN, 'data-action': 'loops-back-portfolio', style: { height: 22, padding: '0 7px', fontSize: '0.73rem' }, onClick: () => store.openLoopsPortfolio?.(), children: '← Portfolio' }),
            jsxs('select', {
              'data-slot': 'loops-lane-select',
              value: selectedLane,
              onChange: e => store.openLoopDetail?.(e.target.value, selectedTab),
              style: { height: 22, padding: '0 6px', borderRadius: 5, border: `1px solid ${C.border}`, background: 'var(--background, #18181b)', color: 'var(--foreground)', fontSize: '0.75rem', fontWeight: 600 },
              children: (() => {
                const seenOpt = new Set()
                const opts = []
                const addOpt = (ln, lbl) => {
                  const k = str(ln).trim()
                  if (!k || seenOpt.has(k)) return
                  seenOpt.add(k)
                  opts.push({ lane: k, label: str(lbl || k) })
                }
                for (const l of loops) addOpt(l.lane, l.title || l.repo_name || l.lane)
                for (const p of projectRoleMixes) addOpt(p.lane, p.title || p.lane)
                for (const l of (Array.isArray(loopsData?.lanes_without_loop) ? loopsData.lanes_without_loop : [])) addOpt(l.lane || l.name, l.title || l.lane || l.name)
                addOpt(selectedLane, selectedLane)
                return opts.map(o => jsx('option', { value: o.lane, children: o.label }, o.lane))
              })()
            }),
            jsx('button', { type: 'button', className: BTN, 'data-action': 'open-manager-log', style: { height: 22, padding: '0 7px', fontSize: '0.73rem' }, onClick: () => setShowManagerLog(v => !v), children: 'Manager Log' }),
            jsx('button', { type: 'button', className: BTN, 'data-action': 'open-new-idea', style: { ...ACCENT, height: 22, padding: '0 7px', fontSize: '0.73rem' }, onClick: () => setShowIdeaModal(v => !v), children: '+ New Idea' }),
            jsx('button', { type: 'button', className: BTN, 'data-action': 'refresh-loop-view', style: { marginLeft: 'auto', height: 22, padding: '0 7px', fontSize: '0.73rem' }, onClick: () => { void store.fetchLoopView?.(selectedLane); void store.fetchLoops?.({ silent: true }) }, children: loopViewLoading ? '…' : '↻' })
          ]
        }),

        // System Health / Stall Alert Banner (always visible in header when active)
        renderHealthBanner(),

        // Missing Lane Banner
        view?.lane_status === 'missing_lane'
          ? jsxs('div', {
              'data-slot': 'loops-missing-lane-banner',
              style: { display: 'flex', alignItems: 'center', gap: 10, padding: '9px 12px', borderRadius: 9, border: '1px solid #f59e0b', background: 'color-mix(in srgb, #f59e0b 10%, transparent)', fontSize: '0.8rem' },
              children: [
                jsx('span', { style: { flex: 1, fontWeight: 600, color: '#f59e0b' }, children: `Lane "${selectedLane}" is configured locally but not yet registered in Aurora Control Plane.` }),
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': 'register-aurora-lane',
                  style: ACCENT,
                  disabled: Boolean(actionBusy),
                  onClick: () => void store.updateLoopGovernor?.(selectedLane, { max_concurrent_runs: maxConc, paused: false, reason: 'Register Aurora lane' }),
                  children: 'Register Aurora Lane'
                })
              ]
            })
          : null,

        loopViewError ? jsx('div', { style: { color: '#ef4444', fontSize: '0.78rem' }, children: loopViewError }) : null,

        // Inline Manager Log Modal
        showManagerLog
          ? jsxs('div', {
              'data-slot': 'loops-manager-log-modal',
              style: { padding: 12, borderRadius: 10, border: `1px solid ${C.accent}`, background: 'color-mix(in srgb, var(--foreground) 4%, var(--background, #18181b))', display: 'flex', flexDirection: 'column', gap: 8 },
              children: [
                jsxs('div', {
                  style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between' },
                  children: [
                    jsx('strong', { style: { fontSize: '0.82rem' }, children: `Manager Log · ${selectedLane}` }),
                    jsx('button', { type: 'button', className: BTN, onClick: () => setShowManagerLog(false), children: 'Close' })
                  ]
                }),
                jsx('pre', {
                  style: { margin: 0, maxHeight: 180, overflow: 'auto', fontSize: '0.72rem', whiteSpace: 'pre-wrap', color: C.muted },
                  children: Array.isArray(header.manager_log) ? header.manager_log.join('\n') : str(header.manager_log || 'No recent manager log entries.')
                })
              ]
            })
          : null,

        // Inline + New Idea Modal
        showIdeaModal
          ? jsxs('div', {
              'data-slot': 'loops-new-idea-modal',
              style: { padding: 12, borderRadius: 10, border: `1px solid ${C.accent}`, background: 'color-mix(in srgb, var(--foreground) 4%, var(--background, #18181b))', display: 'flex', flexDirection: 'column', gap: 8 },
              children: [
                jsxs('div', {
                  style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between' },
                  children: [
                    jsx('strong', { style: { fontSize: '0.82rem' }, children: `Record New Idea for ${selectedLane}` }),
                    jsx('button', { type: 'button', className: BTN, onClick: () => setShowIdeaModal(false), children: 'Cancel' })
                  ]
                }),
                jsxs('div', {
                  style: { display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' },
                  children: [
                    jsx('input', {
                      type: 'text',
                      'data-slot': 'new-idea-title',
                      value: ideaTitle,
                      placeholder: 'Idea title…',
                      onChange: e => setIdeaTitle(e.target.value),
                      style: { flex: '1 1 220px', height: 28, padding: '0 8px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'transparent', color: 'var(--foreground)', fontSize: '0.8rem' }
                    }),
                    jsxs('select', {
                      'data-slot': 'new-idea-priority',
                      value: ideaPriority,
                      onChange: e => setIdeaPriority(e.target.value),
                      style: { height: 28, borderRadius: 6, border: `1px solid ${C.border}`, background: 'var(--background, #18181b)', color: 'var(--foreground)', fontSize: '0.78rem' },
                      children: ['P0', 'P1', 'P2', 'P3'].map(p => jsx('option', { value: p, children: p }, p))
                    }),
                    jsxs('label', {
                      style: { display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: '0.75rem', color: C.muted },
                      children: [
                        jsx('input', { type: 'checkbox', checked: ideaCreateIssue, onChange: e => setIdeaCreateIssue(e.target.checked) }),
                        jsx('span', { children: 'Create GitHub issue' })
                      ]
                    }),
                    jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'submit-new-idea',
                      style: ACCENT,
                      disabled: actionBusy === 'idea' || !ideaTitle.trim(),
                      onClick: async () => {
                        const res = await store.submitLoopIdea?.({ lane: selectedLane, repo_path: header.repo_path || '', title: ideaTitle, priority: ideaPriority, create_github_issue: ideaCreateIssue })
                        if (res) { setIdeaTitle(''); setShowIdeaModal(false) }
                      },
                      children: actionBusy === 'idea' ? 'Saving…' : 'Submit Idea'
                    })
                  ]
                })
              ]
            })
          : null,

        // Header Card: Spine/Probes + Worker Fleet + Concurrency Slider + Pause/Resume + R4 Pill + Saturation Telemetry
        (() => {
          const detailLoop = loops.find(l => str(l?.lane) === selectedLane) || null
          const detailProjMix = projectRoleMixes.find(p => str(p?.lane) === selectedLane) || null
          const detailAurora = (loopsData?.aurora_lanes && typeof loopsData.aurora_lanes === 'object' && !Array.isArray(loopsData.aurora_lanes)
            ? loopsData.aurora_lanes[selectedLane]
            : null)
            || (Array.isArray(loopsData?.lanes_without_loop)
              ? loopsData.lanes_without_loop.find(l => str(l?.lane || l?.name) === selectedLane)
              : null)
            || null
          const detailSat = (view?.saturation && typeof view.saturation === 'object' ? view.saturation : null)
            || (detailLoop?.saturation && typeof detailLoop.saturation === 'object' ? detailLoop.saturation : null)
            || (detailProjMix?.saturation && typeof detailProjMix.saturation === 'object' ? detailProjMix.saturation : null)
            || (detailAurora?.saturation && typeof detailAurora.saturation === 'object' ? detailAurora.saturation : null)
          const detailAttr = describeConcurrencyAttribution({
            max_concurrent_runs: maxConc,
            max_concurrent_runs_set_by: header.concurrency?.set_by ?? detailLoop?.max_concurrent_runs_set_by ?? detailProjMix?.max_concurrent_runs_set_by ?? detailAurora?.max_concurrent_runs_set_by ?? detailSat?.set_by ?? null,
            max_concurrent_runs_reason: header.concurrency?.reason ?? detailLoop?.max_concurrent_runs_reason ?? detailProjMix?.max_concurrent_runs_reason ?? detailAurora?.max_concurrent_runs_reason ?? detailSat?.set_reason ?? null,
            max_concurrent_runs_expires_at: header.concurrency?.expires_at ?? header.concurrency?.pinned_until ?? detailLoop?.max_concurrent_runs_expires_at ?? detailProjMix?.max_concurrent_runs_expires_at ?? detailAurora?.max_concurrent_runs_expires_at ?? null
          }, detailSat)
          const detailHasLoop = typeof detailSat?.has_loop === 'boolean'
            ? detailSat.has_loop
            : (detailLoop ? true : (typeof detailAurora?.has_loop === 'boolean' ? detailAurora.has_loop : (typeof detailProjMix?.has_loop === 'boolean' ? detailProjMix.has_loop : true)))
          const detailMissingLane = str(view?.lane_status) === 'missing_lane' || str(detailLoop?.status || detailLoop?.lane_status) === 'missing_lane'
          const detailTierMeta = detailHasLoop ? saturationTierMeta(detailSat?.tier) : null
          const detailReady = Number(detailSat?.ready ?? header.pipeline?.next_up ?? detailLoop?.ready ?? detailAurora?.ready ?? 0) || 0
          const detailFloor = detailSat?.min_active_runs != null ? parseMaxCap(detailSat.min_active_runs) : null
          const detailStarved = Boolean(detailSat?.starved)
          const detailResearchCap = detailHasLoop && detailSat?.research_cap != null ? (Number(detailSat.research_cap) || 0) : null
          const detailRedMain = detailHasLoop && isLaneMainCiRed({
            watchMain: detailLoop?.health?.watch_main,
            mainState: header.main?.state,
            saturation: detailSat,
            concAttr: detailAttr
          })
          const hasDetailBacklog = Boolean(detailHasLoop && detailSat && (detailSat.ideas_count != null || detailSat.proposed_count != null || detailSat.active_specs_count != null))
          const detailRefillBusy = actionBusy === `saturate:${selectedLane}`

          return jsxs('div', {
            'data-slot': 'loops-header-card',
            style: { display: 'flex', flexDirection: 'column', gap: 5, padding: '6px 10px', borderRadius: 7, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)' },
            children: [
              jsxs('div', {
                style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
                children: [
                  jsx('h2', { style: { margin: 0, fontSize: '0.88rem', fontWeight: 700 }, children: str(header.title || header.repo_name || selectedLane) }),
                  jsx('span', {
                    'data-slot': 'loops-r4-pill',
                    style: { padding: '1px 6px', borderRadius: 999, border: '1px solid color-mix(in srgb, #22c55e 45%, transparent)', background: 'color-mix(in srgb, #22c55e 12%, transparent)', color: '#22c55e', fontSize: '0.64rem', fontWeight: 650 },
                    children: str(header.r4_health || metrics.r4_health || 'R4 OK')
                  }),
                  spineServices.length > 0
                    ? jsxs('div', {
                        'data-slot': 'loops-spine-pills',
                        style: { display: 'inline-flex', flexWrap: 'wrap', gap: 4 },
                        children: spineServices.map((svc, idx) => {
                          const isOk = svc.ok === true || ['ok', 'active', 'pass'].includes(str(svc.status).toLowerCase())
                          const dotColor = isOk ? '#22c55e' : (svc.ok === false ? '#ef4444' : loopToneColor(svc.status))
                          return jsxs('span', {
                            style: { display: 'inline-flex', alignItems: 'center', gap: 4, padding: '1px 6px', borderRadius: 999, border: `1px solid ${C.border}`, fontSize: '0.64rem' },
                            children: [
                              jsx('span', { style: { width: 5, height: 5, borderRadius: '50%', background: dotColor } }),
                              jsx('span', { children: str(svc.name ?? svc.label ?? svc.id) })
                            ]
                          }, idx)
                        })
                      })
                    : null,
                  jsxs('div', {
                    style: { marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' },
                    children: [
                      detailAttr.badgeLabel
                        ? jsx('span', {
                            'data-slot': 'loops-concurrency-attribution',
                            'data-attribution': detailAttr.kind,
                            title: detailAttr.tooltip,
                            style: {
                              display: 'inline-flex',
                              alignItems: 'center',
                              gap: 4,
                              padding: '1px 7px',
                              borderRadius: 999,
                              border: `1px solid color-mix(in srgb, ${detailAttr.color} 55%, transparent)`,
                              background: `color-mix(in srgb, ${detailAttr.color} 12%, transparent)`,
                              color: detailAttr.color,
                              fontSize: '0.64rem',
                              fontWeight: 700,
                              fontVariantNumeric: 'tabular-nums',
                              whiteSpace: 'nowrap'
                            },
                            children: detailAttr.badgeLabel
                          })
                        : null,
                      (() => {
                        const basePips = [1, 2, 4, 6, 8, 12, 16]
                        const pipSet = new Set(basePips)
                        pipSet.add(maxConc)
                        if (detailAttr.restoreCap !== null && detailAttr.restoreCap > 0) pipSet.add(detailAttr.restoreCap)
                        const pips = [...pipSet].sort((a, b) => a - b)
                        const setConc = n => {
                          const clamped = Math.max(1, Math.min(24, Number(n) || 1))
                          if (clamped === maxConc) return
                          void store.updateLoopGovernor?.(selectedLane, { max_concurrent_runs: clamped })
                        }
                        return jsxs('div', {
                          'data-slot': 'loops-concurrency-pips',
                          'data-attribution': detailAttr.kind,
                          title: detailAttr.tooltip,
                          role: 'group',
                          'aria-label': 'Max concurrency',
                          style: { display: 'inline-flex', alignItems: 'center', gap: 2, fontSize: '0.68rem', color: C.muted },
                          children: [
                            jsx('span', { style: { marginRight: 2, fontWeight: 600 }, children: 'Max:' }),
                            jsx('button', {
                              type: 'button',
                              className: BTN,
                              'data-action': 'concurrency-dec',
                              title: 'Decrease max concurrency',
                              disabled: Boolean(actionBusy) || maxConc <= 1,
                              onClick: () => setConc(maxConc - 1),
                              style: { height: 20, minWidth: 20, padding: '0 4px', fontSize: '0.7rem' },
                              children: '−'
                            }),
                            ...pips.map(n => {
                              const active = n === maxConc
                              const isRestoreTarget = !active && detailAttr.restoreCap !== null && n === detailAttr.restoreCap
                              return jsx('button', {
                                type: 'button',
                                className: BTN,
                                'data-slot': 'concurrency-pip',
                                'data-value': String(n),
                                'data-restore-cap': isRestoreTarget ? 'true' : undefined,
                                title: isRestoreTarget
                                  ? `Base [restore_cap=${n}] before ${detailAttr.kind === 'burst' ? 'repopt:saturate elastic burst' : 'CI Guard throttle'}`
                                  : undefined,
                                'aria-pressed': active ? 'true' : 'false',
                                disabled: Boolean(actionBusy),
                                onClick: () => setConc(n),
                                style: {
                                  height: 20,
                                  minWidth: 21,
                                  padding: '0 5px',
                                  fontSize: '0.67rem',
                                  fontWeight: active || isRestoreTarget ? 700 : 500,
                                  fontVariantNumeric: 'tabular-nums',
                                  ...(isRestoreTarget ? { border: `1px dashed ${detailAttr.color}`, color: detailAttr.color } : {}),
                                  ...(active ? ACCENT : {})
                                },
                                children: String(n)
                              }, n)
                            }),
                            jsx('button', {
                              type: 'button',
                              className: BTN,
                              'data-action': 'concurrency-inc',
                              title: 'Increase max concurrency',
                              disabled: Boolean(actionBusy) || maxConc >= 24,
                              onClick: () => setConc(maxConc + 1),
                              style: { height: 20, minWidth: 20, padding: '0 4px', fontSize: '0.7rem' },
                              children: '+'
                            })
                          ]
                        })
                      })(),
                      jsx('button', {
                        type: 'button',
                        className: BTN,
                        'data-action': 'toggle-loop-pause',
                        disabled: Boolean(actionBusy),
                        style: { height: 20, padding: '0 7px', fontSize: '0.7rem' },
                        onClick: () => void store.updateLoopGovernor?.(selectedLane, { paused: !paused }),
                        children: paused ? '▶ Resume' : '⏸ Pause'
                      })
                    ]
                  })
                ]
              }),
              detailSat
                ? jsxs('div', {
                    'data-slot': 'loops-detail-saturation',
                    style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 5, fontSize: '0.64rem' },
                    children: renderSaturationPills({
                      isDetail: true,
                      lane: selectedLane,
                      hasLoop: detailHasLoop,
                      missingLane: detailMissingLane,
                      running,
                      ready: detailReady,
                      maxCap: maxConc,
                      utilPct: maxConc > 0 ? Math.round((running / maxConc) * 100) : null,
                      showUtilPill: !detailHasLoop && maxConc > 0,
                      isStarved: detailStarved,
                      tierMeta: detailTierMeta,
                      floorVal: detailFloor,
                      researchCapVal: detailResearchCap,
                      isRedMain: detailRedMain,
                      hasBacklog: hasDetailBacklog,
                      saturation: detailSat,
                      refillBusy: detailRefillBusy,
                      actionBusy,
                      onRefill: () => store.saturateLoops?.({ lane: selectedLane })
                    })
                  })
                : null,
              workers.length > 0
                ? jsxs('div', {
                    'data-slot': 'loops-worker-fleet',
                    style: { display: 'flex', flexWrap: 'wrap', gap: 4, fontSize: '0.65rem', color: C.muted },
                    children: workers.map((w, idx) =>
                      jsx('span', {
                        style: { padding: '1px 5px', borderRadius: 4, border: `1px solid ${C.border}`, fontVariantNumeric: 'tabular-nums' },
                        children: `${str(w.name || w.id)} ${Number(w.active ?? w.busy ?? 0)}/${Number(w.max ?? w.capacity ?? w.slots ?? 0)}`
                      }, idx)
                    )
                  })
                : null
            ]
          })
        })(),

        // Lane Guardian Panel (mode toggle, manual triggers, retro meter, bottlenecks/suggestions, recent actions)
        (() => {
          const laneLoop = loops.find(l => str(l?.lane) === selectedLane)
          const laneExtra = (Array.isArray(loopsData?.lanes_without_loop) ? loopsData.lanes_without_loop : []).find(l => str(l?.lane || l?.name) === selectedLane)
          const laneMix = projectRoleMixes.find(p => str(p?.lane) === selectedLane)
          const laneAurora = loopsData?.aurora_lanes && typeof loopsData.aurora_lanes === 'object' ? loopsData.aurora_lanes[selectedLane] : null
          const guardianSource = view?.guardian
            ?? view?.lane_summary
            ?? laneLoop
            ?? laneExtra
            ?? laneMix
            ?? laneAurora
            ?? null
          return jsx(LaneGuardianPanel, {
            lane: selectedLane,
            guardian: guardianSource,
            busy: actionBusy,
            onUpdateMode: (ln, payload) => store.updateLaneGuardian?.(ln, payload),
            onTrigger: (ln, kind) => store.triggerLaneGuardian?.(ln, kind),
            onApplySuggestion: (ln, sid) => store.applyGuardianSuggestion?.(ln, sid),
            onDismissSuggestion: (ln, sid) => store.dismissGuardianSuggestion?.(ln, sid)
          })
        })(),

        // 4 Sub-Tabs
        jsx('div', {
          'data-slot': 'loops-subtabs',
          role: 'tablist',
          style: { display: 'flex', gap: 4, borderBottom: `1px solid ${C.border}`, paddingBottom: 4 },
          children: subtabs.map(t => {
            const active = selectedTab === t.id
            return jsx('button', {
              type: 'button',
              role: 'tab',
              'data-loop-tab': t.id,
              'aria-selected': active ? 'true' : 'false',
              onClick: () => store.$selectedLoopTab.set(t.id),
              style: {
                height: 22,
                padding: '0 8px',
                borderRadius: 5,
                border: active ? `1px solid ${C.accent}` : `1px solid transparent`,
                background: active ? 'color-mix(in srgb, var(--accent) 12%, transparent)' : 'transparent',
                color: active ? 'var(--foreground)' : C.muted,
                fontSize: '0.73rem',
                fontWeight: active ? 650 : 500,
                cursor: 'pointer'
              },
              children: t.label
            }, t.id)
          })
        }),

        // Tab 1: Burndown & Tracks (`progress`)
        selectedTab === 'progress'
          ? jsxs('div', {
              'data-slot': 'loops-tab-progress',
              style: { display: 'flex', flexDirection: 'column', gap: 8 },
              children: [
                // 4 Compact KPI Cards
                jsxs('div', {
                  'data-slot': 'loops-kpi-grid',
                  style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 6 },
                  children: [
                    // KPI 1: Cards Settled (3-segment bar)
                    jsxs('div', {
                      'data-slot': 'kpi-cards-settled',
                      style: { padding: '6px 9px', borderRadius: 7, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 3 },
                      children: [
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 6 },
                          children: [
                            jsx('span', { style: { fontSize: '0.64rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: 'Cards Settled' }),
                            jsx('span', { style: { fontSize: '0.92rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: `${settled}/${total} (${pct}%)` })
                          ]
                        }),
                        jsxs('div', {
                          'data-slot': 'settled-3seg-bar',
                          style: { display: 'flex', height: 5, borderRadius: 999, overflow: 'hidden', background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', marginTop: 2 },
                          children: [
                            jsx('div', { style: { width: `${total ? (settled / total) * 100 : 0}%`, background: '#22c55e' } }),
                            jsx('div', { style: { width: `${total ? (running / total) * 100 : 0}%`, background: '#3b82f6' } }),
                            inCiCount > 0 ? jsx('div', { style: { width: `${total ? (inCiCount / total) * 100 : 0}%`, background: '#a855f7' } }) : null
                          ]
                        })
                      ]
                    }),
                    // KPI 2: Live Execution (Running + PR/CI + CB tripped)
                    jsxs('div', {
                      'data-slot': 'kpi-live-exec',
                      style: { padding: '6px 9px', borderRadius: 7, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 3 },
                      children: [
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 6 },
                          children: [
                            jsx('span', { style: { fontSize: '0.64rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: 'Live Execution' }),
                            jsx('span', { style: { fontSize: '0.92rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: `${running}/${maxConc} active` })
                          ]
                        }),
                        jsxs('div', {
                          style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, fontSize: '0.68rem', fontVariantNumeric: 'tabular-nums' },
                          children: [
                            jsx('span', {
                              'data-slot': 'kpi-running-count',
                              style: { color: running > 0 ? '#3b82f6' : C.muted, fontWeight: 600 },
                              children: `${running} running`
                            }),
                            jsx('span', { style: { color: C.muted }, children: '·' }),
                            jsx('span', {
                              'data-slot': 'kpi-ci-count',
                              style: { color: inCiCount > 0 ? '#a855f7' : C.muted, fontWeight: 600 },
                              children: mqCount > 0 && prCiCount > 0
                                ? `${prCiCount} PR/CI · ${mqCount} MQ`
                                : (mqCount > 0 ? `${inCiCount} in PR/CI (${mqCount} MQ)` : `${inCiCount} in PR/CI`)
                            }),
                            jsx('span', { style: { color: C.muted }, children: '·' }),
                            jsx('span', { style: { color: cbTripped > 0 ? '#f59e0b' : C.muted }, children: cbTripped > 0 ? `${cbTripped} CB tripped` : '0 CB tripped' })
                          ]
                        })
                      ]
                    }),
                    // KPI 3: Clickable Next Fan-Out Gate
                    jsxs('button', {
                      type: 'button',
                      'data-slot': 'kpi-next-gate',
                      'data-action': 'jump-next-gate',
                      onClick: () => {
                        if (nextGate && nextGateKey) {
                          store.$selectedDagKey.set(nextGateKey)
                          store.$selectedLoopTab.set('dag')
                        }
                      },
                      style: { textAlign: 'left', padding: '6px 9px', borderRadius: 7, border: `1px solid ${nextGate ? 'color-mix(in srgb, #f59e0b 45%, var(--border))' : C.border}`, background: 'transparent', color: 'inherit', cursor: nextGate ? 'pointer' : 'default', display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 },
                      children: [
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'center', gap: 5, fontSize: '0.64rem', color: '#f59e0b', textTransform: 'uppercase', fontWeight: 650 },
                          children: [
                            jsx('span', { children: 'Next Fan-Out Gate' }),
                            nextGateHumanHold ? jsx('span', { style: { padding: '0 4px', borderRadius: 999, border: '1px solid #f59e0b', fontSize: '0.58rem' }, children: 'Human Hold' }) : null
                          ]
                        }),
                        jsx('div', { style: { fontSize: '0.76rem', fontWeight: 650, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: nextGate ? str(nextGate.title || nextGateKey) : 'None' }),
                        jsx('div', {
                          style: { fontSize: '0.66rem', color: C.muted, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
                          children: nextGate
                            ? `Unblocks ${nextGateUnblocks} cards${nextGateGroups.length ? ` (${nextGateGroups.join(', ')})` : ''} → DAG`
                            : 'No gated fan-out'
                        })
                      ]
                    }),
                    // KPI 4: Est. Code-Complete
                    jsxs('div', {
                      'data-slot': 'kpi-eta',
                      style: { padding: '6px 9px', borderRadius: 7, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 3 },
                      children: [
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', fontSize: '0.64rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 },
                          children: [
                            jsx('span', { children: 'Est. Code-Complete' }),
                            jsx('button', {
                              type: 'button',
                              className: BTN,
                              'data-action': 'eta-mode-toggle',
                              style: { height: 16, padding: '0 5px', fontSize: '0.6rem' },
                              onClick: () => setEtaMode(m => (m === 'burst' ? 'rolling' : 'burst')),
                              children: etaMode === 'burst' ? 'Burst' : '72h Rolling'
                            })
                          ]
                        }),
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                          children: [
                            jsx('div', { 'data-slot': 'kpi-eta-value', style: { fontSize: '0.92rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: etaDisplay }),
                            jsxs('label', {
                              style: { display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: '0.66rem', color: C.muted, cursor: 'pointer' },
                              children: [
                                jsx('input', { type: 'checkbox', 'data-action': 'eta-soak-toggle', checked: addSoak, onChange: e => setAddSoak(e.target.checked) }),
                                jsx('span', { children: `Add ${soakDays}d soak` })
                              ]
                            })
                          ]
                        })
                      ]
                    })
                  ]
                }),

                // Top Transitive Root Blockers (compact)
                rootBlockers.length > 0
                  ? jsxs('div', {
                      'data-slot': 'loops-root-blockers',
                      style: { display: 'flex', flexDirection: 'column', gap: 5, padding: '6px 10px', borderRadius: 7, border: `1px solid ${C.border}` },
                      children: [
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
                          children: [
                            jsx('strong', { style: { fontSize: '0.74rem' }, children: 'Top Transitive Root Blockers' }),
                            jsx('span', { style: { fontSize: '0.66rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${rootBlockers.length} leaf blocker${rootBlockers.length === 1 ? '' : 's'}` })
                          ]
                        }),
                        jsx('div', {
                          style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(230px, 1fr))', gap: 4 },
                          children: rootBlockers.map((b, idx) => {
                            const bKey = str(b.nodeKey ?? b.cardId ?? b.id ?? b.key ?? b.card_id)
                            const bTitle = str(b.title || bKey || `Blocker ${idx + 1}`)
                            const bSt = str(b.st ?? b.status ?? 'todo').toLowerCase()
                            const bHold = Boolean(b.hold ?? b.hasHumanHold)
                            const bUnblocks = Number(b.transitiveUnblocks ?? b.fanout ?? b.downstreamCount ?? b.unblocks ?? 0) || 0
                            const bPr = extractPrNum(b)
                            let badgeLabel = bSt
                            let badgeColor = loopToneColor(bSt)
                            if (bHold) {
                              badgeColor = '#ef4444'
                              badgeLabel = typeof b.hold === 'string' && b.hold
                                ? `${bSt} · ${b.hold}`
                                : (bSt === 'triage' ? 'triage · HOLD' : `${bSt} · HOLD`)
                            } else if (bSt === 'scheduled' && b.wait?.kind) {
                              badgeLabel = b.wait.kind === 'merge_queue' ? 'MQ' : str(b.wait.kind)
                            }
                            return jsxs('button', {
                              type: 'button',
                              'data-slot': 'root-blocker-row',
                              'data-action': 'jump-root-blocker',
                              'data-blocker-key': bKey,
                              onClick: () => {
                                if (bKey) {
                                  store.$selectedDagKey.set(bKey)
                                  store.$selectedLoopTab.set('dag')
                                }
                              },
                              style: {
                                display: 'flex',
                                alignItems: 'center',
                                gap: 5,
                                padding: '3px 7px',
                                borderRadius: 6,
                                border: `1px solid ${bHold ? 'color-mix(in srgb, #ef4444 45%, var(--border))' : C.border}`,
                                background: 'transparent',
                                color: 'inherit',
                                cursor: bKey ? 'pointer' : 'default',
                                textAlign: 'left',
                                fontSize: '0.71rem',
                                minWidth: 0
                              },
                              children: [
                                jsx('span', {
                                  'data-slot': 'root-blocker-unblocks',
                                  style: { padding: '0 4px', borderRadius: 4, border: `1px solid ${C.border}`, fontWeight: 700, fontSize: '0.63rem', color: bUnblocks >= 3 ? '#f59e0b' : 'var(--foreground)', fontVariantNumeric: 'tabular-nums', flexShrink: 0 },
                                  children: `Unblocks ${bUnblocks}`
                                }),
                                jsx('span', {
                                  'data-slot': 'root-blocker-badge',
                                  style: { padding: '0 5px', borderRadius: 999, border: `1px solid ${badgeColor}`, color: badgeColor, fontSize: '0.61rem', fontWeight: 650, flexShrink: 0 },
                                  children: badgeLabel
                                }),
                                bPr ? jsx('span', { style: { fontSize: '0.64rem', color: C.accent, flexShrink: 0 }, children: `#${bPr}` }) : null,
                                jsx('span', { style: { fontWeight: 600, flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: bTitle })
                              ]
                            }, bKey || idx)
                          })
                        })
                      ]
                    })
                  : null,

                // Dual-Mode SVG Chart (long & compact)
                jsxs('div', {
                  'data-slot': 'loops-burn-chart',
                  style: { padding: '6px 10px', borderRadius: 7, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 4 },
                  children: [
                    jsxs('div', {
                      style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between' },
                      children: [
                        jsx('strong', { style: { fontSize: '0.74rem' }, children: chartMode === 'burn' ? 'Burnup + Burndown' : '12h Velocity Bars' }),
                        jsx('button', {
                          type: 'button',
                          className: BTN,
                          'data-action': 'chart-mode-toggle',
                          style: { height: 20, padding: '0 6px', fontSize: '0.68rem' },
                          onClick: () => setChartMode(m => (m === 'burn' ? 'velocity' : 'burn')),
                          children: chartMode === 'burn' ? 'Switch to 12h Velocity' : 'Switch to Burnup + Burndown'
                        })
                      ]
                    }),
                    jsx(LoopsBurnChart, { series: telemetry.burnSeries, mode: chartMode, height: 76 })
                  ]
                }),

                // Clickable Milestone / Subsystem Swimlanes (compact multi-column grid)
                groups.length > 0
                  ? jsxs('div', {
                      'data-slot': 'loops-swimlanes',
                      style: { display: 'flex', flexDirection: 'column', gap: 4 },
                      children: [
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                          children: [
                            jsx('strong', { style: { fontSize: '0.74rem' }, children: 'Milestone & Subsystem Swimlanes' }),
                            jsx('span', { style: { fontSize: '0.66rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${groups.length}` })
                          ]
                        }),
                        jsx('div', {
                          style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))', gap: '4px 6px' },
                          children: buildLaneMilestoneRows(view, { includeEmpty: true }).map((ms, idx) =>
                            jsxs('button', {
                              type: 'button',
                              'data-slot': 'loops-swimlane-row',
                              title: `${ms.label}: ${ms.done}/${ms.total} (${ms.pct}%)`,
                              onClick: () => {
                                store.$explorerGroupFilter.set(ms.id)
                                store.$selectedLoopTab.set('explorer')
                              },
                              style: { display: 'flex', alignItems: 'center', gap: 6, padding: '3px 7px', borderRadius: 5, border: `1px solid ${C.border}`, background: 'transparent', color: 'inherit', cursor: 'pointer', fontSize: '0.71rem', minWidth: 0 },
                              children: [
                                jsx('span', { style: { width: 76, flexShrink: 0, textAlign: 'left', fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: ms.label }),
                                jsx('div', {
                                  style: { flex: 1, minWidth: 36, height: 5, borderRadius: 999, background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', overflow: 'hidden', display: 'flex' },
                                  children: [
                                    jsx('div', { style: { width: `${ms.donePct}%`, height: '100%', background: '#22c55e' } }, 'done'),
                                    ms.runningPct > 0 ? jsx('div', { style: { width: `${ms.runningPct}%`, height: '100%', background: '#3b82f6' } }, 'run') : null,
                                    ms.ciQueuePct > 0 ? jsx('div', { style: { width: `${ms.ciQueuePct}%`, height: '100%', background: '#f59e0b' } }, 'ciq') : null
                                  ]
                                }),
                                jsx('span', { style: { fontVariantNumeric: 'tabular-nums', color: C.muted, fontSize: '0.66rem', flexShrink: 0, whiteSpace: 'nowrap', textAlign: 'right' }, children: `${ms.done}/${ms.total} (${ms.pct}%)` })
                              ]
                            }, ms.id || idx)
                          )
                        })
                      ]
                    })
                  : null,

                // In Flight Right Now Feed (compact)
                jsxs('div', {
                  'data-slot': 'loops-inflight-feed',
                  style: { display: 'flex', flexDirection: 'column', gap: 4 },
                  children: [
                    jsx('strong', { style: { fontSize: '0.74rem' }, children: `In Flight Right Now (${inFlight.length})` }),
                    !inFlight.length
                      ? jsx('div', { style: { fontSize: '0.72rem', color: C.muted }, children: 'No cards actively running right now.' })
                      : inFlight.map((c, idx) => {
                          const cid = str(c.id || c.card_id || idx)
                          const st = cardSt(c)
                          const runs = cardRc(c)
                          const maxR = cardMr(c)
                          const prNum = cardPr(c)
                          const waitNote = cardWait(c)
                          const wk = cardWk(c)
                          const askMatch = attention.find(e => e.card_id && str(e.card_id) === cid)
                          return jsxs('div', {
                            'data-slot': 'inflight-card-row',
                            style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, padding: '4px 8px', borderRadius: 6, border: `1px solid ${C.border}`, fontSize: '0.73rem' },
                            children: [
                              jsx('span', { style: { width: 6, height: 6, borderRadius: '50%', background: loopToneColor(st), flexShrink: 0 } }),
                              jsx('span', { style: { fontWeight: 600, flex: '1 1 200px', minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: str(c.title || cid) }),
                              jsx(WaitingGraphBadge, { card: c, view }),
                              wk ? jsx('span', { style: { fontSize: '0.66rem', color: C.muted }, children: wk }) : null,
                              jsx('span', {
                                'data-slot': 'run-heat-squares',
                                title: `Runs ${runs}/${maxR}`,
                                style: { display: 'inline-flex', gap: 2 },
                                children: Array.from({ length: Math.min(maxR, 8) }, (_, i) =>
                                  jsx('span', { style: { width: 6, height: 6, borderRadius: 2, background: i < runs ? (runs >= maxR - 1 ? '#f59e0b' : '#3b82f6') : 'color-mix(in srgb, var(--foreground) 12%, transparent)' } }, i)
                                )
                              }),
                              prNum ? jsx('span', { style: { fontSize: '0.66rem', color: C.accent }, children: `#${prNum}` }) : null,
                              waitNote ? jsx('span', { style: { fontSize: '0.66rem', color: C.muted }, children: waitNote }) : null,
                              askMatch
                                ? jsx('button', { type: 'button', className: BTN, 'data-action': 'inflight-decide', style: { ...ACCENT, height: 20, padding: '0 6px', fontSize: '0.68rem' }, onClick: () => store.openInAttention?.(askMatch.uid), children: 'Decide ↑' })
                                : null,
                              jsx('button', {
                                type: 'button',
                                className: BTN,
                                'data-action': 'inflight-worker',
                                style: { height: 20, padding: '0 6px', fontSize: '0.68rem' },
                                onClick: () => void store.openCardWorkingSession?.({ cardId: cid, workerSessionId: c.worker_session_id || '' }),
                                children: 'Worker Session ↗'
                              })
                            ]
                          }, cid)
                        })
                  ]
                })
              ]
            })
          : null,

        // Tab 2: Critical-Path DAG (`dag`)
        selectedTab === 'dag' ? jsx(LoopsDagView, { store, view, lane: selectedLane }) : null,

        // Tab 3: Supply, Specs & Probes (`kaizen`)
        selectedTab === 'kaizen'
          ? jsxs('div', {
              'data-slot': 'loops-tab-kaizen',
              style: { display: 'flex', flexDirection: 'column', gap: 14 },
              children: [
                // 4-Tier Waterfall Summary
                jsxs('div', {
                  'data-slot': 'loops-waterfall',
                  style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 8 },
                  children: (waterfall.length ? waterfall : [{ tier: 'T1', label: 'Active Bugs', count: 0 }, { tier: 'T2', label: 'Specs', count: specs.length }, { tier: 'T3', label: 'Probes', count: probes.length }, { tier: 'T4', label: 'Ideas', count: ideas.length }]).map((w, idx) =>
                    jsxs('div', {
                      style: { padding: 10, borderRadius: 8, border: `1px solid ${C.border}` },
                      children: [
                        jsx('div', { style: { fontSize: '0.68rem', color: C.muted, fontWeight: 700 }, children: `${str(w.tier || `T${idx + 1}`)} · ${str(w.label || '')}` }),
                        jsx('div', { style: { fontSize: '1.1rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: String(w.count ?? 0) })
                      ]
                    }, idx)
                  )
                }),
                // Probes + Run Probes
                jsxs('div', {
                  'data-slot': 'loops-probes',
                  style: { display: 'flex', flexDirection: 'column', gap: 8, padding: 12, borderRadius: 10, border: `1px solid ${C.border}` },
                  children: [
                    jsxs('div', {
                      style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between' },
                      children: [
                        jsx('strong', { style: { fontSize: '0.82rem' }, children: `Probes (${probes.length})` }),
                        jsx('button', {
                          type: 'button',
                          className: BTN,
                          'data-action': 'run-probes',
                          disabled: actionBusy === 'doctor',
                          onClick: () => void store.runLoopDoctor?.({ lane: selectedLane, repo_path: header.repo_path || '', run_probes: true }),
                          children: actionBusy === 'doctor' ? 'Running…' : '▶ Run Probes'
                        })
                      ]
                    }),
                    !probes.length
                      ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: 'No probes configured yet.' })
                      : probes.map((pr, idx) =>
                          jsxs('div', {
                            style: { display: 'flex', alignItems: 'center', gap: 8, fontSize: '0.78rem' },
                            children: [
                              jsx('span', { style: { width: 7, height: 7, borderRadius: '50%', background: loopToneColor(pr.status) } }),
                              jsx('span', { style: { fontWeight: 600 }, children: str(pr.name || pr.id) }),
                              jsx('span', { style: { color: C.muted, flex: 1 }, children: str(pr.message || pr.summary || '') })
                            ]
                          }, idx)
                        )
                  ]
                }),
                // 3-Stage docs/specs/ Pipeline
                jsxs('div', {
                  'data-slot': 'loops-specs-pipeline',
                  style: { display: 'flex', flexDirection: 'column', gap: 8, padding: 12, borderRadius: 10, border: `1px solid ${C.border}` },
                  children: [
                    jsx('strong', { style: { fontSize: '0.82rem' }, children: `docs/specs/ Pipeline (${specs.length})` }),
                    !specs.length
                      ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: 'No specs in pipeline.' })
                      : specs.map((sp, idx) => {
                          const rawRef = str(sp.file || sp.path || sp.spec_file || sp.basename || sp.id || '').trim().replace(/^\/+/, '')
                          const sf = str(sp.basename || rawRef.split('/').pop())
                          const stage = str(sp.stage || sp.status || 'proposed')
                          const optDec = decidedSpecs[`${selectedLane}:${rawRef}`] || decidedSpecs[`${selectedLane}:${sf}`]
                          const effectiveStage = optDec
                            ? (optDec === 'approve' ? 'active' : (optDec === 'defer' || optDec === 'backlog' ? 'backlog' : 'rejected'))
                            : stage
                          return jsxs('div', {
                            'data-slot': 'spec-row',
                            style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8, padding: '6px 8px', borderRadius: 7, border: `1px solid ${C.border}`, fontSize: '0.78rem' },
                            children: [
                              jsx('span', { style: { padding: '1px 6px', borderRadius: 999, border: `1px solid ${C.border}`, fontSize: '0.65rem', textTransform: 'uppercase' }, children: effectiveStage }),
                              jsx('span', { style: { fontWeight: 600, flex: 1 }, children: str(sp.title || sf) }),
                              effectiveStage.toLowerCase() === 'proposed'
                                ? jsxs('div', {
                                    style: { display: 'inline-flex', gap: 6 },
                                    children: [
                                      jsx('button', { type: 'button', className: BTN, 'data-action': 'spec-approve', style: ACCENT, onClick: () => void store.submitSpecDecision?.({ lane: selectedLane, repo_path: header.repo_path || '', spec_file: sf, decision: 'approve' }), children: 'Approve' }),
                                      jsx('button', { type: 'button', className: BTN, 'data-action': 'spec-reject', onClick: () => void store.submitSpecDecision?.({ lane: selectedLane, repo_path: header.repo_path || '', spec_file: sf, decision: 'reject' }), children: 'Reject' })
                                    ]
                                  })
                                : null
                            ]
                          }, idx)
                        })
                  ]
                }),
                // docs/ideas/ Funnel (highlighting preserved rejected / weak-evidence dead ends)
                jsxs('div', {
                  'data-slot': 'loops-ideas-funnel',
                  style: { display: 'flex', flexDirection: 'column', gap: 6, padding: 12, borderRadius: 10, border: `1px solid ${C.border}` },
                  children: [
                    jsx('strong', { style: { fontSize: '0.82rem' }, children: `docs/ideas/ Funnel (${ideas.length})` }),
                    !ideas.length
                      ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: 'No ideas recorded yet.' })
                      : ideas.map((idItem, idx) => {
                          const st = str(idItem.status || 'open').toLowerCase()
                          const isDeadEnd = st === 'rejected' || st === 'weak-evidence'
                          return jsxs('div', {
                            'data-slot': 'idea-row',
                            'data-dead-end': isDeadEnd ? 'true' : 'false',
                            style: { display: 'flex', alignItems: 'center', gap: 8, fontSize: '0.78rem', opacity: isDeadEnd ? 0.85 : 1 },
                            children: [
                              jsx('span', {
                                style: {
                                  padding: '1px 6px',
                                  borderRadius: 999,
                                  border: `1px solid ${isDeadEnd ? '#f59e0b' : C.border}`,
                                  color: isDeadEnd ? '#f59e0b' : C.muted,
                                  fontSize: '0.65rem',
                                  fontWeight: isDeadEnd ? 650 : 500
                                },
                                children: isDeadEnd ? `Preserved · ${st}` : st
                              }),
                              jsx('span', { style: { fontWeight: 550, flex: 1 }, children: str(idItem.title || idItem.file) }),
                              idItem.priority ? jsx('span', { style: { fontSize: '0.68rem', color: C.muted }, children: str(idItem.priority) }) : null
                            ]
                          }, idx)
                        })
                  ]
                })
              ]
            })
          : null,

        // Tab 4: Card Explorer (`explorer`)
        selectedTab === 'explorer'
          ? jsxs('div', {
              'data-slot': 'loops-tab-explorer',
              style: { display: 'flex', flexDirection: 'column', gap: 10 },
              children: [
                jsxs('div', {
                  style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
                  children: [
                    ...[
                      { id: 'all', label: 'All' },
                      { id: 'running', label: 'Running' },
                      { id: 'ci', label: 'CI / Merge Queue' },
                      { id: 'dep_gated', label: 'Dep-Gated' },
                      { id: 'done', label: 'Done' }
                    ].map(f =>
                      jsx('button', {
                        type: 'button',
                        className: BTN,
                        'data-explorer-status': f.id,
                        'aria-pressed': explorerStatus === f.id ? 'true' : 'false',
                        style: explorerStatus === f.id ? ACCENT : undefined,
                        onClick: () => setExplorerStatus(f.id),
                        children: f.label
                      }, f.id)
                    ),
                    jsxs('select', {
                      'data-slot': 'explorer-group-select',
                      value: groupFilter || 'all',
                      onChange: e => store.$explorerGroupFilter.set(e.target.value),
                      style: { height: 26, borderRadius: 6, border: `1px solid ${C.border}`, background: 'var(--background, #18181b)', color: 'var(--foreground)', fontSize: '0.75rem' },
                      children: [
                        jsx('option', { value: 'all', children: 'All Milestones' }),
                        ...groups.map(g => jsx('option', { value: str(g.id ?? g.name), children: str(g.name || g.label || g.id) }, str(g.id ?? g.name)))
                      ]
                    }),
                    jsx('input', {
                      type: 'search',
                      'data-slot': 'explorer-search',
                      value: explorerQuery,
                      placeholder: 'Filter cards…',
                      onChange: e => setExplorerQuery(e.target.value),
                      style: { marginLeft: 'auto', width: 190, height: 26, padding: '0 8px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'transparent', color: 'var(--foreground)', fontSize: '0.75rem' }
                    })
                  ]
                }),
                jsx('div', {
                  'data-slot': 'explorer-card-list',
                  style: { display: 'flex', flexDirection: 'column', gap: 6 },
                  children: !filteredExplorerCards.length
                    ? jsx('div', { style: { fontSize: '0.78rem', color: C.muted, padding: 12 }, children: 'No cards match the current filter.' })
                    : filteredExplorerCards.map((c, idx) => {
                        const cid = str(c.id || c.card_id || idx)
                        const st = cardSt(c)
                        const grp = cardMs(c)
                        const rc = cardRc(c)
                        const mr = cardMr(c)
                        const rpct = Math.min(100, Math.round((rc / mr) * 100))
                        return jsxs('div', {
                          'data-slot': 'explorer-card-row',
                          style: { display: 'flex', alignItems: 'center', gap: 10, padding: '7px 10px', borderRadius: 8, border: `1px solid ${C.border}`, fontSize: '0.78rem' },
                          children: [
                            jsx('span', { style: { width: 7, height: 7, borderRadius: '50%', background: loopToneColor(st) } }),
                            jsx('span', { style: { flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', fontWeight: 550 }, children: str(c.title || cid) }),
                            jsx(WaitingGraphBadge, { card: c, view }),
                            grp ? jsx('span', { style: { fontSize: '0.7rem', color: C.muted }, children: grp }) : null,
                            jsxs('div', {
                              'data-slot': 'card-runs-bar',
                              style: { display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                              children: [
                                jsx('span', { children: `Runs ${rc}/${mr}` }),
                                jsx('div', {
                                  style: { width: 42, height: 5, borderRadius: 999, background: 'color-mix(in srgb, var(--foreground) 12%, transparent)', overflow: 'hidden' },
                                  children: jsx('div', { style: { width: `${rpct}%`, height: '100%', background: rpct >= 80 ? '#f59e0b' : '#3b82f6' } })
                                })
                              ]
                            }),
                            jsx('button', {
                              type: 'button',
                              className: BTN,
                              onClick: () => void store.openCardWorkingSession?.({ cardId: cid, workerSessionId: c.worker_session_id || '' }),
                              children: '↗'
                            })
                          ]
                        }, cid)
                      })
                })
              ]
            })
          : null,

        // Tab 5: Roles & ROI (`roles`)
        selectedTab === 'roles'
          ? jsxs('div', {
              'data-slot': 'loops-tab-roles',
              style: { display: 'flex', flexDirection: 'column', gap: 14 },
              children: [
                (() => {
                  const laneLoop = loops.find(l => str(l?.lane) === selectedLane)
                  const laneMix = projectRoleMixes.find(p => str(p?.lane) === selectedLane)
                  const lanePolicy = rolesRoi.role_policy ?? laneLoop?.role_policy ?? laneMix?.role_policy ?? null
                  const laneEffPolicy = rolesRoi.effective_role_policy ?? laneLoop?.effective_role_policy ?? laneMix?.effective_role_policy ?? null
                  const laneSetBy = rolesRoi.role_policy_set_by ?? laneLoop?.role_policy_set_by ?? laneMix?.role_policy_set_by ?? null
                  const laneSetAt = rolesRoi.role_policy_set_at ?? laneLoop?.role_policy_set_at ?? laneMix?.role_policy_set_at ?? null
                  const laneExpiresAt = rolesRoi.role_policy_expires_at ?? laneLoop?.role_policy_expires_at ?? laneMix?.role_policy_expires_at ?? null
                  return jsx(RolePolicyControlBar, {
                    lane: selectedLane,
                    policy: lanePolicy,
                    effectivePolicy: laneEffPolicy,
                    setBy: laneSetBy,
                    setAt: laneSetAt,
                    expiresAt: laneExpiresAt,
                    rolePolicyPresets,
                    onSave: (laneName, payload) => store.updateLaneRolePolicy?.(laneName, payload),
                    compact: false
                  }, selectedLane)
                })(),
                // KPI Strip
                jsxs('div', {
                  'data-slot': 'roles-kpi-strip',
                  style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 10 },
                  children: [
                    jsxs('div', {
                      'data-slot': 'kpi-selective-funnel',
                      style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 6 },
                      children: [
                        jsx('div', { style: { fontSize: '0.7rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: 'Selective Funnel' }),
                        jsx('div', {
                          style: { fontSize: '0.82rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums', lineHeight: 1.35 },
                          children: `${fProposed} Proposed → ${fPassed} Passed / ${fKilled} Killed → ${fAuto} Auto-Approved → ${fInbox} Inbox → ${fShipped} Shipped`
                        })
                      ]
                    }),
                    jsxs('div', {
                      'data-slot': 'kpi-discovery-overhead',
                      style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 6 },
                      children: [
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, fontSize: '0.7rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 },
                          children: [
                            jsx('span', { children: 'Discovery Overhead' }),
                            jsx('span', {
                              'data-slot': 'discovery-budget-badge',
                              style: {
                                padding: '1px 6px',
                                borderRadius: 999,
                                border: `1px solid ${discoveryWithinBudget ? '#22c55e' : '#f59e0b'}`,
                                color: discoveryWithinBudget ? '#22c55e' : '#f59e0b',
                                fontSize: '0.625rem',
                                fontWeight: 700
                              },
                              children: `<= ${discoveryTargetPct}%`
                            })
                          ]
                        }),
                        jsx('div', {
                          style: { fontSize: '1.1rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums', color: discoveryWithinBudget ? '#22c55e' : '#f59e0b' },
                          children: `${Number(discoveryOverheadPct.toFixed(1))}%`
                        })
                      ]
                    }),
                    jsxs('div', {
                      'data-slot': 'kpi-pop-quiz',
                      style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 6 },
                      children: [
                        jsx('div', { style: { fontSize: '0.7rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: 'Pop-Quiz Guard' }),
                        jsx('div', { style: { fontSize: '1.1rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: `${popQuizCount} invariants` }),
                        jsx('div', { style: { fontSize: '0.7rem', color: C.muted }, children: popQuizCount > 0 ? '.repopt/pop-quiz.jsonl active' : 'No pop-quiz items yet' })
                      ]
                    }),
                    jsxs('div', {
                      'data-slot': 'kpi-calibration-ratio',
                      style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 6 },
                      children: [
                        jsx('div', { style: { fontSize: '0.7rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: 'Median Calibration Ratio' }),
                        jsx('div', {
                          style: { fontSize: '1.1rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' },
                          children: calMedianRaw != null ? `${Number(calMedianRaw).toFixed(2)}x` : '—'
                        }),
                        jsx('div', {
                          style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                          children: calWithinP90Raw != null ? `${Number(calWithinP90Raw)}% within P90` : 'Cold-start (no settled actuals)'
                        })
                      ]
                    })
                  ]
                }),

                (() => {
                  const laneLoop = loops.find(l => str(l?.lane) === selectedLane)
                  const laneMix = projectRoleMixes.find(p => str(p?.lane) === selectedLane)
                  const laneRoleRoi = rolesRoi.role_roi ?? telemetry?.roleMix?.role_roi ?? laneLoop?.role_mix?.role_roi ?? laneMix?.role_roi ?? null
                  return jsx(RoleRoiStrip, { roleRoi: laneRoleRoi, compact: false })
                })(),

                // Roles Activity & Spend + Scanner Lenses Tables
                jsxs('div', {
                  style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 12 },
                  children: [
                    jsxs('div', {
                      'data-slot': 'roles-activity-table',
                      style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 8 },
                      children: [
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
                          children: [
                            jsx('strong', { style: { fontSize: '0.82rem' }, children: `Roles Activity & Spend (${roleRows.length})` }),
                            jsxs('div', {
                              style: { display: 'inline-flex', gap: 4 },
                              children: [
                                { id: 'time', label: 'Time' },
                                { id: 'tokens', label: 'Tokens' },
                                { id: 'cost', label: 'Cost' }
                              ].map(opt =>
                                jsx('button', {
                                  type: 'button',
                                  className: BTN,
                                  'data-role-metric': opt.id,
                                  style: { height: 20, padding: '0 6px', fontSize: '0.66rem', ...(roleMetric === opt.id ? ACCENT : {}) },
                                  onClick: () => setRoleMetric(opt.id),
                                  children: opt.label
                                }, opt.id)
                              )
                            })
                          ]
                        }),
                        !roleRows.length
                          ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: 'No role activity recorded yet.' })
                          : jsxs('table', {
                              style: { width: '100%', borderCollapse: 'collapse', fontSize: '0.76rem' },
                              children: [
                                jsx('thead', {
                                  children: jsxs('tr', {
                                    style: { borderBottom: `1px solid ${C.border}`, color: C.muted, textAlign: 'left', fontSize: '0.68rem', textTransform: 'uppercase' },
                                    children: [
                                      jsx('th', { style: { padding: '4px 6px' }, children: 'Role' }),
                                      jsx('th', { style: { padding: '4px 6px', textAlign: 'right' }, children: 'Runs' }),
                                      jsx('th', { style: { padding: '4px 6px', textAlign: 'right' }, children: 'Completed' }),
                                      jsx('th', { style: { padding: '4px 6px', textAlign: 'right' }, children: 'Time' }),
                                      jsx('th', { style: { padding: '4px 6px', textAlign: 'right' }, children: 'Tokens' }),
                                      jsx('th', { style: { padding: '4px 6px', textAlign: 'right' }, children: 'Cost' }),
                                      jsx('th', { style: { padding: '4px 6px', textAlign: 'right' }, children: '7d Trend' })
                                    ]
                                  })
                                }),
                                jsx('tbody', {
                                  children: roleRows.map((row, idx) => {
                                    const rName = str(row.role || `role-${idx}`)
                                    const rRuns = Number(row.runs ?? 0) || 0
                                    const rCompleted = row.completed ?? null
                                    const rMins = row.active_minutes ?? null
                                    const rTok = row.tokens ?? null
                                    const rCost = Number(row.cost_usd ?? 0) || 0
                                    const rSeries = Array.isArray(row.series) ? row.series : []
                                    return jsxs('tr', {
                                      'data-slot': 'role-activity-row',
                                      style: { borderBottom: `1px solid color-mix(in srgb, ${C.border} 55%, transparent)` },
                                      children: [
                                        jsxs('td', {
                                          style: { padding: '6px', fontWeight: 600, display: 'flex', alignItems: 'center', gap: 6 },
                                          children: [
                                            jsx('span', { style: { width: 7, height: 7, borderRadius: '50%', background: roleColor(rName), flexShrink: 0 } }),
                                            jsx('span', { children: rName })
                                          ]
                                        }),
                                        jsx('td', { style: { padding: '6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }, children: String(rRuns) }),
                                        jsx('td', { style: { padding: '6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: C.muted }, children: rCompleted != null ? String(Number(rCompleted) || 0) : '—' }),
                                        jsx('td', { style: { padding: '6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: roleMetric === 'time' ? 'var(--foreground)' : C.muted }, children: rMins != null ? fmtRoleMinutes(rMins) : '—' }),
                                        jsx('td', { style: { padding: '6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: roleMetric === 'tokens' ? 'var(--foreground)' : C.muted }, children: rTok != null ? fmtRoleTokens(rTok) : '—' }),
                                        jsx('td', { style: { padding: '6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: roleMetric === 'cost' ? 'var(--foreground)' : C.muted }, children: `$${rCost.toFixed(2)}` }),
                                        jsx('td', {
                                          style: { padding: '4px 6px', textAlign: 'right' },
                                          children: rSeries.length >= 2
                                            ? jsx('div', { style: { display: 'inline-block' }, children: jsx(RoleMixSparkline, { series: rSeries, metric: roleMetric, color: roleColor(rName), width: 68, height: 18 }) })
                                            : jsx('span', { style: { color: C.muted, fontSize: '0.68rem' }, children: '—' })
                                        })
                                      ]
                                    }, `${rName}-${idx}`)
                                  })
                                })
                              ]
                            })
                      ]
                    }),

                    jsxs('div', {
                      'data-slot': 'roles-scanners-table',
                      style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 8 },
                      children: [
                        jsx('strong', { style: { fontSize: '0.82rem' }, children: `Scanner Lenses (${scannerRows.length})` }),
                        !scannerRows.length
                          ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: 'No scanner lenses configured.' })
                          : jsxs('table', {
                              style: { width: '100%', borderCollapse: 'collapse', fontSize: '0.76rem' },
                              children: [
                                jsx('thead', {
                                  children: jsxs('tr', {
                                    style: { borderBottom: `1px solid ${C.border}`, color: C.muted, textAlign: 'left', fontSize: '0.68rem', textTransform: 'uppercase' },
                                    children: [
                                      jsx('th', { style: { padding: '4px 6px' }, children: 'ID' }),
                                      jsx('th', { style: { padding: '4px 6px' }, children: 'Source' }),
                                      jsx('th', { style: { padding: '4px 6px', textAlign: 'right' }, children: 'Cadence' }),
                                      jsx('th', { style: { padding: '4px 6px' }, children: 'Lens' })
                                    ]
                                  })
                                }),
                                jsx('tbody', {
                                  children: scannerRows.map((sc, idx) => {
                                    const sId = str(sc.id || `lens-${idx}`)
                                    const sSrc = str(sc.source || 'repo')
                                    const sCad = Number(sc.cadence_minutes ?? 0) || 0
                                    const sLens = str(sc.lens || '')
                                    return jsxs('tr', {
                                      'data-slot': 'scanner-lens-row',
                                      style: { borderBottom: `1px solid color-mix(in srgb, ${C.border} 55%, transparent)` },
                                      children: [
                                        jsx('td', { style: { padding: '6px', fontWeight: 600 }, children: sId }),
                                        jsx('td', { style: { padding: '6px', color: C.muted }, children: sSrc }),
                                        jsx('td', { style: { padding: '6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }, children: `${sCad}m` }),
                                        jsx('td', { style: { padding: '6px', color: C.muted, wordBreak: 'break-all' }, children: sLens })
                                      ]
                                    }, `${sId}-${idx}`)
                                  })
                                })
                              ]
                            })
                      ]
                    })
                  ]
                }),

                // Estimate vs. Actual Calibration Rows
                jsxs('div', {
                  'data-slot': 'roles-calibration-list',
                  style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 8 },
                  children: [
                    jsx('strong', { style: { fontSize: '0.82rem' }, children: `Estimate vs. Actual Calibration (${calItems.length})` }),
                    !calItems.length
                      ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: 'No proposal calibration items recorded yet.' })
                      : calItems.map((it, idx) => {
                          const cId = str(it.id ?? `cal-${idx}`)
                          const cTitle = str(it.title || cId)
                          const cP50 = it.cost_p50 ?? null
                          const cP90 = it.cost_p90 ?? null
                          const aCost = it.actual_cost_usd ?? null
                          const cRatio = it.cost_ratio_vs_p50 ?? (aCost != null && cP50 != null && Number(cP50) > 0 ? Number(aCost) / Number(cP50) : null)
                          const ratioColor = cRatio == null
                            ? C.muted
                            : (Number(cRatio) <= 1.25 ? '#22c55e' : (Number(cRatio) <= 2.0 ? '#f59e0b' : '#ef4444'))
                          const estText = cP50 != null && cP90 != null
                            ? `Est $${Number(cP50).toFixed(2)}–$${Number(cP90).toFixed(2)}`
                            : (cP50 != null ? `Est $${Number(cP50).toFixed(2)}` : 'Est —')
                          const actText = aCost != null ? `Actual $${Number(aCost).toFixed(2)}` : 'Actual pending'
                          return jsxs('div', {
                            'data-slot': 'calibration-row',
                            style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8, padding: '7px 10px', borderRadius: 8, border: `1px solid ${C.border}`, fontSize: '0.76rem' },
                            children: [
                              jsx('span', { style: { fontWeight: 600, flex: '1 1 180px', minWidth: 0 }, children: cTitle }),
                              jsx('span', { style: { color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: estText }),
                              jsx('span', { style: { fontVariantNumeric: 'tabular-nums' }, children: actText }),
                              jsx('span', {
                                style: { padding: '1px 6px', borderRadius: 999, border: `1px solid ${ratioColor}`, color: ratioColor, fontSize: '0.66rem', fontWeight: 650, fontVariantNumeric: 'tabular-nums' },
                                children: cRatio != null ? `${Number(cRatio).toFixed(2)}x` : '—'
                              })
                            ]
                          }, cId)
                        })
                  ]
                })
              ]
            })
          : null
      ]
    })
  }

  // ── Portfolio View (`mode === 'portfolio'`) ──────────────────────────────
  const totalSettled = loops.reduce((s, l) => s + (Number(l.done ?? l.settled ?? 0) || 0), 0)
  const totalCards = loops.reduce((s, l) => s + Math.max(Number(l.done ?? l.settled ?? 0) || 0, Number(l.total ?? l.total_cards ?? 0) || 0), 0)
  const totalPct = totalCards > 0 ? Math.round((totalSettled / totalCards) * 100) : 0
  const totalRemaining = Math.max(0, totalCards - totalSettled)
  const lanesWithoutLoop = Array.isArray(loopsData?.lanes_without_loop) ? loopsData.lanes_without_loop : []
  const loopLaneSet = new Set(loops.map(l => str(l.lane)).filter(Boolean))
  const seenExtraAurora = new Set()
  const extraAuroraLanes = []
  for (const l of lanesWithoutLoop) {
    const ln = str(l?.lane || l?.name)
    if (!ln || loopLaneSet.has(ln) || seenExtraAurora.has(ln)) continue
    seenExtraAurora.add(ln)
    extraAuroraLanes.push(l)
  }
  const totalRunning = loops.reduce((s, l) => s + (Number(l.running ?? l.active_runs ?? 0) || 0), 0)
    + extraAuroraLanes.reduce((s, l) => s + (Number(l.running ?? l.active_runs ?? 0) || 0), 0)
  const totalMaxSlots = loops.reduce((s, l) => s + (parseMaxCap(l.max_concurrent_runs) ?? 0), 0)
    + extraAuroraLanes.reduce((s, l) => s + (parseMaxCap(l.max_concurrent_runs) ?? 0), 0)
  const totalScheduled = loops.reduce((s, l) => s + (Number(l.scheduled ?? 0) || 0), 0)
    + extraAuroraLanes.reduce((s, l) => s + (Number(l.scheduled ?? 0) || 0), 0)
  const totalBlocked = loops.reduce((s, l) => s + (Number(l.blocked ?? 0) || 0), 0)
    + extraAuroraLanes.reduce((s, l) => s + (Number(l.blocked ?? 0) || 0), 0)
  const totalClosedToday = loops.reduce((s, l) => s + (Number(l.closed_today ?? l.closedToday ?? 0) || 0), 0)
  const totalClosed72h = loops.reduce((s, l) => s + (Number(l.closed_72h ?? l.closed72h ?? 0) || 0), 0)
  const totalRollingRate = loops.reduce((s, l) => s + (Number(l.rolling_rate_per_day ?? l.rollingRatePerDay ?? 0) || 0), 0)
  const totalCbTripped = loops.reduce((s, l) => s + (Number(l.cb_tripped ?? l.cbTrippedCount ?? 0) || 0), 0)
  const totalPendingSpecs = loops.reduce((s, l) => s + (Number(l.pending_specs ?? 0) || 0), 0)
  const activeCount = loops.filter(l => (l.status || l.lane_status) === 'active').length
  const unlinkedCount = loops.filter(l => (l.status || l.lane_status) === 'missing_lane').length

  // Aggregate top transitive root blockers across all loops, sorted by blast radius
  const crossLoopBlockers = []
  const seenBlockerKeys = new Set()
  for (const loop of loops) {
    const list = Array.isArray(loop.top_blockers) ? loop.top_blockers : []
    for (const b of list) {
      if (!b || typeof b !== 'object') continue
      const bk = str(b.nodeKey ?? b.cardId ?? b.id ?? b.key ?? b.card_id)
      const dedupeKey = `${loop.lane}:${bk || str(b.title)}`
      if (seenBlockerKeys.has(dedupeKey)) continue
      seenBlockerKeys.add(dedupeKey)
      crossLoopBlockers.push({
        ...b,
        _lane: loop.lane,
        _laneTitle: str(loop.title || loop.repo_name || loop.lane),
        _key: bk,
        _unblocks: Number(b.transitiveUnblocks ?? b.fanout ?? b.downstreamCount ?? b.unblocks ?? 0) || 0
      })
    }
  }
  crossLoopBlockers.sort((a, b) => b._unblocks - a._unblocks)
  const topCrossBlockers = crossLoopBlockers.slice(0, 8)
  const totalRootBlockers = loops.reduce((s, l) => s + (Number(l.root_blockers_count ?? 0) || 0), 0)

  const fmtLoopEta = v => {
    if (v == null || v === '' || !Number.isFinite(Number(v))) return ''
    return `${Number(Number(v).toFixed(1))}d`
  }

  const activeWin = typeof loopsWindow === 'string' && loopsWindow ? loopsWindow : str(loopsData?.window || '7d')
  const factoryShare = loopsData?.factory_share && typeof loopsData.factory_share === 'object' ? loopsData.factory_share : null
  const toggleProjectExpand = lane => {
    setExpandedProjects(prev => ({ ...prev, [lane]: !prev[lane] }))
  }

  // Merge configured `loops` + `projectRoleMixes` into ONE unified deduplicated list (no duplicate listing!)
  const auroraLanesObj = loopsData?.aurora_lanes && typeof loopsData.aurora_lanes === 'object' && !Array.isArray(loopsData.aurora_lanes)
    ? loopsData.aurora_lanes
    : {}
  const loopByLane = new Map(loops.map(l => [str(l.lane), l]))
  const projMixByLane = new Map(projectRoleMixes.map(p => [str(p.lane), p]))
  const auroraLaneByName = new Map(extraAuroraLanes.map(l => [str(l.lane || l.name), l]))
  const activeExtraLaneNames = extraAuroraLanes
    .filter(l => (Number(l.running ?? l.active_runs ?? 0) || 0) > 0
      || (Number(l.scheduled ?? 0) || 0) > 0
      || (Number(l.blocked ?? 0) || 0) > 0
      || parseMaxCap(l.max_concurrent_runs) !== null
      || Boolean(l.paused)
      || l.status === 'paused')
    .map(l => str(l.lane || l.name))
  const unifiedLanes = [...new Set([...projectRoleMixes.map(p => str(p.lane)), ...loops.map(l => str(l.lane)), ...activeExtraLaneNames].filter(Boolean))]
  const unifiedProjects = unifiedLanes.map(lane => {
    const lp = loopByLane.get(lane) || null
    const pm = projMixByLane.get(lane) || null
    const al = !lp ? (auroraLaneByName.get(lane) || (auroraLanesObj[lane] && typeof auroraLanesObj[lane] === 'object' ? auroraLanesObj[lane] : null)) : null
    const health = (lp?.health && typeof lp.health === 'object' ? lp.health : null)
      || (pm?.health && typeof pm.health === 'object' ? pm.health : null)
      || (al?.health && typeof al.health === 'object' ? al.health : null)
    const saturation = (lp?.saturation && typeof lp.saturation === 'object' ? lp.saturation : null)
      || (pm?.saturation && typeof pm.saturation === 'object' ? pm.saturation : null)
      || (al?.saturation && typeof al.saturation === 'object' ? al.saturation : null)
    const rm = pm || (lp?.role_mix && typeof lp.role_mix === 'object' ? lp.role_mix : null)
    const totals = rm?.totals || {}
    const settled = Number(lp?.done ?? lp?.settled ?? 0) || 0
    const total = Math.max(settled, Number(lp?.total ?? lp?.total_cards ?? 0) || 0)
    const pct = Number.isFinite(Number(lp?.pct ?? lp?.settled_pct))
      ? Math.round(Number(lp.pct ?? lp.settled_pct))
      : (total > 0 ? Math.round((settled / total) * 100) : 0)
    const running = Number(lp?.running ?? lp?.active_runs ?? al?.running ?? pm?.running ?? saturation?.running ?? 0) || 0
    const ready = Number(lp?.ready ?? al?.ready ?? pm?.ready ?? saturation?.ready ?? 0) || 0
    const parsedMaxR = parseMaxCap(lp?.max_concurrent_runs ?? al?.max_concurrent_runs ?? pm?.max_concurrent_runs ?? saturation?.cap)
    const hasMaxCap = parsedMaxR !== null
    const maxR = hasMaxCap ? parsedMaxR : 4
    const scheduled = Number(lp?.scheduled ?? al?.scheduled ?? pm?.scheduled ?? 0) || 0
    const blocked = Number(lp?.blocked ?? al?.blocked ?? pm?.blocked ?? 0) || 0
    const cbTripped = Number(lp?.cb_tripped ?? lp?.cbTrippedCount ?? 0) || 0
    const missingLane = Boolean(lp) && (lp.status || lp.lane_status) === 'missing_lane'
    const isPaused = Boolean(lp?.paused ?? al?.paused ?? pm?.paused) || (lp?.status || lp?.lane_status || al?.status || pm?.status) === 'paused'
    const throttleReason = str(lp?.max_concurrent_runs_reason ?? al?.max_concurrent_runs_reason ?? pm?.max_concurrent_runs_reason ?? '')
    const isThrottled = Boolean(lp) && !missingLane && !isPaused && (Boolean(lp.concurrency_capped) || lp.limiter?.kind === 'concurrency' || (hasMaxCap && running > maxR))
    const nextGate = lp?.next_gate && typeof lp.next_gate === 'object' ? lp.next_gate : (lp?.next_gate ? { title: str(lp.next_gate) } : null)
    const hasHumanHold = Boolean(nextGate?.hasHumanHold)
    const isIdleBlocked = !missingLane && !isPaused && running === 0 && blocked > 0
    const r4Health = str(lp?.r4_health || '')
    const r4Degraded = Number.isFinite(Number(lp?.r4_fail_timeout_ratio)) && Number(lp.r4_fail_timeout_ratio) > 0.1
    const isStuck = missingLane || isPaused || isThrottled || hasHumanHold || cbTripped > 0 || isIdleBlocked

    // Fixed traffic-light status: red (needs user attention), yellow (issues but running/fine), green (healthy/running)
    const statusBadge = isThrottled
      ? { tone: 'red', color: '#ef4444', label: 'throttled', slot: 'loop-throttled-badge', title: throttleReason || 'Concurrency throttled — needs attention' }
      : hasHumanHold
        ? { tone: 'red', color: '#ef4444', label: 'HOLD', slot: 'loop-stuck-badge', title: nextGate?.title ? `Human hold: ${str(nextGate.title)}` : 'Human hold — needs your attention' }
        : missingLane
          ? { tone: 'yellow', color: '#f59e0b', label: 'no lane', slot: 'missing-lane-badge', title: 'No Aurora lane registered' }
          : isPaused
            ? { tone: 'yellow', color: '#f59e0b', label: 'paused', slot: 'loop-stuck-badge', title: 'Lane is paused' }
            : cbTripped > 0
              ? { tone: 'yellow', color: '#f59e0b', label: `${cbTripped} CB`, slot: 'loop-stuck-badge', title: `${cbTripped} circuit breaker${cbTripped === 1 ? '' : 's'} tripped` }
              : isIdleBlocked
                ? { tone: 'yellow', color: '#f59e0b', label: 'blocked', slot: 'loop-stuck-badge', title: `${blocked} blocked, 0 running` }
                : r4Degraded
                  ? { tone: 'yellow', color: '#f59e0b', label: r4Health || 'degraded', slot: 'project-status-badge', title: `${r4Health || 'R4 degraded'} — elevated failure/timeout ratio` }
                  : !lp
                    ? { tone: 'green', color: '#22c55e', label: running > 0 ? 'running' : 'lane', slot: 'project-lane-badge', title: running > 0 ? (hasMaxCap ? `Aurora lane · ${running}/${maxR} running` : `Aurora lane · ${running} running`) : 'Aurora-only lane' }
                    : running > 0
                      ? { tone: 'green', color: '#22c55e', label: 'running', slot: 'project-status-badge', title: r4Health ? `${r4Health} · ${hasMaxCap ? `${running}/${maxR}` : running} active` : `${hasMaxCap ? `${running}/${maxR}` : running} active` }
                      : total > 0 && settled >= total
                        ? { tone: 'green', color: '#22c55e', label: 'done', slot: 'project-status-badge', title: `${settled}/${total} settled` }
                        : { tone: 'green', color: '#22c55e', label: 'active', slot: 'project-status-badge', title: r4Health || 'Healthy loop' }

    const metricVal = roleMetric === 'tokens'
      ? (Number(totals.tokens ?? 0) || 0)
      : roleMetric === 'cost'
        ? (Number(totals.cost_usd ?? 0) || 0)
        : (Number(totals.active_minutes ?? 0) || 0)
    const pinMaxRuns = pm?.max_concurrent_runs ?? lp?.max_concurrent_runs ?? al?.max_concurrent_runs ?? null
    const pinSetBy = pm?.max_concurrent_runs_set_by ?? lp?.max_concurrent_runs_set_by ?? al?.max_concurrent_runs_set_by ?? null
    const pinReason = pm?.max_concurrent_runs_reason ?? lp?.max_concurrent_runs_reason ?? al?.max_concurrent_runs_reason ?? null
    const pinExpiresAt = pm?.max_concurrent_runs_expires_at ?? lp?.max_concurrent_runs_expires_at ?? al?.max_concurrent_runs_expires_at ?? null
    const hasHumanPin = isHumanConcurrencyPin({
      max_concurrent_runs: pinMaxRuns,
      max_concurrent_runs_set_by: pinSetBy,
      max_concurrent_runs_reason: pinReason,
      max_concurrent_runs_expires_at: pinExpiresAt
    })
    const concAttr = describeConcurrencyAttribution({
      max_concurrent_runs: pinMaxRuns ?? (hasMaxCap ? maxR : null),
      max_concurrent_runs_set_by: pinSetBy,
      max_concurrent_runs_reason: pinReason,
      max_concurrent_runs_expires_at: pinExpiresAt
    }, saturation)
    return {
      lane,
      title: str(lp?.title || lp?.repo_name || pm?.title || al?.title || lane),
      hasLoop: Boolean(lp),
      loop: lp,
      auroraLane: al,
      projMix: pm,
      roleMix: rm,
      health,
      saturation,
      concAttr,
      totals,
      settled,
      total,
      pct,
      running,
      ready,
      hasMaxCap,
      maxR,
      scheduled,
      blocked,
      cbTripped,
      missingLane,
      isPaused,
      throttleReason,
      isThrottled,
      nextGate,
      hasHumanHold,
      isIdleBlocked,
      isStuck,
      statusBadge,
      metricVal,
      pinMaxRuns,
      pinSetBy,
      pinReason,
      pinExpiresAt,
      hasHumanPin
    }
  })
  unifiedProjects.sort((a, b) => {
    if (b.metricVal !== a.metricVal) return b.metricVal - a.metricVal
    if (a.hasLoop !== b.hasLoop) return a.hasLoop ? -1 : 1
    return (Number(b.totals?.runs) || 0) - (Number(a.totals?.runs) || 0) || a.lane.localeCompare(b.lane)
  })
  const stuckProjectsCount = unifiedProjects.filter(p => p.isStuck).length
  const fleetSaturation = loopsData?.fleet_saturation && typeof loopsData.fleet_saturation === 'object' ? loopsData.fleet_saturation : null
  const fleetSatTotalCap = Number(fleetSaturation?.total_cap ?? 0) || 0
  const fleetSatActiveRuns = Number(fleetSaturation?.active_runs ?? 0) || 0
  const fleetSatUtilPct = fleetSatTotalCap > 0
    ? (Number.isFinite(Number(fleetSaturation?.utilization_pct)) && fleetSaturation?.utilization_pct !== null
        ? Number(fleetSaturation.utilization_pct)
        : Math.round((fleetSatActiveRuns / fleetSatTotalCap) * 1000) / 10)
    : null
  const fleetSatColor = fleetSatUtilPct === null
    ? C.muted
    : (fleetSatUtilPct < 50 ? '#f59e0b' : (fleetSatUtilPct <= 85 ? '#22c55e' : '#3b82f6'))
  const fleetSatTone = fleetSatUtilPct === null
    ? 'muted'
    : (fleetSatUtilPct < 50 ? 'amber' : (fleetSatUtilPct <= 85 ? 'green' : 'blue'))
  const fleetSatStarved = Array.isArray(fleetSaturation?.starved_lanes) ? fleetSaturation.starved_lanes.filter(Boolean) : []
  const fleetSatThrottled = Array.isArray(fleetSaturation?.throttled_lanes) ? fleetSaturation.throttled_lanes.filter(Boolean) : []
  const fmtHeartbeatAge = (ageS, isoTs) => {
    let sec = Number.isFinite(Number(ageS)) && ageS !== null && ageS !== '' ? Number(ageS) : NaN
    if (!Number.isFinite(sec) && isoTs) {
      const parsed = Date.parse(str(isoTs))
      if (Number.isFinite(parsed)) sec = Math.max(0, (Date.now() - parsed) / 1000)
    }
    if (!Number.isFinite(sec) || sec < 0) return ''
    if (sec < 60) return '<1m'
    if (sec < 3600) return `${Math.floor(sec / 60)}m`
    if (sec < 86400) return `${Math.floor(sec / 3600)}h`
    return `${Math.floor(sec / 86400)}d`
  }
  const portfolioMixTotals = portfolioRoleMix?.totals || null
  const portfolioMixSeries = Array.isArray(portfolioRoleMix?.series) && portfolioRoleMix.series.length >= 2 ? portfolioRoleMix.series : []
  const UNIFIED_GRID_COLS = 'minmax(108px, 136px) 104px 104px 62px minmax(78px, 1fr) 96px 58px 74px 66px 64px 32px'

  return jsxs('div', {
    'data-slot': 'loops-page',
    'data-mode': 'portfolio',
    style: { display: 'flex', flexDirection: 'column', gap: 12, padding: '16px 22px 32px', height: '100%', overflow: 'auto' },
    children: [
      // Header bar: Title + Timescale (1h | 1d | 7d | 30d) + Metric (Time | Tokens | Cost) + Add Repo + Refresh
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' },
        children: [
          jsx('h1', { style: { margin: 0, fontSize: '1.05rem', fontWeight: 700 }, children: 'Repo & Campaign Loops' }),
          jsx('span', {
            style: { fontSize: '0.75rem', color: stuckProjectsCount > 0 ? '#f59e0b' : C.muted, fontVariantNumeric: 'tabular-nums', fontWeight: stuckProjectsCount > 0 ? 600 : 400 },
            children: [
              unlinkedCount > 0 ? `${activeCount} active · ${unlinkedCount} unlinked` : `${loops.length} active`,
              stuckProjectsCount > 0 ? ` · ${stuckProjectsCount} need attention` : ''
            ].join('')
          }),
          jsxs('div', {
            'data-slot': 'loops-window-switcher',
            role: 'group',
            'aria-label': 'Time window',
            style: { display: 'inline-flex', gap: 3, marginLeft: 4 },
            children: ['1h', '1d', '7d', '30d'].map(w =>
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-loop-window': w,
                'aria-pressed': activeWin === w ? 'true' : 'false',
                style: { height: 22, padding: '0 7px', fontSize: '0.7rem', ...(activeWin === w ? ACCENT : {}) },
                onClick: () => void store.setLoopsWindow?.(w),
                children: w
              }, w)
            )
          }),
          jsxs('div', {
            'data-slot': 'loops-metric-switcher',
            role: 'group',
            'aria-label': 'Work mix metric',
            style: { display: 'inline-flex', gap: 3 },
            children: [
              { id: 'time', label: 'Time' },
              { id: 'tokens', label: 'Tokens' },
              { id: 'cost', label: 'Cost' }
            ].map(opt =>
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-portfolio-metric': opt.id,
                'aria-pressed': roleMetric === opt.id ? 'true' : 'false',
                style: { height: 22, padding: '0 7px', fontSize: '0.7rem', ...(roleMetric === opt.id ? ACCENT : {}) },
                onClick: () => setRoleMetric(opt.id),
                children: opt.label
              }, opt.id)
            )
          }),
          jsxs('div', {
            style: { marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 8 },
            children: [
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'open-add-repo',
                title: unconfigured.length > 0 ? `Configure a repo loop (${unconfigured.length} unconfigured repos)` : 'Configure a repo loop',
                onClick: () => store.openLoopSetup?.(''),
                children: '+ Add Repo'
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'refresh-loops',
                onClick: () => void store.fetchLoops?.({ window: activeWin, force: true }),
                children: loopsLoading ? 'Refreshing…' : '↻ Refresh'
              })
            ]
          })
        ]
      }),
      loopsError ? jsx('div', { style: { color: '#ef4444', fontSize: '0.78rem' }, children: loopsError }) : null,

      // System Health / Stall Alert Banner (defaults to 1-line summary; click to expand/collapse)
      renderHealthBanner(),

      // Compact Fleet Saturation Gauge Bar
      fleetSatTotalCap > 0
        ? jsxs('div', {
            'data-slot': 'fleet-saturation-bar',
            'data-tone': fleetSatTone,
            style: {
              display: 'flex',
              alignItems: 'center',
              gap: 10,
              flexWrap: 'wrap',
              padding: '7px 12px',
              borderRadius: 10,
              border: `1px solid ${C.border}`,
              background: 'color-mix(in srgb, var(--foreground) 2%, transparent)',
              fontSize: '0.74rem'
            },
            children: [
              jsx('span', {
                'data-slot': 'fleet-saturation-label',
                style: { fontWeight: 650, fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap' },
                children: `Fleet Saturation: ${fleetSatActiveRuns} / ${fleetSatTotalCap} (${fleetSatUtilPct}%)`
              }),
              jsx('div', {
                'data-slot': 'fleet-saturation-track',
                style: {
                  flex: 1,
                  minWidth: 110,
                  height: 6,
                  borderRadius: 999,
                  background: 'color-mix(in srgb, var(--foreground) 10%, transparent)',
                  overflow: 'hidden'
                },
                children: jsx('div', {
                  'data-slot': 'fleet-saturation-fill',
                  style: {
                    width: `${Math.max(0, Math.min(100, Number(fleetSatUtilPct) || 0))}%`,
                    height: '100%',
                    borderRadius: 999,
                    background: fleetSatColor
                  }
                })
              }),
              fleetSatThrottled.length > 0
                ? jsx('span', {
                    'data-slot': 'fleet-saturation-throttled-badge',
                    title: `Red-main throttled lanes: ${fleetSatThrottled.join(', ')}`,
                    style: {
                      display: 'inline-flex',
                      alignItems: 'center',
                      padding: '1px 7px',
                      borderRadius: 999,
                      border: '1px solid color-mix(in srgb, #ef4444 55%, transparent)',
                      background: 'color-mix(in srgb, #ef4444 12%, transparent)',
                      color: '#ef4444',
                      fontSize: '0.66rem',
                      fontWeight: 700,
                      fontVariantNumeric: 'tabular-nums',
                      whiteSpace: 'nowrap'
                    },
                    children: `${fleetSatThrottled.length} red-main`
                  })
                : null,
              fleetSatStarved.length > 0
                ? jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-slot': 'fleet-saturate-btn',
                    'data-action': 'saturate-fleet',
                    title: `Refill lanes below activity floor via repopt saturate (${fleetSatStarved.join(', ')})`,
                    disabled: Boolean(actionBusy),
                    onClick: () => void store.saturateLoops?.(),
                    style: {
                      height: 22,
                      padding: '0 9px',
                      fontSize: '0.68rem',
                      fontWeight: 700,
                      whiteSpace: 'nowrap',
                      ...ACCENT
                    },
                    children: actionBusy === 'saturate:all' ? 'Saturating…' : 'Saturate'
                  })
                : null
            ]
          })
        : null,

      // Portfolio KPI Summary Strip
      loops.length > 0
        ? jsxs('div', {
            'data-slot': 'loops-portfolio-kpis',
            style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: 10 },
            children: [
              jsxs('div', {
                'data-slot': 'portfolio-kpi-progress',
                style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)', display: 'flex', flexDirection: 'column', gap: 6 },
                children: [
                  jsx('div', { style: { fontSize: '0.68rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: 'Total Progress' }),
                  jsx('div', { style: { fontSize: '1.1rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: `${totalSettled}/${totalCards} (${totalPct}%)` }),
                  jsxs('div', {
                    style: { display: 'flex', height: 5, borderRadius: 999, overflow: 'hidden', background: 'color-mix(in srgb, var(--foreground) 10%, transparent)' },
                    children: [
                      jsx('div', { style: { width: `${totalCards ? (totalSettled / totalCards) * 100 : 0}%`, background: '#22c55e' } }),
                      jsx('div', { style: { width: `${totalCards ? (totalRunning / totalCards) * 100 : 0}%`, background: '#3b82f6' } })
                    ]
                  }),
                  jsx('div', { style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${totalRemaining} remaining across ${loops.length} loops` })
                ]
              }),
              jsxs('div', {
                'data-slot': 'portfolio-kpi-execution',
                style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)', display: 'flex', flexDirection: 'column', gap: 6 },
                children: [
                  jsx('div', { style: { fontSize: '0.68rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: 'Live Execution' }),
                  jsx('div', { style: { fontSize: '1.1rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums', color: totalRunning > 0 ? '#22c55e' : 'inherit' }, children: totalMaxSlots > 0 ? `${totalRunning}/${totalMaxSlots} active` : `${totalRunning} active` }),
                  jsx('div', { style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${totalScheduled} scheduled · ${totalBlocked} blocked` })
                ]
              }),
              jsxs('div', {
                'data-slot': 'portfolio-kpi-throughput',
                'data-window': activeWin,
                style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)', display: 'flex', flexDirection: 'column', gap: 6 },
                children: [
                  jsxs('div', {
                    style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                    children: [
                      jsx('span', { style: { fontSize: '0.68rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: `Throughput (${activeWin})` }),
                      portfolioMixSeries.length >= 2
                        ? jsx(RoleMixSparkline, { series: portfolioMixSeries, metric: roleMetric, color: '#3b82f6', width: 64, height: 16 })
                        : null
                    ]
                  }),
                  jsx('div', {
                    style: { fontSize: '1.05rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' },
                    children: portfolioMixTotals
                      ? `${Number(portfolioMixTotals.runs) || 0} runs · ${fmtRoleMinutes(portfolioMixTotals.active_minutes)}`
                      : `+${totalClosedToday} today`
                  }),
                  jsx('div', {
                    style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                    children: portfolioMixTotals
                      ? `+${totalClosedToday} today · +${totalClosed72h} / 72h${totalRollingRate > 0 ? ` · ${Math.round(totalRollingRate)}/d` : ''}`
                      : (totalRollingRate > 0 ? `+${totalClosed72h} / 72h · ${Math.round(totalRollingRate)}/d rolling` : `+${totalClosed72h} / 72h`)
                  })
                ]
              }),
              jsxs('div', {
                'data-slot': 'portfolio-kpi-health',
                style: { padding: 12, borderRadius: 10, border: `1px solid ${totalCbTripped > 0 ? 'color-mix(in srgb, #f59e0b 40%, var(--border))' : C.border}`, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)', display: 'flex', flexDirection: 'column', gap: 6 },
                children: [
                  jsx('div', { style: { fontSize: '0.68rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: 'Blockers & Health' }),
                  jsx('div', {
                    style: { fontSize: '1.1rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums', color: totalCbTripped > 0 ? '#f59e0b' : '#22c55e' },
                    children: totalCbTripped > 0 ? `${totalCbTripped} CB tripped` : '0 CB tripped'
                  }),
                  jsx('div', {
                    style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                    children: `${totalRootBlockers} root blockers${totalPendingSpecs > 0 ? ` · ${totalPendingSpecs} pending specs` : ''}`
                  })
                ]
              }),
              factoryShare
                ? jsxs('div', {
                    'data-slot': 'portfolio-kpi-factory-share',
                    'data-window': activeWin,
                    title: `Hermes (factory): ${fmtRoleMinutes(factoryShare.hermes_minutes)} (${factoryShare.hermes_pct}%) · Product: ${fmtRoleMinutes(factoryShare.product_minutes)} (${factoryShare.product_pct}%)${factoryShare.default_pct > 0 ? ` · Default/unclassified: ${fmtRoleMinutes(factoryShare.default_minutes)} (${factoryShare.default_pct}%)` : ''}`,
                    style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)', display: 'flex', flexDirection: 'column', gap: 6 },
                    children: [
                      jsx('div', { style: { fontSize: '0.68rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: `Hermes Share (${activeWin})` }),
                      jsxs('div', {
                        style: { display: 'flex', alignItems: 'baseline', gap: 6, fontSize: '1.05rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' },
                        children: [
                          jsx('span', { style: { color: factoryShare.hermes_pct > 40 ? '#f59e0b' : '#22c55e' }, children: `${factoryShare.hermes_pct}%` }),
                          jsx('span', { style: { fontSize: '0.72rem', fontWeight: 500, color: C.muted }, children: `Hermes · ${factoryShare.product_pct}% Product` })
                        ]
                      }),
                      jsxs('div', {
                        style: { display: 'flex', height: 5, borderRadius: 999, overflow: 'hidden', background: 'color-mix(in srgb, var(--foreground) 10%, transparent)' },
                        children: [
                          jsx('div', { style: { width: `${factoryShare.product_pct}%`, background: '#22c55e' } }),
                          jsx('div', { style: { width: `${factoryShare.hermes_pct}%`, background: '#f59e0b' } }),
                          factoryShare.default_pct > 0
                            ? jsx('div', { style: { width: `${factoryShare.default_pct}%`, background: '#94a3b8' } })
                            : null
                        ]
                      }),
                      jsx('div', {
                        style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                        children: `${fmtRoleMinutes(factoryShare.hermes_minutes)} Hermes · ${fmtRoleMinutes(factoryShare.product_minutes)} Product${factoryShare.default_pct > 0 ? ` · ${factoryShare.default_pct}% default` : ''}`
                      })
                    ]
                  })
                : null
            ]
          })
        : null,

      // Shared Worker Fleet Strip
      portfolioWorkers.length > 0
        ? jsxs('div', {
            'data-slot': 'portfolio-worker-fleet',
            style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, fontSize: '0.7rem', color: C.muted },
            children: [
              jsx('span', { style: { fontWeight: 650, textTransform: 'uppercase', fontSize: '0.65rem', marginRight: 2 }, children: 'Fleet:' }),
              ...portfolioWorkers.map((w, idx) =>
                jsx('span', {
                  style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${C.border}`, fontVariantNumeric: 'tabular-nums' },
                  children: `${str(w.name || w.id)} ${Number(w.active ?? w.busy ?? 0)}/${Number(w.max ?? w.capacity ?? w.slots ?? 0)}`
                }, idx)
              )
            ]
          })
        : null,

      // Minimizable Global Work Mix by Role (defaults to 1-line summary; click to expand full table)
      portfolioRoleMix
        ? jsx(RoleMixPanel, {
            roleMix: portfolioRoleMix,
            metric: roleMetric,
            onMetricChange: setRoleMetric,
            title: `Work Mix (${activeWin})`,
            windowLabel: activeWin,
            minimized: roleMixMinimized,
            onToggleMinimized: () => setRoleMixMinimized(v => !v)
          })
        : null,

      // Unified Project Rows Table (every project/lane listed ONCE; click row to expand inline)
      jsxs('div', {
        'data-slot': 'loops-portfolio',
        style: {
          display: 'flex',
          flexDirection: 'column',
          borderRadius: 10,
          border: `1px solid ${C.border}`,
          background: 'color-mix(in srgb, var(--foreground) 2%, transparent)',
          overflowX: 'auto'
        },
        children: unifiedProjects.length
          ? [
              jsxs('div', {
                'data-slot': 'loops-portfolio-header',
                style: {
                  display: 'grid',
                  gridTemplateColumns: UNIFIED_GRID_COLS,
                  alignItems: 'center',
                  columnGap: 8,
                  padding: '8px 12px',
                  borderBottom: `1px solid ${C.border}`,
                  fontSize: '0.65rem',
                  fontWeight: 650,
                  textTransform: 'uppercase',
                  letterSpacing: '0.03em',
                  color: C.muted,
                  minWidth: 900
                },
                children: [
                  jsx('span', { children: 'Project' }),
                  jsx('span', { children: 'Status' }),
                  jsx('span', { children: 'Progress' }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Live' }),
                  jsx('span', { children: 'Mix' }),
                  jsx('span', { children: `${activeWin} Trend` }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Time' }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Tokens' }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Cost' }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Runs' }),
                  jsx('span', { children: '' })
                ]
              }, 'hdr'),
              ...unifiedProjects.map(item => {
                const {
                  lane, title, hasLoop, loop, auroraLane, projMix, roleMix, health, saturation, concAttr, totals,
                  settled, total, pct, running, ready, hasMaxCap, maxR, scheduled, blocked,
                  cbTripped, missingLane, isPaused, throttleReason, isThrottled,
                  nextGate, hasHumanHold, statusBadge,
                  pinMaxRuns, pinSetBy, pinReason, pinExpiresAt, hasHumanPin
                } = item
                const mgrHealth = health?.manager && typeof health.manager === 'object' ? health.manager : null
                const wmHealth = health?.watch_main && typeof health.watch_main === 'object' ? health.watch_main : null
                const isStarved = Boolean(saturation?.starved)
                const isBurstActive = concAttr?.kind === 'burst'
                const tierMeta = hasLoop ? saturationTierMeta(saturation?.tier) : null
                const floorVal = !missingLane && saturation && saturation.min_active_runs != null
                  ? parseMaxCap(saturation.min_active_runs)
                  : null
                const researchCapVal = hasLoop && saturation && saturation.research_cap != null
                  ? (Number(saturation.research_cap) || 0)
                  : null
                const isRedMainResearch = isLaneMainCiRed({ watchMain: wmHealth, saturation, concAttr })
                const hasBacklogCounts = Boolean(saturation && (
                  saturation.ideas_count != null
                  || saturation.proposed_count != null
                  || saturation.active_specs_count != null
                ))
                const showAuroraUtilPill = Boolean(!hasLoop && hasMaxCap && maxR > 0 && (saturation || isBurstActive || concAttr?.kind === 'throttle'))
                const hasHeartbeats = Boolean(
                  mgrHealth
                  || wmHealth
                  || isStarved
                  || isBurstActive
                  || tierMeta
                  || floorVal !== null
                  || researchCapVal !== null
                  || hasBacklogCounts
                  || showAuroraUtilPill
                )
                const isRefillBusy = actionBusy === `saturate:${lane}`
                const utilPct = hasMaxCap && maxR > 0
                  ? (saturation?.utilization_pct != null && Number.isFinite(Number(saturation.utilization_pct))
                      ? Math.round(Number(saturation.utilization_pct))
                      : Math.round((running / maxR) * 100))
                  : null
                const liveCellTooltip = [
                  hasLoop
                    ? (hasMaxCap ? `${running}/${maxR} active${utilPct !== null ? ` (${utilPct}%)` : ''}` : `${running} active (uncapped Aurora lane)`)
                    : (hasMaxCap ? `Aurora lane · ${running}/${maxR} active${utilPct !== null ? ` (${utilPct}%)` : ''}` : `Aurora lane · ${running} active (uncapped)`),
                  floorVal !== null ? `floor ${floorVal} (${running}+${ready})` : '',
                  concAttr && concAttr.kind !== 'default' ? concAttr.tooltip : '',
                  hasLoop && etaStrForTip() ? etaStrForTip() : ''
                ].filter(Boolean).join(' · ')
                function etaStrForTip() {
                  const es = fmtLoopEta(loop?.rolling_eta_days ?? loop?.rollingEtaDays)
                  const ct = Number(loop?.closed_today ?? loop?.closedToday ?? 0) || 0
                  return [es ? `ETA ${es}` : '', ct > 0 ? `+${ct} today` : ''].filter(Boolean).join(' · ')
                }
                const policySource = projMix || (!missingLane ? loop : null) || auroraLane
                const isExpanded = Boolean(expandedProjects[lane])
                const closedToday = Number(loop?.closed_today ?? loop?.closedToday ?? 0) || 0
                const rollingRate = Number(loop?.rolling_rate_per_day ?? loop?.rollingRatePerDay ?? 0) || 0
                const etaStr = fmtLoopEta(loop?.rolling_eta_days ?? loop?.rollingEtaDays)
                const burnSeries = Array.isArray(loop?.burn_series) ? loop.burn_series : []
                const windowedBurnSeries = filterBurnSeriesByWindow(burnSeries, activeWin)
                const nextGateUnblocks = nextGate ? (Number(nextGate.downstreamCount ?? nextGate.unblocks ?? 0) || 0) : 0
                const pendingSpecs = Number(loop?.pending_specs ?? 0) || 0
                const probesSum = loop?.probes_summary && typeof loop.probes_summary === 'object' ? loop.probes_summary : null
                const groupsTotal = Number(loop?.groups_total ?? 0) || 0
                const groupsDone = Number(loop?.groups_done ?? 0) || 0
                const passInfo = loop?.pass && typeof loop.pass === 'object' ? loop.pass : null

                const pRoles = Array.isArray(roleMix?.by_role) ? roleMix.by_role : []
                const pRoleMetricTot = pRoles.reduce((s, r) => s + roleMetricVal(r, roleMetric), 0)
                const pRoleTimeTot = pRoles.reduce((s, r) => s + roleMetricVal(r, 'time'), 0)
                const pRoleRunsTot = pRoles.reduce((s, r) => s + (Number(r?.runs) || 0), 0)
                const roleShare = r => {
                  if (pRoleMetricTot > 0) return roleMetricPct(r, roleMetric, pRoleMetricTot)
                  if (pRoleTimeTot > 0) return roleMetricPct(r, 'time', pRoleTimeTot)
                  if (pRoleRunsTot > 0) return ((Number(r?.runs) || 0) / pRoleRunsTot) * 100
                  return 0
                }
                const sortedRoles = [...pRoles]
                  .filter(r => (Number(r?.runs) || 0) > 0 || roleMetricVal(r, roleMetric) > 0)
                  .sort((a, b) => roleMetricVal(b, roleMetric) - roleMetricVal(a, roleMetric) || (Number(b?.runs) || 0) - (Number(a?.runs) || 0))
                const topRole = str(sortedRoles[0]?.role || 'builder')
                const mixTooltip = sortedRoles.length
                  ? `${title} (${activeWin}) — ` + sortedRoles.map(r => `${str(r.role)} ${roleShare(r).toFixed(1)}%`).join(' · ')
                  : `${title} (${activeWin})`
                const projSeries = Array.isArray(projMix?.series) && projMix.series.length >= 2
                  ? projMix.series
                  : (Array.isArray(sortedRoles[0]?.series) && sortedRoles[0].series.length >= 2 ? sortedRoles[0].series : [])

                return jsxs('div', {
                  'data-slot': 'loop-portfolio-row',
                  'data-lane': lane,
                  'data-expanded': isExpanded ? 'true' : 'false',
                  style: {
                    display: 'flex',
                    flexDirection: 'column',
                    borderBottom: `1px solid color-mix(in srgb, ${C.border} 50%, transparent)`,
                    minWidth: 900
                  },
                  children: [
                    // Collapsed / Summary Row (clickable to expand inline)
                    jsxs('div', {
                      role: 'button',
                      tabIndex: 0,
                      'data-action': 'toggle-project-row',
                      onClick: () => toggleProjectExpand(lane),
                      onKeyDown: e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleProjectExpand(lane) } },
                      style: {
                        display: 'grid',
                        gridTemplateColumns: UNIFIED_GRID_COLS,
                        alignItems: 'center',
                        columnGap: 8,
                        padding: '5px 12px 2px',
                        cursor: 'pointer',
                        fontSize: '0.75rem',
                        fontVariantNumeric: 'tabular-nums',
                        background: isExpanded ? 'color-mix(in srgb, var(--foreground) 4%, transparent)' : 'transparent'
                      },
                      children: [
                        // Col 1: Compact Chevron + Project Name
                        jsxs('div', {
                          title,
                          style: { display: 'inline-flex', alignItems: 'center', gap: 5, minWidth: 0 },
                          children: [
                            jsx('span', { style: { color: C.muted, fontSize: '0.7rem', width: 10, flexShrink: 0 }, children: isExpanded ? '▾' : '▸' }),
                            jsx('strong', { style: { fontSize: '0.78rem', fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: title })
                          ]
                        }),

                        // Col 2: Fixed Status Column (quiet dot + label; subtle tint only for red alerts)
                        jsx('div', {
                          'data-slot': 'project-status-cell',
                          style: { display: 'inline-flex', alignItems: 'center', minWidth: 0 },
                          children: jsxs('span', {
                            'data-slot': statusBadge.slot,
                            'data-status-tone': statusBadge.tone,
                            title: statusBadge.title,
                            style: {
                              display: 'inline-flex',
                              alignItems: 'center',
                              gap: 5,
                              padding: statusBadge.tone === 'red' ? '0 5px' : 0,
                              borderRadius: statusBadge.tone === 'red' ? 4 : 0,
                              background: statusBadge.tone === 'red' ? 'color-mix(in srgb, #ef4444 10%, transparent)' : 'transparent',
                              color: statusBadge.tone === 'green' ? C.muted : statusBadge.color,
                              fontSize: '0.66rem',
                              fontWeight: statusBadge.tone === 'red' ? 650 : 550,
                              whiteSpace: 'nowrap',
                              maxWidth: '100%',
                              overflow: 'hidden',
                              textOverflow: 'ellipsis'
                            },
                            children: [
                              jsx('span', { style: { width: 5.5, height: 5.5, borderRadius: '50%', background: statusBadge.color, flexShrink: 0 } }),
                              jsx('span', { style: { overflow: 'hidden', textOverflow: 'ellipsis' }, children: statusBadge.label })
                            ]
                          })
                        }),

                        // Col 3: Progress (settled/total + slim bar)
                        hasLoop
                          ? jsxs('div', {
                              style: { display: 'flex', flexDirection: 'column', gap: 3 },
                              title: `${settled}/${total} (${pct}%)${etaStr ? ` · ETA ${etaStr}` : ''}`,
                              children: [
                                jsx('span', { style: { fontSize: '0.72rem', fontWeight: 600, whiteSpace: 'nowrap' }, children: `${settled}/${total} (${pct}%)` }),
                                jsxs('div', {
                                  style: { display: 'flex', height: 4, borderRadius: 999, background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', overflow: 'hidden' },
                                  children: [
                                    jsx('div', { style: { width: `${total ? (settled / total) * 100 : 0}%`, height: '100%', background: '#22c55e' } }),
                                    jsx('div', { style: { width: `${total ? (running / total) * 100 : 0}%`, height: '100%', background: '#3b82f6' } })
                                  ]
                                })
                              ]
                            })
                          : jsx('span', { style: { color: C.muted, fontSize: '0.7rem' }, children: '—' }),

                        // Col 4: Live concurrency (configured loops + Aurora-only lanes)
                        !missingLane && (hasLoop || running > 0 || hasMaxCap)
                          ? jsx('span', {
                              'data-slot': 'project-live-cell',
                              title: liveCellTooltip || undefined,
                              style: { textAlign: 'right', fontSize: '0.74rem', fontWeight: 650, color: isThrottled ? '#ef4444' : (running > 0 ? '#22c55e' : C.muted), whiteSpace: 'nowrap' },
                              children: hasMaxCap ? `${running}/${maxR}↻` : `${running}↻`
                            })
                          : jsx('span', { 'data-slot': 'project-live-cell', style: { textAlign: 'right', color: C.muted, fontSize: '0.7rem' }, children: '—' }),

                        // Col 5: Work Mix stacked bar (mouseover shows full role breakdown — no dot-pill clutter)
                        sortedRoles.length > 0
                          ? jsxs('div', {
                              'data-slot': 'project-role-stacked-bar',
                              title: mixTooltip,
                              style: { display: 'flex', width: '100%', height: 7, borderRadius: 999, overflow: 'hidden', background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', gap: 1 },
                              children: sortedRoles.map(r => {
                                const rName = str(r.role)
                                const rPct = roleShare(r)
                                if (rPct <= 0) return null
                                return jsx('div', {
                                  'data-role': rName,
                                  title: `${rName}: ${rPct.toFixed(1)}%`,
                                  style: { width: `${rPct}%`, minWidth: 2, height: '100%', background: roleColor(rName) }
                                }, rName)
                              })
                            })
                          : jsx('span', { style: { color: C.muted, fontSize: '0.68rem' }, children: '—' }),

                        // Col 6: Trend line sparkline (mouseover shows role mix + totals)
                        projSeries.length >= 2
                          ? jsx('div', {
                              title: mixTooltip,
                              style: { display: 'flex', alignItems: 'center' },
                              children: jsx(RoleMixSparkline, { series: projSeries, metric: roleMetric, color: roleColor(topRole), width: 92, height: 22 })
                            })
                          : jsx('span', { style: { width: 92, fontSize: '0.65rem', color: C.muted, textAlign: 'center' }, children: '—' }),

                        // Col 7-10: Right-aligned tabular Time / Tokens / Cost / Runs
                        jsx('span', { 'data-slot': 'project-total-time', style: { textAlign: 'right', fontSize: '0.72rem', color: roleMetric === 'time' ? 'var(--foreground)' : C.muted, fontWeight: roleMetric === 'time' ? 650 : 400, whiteSpace: 'nowrap' }, children: fmtRoleMinutes(totals.active_minutes) }),
                        jsx('span', { 'data-slot': 'project-total-tokens', style: { textAlign: 'right', fontSize: '0.72rem', color: roleMetric === 'tokens' ? 'var(--foreground)' : C.muted, fontWeight: roleMetric === 'tokens' ? 650 : 400, whiteSpace: 'nowrap' }, children: `${fmtRoleTokens(totals.tokens)} tok` }),
                        jsx('span', { 'data-slot': 'project-total-cost', style: { textAlign: 'right', fontSize: '0.72rem', color: roleMetric === 'cost' ? 'var(--foreground)' : C.muted, fontWeight: roleMetric === 'cost' ? 650 : 400, whiteSpace: 'nowrap' }, children: `$${Number(totals.cost_usd || 0).toFixed(2)}` }),
                        jsx('span', { 'data-slot': 'project-total-runs', style: { textAlign: 'right', fontSize: '0.72rem', color: C.muted, whiteSpace: 'nowrap' }, children: `${Number(totals.runs) || 0} runs` }),

                        // Col 11: Direct Flight Deck jump button
                        hasLoop
                          ? jsx('button', {
                              type: 'button',
                              className: BTN,
                              'data-action': 'open-loop-detail',
                              'data-lane': lane,
                              title: `Open ${title} Flight Deck`,
                              onClick: e => { e.stopPropagation(); store.openLoopDetail?.(lane, 'progress') },
                              style: { height: 22, padding: '0 6px', fontSize: '0.72rem', justifySelf: 'end' },
                              children: '→'
                            })
                          : jsx('span', { children: '' })
                      ]
                    }),

                    // Single compact inline metadata strip (Guardian + Heartbeats + Saturation + Human Pin)
                    jsxs('div', {
                      'data-slot': 'loop-heartbeat-pills',
                      'data-lane': lane,
                      style: {
                        display: 'flex',
                        alignItems: 'center',
                        flexWrap: 'wrap',
                        gap: '2px 9px',
                        padding: '0 12px 5px 27px',
                        fontSize: '0.63rem',
                        fontVariantNumeric: 'tabular-nums',
                        lineHeight: 1.35
                      },
                      children: [
                        jsx(LaneGuardianPill, {
                          lane,
                          compact: true,
                          guardian: loop || auroraLane || projMix || (loopsData?.aurora_lanes?.[lane] ?? null)
                        }),
                        mgrHealth
                          ? (() => {
                              const enabled = mgrHealth.enabled !== false
                              const consec = Number(mgrHealth.consecutive_failures ?? 0) || 0
                              const isFail = enabled && consec >= 1
                              const isStale = enabled && !isFail && Boolean(mgrHealth.stale)
                              const ageRef = isFail || isStale
                                ? fmtHeartbeatAge(mgrHealth.last_success_age_s ?? mgrHealth.last_run_age_s, mgrHealth.last_success_at || mgrHealth.last_run_at)
                                : fmtHeartbeatAge(mgrHealth.last_run_age_s ?? mgrHealth.last_success_age_s, mgrHealth.last_run_at || mgrHealth.last_success_at)
                              const label = isFail
                                ? `mgr FAIL x${consec}${ageRef ? ` · ${ageRef}` : (mgrHealth.stale ? ' · stale' : '')}`
                                : isStale
                                  ? `mgr stale${ageRef ? ` ${ageRef}` : ''}`
                                  : enabled
                                    ? `mgr${ageRef ? ` ${ageRef}` : ' ok'}`
                                    : 'mgr paused'
                              const fullLabel = isFail
                                ? `Mgr: FAIL x${consec}${ageRef ? ` · ${ageRef} stale` : (mgrHealth.stale ? ' · stale' : '')}`
                                : isStale
                                  ? `Mgr: STALE${ageRef ? ` · ${ageRef}` : ''}`
                                  : enabled
                                    ? `Mgr: OK${ageRef ? ` ${ageRef} ago` : ''}`
                                    : 'Mgr: paused'
                              const tipParts = [
                                fullLabel,
                                mgrHealth.last_error ? `Error: ${str(mgrHealth.last_error)}` : '',
                                mgrHealth.job_id ? `Job: ${str(mgrHealth.job_id)}` : '',
                                mgrHealth.last_status ? `Status: ${str(mgrHealth.last_status)}` : '',
                                mgrHealth.last_run_at ? `Last run: ${str(mgrHealth.last_run_at)}` : '',
                                mgrHealth.last_success_at ? `Last OK: ${str(mgrHealth.last_success_at)}` : ''
                              ].filter(Boolean)
                              return jsxs('span', {
                                'data-slot': 'heartbeat-pill-manager',
                                'data-health-state': isFail ? 'error' : (isStale ? 'warn' : (enabled ? 'ok' : 'paused')),
                                title: tipParts.join(' · '),
                                style: {
                                  display: 'inline-flex',
                                  alignItems: 'center',
                                  gap: 4,
                                  padding: isFail ? '0 4px' : 0,
                                  borderRadius: isFail ? 4 : 0,
                                  background: isFail ? 'color-mix(in srgb, #ef4444 10%, transparent)' : 'transparent',
                                  color: isFail ? '#ef4444' : (isStale ? '#f59e0b' : C.muted),
                                  opacity: !enabled && !isFail && !isStale ? 0.65 : 1,
                                  fontWeight: isFail ? 650 : (isStale ? 600 : 500),
                                  whiteSpace: 'nowrap'
                                },
                                children: [
                                  !isFail && !isStale && enabled
                                    ? jsx('span', { style: { width: 4, height: 4, borderRadius: '50%', background: '#22c55e', opacity: 0.65, flexShrink: 0 } })
                                    : null,
                                  jsx('span', { children: label })
                                ]
                              })
                            })()
                          : null,
                        wmHealth
                          ? (() => {
                              const consec = Number(wmHealth.consecutive_errors ?? 0) || 0
                              const isErr = wmHealth.ok === false || Boolean(wmHealth.error) || consec >= 1
                              const isStale = !isErr && Boolean(wmHealth.stale)
                              const ageRef = fmtHeartbeatAge(wmHealth.age_s, wmHealth.last_run_at || wmHealth.last_ok_at)
                              const label = isErr
                                ? `ci ERR${consec > 1 ? ` x${consec}` : ''}`
                                : isStale
                                  ? `ci stale${ageRef ? ` ${ageRef}` : ''}`
                                  : `ci${ageRef ? ` ${ageRef}` : ' ok'}`
                              const fullLabel = isErr
                                ? `CI Guard: ERR${consec > 1 ? ` x${consec}` : ''}`
                                : isStale
                                  ? `CI Guard: STALE${ageRef ? ` (${ageRef})` : ''}`
                                  : `CI Guard: OK${ageRef ? ` ${ageRef} ago` : ''}`
                              const tipParts = [
                                fullLabel,
                                wmHealth.error ? `Error: ${str(wmHealth.error)}` : '',
                                wmHealth.main_state ? `main=${str(wmHealth.main_state)}` : '',
                                wmHealth.action ? `action=${str(wmHealth.action)}` : '',
                                wmHealth.last_run_at ? `Last run: ${str(wmHealth.last_run_at)}` : ''
                              ].filter(Boolean)
                              return jsxs('span', {
                                'data-slot': 'heartbeat-pill-watch-main',
                                'data-health-state': isErr ? 'error' : (isStale ? 'warn' : 'ok'),
                                title: tipParts.join(' · '),
                                style: {
                                  display: 'inline-flex',
                                  alignItems: 'center',
                                  gap: 4,
                                  padding: isErr ? '0 4px' : 0,
                                  borderRadius: isErr ? 4 : 0,
                                  background: isErr ? 'color-mix(in srgb, #ef4444 10%, transparent)' : 'transparent',
                                  color: isErr ? '#ef4444' : (isStale ? '#f59e0b' : C.muted),
                                  fontWeight: isErr ? 650 : (isStale ? 600 : 500),
                                  whiteSpace: 'nowrap'
                                },
                                children: [
                                  !isErr && !isStale
                                    ? jsx('span', { style: { width: 4, height: 4, borderRadius: '50%', background: '#22c55e', opacity: 0.65, flexShrink: 0 } })
                                    : null,
                                  jsx('span', { children: label })
                                ]
                              })
                            })()
                          : null,
                        ...(hasHeartbeats
                          ? renderSaturationPills({
                              isDetail: false,
                              lane,
                              hasLoop,
                              missingLane,
                              isPaused,
                              running,
                              ready,
                              hasMaxCap,
                              maxCap: maxR,
                              utilPct,
                              showUtilPill: showAuroraUtilPill,
                              isStarved,
                              isBurstActive,
                              concAttr,
                              tierMeta,
                              floorVal,
                              researchCapVal,
                              isRedMain: isRedMainResearch,
                              hasBacklog: hasBacklogCounts,
                              saturation,
                              refillBusy: isRefillBusy,
                              actionBusy,
                              onRefill: () => store.saturateLoops?.({ lane })
                            })
                          : []),
                        hasHumanPin
                          ? jsx('span', {
                              'data-slot': 'human-concurrency-pin-badge',
                              title: [
                                `Pinned: ${pinMaxRuns} by ${str(pinSetBy).trim()} · watch-main paused ${pinExpiresAt ? `(expires ${fmtShortPinExpiry(pinExpiresAt)})` : '(no TTL)'}`,
                                pinReason ? `Reason: ${str(pinReason)}` : '',
                                'repopt watch-main skips red-main throttling while a human pin is active.'
                              ].filter(Boolean).join(' · '),
                              style: {
                                display: 'inline-flex',
                                alignItems: 'center',
                                padding: '0 5px',
                                borderRadius: 4,
                                background: 'color-mix(in srgb, #f59e0b 10%, transparent)',
                                color: '#f59e0b',
                                fontSize: '0.63rem',
                                fontWeight: 600,
                                fontVariantNumeric: 'tabular-nums',
                                whiteSpace: 'nowrap'
                              },
                              children: `pin ${pinMaxRuns} (${pinExpiresAt ? fmtShortPinExpiry(pinExpiresAt).replace(/^in\s+/, '') : 'no TTL'})`
                            })
                          : null
                      ]
                    }),

                    // Inline Expanded Details Drawer (burnup, pipeline, blockers, role breakdown, policy bar, nav links)
                    isExpanded
                      ? jsxs('div', {
                          'data-slot': 'project-row-expanded',
                          'data-lane': lane,
                          style: {
                            display: 'flex',
                            flexDirection: 'column',
                            gap: 10,
                            padding: '10px 16px 14px 28px',
                            borderTop: `1px dashed color-mix(in srgb, ${C.border} 65%, transparent)`,
                            background: 'color-mix(in srgb, var(--foreground) 3%, transparent)'
                          },
                          children: [
                            // Throttle reason & Next Fan-Out Gate callouts
                            isThrottled && throttleReason
                              ? jsx('div', {
                                  'data-slot': 'loop-throttle-reason',
                                  title: throttleReason,
                                  style: { padding: '5px 8px', borderRadius: 7, border: '1px solid color-mix(in srgb, #ef4444 45%, transparent)', background: 'color-mix(in srgb, #ef4444 8%, transparent)', color: '#ef4444', fontSize: '0.72rem' },
                                  children: `⚠ ${throttleReason}`
                                })
                              : null,
                            nextGate
                              ? jsxs('div', {
                                  'data-slot': 'loop-card-next-gate',
                                  style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.73rem', color: '#f59e0b' },
                                  children: [
                                    nextGateUnblocks > 0
                                      ? jsx('span', { style: { padding: '1px 5px', borderRadius: 5, border: '1px solid color-mix(in srgb, #f59e0b 45%, transparent)', fontWeight: 700, fontSize: '0.65rem' }, children: `Unblocks ${nextGateUnblocks}` })
                                      : null,
                                    jsx('span', { style: { flex: 1 }, children: `Next Gate: ${str(nextGate.title || nextGate.nodeKey || nextGate)}` }),
                                    hasHumanHold
                                      ? jsx('span', { style: { padding: '0 5px', borderRadius: 999, border: '1px solid #ef4444', color: '#ef4444', fontSize: '0.6rem' }, children: 'HOLD' })
                                      : null
                                  ]
                                })
                              : null,

                            // Pipeline stats + Velocity + Windowed Burnup mini-chart (configured loops & Aurora-only lanes)
                            jsxs('div', {
                              style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 10 },
                              children: [
                                jsxs('div', {
                                  'data-slot': 'loop-pipeline-stats',
                                  style: { display: 'flex', flexWrap: 'wrap', gap: 6, fontSize: '0.7rem', fontVariantNumeric: 'tabular-nums' },
                                  children: [
                                    jsx('span', {
                                      style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${C.border}`, color: running > 0 ? '#3b82f6' : C.muted },
                                      children: hasMaxCap ? `${running}/${maxR} running${utilPct !== null ? ` (${utilPct}%)` : ''}` : `${running} running`
                                    }),
                                    ready > 0 ? jsx('span', { style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${C.border}`, color: C.muted }, children: `${ready} ready` }) : null,
                                    scheduled > 0 ? jsx('span', { style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${C.border}`, color: C.muted }, children: `${scheduled} sched` }) : null,
                                    blocked > 0 ? jsx('span', { style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${C.border}`, color: C.muted }, children: `${blocked} blocked` }) : null,
                                    floorVal !== null
                                      ? jsx('span', {
                                          style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${isStarved ? 'color-mix(in srgb, #f59e0b 50%, transparent)' : C.border}`, color: isStarved ? '#f59e0b' : C.muted },
                                          children: `floor ${floorVal} (${running}+${ready})`
                                        })
                                      : null,
                                    concAttr && concAttr.badgeLabel
                                      ? jsx('span', {
                                          'data-slot': 'expanded-concurrency-attribution',
                                          title: concAttr.tooltip,
                                          style: { padding: '2px 7px', borderRadius: 6, border: `1px solid color-mix(in srgb, ${concAttr.color} 50%, transparent)`, color: concAttr.color, fontWeight: 650 },
                                          children: concAttr.badgeLabel
                                        })
                                      : null,
                                    hasLoop && cbTripped > 0 ? jsx('span', { style: { padding: '2px 7px', borderRadius: 6, border: '1px solid color-mix(in srgb, #f59e0b 50%, transparent)', color: '#f59e0b', fontWeight: 650 }, children: `${cbTripped} CB tripped` }) : null,
                                    hasLoop && pendingSpecs > 0 ? jsx('span', { style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${C.accent}`, color: C.accent, fontWeight: 600 }, children: `${pendingSpecs} pending spec${pendingSpecs === 1 ? '' : 's'}` }) : null,
                                    hasLoop && probesSum && (probesSum.passing > 0 || probesSum.failing > 0)
                                      ? jsx('span', { style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${probesSum.failing > 0 ? '#ef4444' : C.border}`, color: probesSum.failing > 0 ? '#ef4444' : '#22c55e' }, children: `probes ${probesSum.passing}/${probesSum.total}` })
                                      : null,
                                    hasLoop && groupsTotal > 0 ? jsx('span', { style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${C.border}`, color: C.muted }, children: `${groupsDone}/${groupsTotal} tracks` }) : null,
                                    hasLoop && (closedToday > 0 || rollingRate > 0)
                                      ? jsx('span', { style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${C.border}`, color: C.muted }, children: [closedToday > 0 ? `+${closedToday} today` : '', rollingRate > 0 ? `${Math.round(rollingRate)}/d` : '', etaStr ? `ETA ${etaStr}` : ''].filter(Boolean).join(' · ') })
                                      : null
                                  ]
                                }),
                                hasLoop && windowedBurnSeries.length >= 2
                                  ? jsxs('div', {
                                      style: { width: 180, marginLeft: 'auto', display: 'flex', flexDirection: 'column', gap: 2 },
                                      children: [
                                        jsx('span', { style: { fontSize: '0.62rem', color: C.muted, textAlign: 'right' }, children: `${activeWin} burnup` }),
                                        jsx(LoopsMiniSparkline, { series: windowedBurnSeries, windowLabel: activeWin })
                                      ]
                                    })
                                  : null
                              ]
                            }),

                            // Detailed role breakdown for this project
                            sortedRoles.length > 0
                              ? jsxs('div', {
                                  'data-slot': 'project-expanded-roles',
                                  style: { display: 'flex', flexWrap: 'wrap', gap: 10, fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                                  children: sortedRoles.map(r => {
                                    const rName = str(r.role)
                                    const rPct = roleShare(r)
                                    return jsxs('span', {
                                      style: { display: 'inline-flex', alignItems: 'center', gap: 4 },
                                      children: [
                                        jsx('span', { style: { width: 6, height: 6, borderRadius: '50%', background: roleColor(rName) } }),
                                        jsx('span', { style: { color: 'var(--foreground)', fontWeight: 600 }, children: rName }),
                                        jsx('span', { children: `${rPct.toFixed(1)}% (${fmtRoleMinutes(r.active_minutes)}, ${fmtRoleTokens(r.tokens)} tok, $${(Number(r.cost_usd) || 0).toFixed(2)})` })
                                      ]
                                    }, rName)
                                  })
                                })
                              : null,

                            // Role ROI Strip + Policy Control Bar (available even when quiet in 1h window)
                            projMix?.role_roi ? jsx(RoleRoiStrip, { roleRoi: projMix.role_roi, compact: true }) : null,
                            policySource
                              ? jsx(RolePolicyControlBar, {
                                  lane,
                                  policy: policySource.role_policy ?? null,
                                  effectivePolicy: policySource.effective_role_policy ?? null,
                                  setBy: policySource.role_policy_set_by ?? null,
                                  setAt: policySource.role_policy_set_at ?? null,
                                  expiresAt: policySource.role_policy_expires_at ?? null,
                                  rolePolicyPresets,
                                  onSave: (l, payload) => store.updateLaneRolePolicy?.(l, payload),
                                  compact: true
                                })
                              : null,

                            // Navigation & Metadata Footer
                            jsxs('div', {
                              style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', paddingTop: 4, borderTop: `1px solid color-mix(in srgb, ${C.border} 45%, transparent)` },
                              children: [
                                hasLoop
                                  ? jsx('span', {
                                      style: { fontSize: '0.68rem', color: C.muted },
                                      children: [loop.merge_mode ? str(loop.merge_mode) : '', passInfo?.schedule ? `pass ${str(passInfo.schedule)}${passInfo.last_status ? ` (${str(passInfo.last_status)})` : ''}` : ''].filter(Boolean).join(' · ')
                                    })
                                  : null,
                                hasLoop
                                  ? jsxs('div', {
                                      style: { marginLeft: 'auto', display: 'inline-flex', gap: 6 },
                                      children: [
                                        jsx('button', { type: 'button', className: BTN, 'data-action': 'open-expanded-dag', onClick: () => store.openLoopDetail?.(lane, 'dag'), children: 'DAG →' }),
                                        jsx('button', { type: 'button', className: BTN, 'data-action': 'open-expanded-roles', onClick: () => store.openLoopDetail?.(lane, 'roles'), children: 'Roles & ROI →' }),
                                        jsx('button', { type: 'button', className: BTN, style: ACCENT, 'data-action': 'open-expanded-detail', onClick: () => store.openLoopDetail?.(lane, 'progress'), children: 'Flight Deck →' })
                                      ]
                                    })
                                  : null
                              ]
                            })
                          ]
                        })
                      : null
                  ]
                }, lane)
              })
            ]
          : [jsx('div', { style: { fontSize: '0.8125rem', color: C.muted, padding: 14 }, children: 'No configured repo loops found yet. Click "+ Add Repo" to set one up.' }, 'empty')]
      }),

      // Cross-Loop Top Transitive Root Blockers
      topCrossBlockers.length > 0
        ? jsxs('div', {
            'data-slot': 'loops-portfolio-blockers',
            style: { display: 'flex', flexDirection: 'column', gap: 8, padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)' },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
                children: [
                  jsx('strong', { style: { fontSize: '0.82rem' }, children: 'Top Root Blockers Across All Loops' }),
                  jsx('span', { style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `Top ${topCrossBlockers.length} by downstream fan-out — click to open DAG` })
                ]
              }),
              jsx('div', {
                style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', gap: 8 },
                children: topCrossBlockers.map((b, idx) => {
                  const bSt = str(b.st ?? b.status ?? 'todo').toLowerCase()
                  const bHold = Boolean(b.hold ?? b.hasHumanHold)
                  const bPr = extractPrNum(b)
                  let badgeLabel = bSt
                  let badgeColor = loopToneColor(bSt)
                  if (bHold) {
                    badgeColor = '#ef4444'
                    badgeLabel = typeof b.hold === 'string' && b.hold ? `${bSt} · ${b.hold}` : `${bSt} · HOLD`
                  } else if (bSt === 'scheduled' && b.wait?.kind) {
                    badgeLabel = b.wait.kind === 'merge_queue' ? 'MQ' : str(b.wait.kind)
                  }
                  return jsxs('button', {
                    type: 'button',
                    'data-slot': 'portfolio-blocker-row',
                    'data-lane': b._lane,
                    onClick: () => store.openLoopDetail?.(b._lane, 'dag', { dagKey: b._key || null }),
                    style: {
                      display: 'flex',
                      alignItems: 'center',
                      gap: 7,
                      padding: '7px 10px',
                      borderRadius: 8,
                      border: `1px solid ${bHold ? 'color-mix(in srgb, #ef4444 45%, var(--border))' : C.border}`,
                      background: 'transparent',
                      color: 'inherit',
                      cursor: 'pointer',
                      textAlign: 'left',
                      fontSize: '0.75rem',
                      minWidth: 0
                    },
                    children: [
                      jsx('span', { style: { padding: '1px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 8%, transparent)', fontSize: '0.66rem', fontWeight: 650, flexShrink: 0 }, children: b._laneTitle }),
                      jsx('span', { style: { padding: '1px 6px', borderRadius: 5, border: `1px solid ${C.border}`, fontWeight: 700, fontSize: '0.66rem', color: b._unblocks >= 5 ? '#f59e0b' : 'var(--foreground)', fontVariantNumeric: 'tabular-nums', flexShrink: 0 }, children: `Unblocks ${b._unblocks}` }),
                      jsx('span', { style: { padding: '1px 6px', borderRadius: 999, border: `1px solid ${badgeColor}`, color: badgeColor, fontSize: '0.63rem', fontWeight: 650, flexShrink: 0 }, children: badgeLabel }),
                      bPr ? jsx('span', { style: { fontSize: '0.67rem', color: C.accent, flexShrink: 0 }, children: `#${bPr}` }) : null,
                      jsx('span', { style: { fontWeight: 550, flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: str(b.title || b._key) })
                    ]
                  }, `${b._lane}-${b._key || idx}`)
                })
              })
            ]
          })
        : null
    ]
  })
}

// ── Three-Column Right-Pane Lane Deck (`inbox:lane-deck`) & Wide Role Log ──

export const LANE_DECK_SECTION_IDS = ['meta', 'ideas', 'burndown', 'milestones', 'inflight', 'dag', 'ops']
export const LANE_DECK_SECTION_DEFAULTS = { meta: false, ideas: true, burndown: true, milestones: false, inflight: true, dag: false, ops: false }

/** Open/closed map for the Lane Deck's collapsible sections; unknown/missing ids fall back to defaults. */
export function normalizeLaneDeckSections(raw) {
  const src = raw && typeof raw === 'object' ? raw : {}
  const out = {}
  for (const id of LANE_DECK_SECTION_IDS) {
    out[id] = typeof src[id] === 'boolean' ? src[id] : LANE_DECK_SECTION_DEFAULTS[id]
  }
  return out
}

function fmtDeckEta(v) {
  if (v == null || v === '' || !Number.isFinite(Number(v))) return ''
  return `${Number(Number(v).toFixed(1))}d`
}

/** Render a one-line collapsible section summary with semantic colors matching the expanded panel. */
function renderDeckSummaryParts(parts) {
  const valid = (Array.isArray(parts) ? parts : []).filter(p => p && str(p.text).trim())
  if (!valid.length) return ''
  const out = []
  valid.forEach((p, idx) => {
    if (idx > 0) out.push(jsx('span', { style: { color: C.muted }, children: ' · ' }, `sep-${idx}`))
    out.push(jsx('span', {
      'data-summary-part': p.key || undefined,
      style: { ...(p.color ? { color: p.color } : {}), ...(p.bold ? { fontWeight: 650 } : {}) },
      children: p.text
    }, p.key || `p-${idx}`))
  })
  return out
}

/** One collapsible Lane Deck panel: a one-line header (title + summary) that expands into details. */
function LaneDeckSection({ id, title, summary, open, onToggle, borderColor, children }) {
  return jsxs('div', {
    'data-slot': 'lane-deck-section',
    'data-section': id,
    'data-open': open ? 'true' : 'false',
    style: { display: 'flex', flexDirection: 'column', borderRadius: 9, border: `1px solid ${borderColor || C.border}`, minWidth: 0 },
    children: [
      jsxs('button', {
        type: 'button',
        'data-slot': 'lane-deck-section-toggle',
        'data-section': id,
        'aria-expanded': open ? 'true' : 'false',
        onClick: onToggle,
        style: { display: 'flex', alignItems: 'center', gap: 6, width: '100%', minWidth: 0, padding: '6px 9px', border: 0, borderRadius: 9, background: 'transparent', color: 'var(--foreground)', cursor: 'pointer', textAlign: 'left' },
        children: [
          jsx('span', { style: { width: 10, flexShrink: 0, fontSize: '0.62rem', color: C.muted }, children: open ? '▾' : '▸' }),
          jsx('strong', { style: { fontSize: '0.74rem', flexShrink: 0 }, children: title }),
          jsx('span', {
            'data-slot': 'lane-deck-section-summary',
            'data-section': id,
            style: { flex: 1, minWidth: 0, fontSize: '0.66rem', color: C.muted, fontVariantNumeric: 'tabular-nums', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', textAlign: 'right' },
            children: summary
          })
        ]
      }),
      open
        ? jsx('div', { 'data-slot': 'lane-deck-section-body', 'data-section': id, style: { display: 'flex', flexDirection: 'column', gap: 8, padding: '0 9px 9px', minWidth: 0 }, children })
        : null
    ]
  })
}

export const CANONICAL_DECK_ROLES = [
  {
    role: 'accelerate',
    title: 'Accelerate Graph',
    short: 'Accelerate',
    color: '#3b82f6',
    dialKey: 'accelerate',
    options: ['Off', '2h', '1h', '30m'],
    levelToOption: { off: 'Off', low: '2h', med: '1h', high: '30m' }
  },
  {
    role: 'scout',
    title: 'Scout',
    short: 'Scout',
    color: '#10b981',
    dialKey: 'discover',
    options: ['Off', '6h·10%', '2h·20%', '30m·30%'],
    levelToOption: { off: 'Off', low: '6h·10%', med: '2h·20%', high: '30m·30%' }
  },
  {
    role: 'critic_promoter',
    title: 'Critic → Promoter',
    short: 'Critic/Promoter',
    color: '#a855f7',
    dialKey: null,
    options: ['Ask All', 'Auto <=$5', 'Auto <=$15', 'Auto <=$30'],
    optionDisplay: { 'Ask All': 'Ask All', 'Auto <=$5': '≤$5', 'Auto <=$15': '≤$15', 'Auto <=$30': '≤$30' },
    levelToOption: { off: 'Ask All', low: 'Auto <=$5', med: 'Auto <=$15', high: 'Auto <=$30' }
  },
  {
    role: 'builder',
    title: 'Builder',
    short: 'Builder',
    color: '#22c55e',
    dialKey: 'build',
    options: ['Paused', 'Floor', 'Steady', 'Burst'],
    levelToOption: { off: 'Paused', low: 'Floor', med: 'Steady', high: 'Burst' }
  },
  {
    role: 'judge',
    title: 'Judge',
    short: 'Judge',
    color: '#f59e0b',
    dialKey: 'judge',
    options: ['Off', 'Specs', 'Risk-Tier', 'Every PR'],
    levelToOption: { off: 'Off', low: 'Specs', med: 'Risk-Tier', high: 'Every PR' }
  },
  {
    role: 'retro_probes',
    title: 'Retro & Probes',
    short: 'Retro',
    color: '#ec4899',
    dialKey: 'retro_hygiene',
    options: ['Off', '40c·4h', '25c·2h', '15c·1h'],
    levelToOption: { off: 'Off', low: '40c·4h', med: '25c·2h', high: '15c·1h' }
  },
  {
    role: 'vetter',
    title: 'Vetter',
    short: 'Vetter',
    color: '#06b6d4',
    dialKey: null,
    options: ['Conservative', 'Standard', 'Autonomous'],
    levelToOption: { off: 'Conservative', low: 'Conservative', med: 'Standard', high: 'Autonomous' }
  }
]

function fmtRelShort(ts) {
  const ms = parseUtcTsMs(ts)
  if (ms == null) return '—'
  const sec = Math.max(0, Math.round((Date.now() - ms) / 1000))
  if (sec < 60) return `${sec}s ago`
  const min = Math.round(sec / 60)
  if (min < 60) return `${min}m ago`
  const hr = Math.round(min / 60)
  if (hr < 48) return `${hr}h ago`
  return `${Math.round(hr / 24)}d ago`
}

function parseUtcTsMs(ts) {
  if (ts == null || ts === '') return null
  if (typeof ts === 'number') {
    const ms = ts > 1e12 ? ts : ts * 1000
    return Number.isFinite(ms) && ms > 0 ? ms : null
  }
  const raw = str(ts).trim()
  if (!raw) return null
  const normalized = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(raw) ? `${raw}Z` : raw
  const ms = Date.parse(normalized)
  return Number.isFinite(ms) && ms > 0 ? ms : null
}

function fmtDurationCompact(ts, nowMs = Date.now()) {
  const ms = parseUtcTsMs(ts)
  if (ms == null) return null
  const sec = Math.max(0, Math.floor((nowMs - ms) / 1000))
  if (sec < 60) return '<1m'
  const totalMin = Math.floor(sec / 60)
  if (totalMin < 60) return `${totalMin}m`
  const totalHr = Math.floor(totalMin / 60)
  const remMin = totalMin % 60
  if (totalHr < 24) return remMin > 0 ? `${totalHr}h ${remMin}m` : `${totalHr}h`
  const days = Math.floor(totalHr / 24)
  const remHr = totalHr % 24
  return remHr > 0 ? `${days}d ${remHr}h` : `${days}d`
}

const CI_QUEUE_WAIT_KINDS = new Set(['github_pr_checks', 'merge_queue', 'github_pr_merged', 'github_run'])

function classifyMilestoneCard(c) {
  const st = str(c?.st ?? c?.status ?? '').toLowerCase()
  const waitKind = str(c?.wait?.kind || '').toLowerCase()
  const unmet = Number(c?.unmet || 0) || 0
  const cbTripped = Boolean(c?.cbTripped === true || c?.cb_tripped === true || c?.circuit_breaker?.tripped === true)
  if (st === 'done' || st === 'settled' || st === 'completed') {
    return { bucket: 'done', rank: 4, color: '#22c55e', label: 'DONE' }
  }
  if (st === 'running' || st === 'in_progress') {
    return { bucket: 'running', rank: 0, color: '#3b82f6', label: 'RUN' }
  }
  if (
    st === 'review'
    || st === 'ci'
    || st === 'ci_waiting'
    || st === 'merge_queue'
    || (st === 'scheduled' && (CI_QUEUE_WAIT_KINDS.has(waitKind) || c?.pr != null))
  ) {
    return { bucket: 'ciQueue', rank: 1, color: '#f59e0b', label: st === 'merge_queue' ? 'MQ' : 'CI' }
  }
  if (st === 'blocked' || st === 'dep_gated' || st === 'waiting' || unmet > 0) {
    return {
      bucket: 'depGated',
      rank: 2,
      color: cbTripped ? '#ef4444' : '#6b7280',
      label: cbTripped ? 'CB' : (unmet > 0 ? `dep:${unmet}` : (st === 'blocked' ? 'BLK' : 'WAIT'))
    }
  }
  return { bucket: 'ready', rank: 3, color: '#94a3b8', label: st ? st.toUpperCase() : 'READY' }
}

export function buildLaneMilestoneRows(view, { includeEmpty = false } = {}) {
  const rawGroups = Array.isArray(view?.telemetry?.groups) ? view.telemetry.groups : []
  const allCards = Array.isArray(view?.telemetry?.cards)
    ? view.telemetry.cards
    : (Array.isArray(view?.cards) ? view.cards : [])

  // Single O(C) pass to bucket cards by milestone/group key
  const cardsByMs = new Map()
  for (const c of allCards) {
    const cms = str(c?.ms ?? c?.milestone ?? c?.group ?? '').trim()
    if (!cms) continue
    let list = cardsByMs.get(cms)
    if (!list) {
      list = []
      cardsByMs.set(cms, list)
    }
    list.push(c)
  }

  const groups = rawGroups.length > 0
    ? rawGroups
    : [...cardsByMs.keys()].map(ms => ({ id: ms, label: ms, sub: '' }))

  const rows = groups.map(g => {
    const id = str(g?.id ?? g?.name ?? '').trim()
    const nameKey = str(g?.name ?? '').trim()
    const label = str(g?.label || g?.name || id).trim() || id
    const sub = str(g?.sub || g?.subtitle || '').trim()
    const byId = id ? (cardsByMs.get(id) || []) : []
    const byName = (nameKey && nameKey !== id) ? (cardsByMs.get(nameKey) || []) : []
    const gCards = byName.length > 0 ? [...byId, ...byName] : byId

    let done = 0
    let running = 0
    let ciQueue = 0
    let depGated = 0
    let total = 0

    if (gCards.length > 0) {
      total = gCards.length
      for (const c of gCards) {
        const cls = classifyMilestoneCard(c)
        if (cls.bucket === 'done') done += 1
        else if (cls.bucket === 'running') running += 1
        else if (cls.bucket === 'ciQueue') ciQueue += 1
        else if (cls.bucket === 'depGated') depGated += 1
      }
    } else {
      done = Number(g?.done ?? g?.settled ?? 0) || 0
      running = Number(g?.running ?? 0) || 0
      ciQueue = Number(g?.ci_queue ?? g?.ciQueue ?? 0) || 0
      depGated = Number(g?.dep_gated ?? g?.depGated ?? 0) || 0
      total = Math.max(done + running + ciQueue + depGated, Number(g?.total ?? 0) || 0)
    }

    const pct = total > 0 ? Math.round((done / total) * 100) : 0
    const donePct = total > 0 ? (done / total) * 100 : 0
    const runningPct = total > 0 ? (running / total) * 100 : 0
    const ciQueuePct = total > 0 ? (ciQueue / total) * 100 : 0
    const depGatedPct = total > 0 ? (depGated / total) * 100 : 0

    return { id, label, sub, done, running, ciQueue, depGated, total, pct, donePct, runningPct, ciQueuePct, depGatedPct, cards: gCards }
  })

  if (includeEmpty) return rows
  const nonEmpty = rows.filter(r => r.total > 0)
  return nonEmpty.length > 0 ? nonEmpty : rows
}

export function buildLaneInFlightRows(view, activeNowCards = [], nowMs = Date.now()) {
  const allCards = Array.isArray(view?.telemetry?.cards)
    ? view.telemetry.cards
    : (Array.isArray(view?.cards) ? view.cards : [])
  const telById = new Map()
  for (const c of allCards) {
    const cid = str(c?.id || c?.card_id || '').trim()
    if (cid) telById.set(cid, c)
  }

  const seen = new Set()
  const rows = []
  const pushItem = (c, telCard) => {
    const cardId = str(c?.card_id || c?.id || telCard?.id || '').trim()
    if (!cardId || seen.has(cardId)) return
    seen.add(cardId)
    const title = str(c?.title || telCard?.title || cardId).trim()
    const track = str(telCard?.ms || telCard?.milestone || c?.subsystem || c?.ms || c?.phase || '').trim()
    const worker = str(c?.lease?.owner || c?.lease?.worker_id || c?.worker || telCard?.wk || telCard?.worker || '').trim()
    const nowStartedMs = parseUtcTsMs(c?.claimed_at || c?.phase_since || telCard?.rs || c?.started_at)
    const totalStartedMs = parseUtcTsMs(telCard?.sa || c?.first_started_at || c?.claimed_at || c?.phase_since || telCard?.rs)
    const nowElapsedMs = nowStartedMs != null ? Math.max(0, nowMs - nowStartedMs) : 0
    const nowLabel = nowStartedMs != null ? (fmtDurationCompact(nowStartedMs, nowMs) || '—') : '—'
    const totalLabel = totalStartedMs != null ? (fmtDurationCompact(totalStartedMs, nowMs) || nowLabel) : nowLabel
    const runs = Number(c?.runs ?? telCard?.rc ?? c?.run_count ?? 0) || 0
    const maxRuns = Number(c?.max_runs ?? telCard?.mr ?? 0) || 0
    const prNum = extractPrNum(c) || (telCard ? extractPrNum(telCard) : null)
    const workingSessionId = str(c?.working_session_id || telCard?.working_session_id || telCard?.worker_session_id || '').trim()
    rows.push({
      cardId,
      title,
      track,
      worker,
      nowElapsedMs,
      nowLabel,
      totalLabel,
      runs,
      maxRuns,
      prNum,
      workingSessionId
    })
  }

  for (const c of (Array.isArray(activeNowCards) ? activeNowCards : [])) {
    if (!c) continue
    const cid = str(c.card_id || c.id || '').trim()
    pushItem(c, cid ? telById.get(cid) : null)
  }
  for (const tc of allCards) {
    const st = str(tc?.st ?? tc?.status ?? '').toLowerCase()
    if (st === 'running' || st === 'in_progress') {
      pushItem(tc, tc)
    }
  }

  rows.sort((a, b) => (b.nowElapsedMs - a.nowElapsedMs) || a.cardId.localeCompare(b.cardId))
  return rows
}

function resolveLaneMainIncident({ view, loop, wm, concAttr, isCiRed, effectiveCap }) {
  if (!isCiRed) return null
  const srv = view?.main_incident
  if (srv && typeof srv === 'object' && srv.broken) return srv

  const reason = str(view?.throttle_attribution?.reason || concAttr?.reason || loop?.max_concurrent_runs_reason || '').trim()
  const setBy = str(view?.throttle_attribution?.set_by || concAttr?.setBy || loop?.max_concurrent_runs_set_by || '').trim()
  const triggerReason = reason
    .replace(/^red_main_cap\s*[:=]?\s*/i, '')
    .replace(/\s*\[restore_cap=\d+\]\s*/gi, ' ')
    .replace(/^[\s:-]+|[\s:-]+$/g, '') || null
  const rawSha = str(wm?.sha || view?.header?.main?.sha || '').trim()
  const brokenSince = wm?.red_since
    || ((/red_main_cap/i.test(reason) || setBy === 'repopt:watch-main')
      ? (view?.throttle_attribution?.set_at || loop?.max_concurrent_runs_set_at || null)
      : null)
  return {
    broken: true,
    main_state: 'red',
    broken_since: brokenSince,
    trigger_reason: triggerReason,
    sha: rawSha ? rawSha.slice(0, 8) : null,
    cap: effectiveCap ?? null,
    restore_cap: concAttr?.restoreCap ?? view?.saturation?.restore_cap ?? null,
    fix_state: 'unassigned',
    primary_fixer: null,
    fixers: [],
    queued_count: 0
  }
}

function RoleTranscriptView({ store, inspector, compact = true }) {
  if (!inspector) return null
  const runs = Array.isArray(inspector.runs) ? inspector.runs : []
  const selId = str(inspector.selectedRunId || runs[0]?.id || runs[0]?.run_id || runs[0]?.session_id || '')
  const transcript = (selId && inspector.transcriptByRun?.[selId]) || []
  return jsxs('div', {
    'data-slot': 'lane-deck-role-logs',
    'data-role': inspector.role,
    'data-lane': inspector.lane,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 8,
      padding: compact ? 10 : 14,
      borderRadius: 9,
      border: `1px solid color-mix(in srgb, var(--accent) 40%, ${C.border})`,
      background: 'color-mix(in srgb, var(--foreground) 3%, transparent)'
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, flexWrap: 'wrap' },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 },
            children: [
              jsx('span', {
                style: { padding: '1px 6px', borderRadius: 4, background: 'color-mix(in srgb, var(--accent) 16%, transparent)', color: 'var(--accent)', fontSize: '0.62rem', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em' },
                children: 'Role Session Log'
              }),
              jsx('strong', { style: { fontSize: '0.77rem' }, children: `${inspector.label} · ${inspector.lane}` })
            ]
          }),
          jsxs('div', {
            style: { display: 'inline-flex', alignItems: 'center', gap: 5 },
            children: [
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'refresh-role-logs',
                onClick: () => void store.openRoleSessionLogs?.(inspector.lane, inspector.role, { runId: selId || null, wide: !compact, label: inspector.label }),
                style: { height: 21, padding: '0 7px', fontSize: '0.66rem' },
                children: '↻ Refresh'
              }),
              compact
                ? jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'open-role-log-wide',
                    onClick: () => store.openRoleLogWide?.(),
                    style: { height: 21, padding: '0 7px', fontSize: '0.66rem', color: 'var(--accent)' },
                    children: 'Open Wide in Middle ↗'
                  })
                : null,
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'close-role-logs',
                onClick: () => store.closeRoleSessionLogs?.(),
                style: { height: 21, padding: '0 6px', fontSize: '0.66rem' },
                children: '✕'
              })
            ]
          })
        ]
      }),
      runs.length > 0
        ? jsx('div', {
            'data-slot': 'role-log-run-pills',
            style: { display: 'flex', alignItems: 'center', gap: 5, overflowX: 'auto', paddingBottom: 2 },
            children: runs.slice(0, 12).map((r, idx) => {
              const rid = str(r.id || r.run_id || r.session_id || idx)
              const active = rid === selId
              const st = str(r.status || 'done').toLowerCase()
              const dotCol = st === 'running' ? '#3b82f6' : (st === 'failed' || st === 'error' ? '#ef4444' : '#22c55e')
              return jsxs('button', {
                type: 'button',
                'data-slot': 'role-log-run-pill',
                'data-run-id': rid,
                onClick: () => void store.selectRoleSessionRun?.(rid),
                style: {
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 4,
                  height: 21,
                  padding: '0 7px',
                  borderRadius: 999,
                  fontSize: '0.65rem',
                  fontWeight: active ? 700 : 500,
                  cursor: 'pointer',
                  whiteSpace: 'nowrap',
                  border: active ? '1px solid var(--accent)' : `1px solid ${C.border}`,
                  background: active ? 'color-mix(in srgb, var(--accent) 15%, transparent)' : 'transparent',
                  color: active ? 'var(--foreground)' : C.muted
                },
                children: [
                  jsx('span', { style: { width: 5, height: 5, borderRadius: 999, background: dotCol } }),
                  jsx('span', { children: r.started_at ? fmtRelShort(r.started_at) : `Run #${idx + 1}` })
                ]
              }, rid)
            })
          })
        : null,
      inspector.loading
        ? jsx('div', { style: { fontSize: '0.73rem', color: C.muted, padding: '8px 2px' }, children: 'Loading session transcript…' })
        : inspector.error
          ? jsx('div', { style: { fontSize: '0.73rem', color: '#ef4444', padding: '6px 2px' }, children: inspector.error })
          : jsx('div', {
              'data-slot': 'role-log-transcript',
              style: {
                display: 'flex',
                flexDirection: 'column',
                gap: 6,
                maxHeight: compact ? 260 : '68vh',
                overflowY: 'auto',
                paddingRight: 2
              },
              children: transcript.length > 0
                ? transcript.map((m, idx) => {
                    const roleTag = str(m.role || 'assistant').toUpperCase()
                    const tagColor = m.role === 'user' ? '#38bdf8' : (m.role === 'tool' || m.role === 'tool_call' ? '#a855f7' : '#22c55e')
                    return jsxs('div', {
                      'data-slot': 'role-log-turn',
                      style: {
                        padding: '6px 8px',
                        borderRadius: 6,
                        border: `1px solid ${C.border}`,
                        background: 'color-mix(in srgb, var(--background, #0b0d12) 65%, transparent)',
                        fontSize: '0.71rem',
                        lineHeight: 1.4
                      },
                      children: [
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 3 },
                          children: [
                            jsx('span', { style: { fontSize: '0.6rem', fontWeight: 700, color: tagColor, letterSpacing: '0.05em' }, children: roleTag }),
                            m.timestamp ? jsx('span', { style: { fontSize: '0.6rem', color: C.muted }, children: fmtRelShort(m.timestamp) }) : null
                          ]
                        }),
                        jsx('pre', {
                          style: { margin: 0, whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: '0.68rem', color: 'var(--foreground)' },
                          children: str(m.text)
                        })
                      ]
                    }, `${m.id || idx}`)
                  })
                : jsx('div', { style: { fontSize: '0.72rem', color: C.muted, padding: '6px 2px' }, children: 'No recent role runs recorded yet. Click ▶ on any role to run an immediate pass.' })
            })
    ]
  })
}

export function RoleLogWidePage({ store }) {
  const inspector = useValue(store.$roleLogInspector || FALLBACK_BOOL_ATOM)
  const selectedLane = useValue(store.$selectedLoopLane || FALLBACK_BOOL_ATOM)
  return jsxs('div', {
    'data-slot': 'role-log-page',
    style: { display: 'flex', flexDirection: 'column', gap: 12, padding: '16px 20px', height: '100%', overflowY: 'auto' },
    children: [
      jsxs('div', {
        style: {
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 10,
          padding: '8px 12px',
          borderRadius: 8,
          border: '1px solid color-mix(in srgb, #f59e0b 45%, var(--border))',
          background: 'color-mix(in srgb, #f59e0b 10%, transparent)'
        },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', gap: 8 },
            children: [
              jsx('span', {
                style: { padding: '2px 7px', borderRadius: 4, background: 'color-mix(in srgb, #f59e0b 20%, transparent)', color: '#f59e0b', fontSize: '0.65rem', fontWeight: 700, letterSpacing: '0.06em' },
                children: 'READ-ONLY ROLE LOG'
              }),
              jsx('span', {
                style: { fontSize: '0.76rem', color: 'var(--foreground)' },
                children: inspector ? `Inspecting automated ${inspector.label} runs for ${inspector.lane}` : `Role log viewer (${selectedLane || 'lane'})`
              })
            ]
          }),
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'back-to-human-chat',
            onClick: () => store.returnFromRoleLogToChat?.(),
            style: { ...ACCENT, height: 26, padding: '0 11px', fontSize: '0.74rem', fontWeight: 650 },
            children: '← Back to Human Chat'
          })
        ]
      }),
      inspector
        ? jsx(RoleTranscriptView, { store, inspector, compact: false })
        : jsx('div', { style: { fontSize: '0.8rem', color: C.muted, padding: 12 }, children: 'Select a role log from the Right-Column Lane Deck to inspect its transcript.' })
    ]
  })
}

export function LaneDeckRightPane({ store }) {
  const loopsData = useValue(store.$loopsData || EMPTY_LOOPS_ATOM)
  const loopsGateway = useValue(store.$loopsGateway || FALLBACK_BOOL_ATOM)
  const attention = useValue(store.$attention) || []
  const asksHealthy = useValue(store.$asksHealthy || FALLBACK_BOOL_ATOM)
  const asksMeta = useValue(store.$asksMeta || FALLBACK_BOOL_ATOM)
  const asksStale = Boolean(asksMeta && asksMeta.stale)
  const selectedLaneRaw = useValue(store.$selectedLoopLane || FALLBACK_BOOL_ATOM)
  const deckMode = useValue(store.$laneDeckMode || FALLBACK_BOOL_ATOM) || 'detail'
  const deckSections = normalizeLaneDeckSections(useValue(store.$laneDeckSections || FALLBACK_BOOL_ATOM))
  const toggleSection = id => () => store.toggleLaneDeckSection?.(id)
  const throttleOpen = Boolean(useValue(store.$throttleDrawerOpen || FALLBACK_BOOL_ATOM))
  const waitingScope = useValue(store.$laneDeckWaitingScope || FALLBACK_BOOL_ATOM) || 'lane'
  const viewsByLane = useValue(store.$loopViewByLane || FALLBACK_BOOL_ATOM) || {}
  const loopViewErrorByLane = useValue(store.$loopViewErrorByLane || FALLBACK_BOOL_ATOM) || {}
  const loopViewLoading = Boolean(useValue(store.$loopViewLoading || FALLBACK_BOOL_ATOM))
  const actionBusy = useValue(store.$loopActionBusy || FALLBACK_BOOL_ATOM) || ''
  const decidedSpecs = useValue(store.$decidedSpecFiles || FALLBACK_BOOL_ATOM) || {}
  const expandedIdeas = useValue(store.$expandedIdeaDetails || FALLBACK_BOOL_ATOM) || {}
  const expandedMilestones = useValue(store.$expandedLaneMilestones || FALLBACK_BOOL_ATOM) || {}
  const roleInspector = useValue(store.$roleLogInspector || FALLBACK_BOOL_ATOM)
  const localRoleOv = useValue(store.$localRoleOverrides || FALLBACK_BOOL_ATOM) || {}
  const localThrottleOv = useValue(store.$localThrottleOverrides || FALLBACK_BOOL_ATOM) || {}

  const [capDraft, setCapDraft] = useState(null)
  const [pinTtl, setPinTtl] = useState('')
  const [policyTtl, setPolicyTtl] = useState('')
  const [quickIdeaOpen, setQuickIdeaOpen] = useState(false)
  const [quickIdeaText, setQuickIdeaText] = useState('')

  const rows = buildSidebarLaneRows({
    loopsData,
    loopsGateway: typeof loopsGateway === 'string' ? loopsGateway : '',
    attention,
    asksHealthy,
    matchLoopForEntry: store.matchLoopForEntry
  })

  const laneKey = str(typeof selectedLaneRaw === 'string' && selectedLaneRaw ? selectedLaneRaw : rows[0]?.lane || '').trim()
  const row = rows.find(r => r.lane === laneKey) || rows[0] || null
  const loopsList = Array.isArray(loopsData?.loops) ? loopsData.loops : []
  const loop = loopsList.find(l => str(l?.lane) === laneKey) || null
  const view = (laneKey && viewsByLane?.[laneKey]) || null

  useEffect(() => {
    setCapDraft(null)
    setQuickIdeaOpen(false)
    if (laneKey) {
      void store.fetchLoopView?.(laneKey, { silent: true })
    }
    return () => store.cancelThrottleSlider?.(laneKey)
  }, [laneKey])

  // Portfolio ("All Lanes") mode inside the Right Column
  if (deckMode === 'portfolio' || !row) {
    const totalRun = rows.reduce((s, r) => s + r.running, 0)
    const totalTpm = rows.reduce((s, r) => s + r.tokensPerMin, 0)
    const totalAsks = rows.reduce((s, r) => s + r.needsYou, 0)
    return jsxs('div', {
      'data-slot': 'lane-deck-pane',
      'data-mode': 'portfolio',
      style: {
        display: 'flex',
        flexDirection: 'column',
        height: '100%',
        overflowY: 'auto',
        borderLeft: `1px solid ${C.border}`,
        background: 'var(--background)'
      },
      children: [
        jsxs('div', {
          'data-slot': 'lane-deck-portfolio-header',
          style: {
            position: 'sticky',
            top: 0,
            zIndex: 5,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 8,
            padding: '10px 12px',
            borderBottom: `1px solid ${C.border}`,
            background: 'var(--background)'
          },
          children: [
            jsxs('div', {
              style: { display: 'flex', alignItems: 'center', gap: 7 },
              children: [
                jsx('strong', { style: { fontSize: '0.84rem' }, children: 'All Lanes · Fleet Deck' }),
                jsx('span', { style: { fontSize: '0.68rem', color: '#22c55e', fontWeight: 650, fontVariantNumeric: 'tabular-nums' }, children: `${totalRun} running` }),
                jsx('span', { style: { fontSize: '0.68rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `· ${fmtLaneTokensPerMin(totalTpm)} tok/m` }),
                totalAsks > 0
                  ? jsx('span', { style: { padding: '1px 6px', borderRadius: 999, background: 'color-mix(in srgb, #ef4444 16%, transparent)', color: '#ef4444', fontSize: '0.64rem', fontWeight: 700 }, children: `${totalAsks} waiting` })
                  : null
              ]
            }),
            jsxs('div', {
              style: { display: 'inline-flex', alignItems: 'center', gap: 5 },
              children: [
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  title: 'Open full-width Loops page',
                  onClick: () => store.openLoopsPortfolio?.(),
                  style: { height: 22, padding: '0 7px', fontSize: '0.68rem' },
                  children: 'Full View ⤢'
                }),
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': 'close-lane-deck',
                  title: 'Collapse Right Column',
                  onClick: () => store.setLaneDeckOpen?.(false),
                  style: { height: 22, padding: '0 6px', fontSize: '0.68rem' },
                  children: '✕'
                })
              ]
            })
          ]
        }),
        jsx('div', {
          style: { display: 'flex', flexDirection: 'column', gap: 7, padding: 12 },
          children: rows.map(r => {
            const statusCol = r.needsYou > 0 ? '#ef4444' : (r.isThrottled || r.isPaused ? '#f59e0b' : (r.running > 0 ? '#22c55e' : C.muted))
            const statusLbl = r.isPaused ? 'PAUSED' : (r.isThrottled ? 'THROTTLED' : (r.isBurstActive ? 'BURST' : (r.running > 0 ? 'RUNNING' : 'IDLE')))
            return jsxs('button', {
              type: 'button',
              'data-slot': 'lane-deck-portfolio-card',
              'data-lane': r.lane,
              onClick: () => store.selectSidebarLane?.(r.lane),
              style: {
                display: 'flex',
                flexDirection: 'column',
                gap: 5,
                padding: '9px 11px',
                borderRadius: 9,
                border: `1px solid ${r.needsYou > 0 ? 'color-mix(in srgb, #ef4444 45%, var(--border))' : C.border}`,
                background: 'color-mix(in srgb, var(--foreground) 2.5%, transparent)',
                textAlign: 'left',
                cursor: 'pointer',
                color: 'inherit'
              },
              children: [
                jsxs('div', {
                  style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                  children: [
                    jsxs('div', {
                      style: { display: 'flex', alignItems: 'center', gap: 6 },
                      children: [
                        jsx('span', { style: { width: 6, height: 6, borderRadius: 999, background: statusCol } }),
                        jsx('strong', { style: { fontSize: '0.8rem' }, children: r.title }),
                        jsx('span', { style: { padding: '1px 5px', borderRadius: 4, border: `1px solid color-mix(in srgb, ${statusCol} 45%, transparent)`, color: statusCol, fontSize: '0.58rem', fontWeight: 700 }, children: statusLbl })
                      ]
                    }),
                    jsx('span', { style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${fmtLaneTokensPerMin(r.tokensPerMin)} tok/m` })
                  ]
                }),
                jsxs('div', {
                  style: { display: 'flex', alignItems: 'center', gap: 10, fontSize: '0.69rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                  children: [
                    jsx('span', { style: { color: r.running > 0 ? '#22c55e' : C.muted, fontWeight: 600 }, children: `${r.running}/${r.maxSlots ?? '∞'} slots` }),
                    jsx('span', { children: `${r.ready} ready` }),
                    r.needsYou > 0
                      ? jsx('span', { style: { color: '#ef4444', fontWeight: 700 }, children: `${r.needsYou} waiting on you` })
                      : jsx('span', { children: '0 waiting' })
                  ]
                })
              ]
            }, r.lane)
          })
        })
      ]
    })
  }

  // Resolve lane vitals, throttle/CI state, waiting items, roles, meta-ops, and active/upcoming tasks
  const throtOv = localThrottleOv[laneKey] || null
  const effectiveCap = throtOv && throtOv.cap !== undefined ? throtOv.cap : row.maxSlots
  const concAttr = row.concAttr || describeConcurrencyAttribution(loop || {}, row.saturation)
  const effectivePaused = throtOv
    ? (Boolean(throtOv.paused) || throtOv.cap === 0)
    : (row.isPaused || effectiveCap === 0 || /\bdesktop paused\b/i.test(str(concAttr?.reason)))
  const wm = loop?.health?.watch_main || view?.loop?.health?.watch_main || null
  const isCiRed = isLaneMainCiRed({ watchMain: wm, saturation: row.saturation, concAttr })
  const inCiMq = Number(loop?.in_ci_mq ?? view?.telemetry?.metrics?.inCiMq ?? 0) || 0
  const settled = Number(loop?.settled ?? view?.loop?.settled ?? 0) || 0
  const totalCards = Number(loop?.total ?? view?.loop?.total ?? 0) || 0
  const settledPct = totalCards > 0 ? Math.round((settled / totalCards) * 100) : 0
  const liveTpm = Number(view?.lane_summary?.live_tokens_per_min ?? loop?.live_tokens_per_min ?? row.tokensPerMin ?? 0) || 0

  const statusBadge = effectivePaused
    ? { label: 'PAUSED', color: '#f59e0b' }
    : isCiRed
      ? { label: 'CI RED', color: '#ef4444' }
      : row.isThrottled
        ? { label: 'THROTTLED', color: '#f59e0b' }
        : row.isBurstActive || throtOv?.mode === 'burst'
          ? { label: 'BURST', color: '#06b6d4' }
          : row.running > 0
            ? { label: 'RUNNING', color: '#22c55e' }
            : { label: 'IDLE', color: C.muted }

  // Waiting on You items (strictly blocking cards preventing work; pending idea approvals live in their own section)
  const allBlockingAsks = attention.filter(e => e && !e.resolvedByAgent && e.kind !== 'idea_approval' && e.raw?.kind !== 'idea_approval')
  const allLanesAskCount = allBlockingAsks.length
  const laneAttentionAsks = waitingScope === 'all'
    ? allBlockingAsks
    : allBlockingAsks.filter(e => {
        const m = store.matchLoopForEntry?.(e)
        const raw = e.raw || {}
        return str(m?.lane || raw.lane || raw.context?.lane || '').trim().toLowerCase() === laneKey.toLowerCase()
      })
  const viewWaitingFallback = (waitingScope === 'lane' && laneAttentionAsks.length === 0 && Array.isArray(view?.waiting_on_you))
    ? view.waiting_on_you.filter(w => w && w.ask && w.kind !== 'idea_approval')
    : []
  const rawPendingIdeas = (
    Array.isArray(view?.pending_idea_approvals) && view.pending_idea_approvals.length > 0
      ? view.pending_idea_approvals
      : normalizeLoopSpecs(view).filter(s => str(s.stage).toLowerCase() === 'proposed')
  ).filter(sp => {
    const ref = str(sp?.file || sp?.path || sp?.spec_file || sp?.basename || sp?.id || '').trim().replace(/^\/+/, '')
    const base = ref.split('/').pop()
    return !decidedSpecs[`${laneKey}:${ref}`] && !decidedSpecs[`${laneKey}:${base}`]
  })
  const waitingTotal = laneAttentionAsks.length + viewWaitingFallback.length

  // Guardian & Active Meta-Operations (Accelerate Graph & Retro)
  const guardianSummary = summarizeLaneGuardian(view || loop || {})
  const guardianState = (view?.guardian?.guardian_state || view?.lane_summary?.guardian_state || loop?.guardian_state || {})
  const activeMetaList = Array.isArray(guardianState.active_meta_ops) ? guardianState.active_meta_ops : []
  const roleTimeline = Array.isArray(view?.role_timeline)
    ? view.role_timeline
    : (Array.isArray(view?.telemetry?.role_timeline) ? view.telemetry.role_timeline : [])
  const roleRowByKey = Object.fromEntries(roleTimeline.filter(r => r && r.role).map(r => [str(r.role), r]))

  const accelMeta = activeMetaList.find(m => /accel/i.test(str(m?.role || m?.kind))) || null
  const retroMeta = activeMetaList.find(m => /retro/i.test(str(m?.role || m?.kind))) || null
  const accelTl = roleRowByKey.accelerate || null
  const retroTl = roleRowByKey.retro_probes || roleRowByKey.retro || null
  const accelLastNum = accelMeta?.numerical_summary
    || [...(Array.isArray(accelTl?.ticks_12h) ? accelTl.ticks_12h : [])].reverse().find(t => t?.numerical_summary)?.numerical_summary
    || null
  const retroLastNum = retroMeta?.numerical_summary
    || [...(Array.isArray(retroTl?.ticks_12h) ? retroTl.ticks_12h : [])].reverse().find(t => t?.numerical_summary)?.numerical_summary
    || null
  const isAccelRunning = Boolean(
    guardianSummary.status === 'accelerating'
    || guardianSummary.activeAccelerateCardId
    || (Number(accelTl?.active_count) || 0) > 0
    || str(accelMeta?.status).toLowerCase() === 'running'
  )
  const isRetroRunning = Boolean(
    guardianSummary.status === 'retro_running'
    || guardianSummary.activeRetroCardId
    || (Number(retroTl?.active_count) || 0) > 0
    || str(retroMeta?.status).toLowerCase() === 'running'
  )

  // Role policy presets & dials
  const policyState = resolveRolePolicyState(
    loop?.role_policy ?? view?.telemetry?.rolesAndRoi?.role_policy,
    loop?.effective_role_policy ?? view?.telemetry?.rolesAndRoi?.effective_role_policy,
    loopsData?.role_policy_presets
  )
  const presets = normalizeRolePolicyPresets(loopsData?.role_policy_presets)

  // Working On Now & Working On Soon
  const activeNowCards = (Array.isArray(view?.active) ? view.active : [])
    .filter(c => c && str(c.status).toLowerCase() !== 'done' && str(c.group) !== 'needs_you')
  const workingSoonCards = Array.isArray(view?.working_soon) && view.working_soon.length > 0
    ? view.working_soon
    : (Array.isArray(view?.telemetry?.working_soon) ? view.telemetry.working_soon : [])
  const mainIncident = resolveLaneMainIncident({
    view,
    loop,
    wm,
    concAttr,
    isCiRed,
    effectiveCap
  })

  const burnSeries = Array.isArray(view?.telemetry?.burnSeries)
    ? view.telemetry.burnSeries
    : (Array.isArray(loop?.burn_series) ? loop.burn_series : [])

  // One-line summaries for the collapsed Lane Deck sections (colored to match expanded sections)
  const accelGates = accelLastNum?.gates_boosted ?? accelLastNum?.priority_boosts ?? guardianSummary.suggestions.filter(sg => sg.kind === 'root_blocker').length
  const accelDrag = accelLastNum?.edges_cut ?? guardianSummary.anomalyCount
  const retroReady = guardianSummary.retroCommitThreshold > 0 && guardianSummary.retroCommits >= guardianSummary.retroCommitThreshold
  const metaSummary = renderDeckSummaryParts([
    { key: 'accel', text: isAccelRunning ? 'Accelerate RUNNING' : `Accelerate ${accelTl?.last_run_at ? fmtRelShort(accelTl.last_run_at) : 'idle'}`, color: isAccelRunning ? '#3b82f6' : null, bold: isAccelRunning },
    { key: 'boosted', text: `${accelGates} boosted`, color: Number(accelGates) > 0 ? '#3b82f6' : null, bold: Number(accelGates) > 0 },
    { key: 'drag', text: `${accelDrag} drag`, color: Number(accelDrag) > 0 ? '#f59e0b' : null, bold: Number(accelDrag) > 0 },
    { key: 'retro', text: isRetroRunning ? 'Retro RUNNING' : `Retro ${guardianSummary.retroCommits}/${guardianSummary.retroCommitThreshold} commits`, color: isRetroRunning || retroReady ? '#ec4899' : null, bold: isRetroRunning }
  ])
  const ideasSummary = renderDeckSummaryParts([
    { key: 'ideas', text: `${rawPendingIdeas.length} pending`, color: '#a855f7', bold: true }
  ])
  const burnEta = fmtDeckEta(loop?.rolling_eta_days ?? loop?.rollingEtaDays)
  const burnClosedToday = Number(loop?.closed_today ?? loop?.closedToday ?? 0) || 0
  const burnRemaining = Math.max(0, totalCards - settled)
  const burndownSummary = renderDeckSummaryParts([
    totalCards > 0 ? { key: 'settled', text: `${settled}/${totalCards} settled (${settledPct}%)`, color: settled > 0 ? '#22c55e' : null, bold: settled > 0 } : { key: 'settled', text: 'no scope yet' },
    { key: 'left', text: `${burnRemaining} left`, color: burnRemaining > 0 ? '#f59e0b' : null },
    burnClosedToday > 0 ? { key: 'today', text: `+${burnClosedToday} today`, color: '#22c55e', bold: true } : null,
    burnEta ? { key: 'eta', text: `ETA ${burnEta}` } : null
  ])
  const milestoneRows = buildLaneMilestoneRows(view)
  const msTotalCards = milestoneRows.reduce((acc, m) => acc + m.total, 0)
  const msDoneCards = milestoneRows.reduce((acc, m) => acc + m.done, 0)
  const msRunningCards = milestoneRows.reduce((acc, m) => acc + m.running, 0)
  const msCiQueueCards = milestoneRows.reduce((acc, m) => acc + m.ciQueue, 0)
  const msPct = msTotalCards > 0 ? Math.round((msDoneCards / msTotalCards) * 100) : 0
  const milestonesSummary = !view
    ? 'loading…'
    : (milestoneRows.length > 0
        ? renderDeckSummaryParts([
            { key: 'tracks', text: `${milestoneRows.length} track${milestoneRows.length === 1 ? '' : 's'}` },
            msTotalCards > 0 ? { key: 'done', text: `${msDoneCards}/${msTotalCards} done (${msPct}%)`, color: msDoneCards > 0 ? '#22c55e' : null, bold: msDoneCards > 0 } : null,
            msRunningCards > 0 ? { key: 'running', text: `${msRunningCards} running`, color: '#3b82f6', bold: true } : null,
            msCiQueueCards > 0 ? { key: 'ciq', text: `${msCiQueueCards} CI/Q`, color: '#f59e0b', bold: true } : null
          ])
        : 'no milestones')

  const inFlightRows = buildLaneInFlightRows(view, activeNowCards)
  const inFlightWorkers = new Set(inFlightRows.map(r => r.worker).filter(Boolean)).size
  const longestNowLabel = inFlightRows.length > 0 && inFlightRows[0].nowLabel !== '—' ? inFlightRows[0].nowLabel : ''
  const inflightSummary = !view && inFlightRows.length === 0
    ? 'loading…'
    : (inFlightRows.length > 0
        ? renderDeckSummaryParts([
            { key: 'active', text: `${inFlightRows.length} active`, color: '#3b82f6', bold: true },
            inFlightWorkers > 0 ? { key: 'workers', text: `${inFlightWorkers} worker${inFlightWorkers === 1 ? '' : 's'}`, color: '#3b82f6' } : null,
            longestNowLabel ? { key: 'longest', text: `longest ${longestNowLabel}`, color: 'var(--foreground)' } : null
          ])
        : '0 active')

  const dagNodes = Array.isArray(view?.telemetry?.dagNodes) ? view.telemetry.dagNodes : []
  const dagCardById = buildDagCardMap(view)
  const dagBlocked = dagNodes.filter(n => /block/i.test(resolveDagNodeStatus(n, dagCardById, ''))).length
  const dagSummary = !view
    ? 'loading…'
    : (dagNodes.length
        ? renderDeckSummaryParts([
            { key: 'nodes', text: `${dagNodes.length} node${dagNodes.length === 1 ? '' : 's'}` },
            dagBlocked ? { key: 'blocked', text: `${dagBlocked} blocked`, color: '#ef4444', bold: true } : null
          ])
        : 'no dependency nodes')
  const activeRoleCount = roleTimeline.filter(r => (Number(r?.active_count) || 0) > 0).length
  const activePresetLabel = presets.find(p => p.id === policyState.activePreset)?.label || ''
  const soonCount = workingSoonCards.length || row.ready || 0
  const opsSummary = renderDeckSummaryParts([
    { key: 'running', text: `${activeNowCards.length} running`, color: activeNowCards.length > 0 ? '#3b82f6' : null, bold: activeNowCards.length > 0 },
    { key: 'soon', text: `${soonCount} soon`, color: soonCount > 0 ? '#06b6d4' : null },
    { key: 'roles', text: `${activeRoleCount}/${CANONICAL_DECK_ROLES.length} roles active`, color: activeRoleCount > 0 ? '#22c55e' : null, bold: activeRoleCount > 0 },
    activePresetLabel ? { key: 'preset', text: activePresetLabel } : null
  ])
  // Circuit-breaker tripped cards (strictly from Aurora CP's circuit_breaker.tripped flag)
  const CB_VETTER_STALL_MS = 10 * 60 * 1000
  const parseCbCardTsMs = card => {
    const raw = str(card?.circuit_breaker?.triggered_at ?? card?.updated_at ?? card?.updatedAt ?? card?.up).trim()
    if (!raw) return null
    const hasTz = /([zZ]|[+-]\d{2}:?\d{2})$/.test(raw)
    const normalized = !hasTz && /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(raw)
      ? `${raw.replace(' ', 'T')}Z`
      : raw
    const ms = Date.parse(normalized)
    return Number.isFinite(ms) ? ms : null
  }
  const cbNowMs = Date.now()
  const classifyCbCard = card => {
    const bk = str(card?.blockKind ?? card?.block_kind).trim().toLowerCase()
    if (bk === 'owning_session') {
      const tsMs = parseCbCardTsMs(card)
      if (tsMs !== null) {
        const ageMs = cbNowMs - tsMs
        if (ageMs >= -120000 && ageMs <= CB_VETTER_STALL_MS) {
          return { isTriaging: true, tone: '#f59e0b', ageMinutes: Math.max(0, Math.floor(ageMs / 60000)) }
        }
        if (ageMs > CB_VETTER_STALL_MS) {
          return { isTriaging: false, tone: '#ef4444', ageMinutes: Math.floor(ageMs / 60000) }
        }
      }
    }
    return { isTriaging: false, tone: '#ef4444', ageMinutes: null }
  }
  const viewTelemetryCards = Array.isArray(view?.telemetry?.cards) ? view.telemetry.cards : []
  const cbTrippedCards = viewTelemetryCards
    .filter(c => {
      if (!c || !(c.cbTripped === true || c.cb_tripped === true || c.circuit_breaker?.tripped === true)) return false
      const st = str(c.st ?? c.status).toLowerCase()
      return st !== 'done' && st !== 'archived' && st !== 'cancelled'
    })
    .sort((a, b) => Number(classifyCbCard(a).isTriaging) - Number(classifyCbCard(b).isTriaging))
  const cbRedCards = cbTrippedCards.filter(c => !classifyCbCard(c).isTriaging)
  const cbTriagingCards = cbTrippedCards.filter(c => classifyCbCard(c).isTriaging)
  const viewCbCount = view?.telemetry?.metrics?.cbTrippedCount ?? view?.telemetry?.metrics?.cb_tripped
  const effectiveCbTripped = viewCbCount != null
    ? Math.max(cbTrippedCards.length, Number(viewCbCount) || 0)
    : Math.max(cbTrippedCards.length, row.cbTripped || 0)
  const effectiveRedCbCount = cbRedCards.length + Math.max(0, effectiveCbTripped - cbTrippedCards.length)
  const cbSectionIsAmber = cbTrippedCards.length > 0 && cbRedCards.length === 0
  const cbSectionColor = cbSectionIsAmber ? '#f59e0b' : '#ef4444'

  // Health / Error / Throttle messages
  const laneViewError = str(loopViewErrorByLane?.[laneKey] || '').trim()
  const serverViewStaleError = view?.view_stale ? str(view?.view_stale_error || '').trim() : ''
  const healthAlerts = []
  const hasThrottleAlert = Boolean(effectivePaused || isCiRed || row.isThrottled)
  if (effectivePaused) healthAlerts.push({ tone: '#f59e0b', text: 'Lane paused (max slots = 0)' })
  if (isCiRed) healthAlerts.push({ tone: '#ef4444', text: concAttr.badgeLabel || 'Red main CI guard active' })
  else if (row.isThrottled) healthAlerts.push({ tone: '#f59e0b', text: concAttr.badgeLabel || `Concurrency capped (${row.running}/${effectiveCap ?? '—'})` })
  if (effectiveRedCbCount > 0) healthAlerts.push({ tone: '#ef4444', text: `${effectiveCbTripped} circuit-breaker card${effectiveCbTripped === 1 ? '' : 's'} tripped` })
  else if (cbTriagingCards.length > 0) healthAlerts.push({ tone: '#f59e0b', text: `${cbTriagingCards.length} circuit-breaker card${cbTriagingCards.length === 1 ? '' : 's'} in Auto-Vetter triage` })
  if (laneViewError) healthAlerts.push({ tone: '#f59e0b', text: `View refresh failed (showing cached): ${firstLine(laneViewError).slice(0, 80)}` })
  else if (serverViewStaleError) healthAlerts.push({ tone: '#f59e0b', text: `View stale (server refresh failed): ${firstLine(serverViewStaleError).slice(0, 80)}` })
  if (str(loop?.pass?.last_error).trim()) healthAlerts.push({ tone: '#ef4444', text: `Manager cron error: ${firstLine(loop.pass.last_error).slice(0, 90)}` })
  const noTasksActive = row.running === 0 && row.ready === 0 && (row.scheduled || 0) === 0 && activeNowCards.length === 0 && workingSoonCards.length === 0

  // Lanes are unlimited (no CP cap) by default; a numeric limit is an explicit, secondary operation.
  const isUnlimited = effectiveCap == null && !effectivePaused
  const limitEditorOpen = capDraft !== null
  const parsedCapDraft = parseLaneCapInput(capDraft)
  const applyCapDraft = () => {
    if (parsedCapDraft == null) return
    setCapDraft(null)
    void store.setLaneThrottle?.(laneKey, { mode: 'pin', maxConcurrentRuns: parsedCapDraft, ttlSeconds: pinTtl ? Number(pinTtl) : null })
  }

  return jsxs('div', {
    'data-slot': 'lane-deck-pane',
    'data-lane': laneKey,
    'data-mode': 'detail',
    style: {
      display: 'flex',
      flexDirection: 'column',
      height: '100%',
      overflowY: 'auto',
      borderLeft: `1px solid ${C.border}`,
      background: 'var(--background)'
    },
    children: [
      // ── 1. Sticky Vitals HUD ────────────────────────────────────────────────
      jsxs('div', {
        'data-slot': 'lane-deck-hud',
        style: {
          position: 'sticky',
          top: 0,
          zIndex: 6,
          display: 'flex',
          flexDirection: 'column',
          gap: 8,
          padding: '10px 12px',
          borderBottom: `1px solid ${C.border}`,
          background: 'var(--background)'
        },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, flexWrap: 'wrap' },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 },
                children: [
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'lane-deck-all-lanes',
                    title: 'Switch Right Column to All Lanes Fleet Matrix',
                    onClick: () => store.openLaneDeckPortfolio?.(),
                    style: { height: 21, padding: '0 6px', fontSize: '0.65rem', color: C.muted },
                    children: '← All'
                  }),
                  jsx('strong', { 'data-slot': 'lane-deck-title', style: { fontSize: '0.86rem', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: row.title }),
                  jsx('span', {
                    'data-slot': 'lane-deck-status-badge',
                    style: {
                      padding: '1px 6px',
                      borderRadius: 999,
                      border: `1px solid color-mix(in srgb, ${statusBadge.color} 50%, transparent)`,
                      background: `color-mix(in srgb, ${statusBadge.color} 14%, transparent)`,
                      color: statusBadge.color,
                      fontSize: '0.6rem',
                      fontWeight: 700,
                      letterSpacing: '0.04em'
                    },
                    children: statusBadge.label
                  })
                ]
              }),
              jsxs('div', {
                style: { display: 'inline-flex', alignItems: 'center', gap: 4 },
                children: [
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-slot': 'lane-deck-throttle-btn',
                    'data-action': 'toggle-throttle-drawer',
                    'aria-expanded': throttleOpen ? 'true' : 'false',
                    onClick: () => store.$throttleDrawerOpen.set(!throttleOpen),
                    style: {
                      height: 22,
                      padding: '0 7px',
                      fontSize: '0.67rem',
                      fontWeight: 650,
                      borderColor: throttleOpen || row.isThrottled || isCiRed ? '#f59e0b' : undefined,
                      color: throttleOpen || row.isThrottled || isCiRed ? '#f59e0b' : undefined
                    },
                    children: `⚡ ${effectiveCap != null ? `${row.running}/${effectiveCap}` : 'Cap'}`
                  }),
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'toggle-quick-idea',
                    onClick: () => setQuickIdeaOpen(v => !v),
                    style: { height: 22, padding: '0 7px', fontSize: '0.67rem' },
                    children: '+ Idea'
                  }),
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'lane-deck-refresh',
                    title: 'Refresh lane view',
                    onClick: () => {
                      void store.fetchLoopView?.(laneKey)
                      void store.fetchLoops?.({ silent: true })
                    },
                    style: { height: 22, padding: '0 6px', fontSize: '0.67rem' },
                    children: loopViewLoading ? '…' : '↻'
                  }),
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    title: 'Open full-width Loops detail page',
                    onClick: () => store.openLoopDetail?.(laneKey, 'progress'),
                    style: { height: 22, padding: '0 6px', fontSize: '0.67rem' },
                    children: '⤢'
                  }),
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'close-lane-deck',
                    title: 'Collapse Right Column',
                    onClick: () => store.setLaneDeckOpen?.(false),
                    style: { height: 22, padding: '0 6px', fontSize: '0.67rem' },
                    children: '✕'
                  })
                ]
              })
            ]
          }),

          // Quick +Idea inline input
          quickIdeaOpen
            ? jsxs('div', {
                'data-slot': 'lane-deck-idea-form',
                style: { display: 'flex', alignItems: 'center', gap: 5 },
                children: [
                  jsx('input', {
                    type: 'text',
                    value: quickIdeaText,
                    placeholder: `Add optimization idea for ${row.title}…`,
                    onChange: e => setQuickIdeaText(e.target.value),
                    onKeyDown: e => {
                      if (e.key === 'Escape') setQuickIdeaOpen(false)
                      if (e.key === 'Enter' && quickIdeaText.trim()) {
                        const val = quickIdeaText.trim()
                        setQuickIdeaText('')
                        setQuickIdeaOpen(false)
                        void store.submitLoopIdea?.({ lane: laneKey, repo_path: loop?.repo_path || '', title: val })
                      }
                    },
                    style: { flex: 1, height: 24, padding: '0 8px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'transparent', color: 'var(--foreground)', fontSize: '0.73rem' }
                  }),
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    disabled: !quickIdeaText.trim() || actionBusy === 'idea',
                    onClick: () => {
                      const val = quickIdeaText.trim()
                      if (!val) return
                      setQuickIdeaText('')
                      setQuickIdeaOpen(false)
                      void store.submitLoopIdea?.({ lane: laneKey, repo_path: loop?.repo_path || '', title: val })
                    },
                    style: { ...ACCENT, height: 24, padding: '0 8px', fontSize: '0.68rem' },
                    children: 'Add'
                  })
                ]
              })
            : null,

          // 4 At-a-Glance Vitals KPI Cells
          jsxs('div', {
            'data-slot': 'lane-deck-kpis',
            style: { display: 'grid', gridTemplateColumns: 'repeat(4, minmax(0, 1fr))', gap: 6 },
            children: [
              jsxs('div', {
                'data-slot': 'lane-kpi-running',
                onClick: () => store.$throttleDrawerOpen.set(!throttleOpen),
                style: { padding: '6px 7px', borderRadius: 7, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2.5%, transparent)', cursor: 'pointer' },
                children: [
                  jsx('div', { style: { fontSize: '0.57rem', color: C.muted, textTransform: 'uppercase', letterSpacing: '0.05em' }, children: 'Running' }),
                  jsx('div', { style: { fontSize: '0.82rem', fontWeight: 700, color: row.running > 0 ? '#22c55e' : 'var(--foreground)', fontVariantNumeric: 'tabular-nums' }, children: `${row.running}/${effectiveCap ?? '∞'}` }),
                  jsx('div', { style: { fontSize: '0.6rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: noTasksActive ? '0 scheduled' : ((row.scheduled || 0) > 0 ? `${row.ready} ready · ${row.scheduled} sched` : `${row.ready} ready`) })
                ]
              }),
              jsxs('div', {
                'data-slot': 'lane-kpi-waiting',
                style: {
                  padding: '6px 7px',
                  borderRadius: 7,
                  border: `1px solid ${waitingTotal > 0 ? 'color-mix(in srgb, #ef4444 45%, var(--border))' : C.border}`,
                  background: waitingTotal > 0 ? 'color-mix(in srgb, #ef4444 8%, transparent)' : 'color-mix(in srgb, var(--foreground) 2.5%, transparent)'
                },
                children: [
                  jsx('div', { style: { fontSize: '0.57rem', color: C.muted, textTransform: 'uppercase', letterSpacing: '0.05em' }, children: 'Needs You' }),
                  jsx('div', { style: { fontSize: '0.82rem', fontWeight: 700, color: waitingTotal > 0 ? '#ef4444' : '#22c55e', fontVariantNumeric: 'tabular-nums' }, children: String(waitingTotal) }),
                  jsx('div', { style: { fontSize: '0.6rem', color: C.muted, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }, children: waitingTotal > 0 ? (rawPendingIdeas.length > 0 ? `blocked · ${rawPendingIdeas.length} ideas` : 'blocked') : (rawPendingIdeas.length > 0 ? `${rawPendingIdeas.length} ideas` : 'all clear') })
                ]
              }),
              jsxs('div', {
                'data-slot': 'lane-kpi-burn',
                style: { padding: '6px 7px', borderRadius: 7, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2.5%, transparent)' },
                children: [
                  jsx('div', { style: { fontSize: '0.57rem', color: C.muted, textTransform: 'uppercase', letterSpacing: '0.05em' }, children: 'Tok / Min' }),
                  jsx('div', { style: { fontSize: '0.82rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: fmtLaneTokensPerMin(liveTpm) }),
                  jsx('div', { style: { fontSize: '0.6rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: settledPct > 0 ? `${settledPct}% done` : 'live rate' })
                ]
              }),
              jsxs('div', {
                'data-slot': 'lane-kpi-ci',
                style: {
                  padding: '6px 7px',
                  borderRadius: 7,
                  border: `1px solid ${isCiRed ? 'color-mix(in srgb, #ef4444 45%, var(--border))' : C.border}`,
                  background: isCiRed ? 'color-mix(in srgb, #ef4444 8%, transparent)' : 'color-mix(in srgb, var(--foreground) 2.5%, transparent)'
                },
                children: [
                  jsx('div', { style: { fontSize: '0.57rem', color: C.muted, textTransform: 'uppercase', letterSpacing: '0.05em' }, children: 'Git CI' }),
                  jsx('div', { style: { fontSize: '0.78rem', fontWeight: 700, color: isCiRed ? '#ef4444' : '#22c55e' }, children: isCiRed ? 'MAIN RED' : 'GREEN' }),
                  jsx('div', { style: { fontSize: '0.6rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${inCiMq} CI/MQ` })
                ]
              })
            ]
          }),

          // Health / Error / Throttle Strip
          healthAlerts.length > 0
            ? jsxs('div', {
                'data-slot': 'lane-deck-health-strip',
                style: {
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 6,
                  padding: '5px 8px',
                  borderRadius: 6,
                  border: `1px solid color-mix(in srgb, ${healthAlerts[0].tone} 45%, transparent)`,
                  background: `color-mix(in srgb, ${healthAlerts[0].tone} 11%, transparent)`,
                  fontSize: '0.68rem'
                },
                children: [
                  jsx('span', {
                    style: { color: healthAlerts[0].tone, fontWeight: 600, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
                    children: `⚠ ${healthAlerts.map(a => a.text).join(' · ')}`
                  }),
                  hasThrottleAlert
                    ? jsx('button', {
                        type: 'button',
                        className: BTN,
                        'data-action': 'lane-health-adjust',
                        onClick: () => store.$throttleDrawerOpen.set(!throttleOpen),
                        style: { height: 19, padding: '0 6px', fontSize: '0.62rem', flexShrink: 0 },
                        children: throttleOpen ? 'Hide' : 'Adjust'
                      })
                    : null
                ]
              })
            : jsx('div', {
                'data-slot': 'lane-deck-health-strip',
                style: { fontSize: '0.65rem', color: C.muted, display: 'flex', alignItems: 'center', justifyContent: 'space-between' },
                children: [
                  jsx('span', { children: noTasksActive ? 'No tasks currently running or scheduled' : '✓ Healthy · No errors or throttles active' }, 'ok'),
                  totalCards > 0 ? jsx('span', { style: { fontVariantNumeric: 'tabular-nums' }, children: `${settled}/${totalCards} cards settled` }, 'settled') : null
                ]
              })
        ]
      }),

      // ── 2. Interactive Throttle & Concurrency Governor Drawer ───────────────
      throttleOpen
        ? jsxs('div', {
            'data-slot': 'lane-deck-throttle-drawer',
            style: {
              display: 'flex',
              flexDirection: 'column',
              gap: 8,
              margin: '10px 12px 0',
              padding: 10,
              borderRadius: 9,
              border: '1px solid color-mix(in srgb, #f59e0b 45%, var(--border))',
              background: 'color-mix(in srgb, #f59e0b 6%, transparent)'
            },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                children: [
                  jsx('strong', { style: { fontSize: '0.76rem' }, children: '⚡ Concurrency' }),
                  jsx('span', { style: { fontSize: '0.64rem', color: C.muted }, children: effectiveCap != null ? (concAttr.badgeLabel || `Limit ${effectiveCap}`) : 'Unlimited' })
                ]
              }),
              concAttr.tooltip
                ? jsx('div', { style: { fontSize: '0.66rem', color: C.muted, lineHeight: 1.35 }, children: concAttr.tooltip })
                : null,
              jsxs('div', {
                'data-slot': 'lane-throttle-state',
                style: { display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap', fontSize: '0.67rem' },
                children: [
                  jsx('span', {
                    style: { fontWeight: 600, marginRight: 'auto', fontVariantNumeric: 'tabular-nums' },
                    children: effectivePaused ? 'Paused · no new runs' : (isUnlimited ? 'Unlimited concurrency' : `Limited to ${effectiveCap} concurrent`)
                  }),
                  !isUnlimited && !effectivePaused
                    ? jsx('button', {
                        type: 'button',
                        className: BTN,
                        'data-action': 'throttle-mode-auto',
                        disabled: Boolean(actionBusy),
                        onClick: () => {
                          setCapDraft(null)
                          void store.setLaneThrottle?.(laneKey, { mode: 'auto' })
                        },
                        style: { height: 22, padding: '0 8px', fontSize: '0.67rem' },
                        children: 'Remove limit'
                      })
                    : null,
                  !limitEditorOpen && !effectivePaused
                    ? jsx('button', {
                        type: 'button',
                        className: BTN,
                        'data-action': 'throttle-limit-open',
                        disabled: Boolean(actionBusy),
                        onClick: () => setCapDraft(effectiveCap != null ? String(effectiveCap) : ''),
                        style: { height: 22, padding: '0 8px', fontSize: '0.67rem', color: C.muted },
                        children: isUnlimited ? 'Limit lane…' : 'Change limit…'
                      })
                    : null,
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'throttle-mode-pause',
                    disabled: Boolean(actionBusy),
                    onClick: () => void store.setLaneThrottle?.(
                      laneKey,
                      effectivePaused ? { mode: 'resume', paused: false } : { mode: 'pause', paused: true }
                    ),
                    style: { height: 22, padding: '0 8px', fontSize: '0.67rem', color: '#f59e0b' },
                    children: effectivePaused ? '▶ Resume' : '⏸ Pause'
                  }),
                  isCiRed && !isUnlimited
                    ? jsx('button', {
                        type: 'button',
                        className: BTN,
                        'data-action': 'throttle-override-ci',
                        disabled: Boolean(actionBusy),
                        onClick: () => void store.setLaneThrottle?.(laneKey, { mode: 'override_ci', restoreCap: concAttr.restoreCap || 12, ttlSeconds: 7200 }),
                        style: { height: 22, padding: '0 8px', fontSize: '0.67rem', color: '#ef4444', borderColor: '#ef4444' },
                        children: `Override CI Guard → Restore ${concAttr.restoreCap || 12}`
                      })
                    : null
                ]
              }),
              limitEditorOpen
                ? jsxs('form', {
                    'data-slot': 'lane-throttle-limit-editor',
                    onSubmit: e => { e?.preventDefault?.(); applyCapDraft() },
                    style: { display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap', fontSize: '0.67rem' },
                    children: [
                      jsx('label', { htmlFor: `lane-cap-${laneKey}`, children: 'Max concurrent runs' }),
                      jsx('input', {
                        id: `lane-cap-${laneKey}`,
                        type: 'number',
                        inputMode: 'numeric',
                        'data-slot': 'lane-throttle-cap-input',
                        min: 1,
                        step: 1,
                        autoFocus: true,
                        placeholder: 'e.g. 8',
                        value: capDraft,
                        onChange: e => setCapDraft(str(e?.target?.value)),
                        onKeyDown: e => { if (e?.key === 'Escape') setCapDraft(null) },
                        style: { width: 64, height: 22, padding: '0 6px', borderRadius: 5, border: `1px solid ${C.border}`, background: 'transparent', color: 'var(--foreground)', fontSize: '0.7rem', fontVariantNumeric: 'tabular-nums' }
                      }),
                      jsx('span', { style: { color: C.muted, fontSize: '0.62rem' }, children: 'for' }),
                      ...[['7200', '2h'], ['21600', '6h'], ['86400', '24h'], ['', 'Always']].map(([sec, lbl]) =>
                        jsx('button', {
                          type: 'button',
                          onClick: () => setPinTtl(sec),
                          style: {
                            padding: '1px 5px',
                            borderRadius: 4,
                            border: `1px solid ${pinTtl === sec ? 'var(--accent)' : C.border}`,
                            background: pinTtl === sec ? 'color-mix(in srgb, var(--accent) 16%, transparent)' : 'transparent',
                            color: pinTtl === sec ? 'var(--foreground)' : C.muted,
                            fontSize: '0.61rem',
                            cursor: 'pointer'
                          },
                          children: lbl
                        }, sec || 'always')
                      ),
                      jsx('button', {
                        type: 'submit',
                        className: BTN,
                        'data-action': 'throttle-mode-pin',
                        disabled: Boolean(actionBusy) || parsedCapDraft == null,
                        style: { height: 22, padding: '0 8px', fontSize: '0.67rem', ...ACCENT },
                        children: 'Apply limit'
                      }),
                      jsx('button', {
                        type: 'button',
                        className: BTN,
                        'data-action': 'throttle-limit-cancel',
                        onClick: () => setCapDraft(null),
                        style: { height: 22, padding: '0 8px', fontSize: '0.67rem' },
                        children: 'Cancel'
                      })
                    ]
                  })
                : null
            ]
          })
        : null,

      // ── Body Container ──────────────────────────────────────────────────────
      jsxs('div', {
        style: { display: 'flex', flexDirection: 'column', gap: 10, padding: '10px 12px 18px' },
        children: [
          // ── 2b. Red Main CI Incident Spotlight (Broken duration, Fixer, Progress) ──
          mainIncident
            ? (() => {
                const brokenDur = fmtDurationCompact(mainIncident.broken_since)
                const fixer = mainIncident.primary_fixer || null
                const fixState = str(mainIncident.fix_state || (fixer ? 'fixing' : 'unassigned')).toLowerCase()
                const fixStateMeta = fixState === 'fixing'
                  ? { label: 'FIXING', color: '#3b82f6' }
                  : fixState === 'waiting'
                    ? { label: 'WAITING CI', color: '#06b6d4' }
                    : fixState === 'queued'
                      ? { label: 'QUEUED', color: '#f59e0b' }
                      : fixState === 'blocked'
                        ? { label: 'BLOCKED', color: '#ef4444' }
                        : { label: 'NO FIXER', color: '#ef4444' }
                const runDur = fixer?.started_at ? fmtDurationCompact(fixer.started_at) : null
                const capSummary = mainIncident.cap != null && mainIncident.restore_cap != null
                  ? `Cap ${mainIncident.cap}→${mainIncident.restore_cap}`
                  : (mainIncident.cap != null ? `Cap ${mainIncident.cap}` : null)
                const causeParts = [
                  mainIncident.trigger_reason ? str(mainIncident.trigger_reason) : '',
                  mainIncident.sha ? `HEAD ${str(mainIncident.sha).slice(0, 8)}` : ''
                ].filter(Boolean)
                const extraFixers = Array.isArray(mainIncident.fixers) ? mainIncident.fixers.slice(1) : []
                return jsxs('div', {
                  'data-slot': 'lane-deck-ci-incident',
                  'data-fix-state': fixState,
                  style: {
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 7,
                    padding: 10,
                    borderRadius: 9,
                    border: '1px solid color-mix(in srgb, #ef4444 55%, var(--border))',
                    background: 'color-mix(in srgb, #ef4444 8%, transparent)'
                  },
                  children: [
                    jsxs('div', {
                      style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, flexWrap: 'wrap' },
                      children: [
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 },
                          children: [
                            jsx('span', { style: { width: 7, height: 7, borderRadius: 999, background: '#ef4444', flexShrink: 0 } }),
                            jsx('strong', { style: { fontSize: '0.76rem', color: '#ef4444' }, children: 'Main CI Broken' }),
                            brokenDur
                              ? jsx('span', {
                                  'data-slot': 'lane-ci-incident-duration',
                                  title: mainIncident.broken_since ? `Broken since ${str(mainIncident.broken_since)}` : undefined,
                                  style: {
                                    padding: '1px 6px',
                                    borderRadius: 999,
                                    background: 'color-mix(in srgb, #ef4444 18%, transparent)',
                                    color: '#ef4444',
                                    fontSize: '0.61rem',
                                    fontWeight: 700,
                                    fontVariantNumeric: 'tabular-nums'
                                  },
                                  children: `for ${brokenDur}`
                                })
                              : null
                          ]
                        }),
                        capSummary
                          ? jsx('span', {
                              style: { fontSize: '0.62rem', color: C.muted, fontWeight: 600, fontVariantNumeric: 'tabular-nums' },
                              children: capSummary
                            })
                          : null
                      ]
                    }),
                    causeParts.length > 0
                      ? jsx('div', {
                          'data-slot': 'lane-ci-incident-cause',
                          style: { fontSize: '0.66rem', color: C.muted, lineHeight: 1.35, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
                          title: causeParts.join(' · '),
                          children: causeParts.join(' · ')
                        })
                      : null,
                    fixer
                      ? jsxs('div', {
                          'data-slot': 'lane-ci-incident-fixer',
                          'data-card-id': str(fixer.card_id),
                          style: {
                            display: 'flex',
                            flexDirection: 'column',
                            gap: 5,
                            padding: '7px 8px',
                            borderRadius: 7,
                            border: `1px solid color-mix(in srgb, ${fixStateMeta.color} 40%, var(--border))`,
                            background: 'var(--background)'
                          },
                          children: [
                            jsxs('div', {
                              style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                              children: [
                                jsxs('div', {
                                  style: { display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap', minWidth: 0 },
                                  children: [
                                    jsx('span', {
                                      'data-slot': 'lane-ci-incident-fix-state',
                                      style: {
                                        padding: '0 5px',
                                        borderRadius: 4,
                                        background: `color-mix(in srgb, ${fixStateMeta.color} 16%, transparent)`,
                                        color: fixStateMeta.color,
                                        fontSize: '0.58rem',
                                        fontWeight: 700,
                                        letterSpacing: '0.03em'
                                      },
                                      children: fixStateMeta.label
                                    }),
                                    fixer.worker
                                      ? jsx('strong', {
                                          'data-slot': 'lane-ci-incident-worker',
                                          style: { fontSize: '0.7rem', color: 'var(--foreground)' },
                                          children: str(fixer.worker)
                                        })
                                      : jsx('span', {
                                          style: { fontSize: '0.67rem', color: C.muted },
                                          children: fixState === 'waiting' ? 'Waiting on CI' : (fixState === 'queued' ? 'Waiting for worker' : 'Unassigned')
                                        }),
                                    fixer.runs > 0
                                      ? jsx('span', {
                                          style: { fontSize: '0.63rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                                          children: `Run #${fixer.runs}`
                                        })
                                      : null,
                                    runDur && fixState === 'fixing'
                                      ? jsx('span', {
                                          style: { fontSize: '0.63rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                                          children: `· ${runDur}`
                                        })
                                      : null,
                                    fixer.consecutive_failures > 0
                                      ? jsx('span', {
                                          style: { fontSize: '0.61rem', color: '#ef4444', fontWeight: 650, fontVariantNumeric: 'tabular-nums' },
                                          children: `${fixer.consecutive_failures} fail${fixer.consecutive_failures === 1 ? '' : 's'}`
                                        })
                                      : null,
                                    fixer.lease_health && fixer.lease_health !== 'ok'
                                      ? jsx('span', {
                                          style: { fontSize: '0.61rem', color: '#f59e0b', fontWeight: 650 },
                                          children: `lease ${str(fixer.lease_health)}`
                                        })
                                      : null
                                  ]
                                }),
                                fixer.card_id
                                  ? jsx('button', {
                                      type: 'button',
                                      className: BTN,
                                      'data-action': 'open-ci-fixer-session',
                                      onClick: () => void store.openCardWorkingSession?.({ cardId: str(fixer.card_id), workerSessionId: str(fixer.working_session_id || '') }),
                                      style: { height: 20, padding: '0 6px', fontSize: '0.62rem', flexShrink: 0 },
                                      children: 'Session ↗'
                                    })
                                  : null
                              ]
                            }),
                            jsx('div', {
                              'data-slot': 'lane-ci-incident-title',
                              style: { fontSize: '0.71rem', fontWeight: 600, color: 'var(--foreground)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
                              title: str(fixer.title || fixer.card_id),
                              children: str(fixer.title || fixer.card_id)
                            }),
                            (fixer.progress || fixer.wip_branch || fixer.pr?.number != null)
                              ? jsxs('div', {
                                  'data-slot': 'lane-ci-incident-progress',
                                  style: { display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', fontSize: '0.65rem', color: C.muted, lineHeight: 1.35 },
                                  children: [
                                    fixer.pr?.number != null
                                      ? jsx('span', {
                                          style: { padding: '0 5px', borderRadius: 4, border: `1px solid ${C.border}`, color: 'var(--foreground)', fontSize: '0.6rem', fontWeight: 600 },
                                          children: `PR #${fixer.pr.number}`
                                        })
                                      : (fixer.wip_branch
                                          ? jsx('span', {
                                              style: { padding: '0 5px', borderRadius: 4, border: `1px solid ${C.border}`, fontFamily: 'ui-monospace, SFMono-Regular, monospace', fontSize: '0.59rem' },
                                              children: str(fixer.wip_branch)
                                            })
                                          : null),
                                    fixer.progress
                                      ? jsx('span', {
                                          style: { minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: 1 },
                                          title: str(fixer.progress),
                                          children: str(fixer.progress)
                                        })
                                      : null
                                  ]
                                })
                              : null
                          ]
                        })
                      : jsxs('div', {
                          'data-slot': 'lane-ci-incident-fixer',
                          style: {
                            display: 'flex',
                            alignItems: 'center',
                            gap: 6,
                            padding: '6px 8px',
                            borderRadius: 7,
                            border: '1px solid color-mix(in srgb, #ef4444 40%, var(--border))',
                            background: 'var(--background)',
                            fontSize: '0.68rem'
                          },
                          children: [
                            jsx('span', {
                              'data-slot': 'lane-ci-incident-fix-state',
                              style: { padding: '0 5px', borderRadius: 4, background: 'color-mix(in srgb, #ef4444 16%, transparent)', color: '#ef4444', fontSize: '0.58rem', fontWeight: 700 },
                              children: 'NO FIXER'
                            }),
                            jsx('span', { style: { color: C.muted }, children: 'No active fix-main card assigned in this lane.' })
                          ]
                        }),
                    extraFixers.length > 0
                      ? jsx('div', {
                          'data-slot': 'lane-ci-incident-extra',
                          style: { fontSize: '0.63rem', color: C.muted },
                          title: extraFixers.map(f => `${f.status}: ${f.title}`).join('\n'),
                          children: `+${extraFixers.length} more fix card${extraFixers.length === 1 ? '' : 's'} (${extraFixers.map(f => f.status).join(', ')})`
                        })
                      : null
                  ]
                })
              })()
            : null,

          // ── 3. Meta-Operations (Accelerate Graph & Retro): collapsible, collapsed by default ──
          jsx(LaneDeckSection, {
            id: 'meta',
            title: 'Meta-Ops',
            summary: metaSummary,
            open: deckSections.meta,
            onToggle: toggleSection('meta'),
            children: [
              // Accelerate Graph Numerical Summary + Session Log card
              jsxs('div', {
                'data-slot': 'meta-op-card-accelerate',
                'data-running': isAccelRunning ? 'true' : 'false',
                style: {
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 6,
                  padding: '8px 9px',
                  borderRadius: 7,
                  border: `1px solid ${isAccelRunning ? 'color-mix(in srgb, #3b82f6 50%, var(--border))' : C.border}`,
                  background: isAccelRunning ? 'color-mix(in srgb, #3b82f6 8%, transparent)' : 'transparent'
                },
                children: [
                  jsxs('div', {
                    style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                    children: [
                      jsxs('div', {
                        style: { display: 'flex', alignItems: 'center', gap: 6 },
                        children: [
                          jsx('span', { style: { width: 6, height: 6, borderRadius: 999, background: isAccelRunning ? '#3b82f6' : '#64748b' } }),
                          jsx('strong', { style: { fontSize: '0.73rem' }, children: 'Accelerate Graph' }),
                          jsx('span', {
                            style: { padding: '0 5px', borderRadius: 4, fontSize: '0.58rem', fontWeight: 700, color: isAccelRunning ? '#3b82f6' : C.muted, background: isAccelRunning ? 'color-mix(in srgb, #3b82f6 16%, transparent)' : 'color-mix(in srgb, var(--foreground) 6%, transparent)' },
                            children: isAccelRunning ? 'RUNNING' : (accelTl?.last_run_at ? fmtRelShort(accelTl.last_run_at) : 'IDLE')
                          })
                        ]
                      }),
                      jsxs('div', {
                        style: { display: 'inline-flex', alignItems: 'center', gap: 4 },
                        children: [
                          jsx('button', {
                            type: 'button',
                            className: BTN,
                            'data-action': 'trigger-meta-accelerate',
                            disabled: Boolean(actionBusy),
                            onClick: () => void store.triggerLaneRole?.(laneKey, 'accelerate'),
                            style: { height: 20, padding: '0 6px', fontSize: '0.63rem' },
                            children: '▶ Run'
                          }),
                          jsx('button', {
                            type: 'button',
                            className: BTN,
                            'data-action': 'open-meta-accelerate-logs',
                            onClick: () => void store.openRoleSessionLogs?.(laneKey, 'accelerate', { label: 'Accelerate Graph' }),
                            style: { height: 20, padding: '0 6px', fontSize: '0.63rem', color: 'var(--accent)' },
                            children: '📜 Session Log'
                          })
                        ]
                      })
                    ]
                  }),
                  jsxs('div', {
                    'data-slot': 'meta-op-accelerate-metrics',
                    style: { display: 'grid', gridTemplateColumns: 'repeat(4, minmax(0, 1fr))', gap: 5 },
                    children: [
                      jsxs('div', {
                        style: { padding: '4px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)' },
                        children: [
                          jsx('div', { style: { fontSize: '0.55rem', color: C.muted }, children: 'Gates Boosted' }),
                          jsx('div', { style: { fontSize: '0.73rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: String(accelLastNum?.gates_boosted ?? accelLastNum?.priority_boosts ?? guardianSummary.suggestions.filter(s => s.kind === 'root_blocker').length) })
                        ]
                      }),
                      jsxs('div', {
                        style: { padding: '4px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)' },
                        children: [
                          jsx('div', { style: { fontSize: '0.55rem', color: C.muted }, children: 'Drag Signals' }),
                          jsx('div', { style: { fontSize: '0.73rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: String(accelLastNum?.edges_cut ?? guardianSummary.anomalyCount) })
                        ]
                      }),
                      jsxs('div', {
                        style: { padding: '4px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)' },
                        children: [
                          jsx('div', { style: { fontSize: '0.55rem', color: C.muted }, children: 'CI / MQ' }),
                          jsx('div', { style: { fontSize: '0.73rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: str(accelLastNum?.ci_pr_drag ?? `${inCiMq} open`) })
                        ]
                      }),
                      jsxs('div', {
                        style: { padding: '4px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)' },
                        children: [
                          jsx('div', { style: { fontSize: '0.55rem', color: C.muted }, children: 'ETA / Gain' }),
                          jsx('div', { style: { fontSize: '0.73rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: str(accelLastNum?.eta_impact ?? (loop?.rolling_eta_days != null ? `${Number(loop.rolling_eta_days).toFixed(1)}d` : '—')) })
                        ]
                      })
                    ]
                  })
                ]
              }),
              // Retro & Simplification Numerical Summary + Session Log card
              jsxs('div', {
                'data-slot': 'meta-op-card-retro',
                'data-running': isRetroRunning ? 'true' : 'false',
                style: {
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 6,
                  padding: '8px 9px',
                  borderRadius: 7,
                  border: `1px solid ${isRetroRunning ? 'color-mix(in srgb, #ec4899 50%, var(--border))' : C.border}`,
                  background: isRetroRunning ? 'color-mix(in srgb, #ec4899 8%, transparent)' : 'transparent'
                },
                children: [
                  jsxs('div', {
                    style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                    children: [
                      jsxs('div', {
                        style: { display: 'flex', alignItems: 'center', gap: 6 },
                        children: [
                          jsx('span', { style: { width: 6, height: 6, borderRadius: 999, background: isRetroRunning ? '#ec4899' : '#64748b' } }),
                          jsx('strong', { style: { fontSize: '0.73rem' }, children: 'Retro & Simplify' }),
                          jsx('span', {
                            style: { padding: '0 5px', borderRadius: 4, fontSize: '0.58rem', fontWeight: 700, color: isRetroRunning ? '#ec4899' : C.muted, background: isRetroRunning ? 'color-mix(in srgb, #ec4899 16%, transparent)' : 'color-mix(in srgb, var(--foreground) 6%, transparent)' },
                            children: isRetroRunning ? 'RUNNING' : `${guardianSummary.retroCommits}/${guardianSummary.retroCommitThreshold} commits`
                          })
                        ]
                      }),
                      jsxs('div', {
                        style: { display: 'inline-flex', alignItems: 'center', gap: 4 },
                        children: [
                          jsx('button', {
                            type: 'button',
                            className: BTN,
                            'data-action': 'trigger-meta-retro',
                            disabled: Boolean(actionBusy),
                            onClick: () => void store.triggerLaneRole?.(laneKey, 'retro_probes'),
                            style: { height: 20, padding: '0 6px', fontSize: '0.63rem' },
                            children: '▶ Run'
                          }),
                          jsx('button', {
                            type: 'button',
                            className: BTN,
                            'data-action': 'open-meta-retro-logs',
                            onClick: () => void store.openRoleSessionLogs?.(laneKey, 'retro_probes', { label: 'Retro & Probes' }),
                            style: { height: 20, padding: '0 6px', fontSize: '0.63rem', color: 'var(--accent)' },
                            children: '📜 Session Log'
                          })
                        ]
                      })
                    ]
                  }),
                  jsxs('div', {
                    'data-slot': 'meta-op-retro-metrics',
                    style: { display: 'grid', gridTemplateColumns: 'repeat(4, minmax(0, 1fr))', gap: 5 },
                    children: [
                      jsxs('div', {
                        style: { padding: '4px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)' },
                        children: [
                          jsx('div', { style: { fontSize: '0.55rem', color: C.muted }, children: 'Net LOC' }),
                          jsx('div', {
                            style: { fontSize: '0.73rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums', color: Number(retroLastNum?.net_loc_delta) < 0 ? '#22c55e' : 'var(--foreground)' },
                            children: retroLastNum?.net_loc_delta != null
                              ? `${Number(retroLastNum.net_loc_delta) > 0 ? '+' : ''}${retroLastNum.net_loc_delta}`
                              : '—'
                          })
                        ]
                      }),
                      jsxs('div', {
                        style: { padding: '4px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)' },
                        children: [
                          jsx('div', { style: { fontSize: '0.55rem', color: C.muted }, children: 'Files Audited' }),
                          jsx('div', { style: { fontSize: '0.73rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: str(retroLastNum?.files_audited ?? '—') })
                        ]
                      }),
                      jsxs('div', {
                        style: { padding: '4px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)' },
                        children: [
                          jsx('div', { style: { fontSize: '0.55rem', color: C.muted }, children: 'Notes Budget' }),
                          jsx('div', { style: { fontSize: '0.73rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: retroLastNum?.notes_tokens_after != null ? `${retroLastNum.notes_tokens_after}/${retroLastNum.notes_token_budget || 4000}` : '≤4k tok' })
                        ]
                      }),
                      jsxs('div', {
                        style: { padding: '4px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)' },
                        children: [
                          jsx('div', { style: { fontSize: '0.55rem', color: C.muted }, children: 'Friction 24h' }),
                          jsx('div', { style: { fontSize: '0.73rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: retroLastNum?.traps_graduated != null ? `${retroLastNum.traps_graduated} traps` : `${guardianSummary.retroFriction}/${guardianSummary.retroFrictionThreshold}` })
                        ]
                      })
                    ]
                  })
                ]
              })
            ]
          }),

          // ── 3b. Circuit-Breaker Tripped Cards (amber while fresh in Auto-Vetter triage, red if stalled >10m or human) ─
          cbTrippedCards.length > 0
            ? jsxs('div', {
                'data-slot': 'lane-deck-cb-tripped',
                'data-severity': cbSectionIsAmber ? 'amber' : 'red',
                style: {
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 7,
                  padding: 10,
                  borderRadius: 9,
                  border: `1px solid color-mix(in srgb, ${cbSectionColor} 45%, var(--border))`,
                  background: `color-mix(in srgb, ${cbSectionColor} 6%, transparent)`
                },
                children: [
                  jsxs('div', {
                    style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                    children: [
                      jsx('strong', {
                        style: { fontSize: '0.76rem', color: cbSectionColor },
                        children: cbSectionIsAmber
                          ? `Auto-Vetter Triaging (${cbTrippedCards.length})`
                          : `Circuit-Breaker Tripped (${cbTrippedCards.length})`
                      }),
                      cbTrippedCards.length > 6
                        ? jsx('span', { style: { fontSize: '0.62rem', color: C.muted }, children: `showing 6 of ${cbTrippedCards.length}` })
                        : null
                    ]
                  }),
                  ...cbTrippedCards.slice(0, 6).map(card => {
                    const cid = str(card.id || card.card_id)
                    const blockKind = str(card.blockKind ?? card.block_kind).trim()
                    const st = str(card.st ?? card.status).trim()
                    const sev = classifyCbCard(card)
                    const ownerLabel = blockKind === 'human'
                      ? 'Waiting on You'
                      : blockKind === 'owning_session'
                        ? (sev.isTriaging
                            ? (sev.ageMinutes >= 1 ? `Auto-Vetter Triaging · ${sev.ageMinutes}m` : 'Auto-Vetter Triaging')
                            : (sev.ageMinutes != null ? `Vetter / Owning Session (stalled ${sev.ageMinutes}m)` : 'Vetter / Owning Session'))
                        : (blockKind || st || 'blocked')
                    const cbReason = str(card.circuit_breaker?.reason ?? card.blockReason ?? card.block_reason).trim()
                    const waitKind = str(card.wait?.kind || '').trim()
                    const waitTarget = str(card.wait?.target || '').trim()
                    const waitLabel = waitKind ? `wait: ${waitTarget ? `${waitKind} ${waitTarget}` : waitKind}` : ''
                    const rc = card.rc ?? card.run_count
                    const mr = card.mr ?? card.max_runs
                    const cc = card.cc ?? card.comment_count
                    const mc = card.mc ?? card.max_comments
                    const metaParts = [
                      cbReason,
                      waitLabel,
                      rc != null && mr != null ? `${rc}/${mr} runs` : '',
                      cc != null && mc != null ? `${cc}/${mc} comments` : ''
                    ].filter(Boolean)
                    return jsxs('div', {
                      'data-slot': 'lane-cb-tripped-card',
                      'data-card-id': cid,
                      'data-severity': sev.isTriaging ? 'amber' : 'red',
                      style: {
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 5,
                        padding: '8px 9px',
                        borderRadius: 7,
                        border: `1px solid ${C.border}`,
                        background: 'var(--background)'
                      },
                      children: [
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 6 },
                          children: [
                            jsx('strong', { style: { fontSize: '0.74rem', lineHeight: 1.3 }, children: str(card.title || cid) }),
                            jsx('span', {
                              style: {
                                padding: '1px 5px',
                                borderRadius: 4,
                                background: `color-mix(in srgb, ${sev.tone} 14%, transparent)`,
                                color: sev.tone,
                                fontSize: '0.6rem',
                                fontWeight: 700,
                                flexShrink: 0
                              },
                              children: ownerLabel
                            })
                          ]
                        }),
                        metaParts.length > 0
                          ? jsx('div', {
                              style: { fontSize: '0.67rem', color: C.muted, lineHeight: 1.35, fontVariantNumeric: 'tabular-nums' },
                              children: metaParts.join(' · ')
                            })
                          : null,
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap', marginTop: 2 },
                          children: [
                            jsx('button', {
                              type: 'button',
                              className: BTN,
                              'data-action': 'lane-cb-open-session',
                              onClick: () => void store.openCardWorkingSession?.({
                                cardId: cid,
                                workerSessionId: str(card.worker_session_id || card.working_session_id || '')
                              }),
                              style: { height: 22, padding: '0 7px', fontSize: '0.65rem' },
                              children: '← Open in Chat'
                            }),
                            jsx('button', {
                              type: 'button',
                              className: BTN,
                              'data-action': 'lane-cb-discuss',
                              onClick: () => void store.discussInLaneChat?.({
                                card_id: cid,
                                title: str(card.title || cid),
                                lane: laneKey,
                                block_kind: blockKind
                              }),
                              style: { height: 22, padding: '0 7px', fontSize: '0.65rem' },
                              children: 'Discuss in Lane Chat'
                            })
                          ]
                        })
                      ]
                    }, cid)
                  })
                ]
              })
            : null,

          // ── 4. Pinned Waiting on You (Blocking Cards Only) ────────────────────
          waitingTotal === 0
            ? jsxs('div', {
                'data-slot': 'lane-deck-waiting',
                'data-empty': 'true',
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, padding: '7px 10px', borderRadius: 8, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, #22c55e 6%, transparent)', fontSize: '0.72rem' },
                children: [
                  jsx('span', { style: { color: '#22c55e', fontWeight: 600 }, children: `✓ 0 blocked cards waiting on you in ${row.title}` }),
                  allLanesAskCount > 0
                    ? jsx('button', { type: 'button', className: BTN, onClick: () => store.$laneDeckWaitingScope.set(waitingScope === 'all' ? 'lane' : 'all'), style: { height: 20, padding: '0 7px', fontSize: '0.63rem', color: '#ef4444' }, children: `All Lanes (${allLanesAskCount})` })
                    : null
                ]
              })
            : jsxs('div', {
                'data-slot': 'lane-deck-waiting',
                'data-stale': asksStale ? 'true' : undefined,
                style: {
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 7,
                  padding: 10,
                  borderRadius: 9,
                  border: `1px solid color-mix(in srgb, ${asksStale ? '#f59e0b' : '#ef4444'} 45%, var(--border))`,
                  background: `color-mix(in srgb, ${asksStale ? '#f59e0b' : '#ef4444'} 5%, transparent)`
                },
                children: [
                  jsxs('div', {
                    style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                    children: [
                      jsxs('div', {
                        style: { display: 'flex', alignItems: 'center', gap: 6 },
                        children: [
                          jsx('strong', {
                            style: { fontSize: '0.76rem', color: asksStale ? '#f59e0b' : '#ef4444' },
                            children: asksStale ? `Waiting on You (${waitingTotal}) · Stale` : `Waiting on You (${waitingTotal})`
                          }),
                          (waitingScope === 'all' || allLanesAskCount > laneAttentionAsks.length)
                            ? jsx('button', {
                                type: 'button',
                                'data-action': 'lane-waiting-scope-toggle',
                                onClick: () => store.$laneDeckWaitingScope.set(waitingScope === 'all' ? 'lane' : 'all'),
                                style: {
                                  padding: '1px 6px',
                                  borderRadius: 999,
                                  border: `1px solid ${C.border}`,
                                  background: 'transparent',
                                  color: C.muted,
                                  fontSize: '0.61rem',
                                  cursor: 'pointer'
                                },
                                children: waitingScope === 'all' ? `This Lane` : `All Lanes (${allLanesAskCount})`
                              })
                            : null
                        ]
                      }),
                      jsx('button', {
                        type: 'button',
                        className: BTN,
                        onClick: () => store.openInboxTab?.(),
                        style: { height: 20, padding: '0 7px', fontSize: '0.63rem' },
                        children: 'Inbox View ↗'
                      })
                    ]
                  }),
                  asksStale ? jsx(AsksStaleBanner, { asksMeta, onRetry: () => store.refresh(), compact: true }) : null,
                  ...laneAttentionAsks.slice(0, 6).map(entry => {
                    const choices = Array.isArray(entry.choices) && entry.choices.length > 0
                      ? entry.choices.slice(0, 3)
                      : (entry.recommended ? [entry.recommended] : [])
                    return jsxs('div', {
                      'data-slot': 'lane-waiting-ask-card',
                      'data-uid': entry.uid,
                      style: {
                        display: 'flex',
                        flexDirection: 'column',
                        gap: 5,
                        padding: '8px 9px',
                        borderRadius: 7,
                        border: `1px solid ${C.border}`,
                        background: 'var(--background)'
                      },
                      children: [
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                          children: [
                            jsx('strong', { style: { fontSize: '0.74rem', lineHeight: 1.3 }, children: entry.title || 'Blocked Card' }),
                            entry.impact
                              ? jsx('span', { style: { padding: '1px 5px', borderRadius: 4, background: 'color-mix(in srgb, #f59e0b 16%, transparent)', color: '#f59e0b', fontSize: '0.6rem', fontWeight: 700, flexShrink: 0 }, children: entry.impact })
                              : null
                          ]
                        }),
                        entry.question || entry.summary
                          ? jsx('div', {
                              style: { fontSize: '0.69rem', color: C.muted, lineHeight: 1.35, display: '-webkit-box', WebkitLineClamp: 3, WebkitBoxOrient: 'vertical', overflow: 'hidden' },
                              children: str(entry.question || entry.summary)
                            })
                          : null,
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap', marginTop: 2 },
                          children: [
                            ...choices.map((ch, cIdx) =>
                              jsx('button', {
                                type: 'button',
                                className: BTN,
                                'data-action': 'lane-waiting-decide',
                                onClick: () => {
                                  if (ch?.action === 'open_discuss' || ch?.action === 'open_nuance') {
                                    store.openInAttention?.(entry.uid)
                                    return
                                  }
                                  if (entry.kind === 'ask') {
                                    void store.decideAsk?.(entry, ch)
                                    return
                                  }
                                  if (typeof store.runAttentionAction === 'function') {
                                    void store.runAttentionAction(entry, ch)
                                    return
                                  }
                                  void store.accept?.(entry)
                                },
                                style: { height: 22, padding: '0 8px', fontSize: '0.66rem', ...(cIdx === 0 ? ACCENT : {}) },
                                children: str(ch.label || ch.id || 'Approve').slice(0, 34)
                              }, str(ch.id || cIdx))
                            ),
                            choices.length === 0 && entry.card_id
                              ? jsx('button', {
                                  type: 'button',
                                  className: BTN,
                                  onClick: () => void store.unblockAskNow?.(entry),
                                  style: { ...ACCENT, height: 22, padding: '0 8px', fontSize: '0.66rem' },
                                  children: 'Unblock Now'
                                })
                              : null,
                            jsx('button', {
                              type: 'button',
                              className: BTN,
                              'data-action': 'lane-waiting-open-session',
                              onClick: () => void store.openWorkingSession?.(entry),
                              style: { height: 22, padding: '0 7px', fontSize: '0.65rem' },
                              children: '← Open in Chat'
                            }),
                            jsx('button', {
                              type: 'button', className: BTN,
                              'data-action': 'lane-waiting-discuss',
                              onClick: () => void store.discussInLaneChat?.(entry),
                              style: { height: 22, padding: '0 7px', fontSize: '0.65rem' },
                              children: 'Discuss in Lane Chat'
                            })
                          ]
                        })
                      ]
                    }, entry.uid)
                  }),
                  ...viewWaitingFallback.slice(0, 4).map(w =>
                    jsxs('div', {
                      'data-slot': 'lane-waiting-ask-card',
                      style: { display: 'flex', flexDirection: 'column', gap: 5, padding: '8px 9px', borderRadius: 7, border: `1px solid ${C.border}`, background: 'var(--background)' },
                      children: [
                        jsx('strong', { style: { fontSize: '0.74rem' }, children: str(w.title || w.card_id) }),
                        w.ask?.question
                          ? jsx('div', { style: { fontSize: '0.69rem', color: C.muted, lineHeight: 1.35 }, children: firstLine(w.ask.question).slice(0, 140) })
                          : null,
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'center', gap: 5 },
                          children: [
                            jsx('button', {
                              type: 'button',
                              className: BTN,
                              onClick: () => void store.openCardWorkingSession?.({ cardId: w.card_id, workerSessionId: w.working_session_id || '' }),
                              style: { ...ACCENT, height: 22, padding: '0 8px', fontSize: '0.66rem' },
                              children: '← Open in Chat'
                            }),
                            jsx('button', {
                              type: 'button', className: BTN,
                              'data-action': 'lane-waiting-fallback-discuss',
                              onClick: () => void store.discussInLaneChat?.({ ...w, lane: laneKey }),
                              children: 'Discuss in Lane Chat'
                            })
                          ]
                        })
                      ]
                    }, str(w.card_id))
                  )
                ]
              }),

          // ── 4b. Ideas to Approve (Separate non-blocking review queue) ─────────
          rawPendingIdeas.length > 0
            ? jsx(LaneDeckSection, {
                id: 'ideas',
                title: 'Ideas to Approve',
                summary: ideasSummary,
                borderColor: 'color-mix(in srgb, #a855f7 35%, var(--border))',
                open: deckSections.ideas,
                onToggle: toggleSection('ideas'),
                children: jsx('div', {
                  'data-slot': 'lane-deck-ideas',
                  style: { display: 'flex', flexDirection: 'column', gap: 7 },
                  children: rawPendingIdeas.slice(0, 12).map((sp, idx) => {
                      const specFile = str(sp.file || sp.path || sp.spec_file || sp.basename || sp.id || '')
                      const specTitle = str(sp.title || sp.basename || specFile || `Idea #${idx + 1}`)
                      const ideaKey = `${laneKey}:${specFile || idx}`
                      const isExpanded = Boolean(expandedIdeas[ideaKey])
                      const sections = Array.isArray(sp.sections) ? sp.sections.filter(s => s && str(s.body).trim()) : []
                      const summaryText = str(sp.summary || '').trim()
                      const bodyMarkdown = str(sp.body_markdown || sp.description || sp.body || '').trim()
                      const issueTag = sp.issue ? `#${str(sp.issue).replace(/^#/, '')}` : ''
                      const metaTags = [issueTag, sp.priority ? `priority: ${str(sp.priority)}` : '', sp.source ? `source: ${str(sp.source)}` : '', sp.created ? str(sp.created) : '', sp.estimate?.cost_usd != null ? `~$${Number(sp.estimate.cost_usd).toFixed(0)}` : '', sp.estimate?.slices != null ? `${sp.estimate.slices} slices` : ''].filter(Boolean)
                      return jsxs('div', {
                        'data-slot': 'lane-waiting-idea-card',
                        'data-expanded': isExpanded ? 'true' : 'false',
                        style: { display: 'flex', flexDirection: 'column', gap: 6, padding: '8px 9px', borderRadius: 7, border: `1px solid ${isExpanded ? 'color-mix(in srgb, var(--accent) 45%, var(--border))' : C.border}`, background: 'var(--background)' },
                        children: [
                          jsxs('button', {
                            type: 'button',
                            'data-action': 'toggle-idea-details',
                            'aria-expanded': isExpanded ? 'true' : 'false',
                            onClick: () => store.toggleIdeaDetails?.(ideaKey),
                            style: { display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 6, width: '100%', padding: 0, border: 'none', background: 'transparent', color: 'var(--foreground)', textAlign: 'left', cursor: 'pointer' },
                            children: [
                              jsxs('span', {
                                style: { display: 'flex', alignItems: 'flex-start', gap: 6, minWidth: 0, flex: 1 },
                                children: [
                                  jsx('span', { 'aria-hidden': 'true', style: { fontSize: '0.68rem', color: C.muted, lineHeight: 1.4, flexShrink: 0, width: 10 }, children: isExpanded ? '▾' : '▸' }),
                                  jsx('strong', { style: { fontSize: '0.73rem', lineHeight: 1.35, fontWeight: 650 }, children: specTitle })
                                ]
                              }),
                              issueTag ? jsx('span', { style: { fontSize: '0.6rem', color: C.muted, fontVariantNumeric: 'tabular-nums', flexShrink: 0, paddingTop: 1 }, children: issueTag }) : null
                            ]
                          }),
                          !isExpanded && summaryText
                            ? jsx('div', { 'data-slot': 'lane-idea-summary-teaser', onClick: () => store.toggleIdeaDetails?.(ideaKey), style: { fontSize: '0.68rem', color: C.muted, lineHeight: 1.38, paddingLeft: 16, cursor: 'pointer' }, children: summaryText.length > 180 ? `${summaryText.slice(0, 180)}…` : summaryText })
                            : null,
                          isExpanded
                            ? jsxs('div', {
                                'data-slot': 'lane-idea-details',
                                style: { display: 'flex', flexDirection: 'column', gap: 8, padding: '8px 9px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 3%, transparent)', maxHeight: 300, overflowY: 'auto' },
                                children: [
                                  (metaTags.length > 0 || specFile)
                                    ? jsxs('div', {
                                        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 5, fontSize: '0.61rem', color: C.muted },
                                        children: [
                                          ...metaTags.map(tag => jsx('span', { style: { padding: '1px 5px', borderRadius: 4, background: 'color-mix(in srgb, var(--foreground) 6%, transparent)' }, children: tag }, tag)),
                                          specFile ? jsx('code', { style: { fontSize: '0.6rem', color: C.muted, wordBreak: 'break-all' }, children: specFile }) : null
                                        ]
                                      })
                                    : null,
                                  sections.length > 0
                                    ? sections.map((sec, sIdx) => jsxs('div', {
                                        'data-slot': 'lane-idea-section',
                                        style: { display: 'flex', flexDirection: 'column', gap: 3 },
                                        children: [
                                          jsx('div', { style: { fontSize: '0.64rem', fontWeight: 700, color: 'var(--foreground)', letterSpacing: '0.02em' }, children: str(sec.heading) }),
                                          jsx('div', { style: { fontSize: '0.69rem', lineHeight: 1.45, color: 'color-mix(in srgb, var(--foreground) 86%, transparent)', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }, children: str(sec.body) })
                                        ]
                                      }, `${sec.heading}-${sIdx}`))
                                    : jsx('div', { style: { fontSize: '0.69rem', lineHeight: 1.45, color: (bodyMarkdown || summaryText) ? 'color-mix(in srgb, var(--foreground) 86%, transparent)' : C.muted, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }, children: bodyMarkdown || summaryText || 'No additional markdown details available for this idea.' })
                                ]
                              })
                            : null,
                          jsxs('div', {
                            style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 5, paddingLeft: 16 },
                            children: [
                              jsxs('div', {
                                style: { display: 'flex', alignItems: 'center', gap: 5 },
                                children: [
                                  jsx('button', { type: 'button', className: BTN, 'data-action': 'approve-spec-idea', onClick: () => void store.submitSpecDecision?.({ lane: laneKey, repo_path: loop?.repo_path || '', spec_file: specFile, decision: 'approve' }), style: { ...ACCENT, height: 21, padding: '0 8px', fontSize: '0.65rem' }, children: 'Approve Build' }),
                                  jsx('button', { type: 'button', className: BTN, onClick: () => void store.submitSpecDecision?.({ lane: laneKey, repo_path: loop?.repo_path || '', spec_file: specFile, decision: 'defer' }), style: { height: 21, padding: '0 7px', fontSize: '0.65rem' }, children: 'Backlog' }),
                                  jsx('button', { type: 'button', className: BTN, onClick: () => void store.submitSpecDecision?.({ lane: laneKey, repo_path: loop?.repo_path || '', spec_file: specFile, decision: 'reject' }), style: { height: 21, padding: '0 7px', fontSize: '0.65rem', color: '#ef4444' }, children: 'Reject' })
                                ]
                              }),
                              jsx('button', { type: 'button', className: BTN, 'data-action': 'toggle-idea-details-btn', onClick: () => store.toggleIdeaDetails?.(ideaKey), style: { height: 21, padding: '0 7px', fontSize: '0.63rem', color: C.muted }, children: isExpanded ? 'Hide ▴' : 'Details ▾' })
                            ]
                          })
                        ]
                      }, specFile || `idea-${idx}`)
                    })
                })
              })
            : null,

          // ── 5. Collapsible Sections (Burndown | Milestone Progress | In Flight Right Now | Blocker DAG | Ops & Roles) ──
          // Independent panels, each collapsible to a one-line summary. Burndown & In Flight Right Now open by default; Milestones, Blocker DAG & Ops default minimized.
          jsx(LaneDeckSection, {
            id: 'burndown',
            title: 'Burndown',
            summary: burndownSummary,
            open: deckSections.burndown,
            onToggle: toggleSection('burndown'),
            children: jsx('div', {
              'data-slot': 'lane-deck-burndown',
              style: { display: 'flex', flexDirection: 'column', gap: 6 },
              children: burnSeries.length > 0
                ? jsx(LoopsBurnChart, { series: burnSeries, mode: 'burn', height: 110 })
                : jsx('div', { style: { fontSize: '0.72rem', color: C.muted }, children: 'No burndown series recorded yet for this lane.' })
            })
          }),

          jsx(LaneDeckSection, {
            id: 'milestones',
            title: 'Milestone Architecture Progress',
            summary: milestonesSummary,
            open: deckSections.milestones,
            onToggle: toggleSection('milestones'),
            children: jsxs('div', {
              'data-slot': 'lane-deck-milestones',
              style: { display: 'flex', flexDirection: 'column', gap: 1 },
              children: [
                jsx('div', {
                  'data-slot': 'lane-deck-milestone-legend',
                  title: 'Click any milestone row to expand its cards inline',
                  style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: '0.58rem', color: C.muted, padding: '0 4px 3px' },
                  children: [['#22c55e', 'Done'], ['#3b82f6', 'Running'], ['#f59e0b', 'CI/Q'], ['#6b7280', 'Dep-Gated']].map(([bg, lbl]) => jsxs('span', {
                    style: { display: 'inline-flex', alignItems: 'center', gap: 3 },
                    children: [jsx('span', { style: { width: 5, height: 5, borderRadius: 999, background: bg } }), lbl]
                  }, lbl))
                }),
                !view
                  ? jsx('div', { style: { fontSize: '0.72rem', color: C.muted }, children: 'Loading milestones…' })
                  : milestoneRows.length === 0
                    ? jsx('div', { style: { fontSize: '0.72rem', color: C.muted }, children: 'No milestones or tracks recorded for this lane.' })
                    : milestoneRows.map(ms => {
                      // One line per milestone: chevron · label · (sub) · bar · done/total · running/CI chips · pct.
                      // Clicking expands/collapses its cards inline inside the Lane Deck (never navigates the center pane).
                      const msKey = `${laneKey}:${ms.id}`
                      const isExpanded = Boolean(expandedMilestones[msKey])
                      const sub = ms.sub && ms.sub !== `Track ${ms.label}` && ms.sub !== ms.label ? ms.sub : ''
                      const tip = [
                        `${ms.label}${ms.sub && ms.sub !== ms.label ? ` — ${ms.sub}` : ''}`,
                        `${ms.done}/${ms.total} done (${ms.pct}%)`,
                        ms.running > 0 ? `${ms.running} running` : '',
                        ms.ciQueue > 0 ? `${ms.ciQueue} in CI / queue` : '',
                        isExpanded ? 'Click to collapse cards' : 'Click to expand cards inline'
                      ].filter(Boolean).join('\n')
                      const sortedCards = isExpanded && Array.isArray(ms.cards) && ms.cards.length > 0
                        ? [...ms.cards].sort((a, b) => classifyMilestoneCard(a).rank - classifyMilestoneCard(b).rank)
                        : []
                      return jsxs('div', {
                        'data-slot': 'lane-deck-milestone-item',
                        'data-milestone': ms.id,
                        style: { display: 'flex', flexDirection: 'column', gap: 2 },
                        children: [
                          jsxs('button', {
                            type: 'button',
                            'data-slot': 'lane-deck-milestone-row',
                            'data-milestone': ms.id,
                            'aria-expanded': isExpanded ? 'true' : 'false',
                            title: tip,
                            onClick: () => store.toggleLaneMilestone?.(msKey),
                            onMouseEnter: e => { e.currentTarget.style.background = 'color-mix(in srgb, var(--foreground) 6%, transparent)' },
                            onMouseLeave: e => { e.currentTarget.style.background = isExpanded ? 'color-mix(in srgb, var(--foreground) 4%, transparent)' : 'transparent' },
                            style: {
                              display: 'flex',
                              alignItems: 'center',
                              gap: 6,
                              padding: '2px 4px',
                              borderRadius: 4,
                              border: 'none',
                              background: isExpanded ? 'color-mix(in srgb, var(--foreground) 4%, transparent)' : 'transparent',
                              color: 'inherit',
                              cursor: 'pointer',
                              textAlign: 'left',
                              minWidth: 0,
                              width: '100%',
                              fontSize: '0.64rem',
                              lineHeight: 1.3,
                              fontVariantNumeric: 'tabular-nums'
                            },
                            children: [
                              jsxs('span', {
                                style: { flex: '0 1 34%', minWidth: 28, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', display: 'inline-flex', alignItems: 'center', gap: 3 },
                                children: [
                                  jsx('span', { 'aria-hidden': 'true', style: { fontSize: '0.56rem', color: C.muted, flexShrink: 0 }, children: isExpanded ? '▾' : '▸' }),
                                  jsx('span', { style: { fontWeight: 650, overflow: 'hidden', textOverflow: 'ellipsis' }, children: ms.label }),
                                  sub ? jsx('span', { style: { color: C.muted, marginLeft: 3, overflow: 'hidden', textOverflow: 'ellipsis' }, children: sub }) : null
                                ]
                              }),
                              jsxs('span', {
                                style: { flex: '1 1 auto', minWidth: 30, height: 4, borderRadius: 999, background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', overflow: 'hidden', display: 'flex' },
                                children: [
                                  ms.donePct > 0 ? jsx('span', { style: { width: `${ms.donePct}%`, height: '100%', background: '#22c55e' } }, 'done') : null,
                                  ms.runningPct > 0 ? jsx('span', { style: { width: `${ms.runningPct}%`, height: '100%', background: '#3b82f6' } }, 'run') : null,
                                  ms.ciQueuePct > 0 ? jsx('span', { style: { width: `${ms.ciQueuePct}%`, height: '100%', background: '#f59e0b' } }, 'ciq') : null,
                                  ms.depGatedPct > 0 ? jsx('span', { style: { width: `${ms.depGatedPct}%`, height: '100%', background: '#6b7280' } }, 'dep') : null
                                ]
                              }),
                              jsxs('span', {
                                style: { display: 'inline-flex', alignItems: 'center', gap: 4, flexShrink: 0, whiteSpace: 'nowrap' },
                                children: [
                                  jsx('span', { style: { color: C.muted, minWidth: '4.2em', textAlign: 'right' }, children: `${ms.done}/${ms.total}` }),
                                  ms.running > 0 ? jsx('span', { 'data-chip': 'running', style: { color: '#3b82f6', fontWeight: 650 }, children: `▶${ms.running}` }) : null,
                                  ms.ciQueue > 0 ? jsx('span', { 'data-chip': 'ciq', style: { color: '#f59e0b', fontWeight: 650 }, children: `◆${ms.ciQueue}` }) : null,
                                  jsx('span', { style: { color: C.muted, minWidth: '2.6em', textAlign: 'right' }, children: `${ms.pct}%` })
                                ]
                              })
                            ]
                          }),
                          isExpanded
                            ? jsx('div', {
                                'data-slot': 'lane-deck-milestone-cards',
                                'data-milestone': ms.id,
                                style: {
                                  display: 'flex',
                                  flexDirection: 'column',
                                  gap: 2,
                                  marginLeft: 8,
                                  paddingLeft: 8,
                                  paddingTop: 2,
                                  paddingBottom: 4,
                                  borderLeft: `1px solid ${C.border}`,
                                  maxHeight: 260,
                                  overflowY: 'auto'
                                },
                                children: sortedCards.length === 0
                                  ? jsx('div', { style: { fontSize: '0.62rem', color: C.muted, padding: '2px 4px' }, children: 'No individual cards loaded for this milestone.' })
                                  : sortedCards.map((c, idx) => {
                                    const cid = str(c?.id || c?.card_id || idx)
                                    const cls = classifyMilestoneCard(c)
                                    const title = str(c?.title || cid).trim()
                                    const prNum = extractPrNum(c)
                                    const worker = str(c?.wk || c?.worker || c?.lease?.owner || c?.lease?.worker_id || '').trim()
                                    const rc = Number(c?.rc ?? c?.runs ?? c?.run_count ?? 0) || 0
                                    const mr = Number(c?.mr ?? c?.max_runs ?? 0) || 0
                                    const workingSessionId = str(c?.working_session_id || c?.worker_session_id || '').trim()
                                    const runsLabel = rc > 0 ? (mr > 0 ? `${rc}/${mr}` : `#${rc}`) : ''
                                    const cardTip = [
                                      title,
                                      `${cls.label}${worker ? ` · ${worker}` : ''}${prNum ? ` · PR #${prNum}` : ''}${runsLabel ? ` · Runs ${runsLabel}` : ''}`,
                                      'Click to open card session'
                                    ].filter(Boolean).join('\n')
                                    return jsxs('button', {
                                      type: 'button',
                                      'data-slot': 'lane-deck-milestone-card-row',
                                      'data-card-id': cid,
                                      'data-bucket': cls.bucket,
                                      title: cardTip,
                                      onClick: () => void store.openCardWorkingSession?.({ cardId: cid, workerSessionId }),
                                      onMouseEnter: e => { e.currentTarget.style.background = 'color-mix(in srgb, var(--foreground) 6%, transparent)' },
                                      onMouseLeave: e => { e.currentTarget.style.background = 'transparent' },
                                      style: {
                                        display: 'flex',
                                        alignItems: 'center',
                                        gap: 5,
                                        padding: '2px 4px',
                                        borderRadius: 4,
                                        border: 'none',
                                        background: 'transparent',
                                        color: 'inherit',
                                        cursor: 'pointer',
                                        textAlign: 'left',
                                        minWidth: 0,
                                        width: '100%',
                                        fontSize: '0.62rem',
                                        lineHeight: 1.3,
                                        fontVariantNumeric: 'tabular-nums',
                                        opacity: cls.bucket === 'done' ? 0.65 : 1
                                      },
                                      children: [
                                        jsx('span', { style: { width: 5, height: 5, borderRadius: 999, background: cls.color, flexShrink: 0 } }),
                                        jsx('span', { style: { flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', fontWeight: cls.bucket === 'running' ? 600 : 450 }, children: title }),
                                        prNum
                                          ? jsx('span', { style: { fontSize: '0.58rem', color: C.accent, flexShrink: 0 }, children: `#${prNum}` })
                                          : null,
                                        cls.bucket === 'running' && worker
                                          ? jsx('span', { style: { fontSize: '0.57rem', color: '#3b82f6', fontFamily: 'monospace', maxWidth: 64, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flexShrink: 0 }, children: worker })
                                          : jsx('span', { style: { fontSize: '0.56rem', color: cls.color, fontWeight: 650, flexShrink: 0 }, children: cls.label }),
                                        runsLabel
                                          ? jsx('span', { style: { fontSize: '0.56rem', color: C.muted, flexShrink: 0 }, children: runsLabel })
                                          : null
                                      ]
                                    }, cid)
                                  })
                              })
                            : null
                        ]
                      }, ms.id)
                    })
              ]
            })
          }),

          jsx(LaneDeckSection, {
            id: 'inflight',
            title: 'In Flight Right Now',
            summary: inflightSummary,
            open: deckSections.inflight,
            onToggle: toggleSection('inflight'),
            children: jsxs('div', {
              'data-slot': 'lane-deck-inflight',
              style: { display: 'flex', flexDirection: 'column', gap: 4 },
              children: !view && inFlightRows.length === 0
                ? [jsx('div', { style: { fontSize: '0.72rem', color: C.muted }, children: 'Loading in-flight tasks…' }, 'loading')]
                : inFlightRows.length === 0
                  ? [jsx('div', { style: { fontSize: '0.72rem', color: C.muted }, children: 'No cards actively running right now.' }, 'empty')]
                  : [
                      jsxs('div', {
                        'data-slot': 'lane-deck-inflight-header',
                        style: {
                          display: 'grid',
                          gridTemplateColumns: 'minmax(0, 1fr) 68px 38px 38px 28px',
                          gap: 6,
                          padding: '2px 6px',
                          fontSize: '0.58rem',
                          fontWeight: 700,
                          letterSpacing: '0.04em',
                          color: C.muted,
                          textTransform: 'uppercase'
                        },
                        children: [
                          jsx('span', { children: 'Task' }),
                          jsx('span', { children: 'Resource' }),
                          jsx('span', { style: { textAlign: 'right' }, children: 'Now' }),
                          jsx('span', { style: { textAlign: 'right' }, children: 'Total' }),
                          jsx('span', { style: { textAlign: 'right' }, children: 'Run' })
                        ]
                      }, 'hdr'),
                      jsx('div', {
                        style: { display: 'flex', flexDirection: 'column', gap: 3, maxHeight: 340, overflowY: 'auto' },
                        children: inFlightRows.map(item => jsxs('button', {
                          type: 'button',
                          'data-slot': 'lane-deck-inflight-row',
                          'data-card-id': item.cardId,
                          title: `${item.title}${item.worker ? ` · ${item.worker}` : ''}${item.runs ? ` · Run #${item.runs}` : ''}`,
                          onClick: () => void store.openCardWorkingSession?.({ cardId: item.cardId, workerSessionId: item.workingSessionId }),
                          style: {
                            display: 'grid',
                            gridTemplateColumns: 'minmax(0, 1fr) 68px 38px 38px 28px',
                            alignItems: 'center',
                            gap: 6,
                            padding: '5px 6px',
                            borderRadius: 6,
                            border: `1px solid ${C.border}`,
                            background: 'color-mix(in srgb, var(--foreground) 2%, transparent)',
                            color: 'inherit',
                            cursor: 'pointer',
                            textAlign: 'left',
                            fontSize: '0.67rem',
                            minWidth: 0
                          },
                          children: [
                            jsxs('span', {
                              style: { display: 'flex', alignItems: 'center', gap: 5, minWidth: 0 },
                              children: [
                                item.track
                                  ? jsx('span', {
                                      style: {
                                        padding: '0 4px',
                                        borderRadius: 4,
                                        border: `1px solid ${C.border}`,
                                        fontSize: '0.56rem',
                                        fontWeight: 700,
                                        color: C.muted,
                                        flexShrink: 0,
                                        maxWidth: 68,
                                        overflow: 'hidden',
                                        textOverflow: 'ellipsis',
                                        whiteSpace: 'nowrap'
                                      },
                                      children: item.track
                                    })
                                  : null,
                                jsx('span', {
                                  style: { fontWeight: 550, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', minWidth: 0, flex: 1 },
                                  children: item.title
                                }),
                                item.prNum
                                  ? jsx('span', { style: { fontSize: '0.6rem', color: C.accent, flexShrink: 0 }, children: `#${item.prNum}` })
                                  : null
                              ]
                            }),
                            jsx('span', {
                              style: { fontSize: '0.62rem', color: '#3b82f6', fontFamily: 'monospace', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
                              children: item.worker || '—'
                            }),
                            jsx('span', {
                              style: { fontSize: '0.62rem', color: 'var(--foreground)', fontVariantNumeric: 'tabular-nums', textAlign: 'right', whiteSpace: 'nowrap' },
                              children: item.nowLabel
                            }),
                            jsx('span', {
                              style: { fontSize: '0.62rem', color: C.muted, fontVariantNumeric: 'tabular-nums', textAlign: 'right', whiteSpace: 'nowrap' },
                              children: item.totalLabel
                            }),
                            jsx('span', {
                              style: { fontSize: '0.62rem', color: C.muted, fontVariantNumeric: 'tabular-nums', textAlign: 'right', whiteSpace: 'nowrap' },
                              children: item.runs > 0 ? `#${item.runs}` : '—'
                            })
                          ]
                        }, item.cardId))
                      }, 'rows')
                    ]
            })
          }),

          jsx(LaneDeckSection, {
            id: 'dag',
            title: 'Blocker DAG',
            summary: dagSummary,
            open: deckSections.dag,
            onToggle: toggleSection('dag'),
            children: view
              ? jsx(LoopsDagView, { store, view, lane: laneKey })
              : jsx('div', { style: { fontSize: '0.74rem', color: C.muted }, children: 'Loading blocker DAG…' })
          }),

          // ── Ops & Roles (Roles + Frequencies + Session Logs + Work Queues)
          jsx(LaneDeckSection, {
            id: 'ops',
            title: 'Ops & Roles',
            summary: opsSummary,
            open: deckSections.ops,
            onToggle: toggleSection('ops'),
            children: jsxs('div', {
                'data-slot': 'lane-deck-ops',
                style: { display: 'flex', flexDirection: 'column', gap: 10 },
                children: [
                  // 6. Roles, Concrete Frequencies & Session Logs
                  jsxs('div', {
                    'data-slot': 'lane-deck-roles',
                    style: {
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 8,
                      padding: 10,
                      borderRadius: 9,
                      border: `1px solid ${C.border}`,
                      background: 'color-mix(in srgb, var(--foreground) 1.8%, transparent)'
                    },
                    children: [
                      jsxs('div', {
                        style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, flexWrap: 'wrap' },
                        children: [
                          jsx('strong', { style: { fontSize: '0.76rem' }, children: 'Roles, Frequencies & Session Logs' }),
                          jsxs('div', {
                            style: { display: 'inline-flex', alignItems: 'center', gap: 4, flexWrap: 'wrap' },
                            children: [
                              ...presets.map(p => {
                                const isAct = policyState.activePreset === p.id
                                return jsx('button', {
                                  type: 'button',
                                  'data-slot': 'lane-role-preset-pill',
                                  'data-preset': p.id,
                                  disabled: Boolean(actionBusy),
                                  onClick: () => void store.updateLaneRolePolicy?.(laneKey, {
                                    preset: p.id,
                                    ...(policyTtl ? { ttl_seconds: Number(policyTtl) } : {})
                                  }),
                                  style: {
                                    padding: '1px 6px',
                                    borderRadius: 5,
                                    fontSize: '0.62rem',
                                    fontWeight: isAct ? 700 : 500,
                                    cursor: 'pointer',
                                    border: isAct ? '1px solid var(--accent)' : `1px solid ${C.border}`,
                                    background: isAct ? 'color-mix(in srgb, var(--accent) 15%, transparent)' : 'transparent',
                                    color: isAct ? 'var(--foreground)' : C.muted
                                  },
                                  children: p.label
                                }, p.id)
                              }),
                              jsx('select', {
                                'aria-label': 'Role policy TTL',
                                value: policyTtl,
                                onChange: e => setPolicyTtl(e.target.value),
                                style: { height: 20, fontSize: '0.61rem', borderRadius: 4, border: `1px solid ${C.border}`, background: 'transparent', color: C.muted, padding: '0 3px' },
                                children: ROLE_POLICY_TTLS.map(t => jsx('option', { value: t.id, children: t.label }, t.id || 'always'))
                              })
                            ]
                          })
                        ]
                      }),

                      // All 7 Canonical Loop Roles
                      ...(() => {
                        const approvalOverrides = (view?.approval_overrides && typeof view.approval_overrides === 'object' ? view.approval_overrides : null)
                          || (loop?.approval_overrides && typeof loop.approval_overrides === 'object' ? loop.approval_overrides : null)
                          || (view?.lane_summary?.approval_overrides && typeof view.lane_summary.approval_overrides === 'object' ? view.lane_summary.approval_overrides : {})
                        const optionFromApprovalOverride = roleName => {
                          const entry = approvalOverrides?.[roleName]
                          if (!entry || typeof entry !== 'object' || entry.limit_usd === undefined || entry.limit_usd === null) return null
                          const lim = entry.limit_usd
                          if (roleName === 'critic_promoter') {
                            if (lim === 'ask_all') return 'Ask All'
                            if (Number(lim) >= 30) return 'Auto <=$30'
                            if (Number(lim) >= 15) return 'Auto <=$15'
                            return 'Auto <=$5'
                          }
                          if (roleName === 'vetter') {
                            if (lim === 'ask_all') return 'Conservative'
                            if (Number(lim) >= 30) return 'Autonomous'
                            return 'Standard'
                          }
                          return null
                        }
                        return CANONICAL_DECK_ROLES.map(spec => {
                          const tlRow = roleRowByKey[spec.role] || null
                          const opts = Array.isArray(tlRow?.frequency_options) && tlRow.frequency_options.length > 0
                            ? tlRow.frequency_options
                            : spec.options
                          const dialLevel = spec.dialKey ? str(policyState.dials?.[spec.dialKey] || 'med').toLowerCase() : str(tlRow?.level || 'med').toLowerCase()
                          const ovVal = localRoleOv[`${laneKey}:${spec.role}`]
                          const approvalOpt = optionFromApprovalOverride(spec.role)
                          const currentOpt = ovVal
                            || approvalOpt
                            || (spec.dialKey ? spec.levelToOption[dialLevel] : null)
                            || (tlRow?.next_trigger_label && opts.includes(tlRow.next_trigger_label) ? tlRow.next_trigger_label : null)
                            || spec.levelToOption[dialLevel]
                            || opts[Math.min(2, opts.length - 1)]
                        const activeCnt = Number(tlRow?.active_count || 0) || 0
                        const ticks = Array.isArray(tlRow?.ticks_12h) ? tlRow.ticks_12h : []
                        const logsActive = roleInspector && roleInspector.lane === laneKey && roleInspector.role === spec.role

                        return jsxs('div', {
                          'data-slot': 'lane-role-row',
                          'data-role': spec.role,
                          style: {
                            display: 'flex',
                            flexDirection: 'column',
                            gap: 5,
                            padding: '7px 8px',
                            borderRadius: 7,
                            border: `1px solid ${logsActive ? 'var(--accent)' : C.border}`,
                            background: 'var(--background)'
                          },
                          children: [
                            jsxs('div', {
                              style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                              children: [
                                jsxs('div', {
                                  style: { display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 },
                                  children: [
                                    jsx('span', { style: { width: 7, height: 7, borderRadius: 999, background: spec.color, flexShrink: 0 } }),
                                    jsx('strong', { style: { fontSize: '0.73rem' }, children: spec.title }),
                                    activeCnt > 0
                                      ? jsx('span', {
                                          style: { padding: '0 5px', borderRadius: 999, background: 'color-mix(in srgb, #22c55e 16%, transparent)', color: '#22c55e', fontSize: '0.59rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' },
                                          children: `${activeCnt} active`
                                        })
                                      : null
                                  ]
                                }),
                                jsxs('div', {
                                  style: { display: 'inline-flex', alignItems: 'center', gap: 4 },
                                  children: [
                                    jsx('button', {
                                      type: 'button',
                                      className: BTN,
                                      'data-slot': 'lane-role-trigger-btn',
                                      'data-role': spec.role,
                                      title: `Trigger ${spec.title} pass immediately`,
                                      disabled: Boolean(actionBusy),
                                      onClick: () => void store.triggerLaneRole?.(laneKey, spec.role),
                                      style: { height: 20, padding: '0 6px', fontSize: '0.62rem' },
                                      children: '▶'
                                    }),
                                    jsx('button', {
                                      type: 'button',
                                      className: BTN,
                                      'data-slot': 'lane-role-logs-btn',
                                      'data-role': spec.role,
                                      title: `Inspect ${spec.title} session logs`,
                                      onClick: () => (logsActive
                                        ? store.closeRoleSessionLogs?.()
                                        : void store.openRoleSessionLogs?.(laneKey, spec.role, { label: spec.title })),
                                      style: {
                                        height: 20,
                                        padding: '0 6px',
                                        fontSize: '0.62rem',
                                        color: logsActive ? 'var(--accent)' : undefined,
                                        borderColor: logsActive ? 'var(--accent)' : undefined
                                      },
                                      children: ticks.length > 0 ? `📜 Logs (${ticks.length})` : '📜 Logs'
                                    })
                                  ]
                                })
                              ]
                            }),
                            // Concrete Clickable Frequency / Threshold Pills
                            jsxs('div', {
                              style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, flexWrap: 'wrap' },
                              children: [
                                jsx('div', {
                                  'data-slot': 'lane-role-freq-pills',
                                  'data-role': spec.role,
                                  style: { display: 'inline-flex', alignItems: 'center', gap: 3, flexWrap: 'wrap' },
                                  children: opts.map(opt => {
                                    const activeOpt = str(currentOpt).toLowerCase() === str(opt).toLowerCase()
                                    const disp = spec.optionDisplay?.[opt] || opt
                                    return jsx('button', {
                                      type: 'button',
                                      'data-slot': 'lane-role-freq-pill',
                                      'data-role': spec.role,
                                      'data-option': opt,
                                      'aria-pressed': activeOpt ? 'true' : 'false',
                                      onClick: () => void store.setLaneRoleFrequency?.(laneKey, spec.role, opt, { ttlSeconds: policyTtl ? Number(policyTtl) : null }),
                                      style: {
                                        padding: '1px 6px',
                                        borderRadius: 5,
                                        fontSize: '0.62rem',
                                        fontWeight: activeOpt ? 700 : 500,
                                        cursor: 'pointer',
                                        border: activeOpt ? `1px solid ${spec.color}` : `1px solid ${C.border}`,
                                        background: activeOpt ? `color-mix(in srgb, ${spec.color} 16%, transparent)` : 'transparent',
                                        color: activeOpt ? 'var(--foreground)' : C.muted
                                      },
                                      children: disp
                                    }, opt)
                                  })
                                }),
                                // 12h Pulse Timeline Dots + Last/Next Readout
                                jsxs('div', {
                                  'data-slot': 'lane-role-timeline',
                                  style: { display: 'inline-flex', alignItems: 'center', gap: 4 },
                                  children: [
                                    ticks.length > 0
                                      ? jsx('div', {
                                          style: { display: 'inline-flex', alignItems: 'center', gap: 2 },
                                          children: ticks.slice(-10).map((t, tIdx) => {
                                            const st = str(t?.status || '').toLowerCase()
                                            const dotC = st === 'running' ? '#3b82f6' : (st === 'failed' || st === 'error' ? '#ef4444' : '#22c55e')
                                            return jsx('button', {
                                              type: 'button',
                                              title: `${spec.title} · ${st || 'run'} (${fmtRelShort(t.at)}) — click for log`,
                                              onClick: () => void store.openRoleSessionLogs?.(laneKey, spec.role, { runId: t.run_id || null, label: spec.title }),
                                              style: { width: 7, height: 7, padding: 0, borderRadius: 999, border: 0, background: dotC, cursor: 'pointer' }
                                            }, str(t.run_id || tIdx))
                                          })
                                        })
                                      : null,
                                    jsx('span', {
                                      style: { fontSize: '0.59rem', color: C.muted, fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap' },
                                      children: tlRow?.last_run_at
                                        ? `last ${fmtRelShort(tlRow.last_run_at)}`
                                        : `next: ${spec.optionDisplay?.[currentOpt] || currentOpt}`
                                    })
                                  ]
                                })
                              ]
                            })
                          ]
                        }, spec.role)
                        })
                      })(),

                      // Inline Role Session Log Inspector (when open for this lane)
                      roleInspector && roleInspector.lane === laneKey
                        ? jsx(RoleTranscriptView, { store, inspector: roleInspector, compact: true })
                        : null
                    ]
                  }),

                  // 7. Working On Soon (active tasks live in top-level "In Flight Right Now" section)
                  jsxs('div', {
                    'data-slot': 'lane-deck-working-soon',
                    style: { display: 'flex', flexDirection: 'column', gap: 6, padding: 10, borderRadius: 9, border: `1px solid ${C.border}` },
                    children: [
                      jsxs('div', {
                        style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between' },
                        children: [
                          jsx('strong', { style: { fontSize: '0.75rem' }, children: `Working On Soon (${workingSoonCards.length})` }),
                          jsx('span', { style: { fontSize: '0.64rem', color: C.muted }, children: 'Ready + Unblocking' })
                        ]
                      }),
                      workingSoonCards.length > 0
                        ? workingSoonCards.slice(0, 6).map((w, idx) => {
                            const cid = str(w.card_id || w.id || idx)
                            const st = str(w.state || 'READY').toUpperCase()
                            const isUnblocking = st.includes('UNBLOCK')
                            const badgeCol = isUnblocking ? '#06b6d4' : '#22c55e'
                            return jsxs('div', {
                              'data-slot': 'lane-working-soon-row',
                              'data-card-id': cid,
                              style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, padding: '5px 8px', borderRadius: 6, border: `1px solid ${C.border}` },
                              children: [
                                jsx('span', { style: { fontSize: '0.71rem', minWidth: 0, flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: str(w.title || cid) }),
                                jsxs('div', {
                                  style: { display: 'inline-flex', alignItems: 'center', gap: 4, flexShrink: 0 },
                                  children: [
                                    Number(w.downstream_fanout) > 0 ? jsx('span', { style: { fontSize: '0.6rem', color: '#f59e0b', fontWeight: 700 }, children: `+${w.downstream_fanout}` }) : null,
                                    jsx('span', { style: { padding: '0 5px', borderRadius: 4, border: `1px solid color-mix(in srgb, ${badgeCol} 45%, transparent)`, color: badgeCol, fontSize: '0.57rem', fontWeight: 700 }, children: isUnblocking ? 'UNBLOCKING' : 'READY' })
                                  ]
                                })
                              ]
                            }, cid)
                          })
                        : jsx('div', { style: { fontSize: '0.7rem', color: C.muted }, children: row.ready === 0 && (row.scheduled || 0) === 0 ? 'No tasks currently scheduled.' : `${row.ready} ready cards queued.` })
                    ]
                  })
                ]
              })
          })
        ]
      })
    ]
  })
}

export default {
  id: ID,
  name: 'Inbox',
  description: 'Unified Attention Inbox, Three-Column Lane Deck, and Repo & Campaign Loops.',
  register(ctx) {
    const store = createStore(ctx)
    if (typeof window !== 'undefined') window.__inbox = { store, refresh: store.refresh }
    ensureSingleLeftSidebarPanel()
    purgeCronTranscriptTailCache()
    healThreeColumnLayoutTree()
    syncInboxSelectionStyle(true)
    ctx.onDispose?.(() => syncInboxSelectionStyle(false))
    ctx.onDispose?.(() => store.dispose())
    void store.refresh()
    // Defer initial loops fetch slightly so PROJECTS and Inbox hydrate first without contention.
    const bootLoopsTimer = setTimeout(() => { void store.fetchLoops({ silent: true }) }, currentHashPath() === LOOPS_PATH ? 0 : 800)
    ctx.onDispose?.(() => clearTimeout(bootLoopsTimer))
    const subscribe = typeof ctx.onEvent === 'function' ? ctx.onEvent : host?.onEvent
    const offChanged = typeof subscribe === 'function' ? subscribe(CHANGED_EVENT, store.onChanged) : null
    if (typeof offChanged === 'function') ctx.onDispose?.(offChanged)
    const offPanel = typeof subscribe === 'function' ? subscribe(SESSION_PANEL_CHANGED_EVENT, store.onPanelChanged) : null
    if (typeof offPanel === 'function') ctx.onDispose?.(offPanel)
    const offGateway = typeof subscribe === 'function' ? subscribe('*', store.onGatewayEvent) : null
    if (typeof offGateway === 'function') ctx.onDispose?.(offGateway)
    let loopsOffRouteTicks = 0
    pollWhileVisible(ctx, () => { void store.refresh() }, POLL_MS, () => { void store.onShow() })
    pollWhileVisible(
      ctx,
      () => {
        const deckActive = Boolean(store.$laneDeckOpen.get() && !store.$laneDeckAutoHidden.get())
        if (currentHashPath() === LOOPS_PATH || deckActive) {
          loopsOffRouteTicks = 0
          void store.fetchLoops({ silent: true })
          const selLane = str(store.$selectedLoopLane.get() || '').trim()
          if (deckActive && selLane) void store.fetchLoopView(selLane, { silent: true, coalesce: true })
          return
        }
        loopsOffRouteTicks = (loopsOffRouteTicks + 1) % 3
        if (loopsOffRouteTicks === 0) void store.fetchLoops({ silent: true })
      },
      LOOPS_POLL_MS,
      () => {
        void store.fetchLoops({ silent: true })
        const selLane = str(store.$selectedLoopLane.get() || '').trim()
        if (selLane) void store.fetchLoopView(selLane, { silent: true })
      }
    )
    // Focusing a message (from any door) marks it read, syncs hash route state, and scopes the Right-Column Lane Deck.
    const unsub = host.state.focusedStoredSessionId?.listen?.(sid => {
      store.syncRouteState()
      store.markRead(itemFor(store.$items.get(), sid))
      store.syncFocusedSessionLane(sid)
    })
    if (unsub) ctx.onDispose?.(unsub)
    // ⌘⇧A: archive + next inbox message (fork core; older cores archive via core).
    ctx.registerArchiveHotkeyHandler?.(store.archiveHotkey)
    // Sync route state on hash / history navigation.
    if (typeof window !== 'undefined') {
      const onRouteChange = () => store.syncRouteState()
      if (typeof ctx.addEventListener === 'function') {
        ctx.addEventListener(window, 'hashchange', onRouteChange)
        ctx.addEventListener(window, 'popstate', onRouteChange)
      } else if (window.location && typeof window.addEventListener === 'function') {
        if (window.__inboxHashChange) {
          window.removeEventListener('hashchange', window.__inboxHashChange)
          window.removeEventListener('popstate', window.__inboxHashChange)
        }
        window.__inboxHashChange = onRouteChange
        window.addEventListener('hashchange', onRouteChange)
        window.addEventListener('popstate', onRouteChange)
        ctx.onDispose?.(() => {
          window.removeEventListener('hashchange', onRouteChange)
          window.removeEventListener('popstate', onRouteChange)
          if (window.__inboxHashChange === onRouteChange) window.__inboxHashChange = null
        })
      }
      store.syncRouteState()
    }
    // Cross-plugin recall refresh (`hermes-inbox-refresh` from `vetter`).
    if (typeof window !== 'undefined' && window.addEventListener) {
      if (window.__inboxRefresh) window.removeEventListener(INBOX_REFRESH_EVENT, window.__inboxRefresh)
      const onInboxRefresh = ev => {
        if (ev && ev.__alreadyRefreshed) return
        void store.refresh()
      }
      window.__inboxRefresh = onInboxRefresh
      window.addEventListener(INBOX_REFRESH_EVENT, onInboxRefresh)
      ctx.onDispose?.(() => {
        window.removeEventListener(INBOX_REFRESH_EVENT, onInboxRefresh)
        if (window.__inboxRefresh === onInboxRefresh) window.__inboxRefresh = null
      })
    }
    ctx.register({ id: 'nav-tabs', area: TITLEBAR_CENTER_AREA, order: 5, render: () => jsx(TitlebarNavTabs, { store }) })
    ctx.register({ id: 'lanes-section', area: SIDEBAR_SECTIONS, order: 5, render: () => jsx(LanesSidebarSection, { store }) })

    const isLaneDeckVisible = () => {
      if (isAuxiliaryDesktopWindow() || isPortalShellActive()) return false
      if (!store.$laneDeckOpen.get() || store.$laneDeckAutoHidden.get()) return false
      const curPath = store.$currentRoutePath.get() || currentHashPath()
      if (store.$onLoopsRoute.get() || curPath === LOOPS_PATH) return false
      return store.knownLaneSpecs().length > 0 || Boolean(store.$selectedLoopLane.get())
    }

    if (typeof window !== 'undefined') {
      window.__hermesLaneDeckCoversSession = (sessionId, connectionId = '') => {
        if (!isLaneDeckVisible() || store.$laneDeckMode.get() !== 'detail') return false
        const sid = str(sessionId).trim()
        if (!sid || !store.focusedSessionMatchesLoopsGateway(connectionId)) return false
        const matchedLane = store.matchLaneForSessionId(sid)
        return Boolean(matchedLane && matchedLane === store.$selectedLoopLane.get())
      }
      ctx.onDispose?.(() => {
        delete window.__hermesLaneDeckCoversSession
      })
    }

    let unregisterLaneDeckPane = null
    const syncLaneDeckPane = () => {
      const showDeck = isLaneDeckVisible()
      if (!showDeck) {
        if (typeof unregisterLaneDeckPane === 'function') {
          unregisterLaneDeckPane()
          unregisterLaneDeckPane = null
        }
        return
      }
      if (unregisterLaneDeckPane) return
      const dispose = ctx.register({
        id: 'lane-deck',
        area: PANES_AREA,
        title: 'Lane Deck',
        data: {
          id: LANE_DECK_PANE_ID,
          title: 'Lane Deck',
          tabTitle: () => 'Lane Deck',
          tabTitleText: () => 'Lane Deck',
          placement: 'main',
          dock: { pane: 'workspace', pos: 'right' },
          width: '480px',
          minWidth: '360px',
          maxWidth: '720px',
          headerVeto: true,
          collapsible: true,
          hideOnly: true
        },
        render: () => jsx(LaneDeckRightPane, { store })
      })
      unregisterLaneDeckPane = typeof dispose === 'function' ? dispose : () => {}
      host.undismissPane?.(LANE_DECK_PANE_ID)
      host.revealPane?.(LANE_DECK_PANE_ID)
    }

    let unregisterDrawerPane = null
    let registeredDrawerHeight = null
    const syncDrawerPane = () => {
      const count = (store.$attention.get() || []).length
      const collapsed = Boolean(store.$drawerCollapsed.get())
      const curPath = store.$currentRoutePath.get() || currentHashPath()
      const focusedSid = str(host.state.focusedStoredSessionId?.get?.() || '').trim()
      const focusedMatchesSelectedLane = !focusedSid
        || store.$laneDeckWaitingScope.get() === 'all'
        || store.matchLaneForSessionId(focusedSid) === store.$selectedLoopLane.get()
      const onChatWithLaneDeck = isLaneDeckVisible()
        && store.$laneDeckMode.get() === 'detail'
        && focusedMatchesSelectedLane
        && !store.$onAttentionRoute.get()
        && curPath !== ATTENTION_PATH
        && !store.$onLoopsRoute.get()
        && curPath !== LOOPS_PATH
      // Suppress the 178px automated top drawer above pure human chat when the Right-Column Lane Deck covers that lane chat
      const shouldShow = count > 0 && !onChatWithLaneDeck
      const nextHeight = collapsed ? '30px' : '178px'
      if (!shouldShow) {
        if (typeof unregisterDrawerPane === 'function') {
          unregisterDrawerPane()
          unregisterDrawerPane = null
          registeredDrawerHeight = null
        }
        return
      }
      if (unregisterDrawerPane && registeredDrawerHeight === nextHeight) return
      if (typeof unregisterDrawerPane === 'function') {
        unregisterDrawerPane()
        unregisterDrawerPane = null
      }
      const dispose = ctx.register({
        id: 'needs-you-drawer',
        area: PANES_AREA,
        title: 'Needs You',
        data: {
          id: NEEDS_YOU_DRAWER_PANE_ID,
          title: 'Needs You',
          tabTitle: () => 'Needs You',
          tabTitleText: () => 'Needs You',
          placement: 'main',
          dock: { pane: 'workspace', pos: 'top' },
          height: nextHeight,
          ...(collapsed ? { minHeight: '30px', maxHeight: '30px' } : {}),
          headerVeto: true,
          collapsible: true,
          hideOnly: true
        },
        render: () => jsx(HorizontalMailDrawer, { store })
      })
      unregisterDrawerPane = typeof dispose === 'function' ? dispose : () => {}
      registeredDrawerHeight = nextHeight
      host.undismissPane?.(NEEDS_YOU_DRAWER_PANE_ID)
      host.revealPane?.(NEEDS_YOU_DRAWER_PANE_ID)
    }

    const syncAllPanes = () => {
      syncLaneDeckPane()
      syncDrawerPane()
      const laneNames = store.knownLaneSpecs().flatMap(s => [s.lane, s.title]).filter(Boolean)
      syncLaneLinkedSidebarStyle(store.$laneSessionsByLane.get(), laneNames, true)
      store.emitLaneDeckChanged()
    }
    syncAllPanes()
    const paneListeners = [
      store.$drawerCollapsed.listen?.(syncAllPanes),
      store.$attention.listen?.(syncAllPanes),
      store.$laneDeckOpen.listen?.(syncAllPanes),
      store.$laneDeckAutoHidden.listen?.(syncAllPanes),
      store.$laneDeckMode.listen?.(syncAllPanes),
      store.$laneDeckWaitingScope.listen?.(syncAllPanes),
      store.$laneSessionsByLane.listen?.(syncAllPanes),
      store.$loopsData.listen?.(syncAllPanes),
      store.$selectedLoopLane.listen?.(syncAllPanes),
      store.$onLoopsRoute.listen?.(syncAllPanes),
      store.$onAttentionRoute.listen?.(syncAllPanes),
      store.$currentRoutePath.listen?.(syncAllPanes),
      host.state.focusedStoredSessionId?.listen?.(syncAllPanes)
    ]
    ctx.onDispose?.(() => {
      for (const off of paneListeners) off?.()
      syncLaneLinkedSidebarStyle(null, [], false)
      if (typeof unregisterLaneDeckPane === 'function') {
        unregisterLaneDeckPane()
        unregisterLaneDeckPane = null
      }
      if (typeof unregisterDrawerPane === 'function') {
        unregisterDrawerPane()
        unregisterDrawerPane = null
        registeredDrawerHeight = null
      }
    })
    ctx.register({ id: 'attention-page', area: ROUTES_AREA, data: { path: ATTENTION_PATH }, render: () => jsx(AttentionInboxPage, { store }) })
    ctx.register({ id: 'loops-page', area: ROUTES_AREA, data: { path: LOOPS_PATH }, render: () => jsx(LoopsPage, { store }) })
    ctx.register({ id: 'role-log-page', area: ROUTES_AREA, data: { path: ROLE_LOG_PATH }, render: () => jsx(RoleLogWidePage, { store }) })
    const openAttention = () => store.openInboxTab()
    const openLoops = () => store.openLoopsPortfolio()
    const toggleDeck = () => store.toggleLaneDeck()
    ctx.register({
      id: 'open-attention',
      area: PALETTE_AREA,
      data: { id: 'inbox.openAttention', action: 'inbox.openAttention', title: 'Open Attention Inbox', label: 'Open Attention Inbox', handler: openAttention, onSelect: openAttention, run: openAttention }
    })
    ctx.register({
      id: 'open-loops',
      area: PALETTE_AREA,
      data: { id: 'inbox.openLoops', action: 'inbox.openLoops', title: 'Open Repo & Campaign Loops', label: 'Open Repo & Campaign Loops', handler: openLoops, onSelect: openLoops, run: openLoops }
    })
    ctx.register({
      id: 'toggle-lane-deck',
      area: PALETTE_AREA,
      data: { id: 'inbox.toggleLaneDeck', action: 'inbox.toggleLaneDeck', title: 'Toggle Right-Column Lane Deck', label: 'Toggle Right-Column Lane Deck', handler: toggleDeck, onSelect: toggleDeck, run: toggleDeck }
    })
    ctx.register({
      id: 'keybind-attention',
      area: KEYBINDS_AREA,
      data: { id: 'inbox.openAttention', label: 'Open Attention Inbox', defaultBinding: 'Mod+Shift+I', defaults: ['mod+shift+i'], category: 'navigation', handler: openAttention, run: openAttention }
    })
    ctx.register({
      id: 'keybind-loops',
      area: KEYBINDS_AREA,
      data: { id: 'inbox.openLoops', label: 'Open Repo & Campaign Loops', defaultBinding: 'Mod+Shift+L', defaults: ['mod+shift+l'], category: 'navigation', handler: openLoops, run: openLoops }
    })
    if (TRANSCRIPT_DIRECTIVE_AREA) {
      ctx.register({ id: 'social-card', area: TRANSCRIPT_DIRECTIVE_AREA, data: { name: 'social-card', render: props => jsx(LegacySocialCard, { ctx, ...props }) } })
    }
    // Cold-boot default view: open Attention Inbox in the middle pane while keeping left Sessions sidebar open.
    if (!isAuxiliaryDesktopWindow() && typeof window !== 'undefined' && !window.__hermesInboxBootRouted) {
      window.__hermesInboxBootRouted = true
      const initialPath = currentHashPath()
      if (initialPath === '' || initialPath === '/') {
        host.navigate?.(ATTENTION_PATH)
      }
    }
    log('registered')
  }
}
