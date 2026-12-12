import { host } from '@hermes/plugin-sdk'
import {
  BOTS_PANE_ID,
  INBOX_STYLE_ATTR,
  LANE_DECK_PANE_ID,
  SESSIONS_PANE_ID,
  SINGLE_LEFT_PANEL_KEY,
  THREE_COL_LAYOUT_HEALED_KEY,
  str
} from './client-shared.js'

export const OVERLAY_PATH_RE = /^\/(?:settings|command-center|agents|profiles|cron|webhooks|starmap|session-import)(?:\/|$)/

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
