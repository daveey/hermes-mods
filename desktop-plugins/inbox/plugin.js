/**
 * Hermes Inbox & Unified Attention Inbox:
 * - Left-pane Inbox section + composer action bar for open Inbox proposals & social cards
 * - Full-page Unified Attention Inbox (`/attention`) combining Inbox proposals, social cards,
 *   Aurora human asks / card holds, and active `pr` social drafting sessions into one calm surface.
 *
 * Each Inbox message is a real session (hidden from Recents) whose first message is
 * the proposal; see plugins/inbox/store.py. Data: GET /api/plugins/inbox/items
 * on EVERY gateway (`ctx.rest(path, { connectionId })`), read on load, after each
 * action, and when a gateway pushes `plugin.inbox.changed` {feed, seq} (a card was
 * posted, updated or archived there): only the connection whose /items answer
 * carried that `feed` is read again (coalesced; an unknown feed reads them all).
 * A 5-minute safety poll covers missed pushes and the hub replica; nothing is
 * read while the window is hidden, and one pass runs when it is shown again
 * (a push that arrived while hidden is kept for then).
 *
 * Offline gateways: open cards of a gateway whose live /items read failed (or
 * that this Desktop has no connection for) come from the routed gateway's
 * hub-sync replica (GET /api/plugins/hub-sync/inbox), greyed with "<gw> ·
 * synced Xm ago". Their resolve/task actions and Archive become hub owner
 * requests (POST /api/plugins/hub-sync/request {coll:'inbox', action:'act'|
 * 'archive', base_version}); the card stays, marked pending, until the owner
 * applies it. Prompt / Do it actions need the chat and are not offered there.
 */
import {
  atom,
  COMPOSER_AREAS,
  host,
  SIDEBAR_SECTIONS_AREA,
  SidebarSection,
  SidebarSectionRow,
  TRANSCRIPT_DIRECTIVE_AREA,
  useValue
} from '@hermes/plugin-sdk'
import * as sdk from '@hermes/plugin-sdk'
import { useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'inbox'
// Safety net only: pushes (`plugin.inbox.changed`) drive refreshes. Was a 30 s poll of every gateway + the hub.
const POLL_MS = 5 * 60_000
export const CHANGED_EVENT = 'plugin.inbox.changed'
export const SESSION_PANEL_CHANGED_EVENT = 'plugin.session-panel.changed'
export const ROUTES_AREA = sdk.ROUTES_AREA || 'routes'
export const SIDEBAR_NAV_AREA = sdk.SIDEBAR_NAV_AREA || 'sidebar.nav'
export const PALETTE_AREA = sdk.PALETTE_AREA || 'palette'
export const KEYBINDS_AREA = sdk.KEYBINDS_AREA || 'keybinds'
export const ATTENTION_PATH = '/attention'

// A burst of pushes (a poster updating several cards) becomes one read per connection.
const COALESCE_MS = 400
const FIRST = 5
const STEP = 10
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

export const CALM_SIDEBAR_ATTR = 'data-hermes-calm-sidebar'
export const CALM_SIDEBAR_CSS =
  '[data-slot="session-status-stripe"][data-status-stripe="stuck"], [data-slot="session-status-stripe"][data-status-stripe="attention"] { --session-status-color: var(--color-zinc-400, #a1a1aa) !important; opacity: 0.45; }'

export const VETTING_RANGES = ['1h', '6h', '24h', '7d']
export const VETTING_POLL_MS = 30_000
export const VETTER_TITLEBAR_SPAN = 4
export const VETTER_TOGGLE_EVENT = 'hermes-toggle-vetter'
export const VETTER_SHOW_EVENT = 'hermes-show-vetter'
export const VETTER_STYLE_ATTR = 'data-hermes-vetter-style'
export const VETTING_FILTERS = [
  { id: 'all', label: 'All' },
  { id: 'auto_resolved', label: 'Auto-resolved' },
  { id: 'escalated', label: 'Escalated' },
  { id: 'reapproved', label: 'Re-approved (2×+)' },
  { id: 'needs_check', label: 'Needs spot-check' },
  { id: 'disagreed', label: 'Disagreed' },
  { id: 'failed', label: 'Failed' }
]
const VETTER_CHIP_CSS = [
  `.hermes-vet-tool{width:max-content!important;min-width:calc(${VETTER_TITLEBAR_SPAN}*var(--titlebar-control-size,24px))!important;max-width:240px!important;padding:0 6px!important}`,
  `.hermes-vet-tbchip{display:inline-flex;align-items:center;gap:5px;font-size:11px;font-weight:500;font-variant-numeric:tabular-nums;line-height:1;white-space:nowrap;color:var(--foreground);cursor:pointer}`,
  `.hermes-vet-dot{width:7px;height:7px;border-radius:999px;flex:0 0 auto;display:inline-block}`,
  `.hermes-vet-dot[data-health="healthy"]{background:#22c55e}`,
  `.hermes-vet-dot[data-health="degraded"]{background:#f59e0b}`,
  `.hermes-vet-dot[data-health="unhealthy"]{background:#ef4444}`,
  `.hermes-vet-spark{display:inline-block;vertical-align:middle;color:var(--accent, #22c55e);opacity:0.9}`,
  `.hermes-vet-queue{color:#f59e0b;font-weight:600}`,
  // Hermes Desktop sets `body { -webkit-user-select: none; user-select: none }` app-wide.
  // Opt readable Inbox surfaces back into text selection while keeping action buttons/kbd chrome non-selectable.
  `[data-slot="attention-card-detail"],[data-slot="attention-card-detail"] *,[data-slot="social-card"],[data-slot="social-card"] *,[data-slot="vetter-history-panel"],[data-slot="vetter-history-panel"] *,[data-slot="inbox-bar"],[data-slot="inbox-bar"] *,[data-slot="inbox-editor"],[data-slot="inbox-editor"] *{-webkit-user-select:text;user-select:text}`,
  `[data-slot="attention-card-detail"] button:not([data-slot="social-option"]),[data-slot="attention-card-detail"] button:not([data-slot="social-option"]) *,[data-slot="attention-card-detail"] [role="button"],[data-slot="attention-card-detail"] [role="button"] *,[data-slot="attention-card-detail"] kbd,[data-slot="attention-card-detail"] [data-ui-chrome="true"],[data-slot="attention-card-detail"] [data-ui-chrome="true"] *,[data-slot="social-card"] button:not([data-slot="social-option"]),[data-slot="social-card"] button:not([data-slot="social-option"]) *,[data-slot="vetter-history-panel"] button:not([data-action="vetter-toggle-row"]),[data-slot="vetter-history-panel"] button:not([data-action="vetter-toggle-row"]) *,[data-slot="inbox-bar"] button,[data-slot="inbox-bar"] button *,[data-slot="inbox-editor"] button,[data-slot="inbox-editor"] button *{-webkit-user-select:none;user-select:none}`,
  `[data-slot="attention-ask-choice"]{transition:border-color 120ms ease,background-color 120ms ease}`,
  `[data-slot="attention-ask-choice"]:hover{border-color:color-mix(in srgb,var(--foreground) 24%,var(--border))}`,
  `[data-slot="attention-ask-choice"][data-recommended="true"]:hover{border-color:var(--accent)}`,
  `@media (max-width: 860px){[data-slot="attention-split-view"] [data-slot="attention-ask-choice"]{grid-template-columns:22px minmax(0,1fr)!important}[data-slot="attention-split-view"] [data-slot="attention-ask-choice"]>[data-slot="attention-choice-cta"]{grid-column:2;justify-self:start;margin-top:6px}}`
].join('')

export function syncVetterStyle(enabled) {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function' || !document.head) return null
  const head = document.head
  const selector = `style[${VETTER_STYLE_ATTR}="true"]`
  let existing = typeof head.querySelector === 'function' ? head.querySelector(selector) : null
  if (!existing && Array.isArray(head.children)) {
    existing = head.children.find(n => n && (n.getAttribute?.(VETTER_STYLE_ATTR) === 'true' || n.dataset?.hermesVetterStyle === 'true')) || null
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
    existing.textContent = VETTER_CHIP_CSS
    return existing
  }
  const el = document.createElement('style')
  el.setAttribute?.(VETTER_STYLE_ATTR, 'true')
  if (el.dataset) el.dataset.hermesVetterStyle = 'true'
  el.textContent = VETTER_CHIP_CSS
  head.appendChild?.(el)
  return el
}

const str = v => (typeof v === 'string' ? v : v == null ? '' : String(v))
const firstLine = v => str(v).split('\n').map(s => s.trim()).find(Boolean) || ''
const log = (...a) => console.info(`[${ID}]`, ...a)

const isHidden = () => typeof document !== 'undefined' && !!document.hidden

/** Mount or remove the Calm Sidebar `<style>` tag without touching JS observation atoms. */
export function syncCalmSidebarStyle(enabled) {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function' || !document.head) return null
  const head = document.head
  const selector = `style[${CALM_SIDEBAR_ATTR}="true"]`
  let existing = typeof head.querySelector === 'function' ? head.querySelector(selector) : null
  if (!existing && Array.isArray(head.children)) {
    existing = head.children.find(n => n && (n.getAttribute?.(CALM_SIDEBAR_ATTR) === 'true' || n.dataset?.hermesCalmSidebar === 'true')) || null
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
    existing.textContent = CALM_SIDEBAR_CSS
    return existing
  }
  const el = document.createElement('style')
  el.setAttribute?.(CALM_SIDEBAR_ATTR, 'true')
  if (el.dataset) el.dataset.hermesCalmSidebar = 'true'
  el.textContent = CALM_SIDEBAR_CSS
  head.appendChild?.(el)
  return el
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

/** Core session path, scoped to the item's profile. */
export function sessionPath(item) {
  const p = item.profile && item.profile !== 'default' ? `?profile=${encodeURIComponent(item.profile)}` : ''
  return `/api/sessions/${encodeURIComponent(item.session_id)}${p}`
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

/** Row-hover buttons besides Archive: `row: true` actions that need no input. */
export function rowActions(item) {
  return Array.isArray(item && item.actions)
    ? item.actions.filter(a => a && a.row && (a.kind === 'resolve' || a.kind === 'task') && !a.input && a.id !== 'archive')
    : []
}

/** The buttons ⌥1…⌥9 run, in bar order: every bar action but Archive (⌘⇧A). */
export function keyActions(item, selected) {
  return socialBarActions(item, selected).filter(a => a.kind !== 'archive').slice(0, 9)
}

/** Key hint shown on a bar button; '' for buttons without one. */
export function keyHint(item, action, mac = IS_MAC, selected) {
  if (action.kind === 'archive') return mac ? '⌘⇧A' : 'Ctrl+Shift+A'
  const n = keyActions(item, selected).findIndex(a => a.id === action.id) + 1
  return n ? (mac ? `⌥${n}` : `Alt+${n}`) : ''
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

// ComposerPrimitive.Root cancels left mousedown on non-interactive children (`preventDefault` + focus editor).
// Stop propagation at composer-mounted frames so text inside them stays drag-selectable.
export const keepTextSelectable = e => { e?.stopPropagation?.() }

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

/** Select all readable card text inside the active Attention Inbox stage or stream container. */
export function selectAttentionStageText(pageEl) {
  if (!pageEl || typeof pageEl.querySelector !== 'function') return false
  const scope = pageEl.querySelector('[data-slot="attention-stage"] [data-slot="attention-card-detail"], [data-slot="attention-stream-view"]')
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

/** Whether a keydown may run a card action: not already claimed, not typed
 *  into an editable outside the chat surface (the composer is inside it), not
 *  in a dialog or terminal. */
export function keyTargetAllowed(e) {
  if (!e || e.defaultPrevented) return false
  const t = e.target
  const closest = sel => (t && typeof t.closest === 'function' ? t.closest(sel) : null)
  if (closest('[role="dialog"], [role="alertdialog"], [data-terminal], [data-interactive-terminal], [data-slot="inbox-editor"], [data-slot="attention-inbox-page"]')) return false
  return !isEditable(t) || !!closest('[data-chat-surface]')
}

// What ⌥1…⌥9 type on a US Mac layout; Alt+digit elsewhere reports the digit.
const US_OPTION_DIGITS = '¡™£¢∞§¶•ª'

/** In an editable (the composer), claim ⌥n only when it would type the US
 *  Option character or the digit itself: on German/French/Nordic layouts ⌥5…⌥9
 *  type [ ] | { } @ ~, which must keep reaching the composer. */
export function keyCharAllowed(e, n) {
  if (!isEditable(e && e.target)) return true
  const k = str(e.key)
  return k === String(n) || k === US_OPTION_DIGITS[n - 1]
}

// The card bar is on screen (not on Settings or another non-chat route).
// Without a DOM (tests) there is nothing to check.
const barShown = () =>
  typeof document === 'undefined' || typeof document.querySelector !== 'function' || !!document.querySelector('[data-slot="inbox-bar"]')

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

const WORKING_SESSION_FOOTER_RE = /\n{1,3}\*\*Working session\*\*\s*\n\s*`?[a-zA-Z0-9_:-]+`?\s*$/i
const BOILERPLATE_ASK_RE = /^(?:hold \([^)]+\) requires human action|required human step to unblock waiting work|recommended (?:default )?(?:option|action) to unblock waiting work|recommended action proposed by hermes|worker validated preconditions before escalating to you|circuit\s+breaker\s+tripped\b[\s\S]*?(?:only\s+you\s+can|review\s+(?:prior\s+runs|thread|card\s+state)|approve\s+a\s+(?:budget|token))\b[\s\S]*|only\s+(?:you|a\s+human(?:\s+actor)?|david|the\s+owner)\s+can\s+(?:(?:extend|raise|bump)\s+(?:caps|max_runs|max_comments|budget|tokens)|clear\s+(?:a\s+)?[^\n]*?(?:circuit[- ]breaker|hold)|override\s+caps)[^\n]*|card\s+(?:exhausted\s+automatic\s+retries|reached\s+max\s+(?:runs|comments|budget|tokens))[^\n]*|deadline\s+elapsed\s+\d+\/\d+\s+consecutive\s+times[^\n]*)\.?$/i
const STANDALONE_MIXED_SHA_RE = /(?<![0-9A-Za-z_-])(?=[0-9a-fA-F]{16,40}(?![0-9A-Za-z_-]))(?=[0-9a-fA-F]*[0-9])(?=[0-9a-fA-F]*[a-fA-F])([0-9a-fA-F]{16,40})(?![0-9A-Za-z_-])/g
const NOISY_RUN_PREFIX_RE = /(?:^|(?<=:\s))NOT\s+COMPLETE;\s*NO\s+HOST\s+RECOVERY\s+EXECUTED\.?\s*/gi
const GENERIC_CB_PROMPT_RE = /^circuit\s+breaker\s+tripped:\s*card\s+reached\s+max\b[^\n]*\boverride\b[^\n]*$/i

function shortenMixedHexShas(value) {
  const s = str(value)
  if (!s) return ''
  return s
    .split(/(https?:\/\/\S+)/gi)
    .map((part, idx) => (idx % 2 === 1 ? part : part.replace(STANDALONE_MIXED_SHA_RE, m => m.slice(0, 8))))
    .join('')
}

function cleanAskText(value) {
  return shortenMixedHexShas(
    str(value)
      .replace(/\r\n/g, '\n')
      .replace(WORKING_SESSION_FOOTER_RE, '')
      .replace(/\*\*([^*\n]+)\*\*/g, '$1')
      .replace(/^\s*Situation:\s*/i, '')
      .replace(NOISY_RUN_PREFIX_RE, '')
  ).trim()
}

function isExtensionChoiceItem(c) {
  if (!c || typeof c !== 'object') return false
  const act = str(c.action || c.choice_action).trim().toLowerCase()
  if (act === 'retry' || act === 'raise_caps') return true
  const cid = str(c.id || c.choice_id).trim().toLowerCase()
  if (['retry', 'extend', 'extend_caps', 'raise_caps', 'bump_caps'].includes(cid)) return true
  return /\b(?:extend\s+caps|raise\s+(?:caps|max_runs|max_comments|budget))\b/i.test(str(c.label || ''))
}

function defaultChoiceConsequence(id, label, action) {
  const act = str(action).trim().toLowerCase()
  const cid = str(id).trim().toLowerCase()
  const lbl = str(label).trim().toLowerCase()
  if (act === 'raise_caps' || (act === 'retry' && /extend\s+caps/.test(lbl)) || cid === 'extend' || cid === 'extend_caps') {
    return 'Raises card caps and immediately queues a new worker run.'
  }
  if (act === 'retry' || cid === 'retry') {
    return /extend\s+caps/.test(lbl)
      ? 'Raises card caps and immediately queues a new worker run.'
      : 'Clears the hold and immediately queues a fresh retry run.'
  }
  if (act === 'release' || cid === 'release' || cid === 'release_guidance') {
    return 'Unblocks the card so you can steer scope or add guidance first.'
  }
  if (act === 'archive' || cid === 'archive') {
    return 'Stops work and archives this card without running again.'
  }
  return ''
}

function normalizeCompareLine(line) {
  return cleanAskText(line)
    .replace(/^\s*(?:[-*•]|\d+[.)])\s*/, '')
    .replace(/\s+/g, ' ')
    .trim()
    .toLowerCase()
}

function isBoilerplateAskText(value, title = '') {
  const s = cleanAskText(value)
  if (!s) return true
  if (BOILERPLATE_ASK_RE.test(s)) return true
  const t = cleanAskText(title)
  return Boolean(t && s.toLowerCase() === t.toLowerCase())
}

function splitTriedFromWhy(text) {
  const raw = cleanAskText(text)
  if (!raw) return { tried: '', rest: '' }
  const match = raw.match(/^(?:What\s+Hermes\s+(?:already\s+)?tried|Tried):\s*([^\n]+)(?:\n+([\s\S]*))?$/i)
  if (!match) return { tried: '', rest: raw }
  const triedLine = str(match[1]).trim()
  const after = str(match[2] || '').trim()
  if (after) return { tried: triedLine, rest: after }
  // Inline "Tried: X. Next sentence..." -> keep second part if distinct sentence exists after Evidence/Tried
  return { tried: triedLine, rest: '' }
}

function summarizePeekAssistant(peekMessages) {
  const msgs = Array.isArray(peekMessages) ? peekMessages : []
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i]
    if (!m || str(m.role).toLowerCase() !== 'assistant') continue
    const content = cleanAskText(m.content ?? m.text ?? '')
    if (!content || content.startsWith('[tool_calls]')) continue
    const firstPara = content.split(/\n{2,}/).map(s => s.trim()).find(Boolean) || content
    return firstPara.length > 260 ? `${firstPara.slice(0, 257).trimEnd()}…` : firstPara
  }
  return ''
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
  const interaction = str(ask.interaction || '').trim().toLowerCase()
  const isHandsOn =
    HANDSON_ASK_KINDS.has(askKind) ||
    HANDSON_HOLD_KINDS.has(holdKind) ||
    HANDSON_HOLD_KINDS.has(askKind) ||
    interaction === 'physical' ||
    interaction === 'credential'
  const category = isHandsOn ? 'handson' : 'decisions'

  const archetypeLabel = isHandsOn
    ? (holdKind === 'auth_revoked' || askKind === 'auth_revoked'
        ? 'Auth / Credential'
        : holdKind === 'capability_tcc' || askKind === 'capability_tcc'
          ? 'System Permission'
          : 'Hands-On Step')
    : askKind === 'pr_approval'
      ? 'PR Approval'
      : cardId && !askId
        ? 'Card Hold'
        : str(ask.type_label).trim() || 'Decision'

  const lane = str(ask.lane || ask.repo || ask.board || ask.aliases?.[0]?.board || 'default').trim() || 'default'
  const origin = cardId
    ? `${lane} · ${cardId}`
    : str(ask.session_title).trim() || sessionId || lane

  const unblocksCount = Number(ask.unblocks_count ?? ask.unblocksCount ?? 0) || 0
  const impact = unblocksCount > 0
    ? `Unblocks ${unblocksCount} card${unblocksCount === 1 ? '' : 's'}`
    : askKind === 'pr_approval'
      ? 'Ready to merge'
      : 'Waiting on you'

  const title = cleanAskText(ask.title || firstLine(ask.question) || (cardId ? `Card ${cardId}` : 'Needs your decision'))
  const question = cleanAskText(ask.question || '')
  const peekMessages = Array.isArray(ask.peek_messages) ? ask.peek_messages : []
  const rawChoices = Array.isArray(ask.choices) ? ask.choices : []
  const explicitRecChoiceId = str(ask.recommended_choice_id || '').trim()
  const upRecChoiceId = str(ask.recommendation?.choice_id || ask.recommendation?.id || '').trim()
  const hasExplicitChoiceFlag = rawChoices.some(c => c && typeof c === 'object' && c.recommended === true)

  const rawWhatChanges = cleanAskText(ask.what_changes || ask.context?.what_changes || ask.recommendation?.what_changes || '')
  const whatChanges = !isBoilerplateAskText(rawWhatChanges, title) ? rawWhatChanges : ''
  const rawWhyExtend = cleanAskText(
    ask.why_extend_over_alternatives ||
    ask.context?.why_extend_over_alternatives ||
    ask.recommendation?.why_extend_over_alternatives ||
    ''
  )
  const whyExtendOverAlternatives = !isBoilerplateAskText(rawWhyExtend, title) ? rawWhyExtend : ''

  const rawWhyHuman = cleanAskText(ask.why_human || '')
  const rawRecWhy = cleanAskText(ask.recommendation_why || ask.recommendation_reason || ask.recommendation?.why || ask.recommendation?.reason || '')
  const whyHumanSplit = splitTriedFromWhy(rawWhyHuman)
  const recWhySplit = splitTriedFromWhy(rawRecWhy)
  const recOnlyReason = !isBoilerplateAskText(recWhySplit.rest, title) ? recWhySplit.rest : ''

  // Never auto-promote an unvetted retry/extend choice when neither explicit recommendation nor extension rationale exists.
  const hasJustificationForExtend = Boolean(whatChanges || whyExtendOverAlternatives || recOnlyReason || explicitRecChoiceId || hasExplicitChoiceFlag)
  const effectiveRecChoiceId = (() => {
    if (explicitRecChoiceId) return explicitRecChoiceId
    if (hasExplicitChoiceFlag) return ''
    if (upRecChoiceId) {
      const upMatch = rawChoices.find(c => c && str(c.id || c.choice_id).trim() === upRecChoiceId)
      if (upMatch && isExtensionChoiceItem(upMatch) && !hasJustificationForExtend) {
        const rel = rawChoices.find(c => {
          const cid = str(c?.id || c?.choice_id).trim().toLowerCase()
          const act = str(c?.action || c?.choice_action).trim().toLowerCase()
          return cid === 'release' || cid === 'release_guidance' || act === 'release'
        })
        if (rel) return str(rel.id || rel.choice_id).trim()
      }
      return upRecChoiceId
    }
    return ''
  })()

  const choices = rawChoices
    .filter(c => c && typeof c === 'object' && str(c.id || c.choice_id).trim())
    .map(c => {
      const id = str(c.id || c.choice_id).trim()
      const label = str(c.label || c.name || c.title || id).trim() || id
      const action = str(c.action || c.choice_action || '').trim()
      const explicitConsequence = cleanAskText(c.consequence || c.description || c.explain || c.detail || '')
      const consequence = explicitConsequence || defaultChoiceConsequence(id, label, action)
      const rawReason = cleanAskText(c.reason || '')
      return {
        id,
        choice_id: id,
        label,
        consequence,
        hasExplicitConsequence: Boolean(explicitConsequence),
        cost_estimate: str(c.cost_estimate || '').trim(),
        reason: rawReason && rawReason.toLowerCase() !== consequence.toLowerCase() ? rawReason : '',
        action,
        effect: str(c.effect || '').trim(),
        recommended: Boolean(c.recommended || (effectiveRecChoiceId && id === effectiveRecChoiceId))
      }
    })

  const situationRaw = cleanAskText(ask.situation || ask.scope?.markdown || question || title || 'Worker needs your input to continue.')
  const situationSplit = splitTriedFromWhy(situationRaw)
  let situation = situationSplit.rest || situationRaw
  let extractedRunsTried = ''
  const explicitTried = cleanAskText(ask.tried || '')
  if (!explicitTried && situation.includes('\n')) {
    const sitLines = situation.split('\n').map(l => l.trim()).filter(Boolean)
    const runLines = sitLines.filter(l => /^(?:[-*•]\s*)?Runs\s+\d+\/\d+\b/i.test(l))
    const otherLines = sitLines.filter(l => !/^(?:[-*•]\s*)?Runs\s+\d+\/\d+\b/i.test(l))
    if (runLines.length > 0 && otherLines.length > 0) {
      extractedRunsTried = runLines.map(l => l.replace(/^(?:[-*•]\s*)/, '')).join('\n')
      situation = otherLines.map(l => l.replace(/^(?:[-*•]\s*)/, '')).join('\n')
    }
  }

  const triedCandidate =
    (!isBoilerplateAskText(explicitTried, title) ? explicitTried : '') ||
    extractedRunsTried ||
    recWhySplit.tried ||
    whyHumanSplit.tried ||
    situationSplit.tried ||
    summarizePeekAssistant(peekMessages)
  const tried = !isBoilerplateAskText(triedCandidate, title) ? triedCandidate : ''

  // Deduplicate any digest lines in `question` that already appear in `situation` or `tried`.
  const knownBriefLines = new Set(
    [...situation.split('\n'), ...tried.split('\n')]
      .map(normalizeCompareLine)
      .filter(Boolean)
  )
  const dedupedQuestionLines = question
    .split('\n')
    .map(l => l.trim())
    .filter(l => {
      if (!l) return false
      const norm = normalizeCompareLine(l)
      if (!norm || knownBriefLines.has(norm)) return false
      for (const known of knownBriefLines) {
        if (known.length >= 24 && (known.includes(norm) || norm.includes(known))) return false
      }
      return true
    })
  const dedupedQuestion = dedupedQuestionLines.join('\n').trim()

  const concreteWhyCandidate =
    whyExtendOverAlternatives ||
    recOnlyReason ||
    (!isBoilerplateAskText(ask.unblock_effect, title) ? cleanAskText(ask.unblock_effect) : '') ||
    (!isBoilerplateAskText(whyHumanSplit.rest, title) ? whyHumanSplit.rest : '') ||
    (!isBoilerplateAskText(dedupedQuestion, title) && !GENERIC_CB_PROMPT_RE.test(dedupedQuestion) ? firstLine(dedupedQuestion) : '') ||
    (!isBoilerplateAskText(situation, title) ? firstLine(situation) : '') ||
    (tried ? firstLine(tried) : '')

  let pickedChoice = choices.find(c => c.recommended) || null
  if (!pickedChoice && choices.length > 0) {
    if (isExtensionChoiceItem(choices[0]) && !hasJustificationForExtend) {
      pickedChoice =
        choices.find(c => {
          const cid = c.id.toLowerCase()
          const act = c.action.toLowerCase()
          return cid === 'release' || cid === 'release_guidance' || act === 'release'
        }) || choices[0]
    } else {
      pickedChoice = choices[0]
    }
  }

  let recommended
  if (pickedChoice) {
    const pickedIsExt = isExtensionChoiceItem(pickedChoice)
    const fallbackWhy = pickedIsExt
      ? (
          whyExtendOverAlternatives ||
          recOnlyReason ||
          (!hasJustificationForExtend
            ? 'No explanation was provided for why extending beats releasing with guidance or archiving — check What Hermes Already Tried before restarting.'
            : str(pickedChoice.consequence || '').trim() || concreteWhyCandidate)
        )
      : (
          (!hasJustificationForExtend && choices.some(isExtensionChoiceItem) && !recOnlyReason)
            ? 'No change since the last run was recorded — steer with guidance rather than restarting against the same state.'
            : (recOnlyReason || str(pickedChoice.consequence || '').trim() || concreteWhyCandidate || 'Recommended option to unblock waiting work.')
        )
    const fallbackRec = {
      id: pickedChoice.id,
      choice_id: pickedChoice.id,
      action: pickedChoice.action,
      label: pickedChoice.label,
      why: fallbackWhy
    }
    const useUpstreamRec =
      ask.recommendation &&
      typeof ask.recommendation === 'object' &&
      (!effectiveRecChoiceId || str(ask.recommendation.choice_id || ask.recommendation.id || '').trim() === pickedChoice.id)
    recommended = ensureRecommended(useUpstreamRec ? ask.recommendation : null, fallbackRec)
    if (isBoilerplateAskText(recommended.why, title)) {
      recommended = { ...recommended, why: fallbackRec.why }
    }
    if (pickedIsExt && whyExtendOverAlternatives) {
      recommended = { ...recommended, why: whyExtendOverAlternatives }
    }
  } else if (isHandsOn) {
    const rawLabel = cleanAskText(ask.recommendation?.label || ask.unblock_effect || ask.action_label || '')
    const conciseLabel =
      rawLabel && rawLabel.toLowerCase() !== title.toLowerCase() && rawLabel.length <= 64
        ? rawLabel
        : 'Mark step done & unblock'
    recommended = {
      id: str(ask.recommendation?.choice_id || ask.recommendation?.id || 'release').trim() || 'release',
      choice_id: str(ask.recommendation?.choice_id || '').trim() || null,
      action: 'release',
      label: conciseLabel,
      why: concreteWhyCandidate || 'Complete this hands-on step so the worker can resume.'
    }
  } else {
    const upRec = ask.recommendation && typeof ask.recommendation === 'object' ? ask.recommendation : {}
    const upCid = str(upRec.choice_id || '').trim() || null
    const upLabel = cleanAskText(upRec.label || '')
    const hasCustomLabel = Boolean(upCid || (upLabel && upLabel.toLowerCase() !== title.toLowerCase() && upLabel.length <= 64))
    recommended = hasCustomLabel
      ? {
          id: str(upCid || upRec.id || 'approve').trim() || 'approve',
          choice_id: upCid,
          action: str(upRec.action || 'answer').trim() || 'answer',
          label: upLabel || 'Approve & unblock',
          why: concreteWhyCandidate || 'Unblocks the waiting worker so execution can resume.'
        }
      : {
          id: 'open_nuance',
          choice_id: null,
          action: 'open_nuance',
          label: 'Reply with guidance',
          why: concreteWhyCandidate || 'Needs your short direction or override to unblock waiting work.'
        }
  }

  const ifSkipped = cleanAskText(ask.if_skipped || ask.archive_effect || 'Card remains parked waiting on your input.')
  const command = str(ask.command || ask.step_command || ask.context?.command || '').trim()
  const rawStepsArr =
    [ask.steps, ask.context?.steps, ask.user_steps, ask.context?.user_steps].find(
      arr => Array.isArray(arr) && arr.length > 0
    ) || []
  const explicitStepList = rawStepsArr
    .map(s => (typeof s === 'string' ? s : str(s?.text || s?.step || s?.label || '')))
    .map(s => cleanAskText(s).replace(/^\s*(?:\d+[.)]\s+|[-*•]\s+)/, '').trim())
    .filter(Boolean)
  const explicitInstructions = cleanAskText(ask.instructions || ask.context?.instructions || ask.action || '')
  const isGenericCbPrompt = choices.length >= 2 && GENERIC_CB_PROMPT_RE.test(dedupedQuestion)
  const questionDistinctFromBrief = Boolean(
    dedupedQuestion &&
    !isGenericCbPrompt &&
    !isBoilerplateAskText(dedupedQuestion, title) &&
    dedupedQuestion.toLowerCase() !== title.toLowerCase() &&
    dedupedQuestion.toLowerCase() !== situation.toLowerCase() &&
    !situation.toLowerCase().includes(dedupedQuestion.toLowerCase())
  )
  const stepInstructions =
    explicitInstructions ||
    (explicitStepList.length ? explicitStepList.map((s, i) => `${i + 1}. ${s}`).join('\n') : '') ||
    (isHandsOn && dedupedQuestion ? dedupedQuestion : '')
  const actionQuestion = !stepInstructions && questionDistinctFromBrief ? dedupedQuestion : ''
  const isExtensionRecommended = Boolean(
    pickedChoice &&
    isExtensionChoiceItem(pickedChoice) &&
    str(recommended?.choice_id || recommended?.id || '').trim() === pickedChoice.id
  )
  const numberedSource = stepInstructions || actionQuestion
  const parsedNumberedSteps = !explicitStepList.length && numberedSource
    ? (() => {
        const lines = numberedSource.split(/\r?\n/).map(l => l.trim()).filter(Boolean)
        if (lines.length >= 2 && lines.every(l => /^(?:\d+[.)]\s+|[-*•]\s+)/.test(l))) {
          return lines.map(l => l.replace(/^(?:\d+[.)]\s+|[-*•]\s+)/, '').trim()).filter(Boolean)
        }
        return []
      })()
    : []
  const stepList = explicitStepList.length ? explicitStepList : parsedNumberedSteps
  const workerSessionId = str(ask.worker_session_id || '').trim() || null
  const peekSessionId = str(ask.peek_session_id || workerSessionId || sessionId).trim()
  const updatedAt = toUnixSec(ask.updated_at ?? ask.created_at)
  const createdAt = toUnixSec(ask.created_at ?? ask.updated_at)
  const dedupe = askDedupeKey(ask) || `${gw}:${sessionId}`

  return {
    uid: `ask:${dedupe}`,
    kind: 'ask',
    category,
    archetypeLabel,
    gateway: gw,
    profile,
    session_id: sessionId,
    ask_id: askId,
    card_id: cardId,
    requestId,
    ask_kind: askKind,
    hold_kind: holdKind,
    title,
    question,
    origin,
    impact,
    unblocksCount,
    choices,
    recommended,
    isExtensionRecommended,
    whatChanges,
    whyExtendOverAlternatives,
    command,
    stepInstructions,
    stepList,
    actionQuestion,
    situation,
    tried,
    ifSkipped,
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
}

function normalizeSocialSessionEntry(s) {
  const gw = str(s.gateway || LOCAL)
  const profile = str(s.profile || 'default')
  const sid = str(s.session_id || s.id).trim()
  const drafting = !!s.drafting
  const archetypeLabel = drafting ? 'Tweet Session · Drafting…' : 'Tweet Session'
  const recommended = ensureRecommended(s.recommended, {
    id: 'riff',
    choice_id: 'riff',
    label: 'Review & steer draft inline',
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

// ── hub-sync replica (offline gateways) ─────────────────────────────────────

const HUB_NAMES_KEY = 'hermes.desktop.hubGatewayNames.v1' // connection id -> hub gateway name (core store/hub-sync.ts)
const HUB_ACTION_KINDS = new Set(['resolve', 'task']) // prompt actions need the chat on its own gateway

function storedHubNames() {
  try {
    return JSON.parse((typeof localStorage !== 'undefined' && localStorage.getItem(HUB_NAMES_KEY)) || '{}') || {}
  } catch {
    return {}
  }
}

export function isPending(item) {
  return Array.isArray(item && item.pending) && item.pending.some(p => p && (p.state === 'local' || p.state === 'queued'))
}

export function syncedAgo(sec, nowMs = Date.now()) {
  const a = ago(sec, nowMs)
  return !a ? 'never synced' : a === 'now' ? 'synced just now' : `synced ${a} ago`
}

/** Replica rows -> inbox items. `liveNames`: hub names of gateways answered live
 *  (their own list is primary); `connFor(name)`: registry connection id or null. */
export function hubInboxItems(rows, liveNames, connFor) {
  const out = []
  for (const r of Array.isArray(rows) ? rows : []) {
    if (!r || r.local || !r.session_id || !r.gateway || liveNames.has(r.gateway)) continue
    if (r.state !== 'open' && r.state !== 'queuing') continue
    out.push({
      ...r,
      gateway: connFor(r.gateway) || `hub:${r.gateway}`,
      profile: r.profile || 'default',
      unread: false,
      actions: (Array.isArray(r.actions) ? r.actions : []).filter(a => a && a.id && HUB_ACTION_KINDS.has(a.kind)),
      hub: { gateway: r.gateway, key: r.key, version: r.version ?? null, synced_at: r.synced_at ?? null }
    })
  }
  return out
}

/** Sidebar row meta: replica cards show their sync age (or pending). */
export function rowMeta(item, nowMs = Date.now()) {
  if (item && item.hub) return isPending(item) ? 'pending' : `${item.hub.gateway} · ${syncedAgo(item.hub.synced_at, nowMs)}`
  return [ago(item.updated_at, nowMs), posterShort(item.poster)].filter(Boolean).join(' · ')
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

// ── Auto-Vetter pure helpers (exported for tests) ───────────────────────────

function finiteNum(v) {
  if (v == null || v === '') return null
  const n = Number(v)
  return Number.isFinite(n) ? n : null
}

function pctNum(pctVal, rateVal) {
  const p = finiteNum(pctVal)
  if (p != null) return p
  const r = finiteNum(rateVal)
  if (r != null) return r <= 1 ? r * 100 : r
  return null
}

export function vettingQueueCounts(summary) {
  const q = summary && typeof summary.queue === 'object' && summary.queue ? summary.queue : {}
  const queued = finiteNum(q.queued ?? summary?.queued) || 0
  const inFlight = finiteNum(q.in_flight ?? summary?.in_flight) || 0
  return { queued, inFlight, total: queued + inFlight }
}

export function formatVetRate(summary, { loading = false, error = null } = {}) {
  if (!summary || typeof summary !== 'object') return '— vet/m'
  if (loading && !summary) return '— vet/m'
  if (error && !summary) return '— vet/m'
  const raw = finiteNum(
    summary.rate_per_min ??
    summary.vet_per_min ??
    summary.vets_per_min ??
    summary.rolling_rate_per_min ??
    summary.auto_resolved_per_min
  )
  if (raw == null) return '— vet/m'
  if (raw <= 0) return '0 vet/m'
  const txt = raw < 10 ? raw.toFixed(2) : raw < 100 ? raw.toFixed(1) : String(Math.round(raw))
  return `${txt} vet/m`
}

export function vettingHealthStatus(summary, { error = null } = {}) {
  if (error && !summary) return 'unhealthy'
  if (!summary || typeof summary !== 'object') return 'degraded'
  const raw = str(
    typeof summary.health === 'string'
      ? summary.health
      : summary.health?.status ?? summary.health_status ?? summary.status
  ).trim().toLowerCase()
  if (raw === 'healthy' || raw === 'ok' || raw === 'green') return 'healthy'
  if (raw === 'degraded' || raw === 'warn' || raw === 'warning' || raw === 'amber') return 'degraded'
  if (raw === 'unhealthy' || raw === 'error' || raw === 'down' || raw === 'red') return 'unhealthy'
  const total = finiteNum(summary.total ?? summary.total_runs) || 0
  const failed = finiteNum(summary.failed ?? summary.failed_count) || 0
  const { total: qTotal } = vettingQueueCounts(summary)
  if (total > 0 && failed / total >= 0.25) return 'unhealthy'
  if (failed > 0 || qTotal >= 10) return 'degraded'
  return 'healthy'
}

export function vettingSparkValues(summary) {
  if (!summary || typeof summary !== 'object') return []
  const raw = summary.sparkline ?? summary.spark ?? summary.buckets ?? summary.series
  if (!Array.isArray(raw) || !raw.length) return []
  return raw.map(item => {
    if (typeof item === 'number') return Number.isFinite(item) ? item : 0
    if (item && typeof item === 'object') {
      return finiteNum(item.auto_resolved ?? item.resolved ?? item.count ?? item.value ?? item.rate) || 0
    }
    return 0
  })
}

export function formatVetTokens(n) {
  const v = finiteNum(n)
  if (v == null) return '—'
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`
  if (v >= 1_000) return `${(v / 1_000).toFixed(1)}k`
  return String(Math.round(v))
}

export function formatVetCost(usd) {
  const v = finiteNum(usd)
  if (v == null) return '—'
  if (v === 0) return '$0.00'
  if (v < 0.01) return `$${v.toFixed(4)}`
  if (v < 1) return `$${v.toFixed(3)}`
  return `$${v.toFixed(2)}`
}

export function formatVetLatency(ms, sec = null) {
  const s = sec != null ? finiteNum(sec) : (finiteNum(ms) != null ? finiteNum(ms) / 1000 : null)
  if (s == null) return '—'
  if (s < 1) return `${Math.round(s * 1000)}ms`
  if (s < 60) return `${s < 10 ? s.toFixed(1) : Math.round(s)}s`
  const m = Math.floor(s / 60)
  const rem = Math.round(s % 60)
  return rem ? `${m}m${rem}s` : `${m}m`
}

export function formatVetPct(v) {
  const n = finiteNum(v)
  if (n == null) return '—'
  return `${Math.round(n)}%`
}

export function extractVettingMetrics(summary) {
  if (!summary || typeof summary !== 'object') {
    return {
      total: 0, autoResolved: 0, escalated: 0, failed: 0, deflectionPct: null,
      queued: 0, inFlight: 0, p50Ms: null, p50Sec: null,
      totalTokens: null, costUsd: null, avgTokens: null, avgCostUsd: null,
      stickRatePct: null, reapprovedCount: 0,
      agreementPct: null, agreedCount: 0, disagreedCount: 0
    }
  }
  const totals = summary.totals && typeof summary.totals === 'object' ? summary.totals : {}
  const spend = summary.spend && typeof summary.spend === 'object' ? summary.spend : (summary.tokens && typeof summary.tokens === 'object' ? summary.tokens : {})
  const latency = summary.latency && typeof summary.latency === 'object' ? summary.latency : {}
  const fb = summary.feedback && typeof summary.feedback === 'object' ? summary.feedback : {}

  const autoResolved = finiteNum(totals.auto_resolved ?? summary.auto_resolved ?? summary.resolved_count) ?? 0
  const escalated = finiteNum(totals.escalated ?? summary.escalated ?? summary.escalated_count) ?? 0
  const failed = finiteNum(totals.failed ?? summary.failed ?? summary.failed_count) ?? 0
  const total = finiteNum(totals.total ?? summary.total ?? summary.total_runs) ?? (autoResolved + escalated + failed)
  const deflectionPct = pctNum(
    totals.deflection_pct ?? summary.deflection_pct ?? summary.auto_resolved_pct,
    summary.deflection_rate ?? (total > 0 ? autoResolved / total : null)
  )
  const { queued, inFlight } = vettingQueueCounts(summary)
  const p50Ms = finiteNum(latency.p50_ms ?? summary.p50_latency_ms ?? summary.latency_p50_ms)
  const p50Sec = finiteNum(latency.p50_s ?? summary.p50_latency_s ?? summary.latency_p50_s)
  const totalTokens = finiteNum(spend.total_tokens ?? summary.total_tokens ?? spend.total)
  const costUsd = finiteNum(spend.cost_usd ?? summary.cost_usd ?? summary.total_cost_usd)
  const avgTokens = finiteNum(spend.avg_tokens_per_decision ?? summary.avg_tokens_per_decision ?? summary.avg_tokens ?? spend.avg_per_decision)
    ?? (totalTokens != null && total > 0 ? totalTokens / total : null)
  const avgCostUsd = finiteNum(spend.avg_cost_usd_per_decision ?? summary.avg_cost_per_decision_usd ?? summary.avg_cost_usd ?? spend.avg_cost_usd)
    ?? (costUsd != null && total > 0 ? costUsd / total : null)
  const stickRatePct = pctNum(totals.stick_rate_pct ?? summary.stick_rate_pct, summary.stick_rate)
  const reapprovedCount = finiteNum(totals.reapproved_2plus_cards ?? summary.reapproved_2plus_cards ?? summary.reapproved_count ?? summary.re_approved_count) ?? 0
  const agreedCount = finiteNum(totals.agreed ?? summary.agreed_count ?? fb.agreed ?? fb.agree) ?? 0
  const disagreedCount = finiteNum(totals.disagreed ?? summary.disagreed_count ?? fb.disagreed ?? fb.disagree) ?? 0
  const fbTotal = agreedCount + disagreedCount
  const agreementPct = pctNum(
    totals.agreement_pct ?? summary.agreement_pct ?? fb.agreement_pct,
    summary.agreement_rate ?? fb.agreement_rate ?? (fbTotal > 0 ? agreedCount / fbTotal : null)
  )
  return {
    total, autoResolved, escalated, failed, deflectionPct,
    queued, inFlight, p50Ms, p50Sec,
    totalTokens, costUsd, avgTokens, avgCostUsd,
    stickRatePct, reapprovedCount,
    agreementPct, agreedCount, disagreedCount
  }
}

export function vettingTooltipText(summary, { loading = false, error = null } = {}) {
  if (error && !summary) return `Auto-Vetter unavailable: ${str(error).slice(0, 120)}`
  if (!summary) return loading ? 'Auto-Vetter: loading…' : 'Auto-Vetter: no data yet (click for history)'
  const m = extractVettingMetrics(summary)
  const parts = [
    `Auto-Vetter`,
    `Deflection: ${formatVetPct(m.deflectionPct)}`,
    `Tokens: ${formatVetTokens(m.totalTokens)} (${formatVetCost(m.costUsd)})`,
    `p50: ${formatVetLatency(m.p50Ms, m.p50Sec)}`,
    `Stick rate: ${formatVetPct(m.stickRatePct)}`
  ]
  return parts.join(' · ')
}

export function vettingOutcomeMeta(run) {
  const outcomeRaw = str(run?.outcome ?? run?.decision ?? run?.status ?? '').trim().toLowerCase()
  const actionRaw = str(run?.action_taken ?? run?.action ?? '').trim().toLowerCase()
  const raw = (outcomeRaw === 'auto_resolved' || outcomeRaw === 'resolved') && actionRaw ? actionRaw : (outcomeRaw || actionRaw)
  if (raw === 'approved' || raw === 'approve' || raw === 'auto_approved' || raw === 'auto_resolved' || raw === 'resolved' || raw === 'answer' || raw === 'decide') {
    return { label: 'Approved', tone: 'green' }
  }
  if (raw === 'rerouted' || raw === 're_routed' || raw === 're-routed' || raw === 'reroute' || raw === 'reassign') {
    return { label: 'Re-routed', tone: 'blue' }
  }
  if (raw === 'linked_dep' || raw === 'link_dep' || raw === 'link_dependency' || raw === 'linked' || raw === 'dependency') {
    return { label: 'Linked dep', tone: 'purple' }
  }
  if (raw === 'archived' || raw === 'archive') {
    return { label: 'Archived', tone: 'muted' }
  }
  if (raw === 'escalated' || raw === 'escalate' || raw === 'needs_human') {
    return { label: 'Escalated', tone: 'amber' }
  }
  if (raw === 'failed' || raw === 'error') {
    return { label: 'Failed', tone: 'red' }
  }
  return { label: raw ? raw.replace(/_/g, ' ') : 'Unknown', tone: 'muted' }
}

export function vettingDownstreamMeta(run) {
  const raw = str(run?.downstream_outcome ?? run?.downstream_status ?? run?.card_status ?? '').trim().toLowerCase()
  if (!raw) return null
  if (raw === 'done' || raw === 'completed' || raw === 'merged' || raw === 'resolved') {
    return { label: '→ Done', tone: 'green' }
  }
  if (raw === 'running' || raw === 'in_progress' || raw === 'active') {
    return { label: '→ Running', tone: 'blue' }
  }
  if (raw === 'waiting' || raw === 'queued' || raw === 'scheduled' || raw === 'pending') {
    return { label: '→ Waiting', tone: 'muted' }
  }
  if (raw === 're_blocked' || raw === 'reblocked' || raw === 'blocked' || raw === 'needs_human') {
    return { label: '→ Re-blocked', tone: 'amber' }
  }
  return { label: `→ ${raw.replace(/_/g, ' ')}`, tone: 'muted' }
}

export function extractCardVettingInfo(entry, cachedRuns = null) {
  const raw = entry?.raw && typeof entry.raw === 'object' ? entry.raw : {}
  const ctx = raw.context && typeof raw.context === 'object' ? raw.context : {}
  const vet = raw.vetting && typeof raw.vetting === 'object' ? raw.vetting : {}
  const runs = Array.isArray(cachedRuns) ? cachedRuns : (Array.isArray(vet.runs) ? vet.runs : [])
  const latestRun = runs[0] || null

  const passes = finiteNum(
    ctx.vetting_passes ?? vet.vetting_passes ?? raw.vetting_passes ??
    ctx.pass_count ?? latestRun?.pass_number ?? latestRun?.vetting_passes
  ) ?? (runs.length || 0)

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
  return { passes, vettedBy, escalationCategory, whyNotDecided, runs }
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

export function createStore(ctx) {
  const $items = atom([])
  const $asks = atom([])
  const $socialSessions = atom([])
  const $attention = atom([])
  const $selectedUid = atom(null)
  const $category = atom('all')
  const $layout = atom(ctx.storage?.get?.('attention.layout', 'split') || 'split')
  const $calmSidebar = atom(ctx.storage?.get?.('attention.calmSidebar', true) ?? true)
  const $peekOpen = atom({})
  const $peekCache = atom({})
  const $peekLoading = atom({})
  const $nuanceDraft = atom(null)
  const $verifying = atom({})
  const $asksHealthy = atom({})
  const $undoQueue = atom([])

  // Per-card inline discussion state
  const $discussionsByGw = atom({}) // { [gateway]: { [targetKey]: sessionId } }
  const $discussOpen = atom({}) // { [uid]: boolean }
  const $discussThreads = atom({}) // { [scopeKey]: { sessionId, runtimeId, loaded, loading, running, streamingText, activeTool, error, messages } }
  const $discussDrafts = atom({}) // { [uid]: string }
  const $resolvedInDiscuss = atom({}) // { [uid]: entry }

  const $open = atom(ctx.storage?.get?.('open', true) ?? true)
  const $busy = atom('')
  const $editing = atom(null)
  const $selected = atom({})
  const $cards = atom({})

  // Auto-Vetter state
  const $vettingRange = atom(ctx.storage?.get?.('vetter.range', '6h') || '6h')
  const $vettingFilter = atom('all')
  const $vettingSummary = atom(null)
  const $vettingSummaryLoading = atom(false)
  const $vettingSummaryError = atom(null)
  const $vettingHistory = atom([])
  const $vettingHistoryLoading = atom(false)
  const $vettingHistoryError = atom(null)
  const $vettingOpen = atom(false)
  const $vettingExpanded = atom({})
  const $vettingDisagreeDraft = atom(null)
  const $vettingFeedbackBusy = atom({})
  const $vettingFeedbackError = atom({})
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
    prevAttentionByUid = new Map(liveAll.map(e => [e.uid, e]))
    $attention.set(all)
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

  const fetching = new Set()
  let inflight = null
  let again = false
  let readGen = 0
  const shownGen = new Map()
  const feeds = new Map()
  const noteFeed = (gateway, feed) => {
    if (typeof feed !== 'string' || !feed) return
    for (const [f, ids] of feeds) if (f !== feed) ids.delete(gateway)
    if (!feeds.has(feed)) feeds.set(feed, new Set())
    feeds.get(feed).add(gateway)
  }

  const hubRest = (path, opts = {}) => {
    if (ctx.hubRest) return ctx.hubRest(path, opts)
    const api = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
    if (!api) return Promise.reject(new Error('Hermes desktop bridge unavailable'))
    return api({ path: `/api/plugins/hub-sync${path}`, timeoutMs: 6000, ...opts })
  }
  const safeHub = path => Promise.resolve().then(() => hubRest(path)).catch(() => null)
  const hubName = cid => (ctx.hubGatewayName ? ctx.hubGatewayName(cid) : storedHubNames()[cid]) || ''
  const connForHub = name => {
    const ids = new Set((host.state.gateways?.get?.() ?? []).map(g => g.id))
    ids.add(routedGateway())
    for (const id of ids) if (hubName(id) === name) return id
    return null
  }

  const hubSend = async (item, action, args) => {
    $busy.set(item.session_id)
    try {
      const body = { gateway: item.hub.gateway, coll: 'inbox', key: item.hub.key, action, ...(args ? { args } : {}), base_version: item.hub.version }
      const r = await hubRest('/request', { method: 'POST', body })
      const mark = { id: str(r && r.id), action, state: str(r && r.state) || 'local' }
      $items.set($items.get().map(i => (i.hub && i.hub.key === item.hub.key && i.hub.gateway === item.hub.gateway ? { ...i, pending: [...(i.pending || []), mark] } : i)))
      return true
    } catch (e) {
      host.notifyError?.(e, `Could not queue the change for ${item.hub.gateway}`)
      return false
    } finally {
      $busy.set('')
    }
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
      items: cur.filter(i => !i.hub && i.gateway === gateway),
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
      $asksHealthy.set(nextHealth)
      $asks.set(mergeAsks(partial))
      $socialSessions.set(mergeSocialSessions(partial))
      $items.set(mergeItems(partial))
    }

    inflight = Promise.all(
      gws.map(gateway =>
        restWithTimeout(
          ctx.rest('/items', gateway === routed ? { timeoutMs: 8000 } : { connectionId: gateway, timeoutMs: 8000 }),
          timeoutMs
        )
          .then(r => {
            noteFeed(gateway, r && r.feed)
            const ans = {
              gateway,
              profile: r && r.profile,
              items: r && r.items,
              asks: Array.isArray(r && r.asks) ? r.asks : [],
              asks_ok: !!(r && r.asks_ok !== false),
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
            const ans = { gateway, items: [], asks: [], asks_ok: false, social_sessions: [], failed: true }
            resolvedByGw.set(gateway, ans)
            return ans
          })
      )
    )
      .then(async answers => {
        const curHealth = $asksHealthy.get()
        answers = answers.map(a => {
          if ((shownGen.get(a.gateway) || 0) > pass) return snapshotAnswer(a.gateway)
          if (!a.failed) shownGen.set(a.gateway, pass)
          return a
        })
        const nextHealth = { ...curHealth }
        const nextDiscByGw = { ...($discussionsByGw.get() || {}) }
        let discChanged = false
        for (const a of answers) {
          nextHealth[a.gateway] = !a.failed && a.asks_ok !== false
          if (!a.failed && a.discussions) {
            nextDiscByGw[a.gateway] = a.discussions
            discChanged = true
          }
        }
        if (discChanged) $discussionsByGw.set(nextDiscByGw)
        $asksHealthy.set(nextHealth)
        const live = mergeItems(answers)
        const hub = await safeHub('/inbox')
        let extra = []
        if (hub && hub.available !== false && Array.isArray(hub.items)) {
          const liveNames = new Set(answers.filter(a => !a.failed).map(a => hubName(a.gateway)).filter(Boolean))
          if (hub.gateway) liveNames.add(hub.gateway)
          const seen = new Set(live.map(i => `${hubName(i.gateway) || i.gateway}:${i.session_id}`))
          extra = hubInboxItems(hub.items, liveNames, connForHub).filter(i => !seen.has(`${i.hub.gateway}:${i.session_id}`))
        }
        $asks.set(mergeAsks(answers))
        $socialSessions.set(mergeSocialSessions(answers))
        $items.set(extra.length ? [...live, ...extra] : live)
        markRead(itemFor($items.get(), host.state.focusedStoredSessionId?.get?.()), { poll: true })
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
    const mine = ++readGen
    return Promise.resolve()
      .then(() => ctx.rest('/items', gateway === routed ? { timeoutMs: 8000 } : { connectionId: gateway, timeoutMs: 8000 }))
      .then(r => {
        if (!r || !Array.isArray(r.items)) return refresh()
        noteFeed(gateway, r.feed)
        if ((shownGen.get(gateway) || 0) > mine) return
        shownGen.set(gateway, mine)
        const name = hubName(gateway)
        const cur = $items.get()
        const others = cur.filter(i => !i.hub && i.gateway !== gateway)
        const hubRows = cur.filter(i => i.hub && !(name && i.hub.gateway === name) && i.gateway !== gateway)
        const live = mergeItems([{ gateway, profile: r.profile, items: r.items }, ...others.map(i => ({ gateway: i.gateway, profile: i.profile, items: [i] }))])

        const otherAsks = $asks.get().filter(a => a.gateway !== gateway)
        const nextAsks = mergeAsks([
          { gateway, profile: r.profile, asks: Array.isArray(r.asks) ? r.asks : [] },
          ...otherAsks.map(a => ({ gateway: a.gateway, profile: a.profile, asks: [a] }))
        ])
        const otherSocial = $socialSessions.get().filter(s => s.gateway !== gateway)
        const nextSocial = mergeSocialSessions([
          { gateway, profile: r.profile, social_sessions: Array.isArray(r.social_sessions) ? r.social_sessions : [] },
          ...otherSocial.map(s => ({ gateway: s.gateway, profile: s.profile, social_sessions: [s] }))
        ])
        if (r.discussions && typeof r.discussions === 'object') {
          $discussionsByGw.set({ ...($discussionsByGw.get() || {}), [gateway]: r.discussions })
        }
        $asksHealthy.set({ ...$asksHealthy.get(), [gateway]: r.asks_ok !== false })
        $asks.set(nextAsks)
        $socialSessions.set(nextSocial)
        $items.set(hubRows.length ? [...live, ...hubRows] : live)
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
    if (!item || !item.unread || item.hub) return
    const key = `${item.gateway}:${item.profile || 'default'}:${item.session_id}:${item.updated_at ?? ''}`
    if (poll && polledRead.has(key)) return
    polledRead.add(key)
    $items.set($items.get().map(i => (i === item ? { ...i, unread: false } : i)))
    const api = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
    if (!api) return
    const via = item.gateway && item.gateway !== routedGateway() ? { connectionId: item.gateway } : {}
    void patchSessionFenced(api, item, via, { unread: false }).catch(e => log('mark read failed', item.session_id, str(e && e.message ? e.message : e)))
  }

  const open = item => {
    if (item.hub && str(item.gateway).startsWith('hub:')) {
      host.notify?.({ kind: 'info', message: `${item.hub.gateway} is not registered on this Desktop; acting on it through hub-sync.` })
      return
    }
    const route = routeFor(item, routedGateway(), host.state.gateways?.get?.() ?? [])
    markRead(item)
    void host.openSession(item.session_id, route ? { route } : {}).catch(e => host.notifyError?.(e, 'Could not open inbox message'))
  }

  const openWorkingSession = entry => {
    if (!entry) return
    const targetSid = str(entry.workerSessionId || entry.session_id).trim()
    if (!targetSid) return
    if (entry.kind === 'inbox' && entry.raw) markRead(entry.raw)
    const route = routeFor({ gateway: entry.gateway, profile: entry.profile }, routedGateway(), host.state.gateways?.get?.() ?? [])
    void host.openSession?.(targetSid, route ? { route } : {})?.catch?.(e => host.notifyError?.(e, 'Could not open working session'))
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

  const submitPrompt = async (item, prompt) => {
    if (!prompt || !item || !item.session_id) return
    const sent = host.composer?.submit?.(item.session_id, prompt)
    if (sent) return
    const routed = routedGateway()
    const route = routeFor(item, routed, host.state.gateways?.get?.() ?? [])
    const profile = item.profile || 'default'
    const primaryProfile = host.state.profile?.get?.() || 'default'
    const matchesPrimary = !route || (route.connectionId === routed && profile === primaryProfile)

    if (matchesPrimary && typeof host.request === 'function') {
      const checkPrimary = () => {
        if (routedGateway() !== routed || (host.state.profile?.get?.() || 'default') !== primaryProfile) {
          throw new Error('Active gateway or profile changed before prompt submission')
        }
      }
      checkPrimary()
      const attached = await host.request('session.resume', { session_id: item.session_id, profile, lazy: true, omit_messages: true }, 30000)
      checkPrimary()
      const runtimeSid = str(attached?.session_id || item.session_id).trim() || item.session_id
      await host.request('prompt.submit', { session_id: runtimeSid, text: prompt, profile }, 30000)
      return
    }
    if (route && typeof host.requestProfile === 'function') {
      const rpcProfile = route.targetProfile || route.profile || profile
      const release = typeof host.retainProfile === 'function' ? await host.retainProfile(route) : null
      let submitted = false
      try {
        const attached = await host.requestProfile(route, 'session.resume', { session_id: item.session_id, profile: rpcProfile, lazy: true, omit_messages: true }, 30000)
        const runtimeSid = str(attached?.session_id || item.session_id).trim() || item.session_id
        await host.requestProfile(route, 'prompt.submit', { session_id: runtimeSid, text: prompt, profile: rpcProfile }, 30000)
        submitted = true
        holdRetainUntilSettled(route, item.session_id, rpcProfile, release)
      } finally {
        if (!submitted && typeof release === 'function') release()
      }
      return
    }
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
      if (item && item.hub) return hubSend(item, 'junk')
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
    if (item && item.hub) {
      if (!action || action.kind === 'archive') return hubSend(item, 'archive')
      if (!HUB_ACTION_KINDS.has(action.kind)) return false
      if (action.confirm && !confirmFn(str(action.confirm))) return false
      return hubSend(item, 'act', input == null ? { action: action.id } : { action: action.id, input: str(input) })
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

  /** Decide an Aurora ask inline via `POST /decide` on the owning gateway. */
  const decideAsk = async (entry, choice = null) => {
    if (!entry) return false
    const c = choice || entry.recommended || {}
    if (c.action === 'open_nuance' && c.answerText == null && c.answer_text == null) {
      openInlineInput(entry, 'nuance')
      return true
    }
    const explicitNuance = Boolean(c.isNuance)
    const choiceId = explicitNuance
      ? 'answer'
      : str(c.choice_id || (c.id === 'open_nuance' ? 'answer' : c.id) || entry.recommended?.choice_id || 'answer').trim() || 'approve'
    const rawAction = explicitNuance
      ? 'answer'
      : str(c.choice_action ?? c.action ?? entry.recommended?.choice_action ?? entry.recommended?.action ?? '').trim().toLowerCase()
    const mappedAction = rawAction === 'open_nuance' ? 'answer' : rawAction
    const choiceAction = VALID_CHOICE_ACTIONS.has(mappedAction) ? mappedAction : undefined
    const answerText = str(c.answerText ?? c.answer_text ?? c.label ?? entry.recommended?.label ?? '')
    const session = str(entry.session_id || (entry.card_id ? `card:${entry.card_id}` : 'inbox'))
    const profileQ = entry.profile && entry.profile !== 'default' ? `?profile=${encodeURIComponent(entry.profile)}` : ''
    const dedupe = askDedupeKey(entry.raw || entry)

    stopVerifyAsk(entry.uid)
    advanceSelectionFrom(entry.uid)
    const prevAsks = $asks.get()
    $asks.set(prevAsks.filter(a => askDedupeKey(a) !== dedupe && a !== entry.raw))
    if ($nuanceDraft.get()?.uid === entry.uid) $nuanceDraft.set(null)
    $busy.set(entry.uid)
    try {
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
      await ctx.rest(`/decide${profileQ}`, restOpts(entry, routedGateway(), { method: 'POST', body }))
      return true
    } catch (e) {
      $asks.set(prevAsks)
      host.notifyError?.(e, 'Could not submit decision')
      return false
    } finally {
      $busy.set('')
      void refresh()
    }
  }

  /** Explicit "Done → Unblock Now": calls `POST /decide` when bound to an ask, or `POST /card-action { action: 'release' }` for a card hold. */
  const unblockAskNow = async entry => {
    if (!entry) return false
    if (entry.ask_id || !entry.card_id) {
      const ok = await decideAsk(entry, entry.recommended || { id: 'approve', action: 'release', label: 'Verified & done' })
      if (ok) host.notify?.({ kind: 'success', message: '✓ Verified & unblocked' })
      return ok
    }
    const profileQ = entry.profile && entry.profile !== 'default' ? `?profile=${encodeURIComponent(entry.profile)}` : ''
    const dedupe = askDedupeKey(entry.raw || entry)
    stopVerifyAsk(entry.uid)
    advanceSelectionFrom(entry.uid)
    const prevAsks = $asks.get()
    $asks.set(prevAsks.filter(a => askDedupeKey(a) !== dedupe && a !== entry.raw))
    $busy.set(entry.uid)
    try {
      const body = {
        cardId: entry.card_id,
        card_id: entry.card_id,
        action: 'release',
        ...(entry.session_id ? { session: entry.session_id } : {})
      }
      await ctx.rest(`/card-action${profileQ}`, restOpts(entry, routedGateway(), { method: 'POST', body }))
      host.notify?.({ kind: 'success', message: '✓ Verified & unblocked' })
      return true
    } catch (e) {
      if (/404/.test(str(e && e.message ? e.message : e))) {
        $asks.set(prevAsks)
        const ok = await decideAsk(entry, { id: 'release', action: 'release', label: 'Release hold' })
        if (ok) host.notify?.({ kind: 'success', message: '✓ Verified & unblocked' })
        return ok
      }
      $asks.set(prevAsks)
      host.notifyError?.(e, 'Could not release card hold')
      return false
    } finally {
      $busy.set('')
      void refresh()
    }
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

  /** Inline Riff with Hermes: keeps item right inside Attention Inbox marked `drafting: true`! */
  const riffItem = async (entry, text) => {
    const trimmed = str(text).trim()
    if (!entry || !trimmed) return false
    const sid = entry.session_id
    if (!sid) return false

    const curDraft = $nuanceDraft.get()
    const savedDraft = curDraft && curDraft.uid === entry.uid
      ? curDraft
      : { uid: entry.uid, mode: entry.category === 'tweets' ? 'riff' : 'nuance', value: trimmed }
    $busy.set(sid)
    if (curDraft && curDraft.uid === entry.uid) $nuanceDraft.set(null)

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
          ? { ...s, drafting: !!raw.drafting, riff_count: raw.riff_count, last_riff_prompt: raw.last_riff_prompt }
          : s)))
      }
      $selectedUid.set(entry.uid)
      $nuanceDraft.set(savedDraft)
      host.notifyError?.(e, 'Could not send riff to Hermes')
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

  /** Inline Peek Drawer: toggles transcript drawer and fetches `GET /peek?session=<peekSessionId>` if `peekMessages` is empty. */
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

  const togglePeek = entry => {
    if (!entry) return
    const cur = !!$peekOpen.get()[entry.uid]
    const next = !cur
    $peekOpen.set({ ...$peekOpen.get(), [entry.uid]: next })
    if (next) {
      const key = peekKeyFor(entry)
      const cached = $peekCache.get()[key]
      if ((!entry.peekMessages || !entry.peekMessages.length) && !cached) {
        void fetchPeek(entry)
      }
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
    $nuanceDraft.set({ uid: entry.uid, mode: mode || 'nuance', value: '' })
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

  const setLayout = mode => {
    const v = mode === 'stream' ? 'stream' : 'split'
    $layout.set(v)
    ctx.storage?.set?.('attention.layout', v)
  }

  const setCategory = cat => {
    $category.set(cat || 'all')
  }

  const setCalmSidebar = enabled => {
    const v = !!enabled
    $calmSidebar.set(v)
    ctx.storage?.set?.('attention.calmSidebar', v)
    syncCalmSidebarStyle(v)
  }

  const archiveHotkey = ({ sessionId, isFocused, openNextSession }) => {
    const items = $items.get()
    const item = itemFor(items, sessionId)
    if (!item) return false
    const next = nextItemAfter(items, item)
    void (item.hub ? hubSend(item, 'archive') : archive(item))
    if (isFocused) {
      if (next) open(next)
      else openNextSession?.()
    }
    return true
  }

  const setOpen = v => {
    $open.set(v)
    ctx.storage?.set?.('open', v)
  }

  const run = (item, action) => {
    if (action.input) $editing.set({ sid: item.session_id, action, value: inputDefault(item, action, $selected.get()) })
    else void store.act(item, action)
  }

  const select = (sid, n) => {
    if (!sid || !n) return
    $selected.set({ ...$selected.get(), [sid]: n })
  }

  const cardItem = sid => itemFor($items.get(), sid) || $cards.get()[sid] || null

  const fetchCard = async sid => {
    if (!sid || fetching.has(sid) || cardItem(sid)) return cardItem(sid)
    fetching.add(sid)
    try {
      const routed = routedGateway()
      for (const gateway of gatewayIds()) {
        try {
          const r = await ctx.rest(`/items/${encodeURIComponent(sid)}`, gateway === routed ? { timeoutMs: 8000 } : { connectionId: gateway, timeoutMs: 8000 })
          if (r && r.session_id) {
            const item = { ...r, gateway, profile: r.profile || 'default' }
            $cards.set({ ...$cards.get(), [sid]: item })
            return item
          }
        } catch {}
      }
      $cards.set({ ...$cards.get(), [sid]: { session_id: sid, missing: true } })
      return null
    } finally {
      fetching.delete(sid)
    }
  }

  // ⌥1…⌥9 on the open card. Returns true when it ran something.
  const onKeyDown = e => {
    if (e?.target && typeof e.target.closest === 'function' && e.target.closest('[data-slot="attention-inbox-page"]')) {
      return false
    }
    const d = optionKeyDigit(e)
    if (d && !e.defaultPrevented) {
      const it = itemFor($items.get(), host.state.focusedStoredSessionId?.get?.())
      if (it && socialOptions(it).some(o => o.n === d) && !($editing.get() && $editing.get().sid === it.session_id)) {
        e.preventDefault()
        select(it.session_id, d)
        return true
      }
      return false
    }
    const n = actionKeyDigit(e)
    if (!n || !keyTargetAllowed(e) || !keyCharAllowed(e, n)) return false
    const item = itemFor($items.get(), host.state.focusedStoredSessionId?.get?.())
    if (!item || !barShown()) return false
    const edit = $editing.get()
    if ((edit && edit.sid === item.session_id) || $busy.get() === item.session_id) {
      e.preventDefault()
      return false
    }
    const action = keyActions(item, $selected.get())[n - 1]
    if (!action) return false
    e.preventDefault()
    e.stopImmediatePropagation?.()
    run(item, action)
    return true
  }

  // ── Auto-Vetter actions ───────────────────────────────────────────────────

  const fetchVettingSummary = async (rangeArg = null) => {
    const rng = VETTING_RANGES.includes(rangeArg) ? rangeArg : ($vettingRange.get() || '6h')
    $vettingSummaryLoading.set(true)
    $vettingSummaryError.set(null)
    try {
      const res = await ctx.rest(`/vetting/summary?range=${encodeURIComponent(rng)}`, { timeoutMs: 8000 })
      if (res && typeof res === 'object') {
        $vettingSummary.set(res)
      }
      return res
    } catch (e) {
      $vettingSummaryError.set(str(e && e.message ? e.message : e))
      return null
    } finally {
      $vettingSummaryLoading.set(false)
    }
  }

  const fetchVettingHistory = async (opts = {}) => {
    const filt = opts.filter !== undefined ? opts.filter : ($vettingFilter.get() || 'all')
    const rng = opts.range !== undefined ? opts.range : ($vettingRange.get() || '6h')
    const limit = opts.limit ?? 50
    const qs = new URLSearchParams()
    if (filt && filt !== 'all') qs.set('filter', filt)
    if (rng) qs.set('range', rng)
    qs.set('limit', String(limit))
    $vettingHistoryLoading.set(true)
    $vettingHistoryError.set(null)
    try {
      const res = await ctx.rest(`/vetting/history?${qs.toString()}`, { timeoutMs: 8000 })
      const rows = Array.isArray(res) ? res : (Array.isArray(res?.runs) ? res.runs : (Array.isArray(res?.items) ? res.items : []))
      $vettingHistory.set(rows)
      return rows
    } catch (e) {
      $vettingHistoryError.set(str(e && e.message ? e.message : e))
      return null
    } finally {
      $vettingHistoryLoading.set(false)
    }
  }

  const setVettingOpen = open => {
    const next = Boolean(open)
    $vettingOpen.set(next)
    if (next) {
      void fetchVettingSummary()
      void fetchVettingHistory()
    }
  }

  const toggleVettingOpen = () => setVettingOpen(!$vettingOpen.get())

  const setVettingRange = range => {
    const next = VETTING_RANGES.includes(range) ? range : '6h'
    $vettingRange.set(next)
    ctx.storage?.set?.('vetter.range', next)
    void fetchVettingSummary(next)
    if ($vettingOpen.get()) void fetchVettingHistory({ range: next })
  }

  const setVettingFilter = filter => {
    const next = VETTING_FILTERS.some(f => f.id === filter) ? filter : 'all'
    $vettingFilter.set(next)
    void fetchVettingHistory({ filter: next })
  }

  const toggleVettingRow = runId => {
    const id = str(runId).trim()
    if (!id) return
    const cur = $vettingExpanded.get() || {}
    $vettingExpanded.set({ ...cur, [id]: !cur[id] })
  }

  const openVettingDisagree = runId => {
    const id = str(runId).trim()
    if (!id) return
    $vettingDisagreeDraft.set({ run_id: id, note: '', recall_to_inbox: false })
  }

  const closeVettingDisagree = () => {
    $vettingDisagreeDraft.set(null)
  }

  const updateVettingDisagree = patch => {
    const cur = $vettingDisagreeDraft.get()
    if (!cur) return
    $vettingDisagreeDraft.set({ ...cur, ...patch })
  }

  const submitVettingFeedback = async (runId, { verdict, note = '', recall_to_inbox = false } = {}) => {
    const id = str(runId).trim()
    if (!id || (verdict !== 'agree' && verdict !== 'disagree')) return null
    $vettingFeedbackBusy.set({ ...($vettingFeedbackBusy.get() || {}), [id]: true })
    const errMap = { ...($vettingFeedbackError.get() || {}) }
    delete errMap[id]
    $vettingFeedbackError.set(errMap)
    try {
      const body = { verdict }
      if (verdict === 'disagree') {
        if (str(note).trim()) body.note = str(note).trim()
        body.recall_to_inbox = Boolean(recall_to_inbox)
      }
      const res = await ctx.rest(`/vetting/${encodeURIComponent(id)}/feedback`, {
        method: 'POST',
        body,
        timeoutMs: 8000
      })
      const trimmedNote = str(note).trim()
      const recalledFlag = res?.recalled ?? res?.recall_to_inbox
      const updatedRows = ($vettingHistory.get() || []).map(row => {
        const rid = str(row?.run_id || row?.id).trim()
        if (rid !== id) return row
        const nextNote = res?.note !== undefined ? str(res.note) : trimmedNote
        const nextRecalled = recalledFlag !== undefined
          ? Boolean(recalledFlag)
          : (verdict === 'disagree' ? Boolean(recall_to_inbox) : row.recalled_to_inbox)
        return {
          ...row,
          human_verdict: res?.verdict ?? verdict,
          human_note: nextNote,
          feedback_verdict: res?.verdict ?? verdict,
          feedback_note: nextNote,
          recalled_to_inbox: nextRecalled,
          human_feedback: {
            verdict: res?.verdict ?? verdict,
            note: nextNote,
            recall_to_inbox: Boolean(nextRecalled)
          }
        }
      })
      $vettingHistory.set(updatedRows)
      if ($vettingDisagreeDraft.get()?.run_id === id) $vettingDisagreeDraft.set(null)
      void fetchVettingSummary()
      if (verdict === 'disagree' && recall_to_inbox && recalledFlag !== false) void refresh()
      return res || { ok: true, run_id: id, verdict }
    } catch (e) {
      $vettingFeedbackError.set({ ...($vettingFeedbackError.get() || {}), [id]: str(e && e.message ? e.message : e) })
      return null
    } finally {
      const nextBusy = { ...($vettingFeedbackBusy.get() || {}) }
      delete nextBusy[id]
      $vettingFeedbackBusy.set(nextBusy)
    }
  }

  const cardVettingInFlight = new Set()
  const fetchCardVetting = async cardId => {
    const cid = str(cardId).trim()
    if (!cid || cardVettingInFlight.has(cid)) return null
    cardVettingInFlight.add(cid)
    const cur = $cardVettingCache.get() || {}
    $cardVettingCache.set({ ...cur, [cid]: { ...(cur[cid] || {}), loading: true, error: null } })
    try {
      const res = await ctx.rest(`/vetting/history?card_id=${encodeURIComponent(cid)}&limit=10`, { timeoutMs: 8000 })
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
          return {
            sessionId: sid,
            loaded: true,
            loading: false,
            totalAssistantCount: wm.count,
            lastAssistantId: wm.lastId,
            messages: prev.running ? prev.messages : serverMsgs,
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
    const routed = routedGateway()
    const route = routeFor(entry, routed, host.state.gateways?.get?.() ?? [])
    const profile = entry.profile || 'default'
    const primaryProfile = host.state.profile?.get?.() || 'default'
    const matchesPrimary = !route || (route.connectionId === routed && profile === primaryProfile)

    if (matchesPrimary && typeof host.request === 'function') {
      const checkPrimary = () => {
        if (routedGateway() !== routed || (host.state.profile?.get?.() || 'default') !== primaryProfile) {
          throw new Error('Active gateway or profile changed before discussion prompt submission')
        }
      }
      checkPrimary()
      const attached = await host.request('session.resume', { session_id: sessionId, profile, lazy: true, omit_messages: true }, 30000)
      if (!isDiscussSeqCurrent(scopeKey, expectedSeq)) return null
      checkPrimary()
      const runtimeSid = str(attached?.session_id || sessionId).trim() || sessionId
      sessionToDiscussScope.set(runtimeSid, { scopeKey, entry })
      patchDiscussThread(scopeKey, { runtimeId: runtimeSid })
      if (!isDiscussSeqCurrent(scopeKey, expectedSeq)) return null
      discussTurnControl.set(scopeKey, { seq: expectedSeq, phase: 'submitted', cancelled: false })
      await host.request('prompt.submit', { session_id: runtimeSid, text: promptText, profile }, 30000)
      return runtimeSid
    }
    if (route && typeof host.requestProfile === 'function') {
      const rpcProfile = route.targetProfile || route.profile || profile
      const release = typeof host.retainProfile === 'function' ? await host.retainProfile(route) : null
      let submitted = false
      try {
        if (!isDiscussSeqCurrent(scopeKey, expectedSeq)) return null
        const attached = await host.requestProfile(route, 'session.resume', { session_id: sessionId, profile: rpcProfile, lazy: true, omit_messages: true }, 30000)
        if (!isDiscussSeqCurrent(scopeKey, expectedSeq)) return null
        const runtimeSid = str(attached?.session_id || sessionId).trim() || sessionId
        sessionToDiscussScope.set(runtimeSid, { scopeKey, entry })
        patchDiscussThread(scopeKey, { runtimeId: runtimeSid })
        if (!isDiscussSeqCurrent(scopeKey, expectedSeq)) return null
        discussTurnControl.set(scopeKey, { seq: expectedSeq, phase: 'submitted', cancelled: false })
        await host.requestProfile(route, 'prompt.submit', { session_id: runtimeSid, text: promptText, profile: rpcProfile }, 30000)
        submitted = true
        holdRetainUntilSettled(route, sessionId, rpcProfile, release)
        return runtimeSid
      } finally {
        if (!submitted && typeof release === 'function') release()
      }
    }
    if (!isDiscussSeqCurrent(scopeKey, expectedSeq)) return null
    const sent = host.composer?.submit?.(sessionId, promptText)
    if (sent) {
      discussTurnControl.set(scopeKey, { seq: expectedSeq, phase: 'submitted', cancelled: false })
      return sessionId
    }
    throw new Error('Gateway prompt submission unavailable on this connection')
  }

  const setDiscussDraft = (uid, value) => {
    if (!uid) return
    $discussDrafts.set({ ...($discussDrafts.get() || {}), [uid]: str(value) })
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
        const ensured = await ctx.rest(`/discuss${p}`, restOpts(entry, routedGateway(), {
          method: 'POST',
          timeoutMs: 12000,
          body: {
            target_key: tkey,
            title: entry.title,
            context: buildDiscussContext(entry)
          }
        }))
        if (!isDiscussSeqCurrent(sk, turnSeq)) return false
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
    $socialSessions,
    $attention,
    $selectedUid,
    $category,
    $layout,
    $calmSidebar,
    $peekOpen,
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
    $open,
    $busy,
    $editing,
    $selected,
    $cards,
    refresh,
    refreshGateway,
    onChanged,
    onPanelChanged,
    onGatewayEvent,
    onShow,
    open,
    openWorkingSession,
    openInAttention,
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
    togglePeek,
    fetchPeek,
    peekKeyFor,
    knownDiscussSessionId,
    fetchDiscuss,
    toggleDiscuss,
    setDiscussDraft,
    sendDiscussMessage,
    stopDiscussTurn,
    openDiscussSession,
    dismissResolvedEntry,
    openInlineInput,
    runAttentionAction,
    setLayout,
    setCategory,
    setCalmSidebar,
    run,
    onKeyDown,
    setOpen,
    select,
    cardItem,
    fetchCard,
    $vettingRange,
    $vettingFilter,
    $vettingSummary,
    $vettingSummaryLoading,
    $vettingSummaryError,
    $vettingHistory,
    $vettingHistoryLoading,
    $vettingHistoryError,
    $vettingOpen,
    $vettingExpanded,
    $vettingDisagreeDraft,
    $vettingFeedbackBusy,
    $vettingFeedbackError,
    $cardVettingCache,
    $cardVettingExpanded,
    fetchVettingSummary,
    fetchVettingHistory,
    setVettingOpen,
    toggleVettingOpen,
    setVettingRange,
    setVettingFilter,
    toggleVettingRow,
    openVettingDisagree,
    closeVettingDisagree,
    updateVettingDisagree,
    submitVettingFeedback,
    fetchCardVetting,
    toggleCardVettingExpanded,
    dispose
  }
  return store
}

// ── UI (Sidebar Section & Composer Bar) ─────────────────────────────────────

function ArchiveButton({ onClick }) {
  return jsx('button', {
    type: 'button',
    'aria-label': 'Archive',
    title: 'Archive',
    className: 'grid size-5 place-items-center rounded text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground',
    onClick: e => {
      e.stopPropagation()
      onClick()
    },
    children: jsx('span', { className: 'codicon codicon-archive', style: { fontSize: '0.75rem' }, 'aria-hidden': true })
  })
}

function RowActionButton({ action, onClick }) {
  return jsx('button', {
    type: 'button',
    'aria-label': action.label,
    title: action.label,
    'data-inbox-action': action.id,
    className: 'grid size-5 place-items-center rounded text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground',
    onClick: e => {
      e.stopPropagation()
      onClick()
    },
    children: jsx('span', { className: `codicon codicon-${action.icon || 'check'}`, style: { fontSize: '0.75rem' }, 'aria-hidden': true })
  })
}

export function RowActions({ store, item }) {
  const extra = rowActions(item)
  const archive = jsx(ArchiveButton, { onClick: () => void store.act(item, ARCHIVE) })
  const junk = jsx(RowActionButton, { action: JUNK, onClick: () => void store.act(item, JUNK) }, 'junk')
  if (!extra.length) return jsxs('span', { className: 'flex items-center gap-0.5', children: [junk, archive] })
  return jsxs('span', {
    className: 'flex items-center gap-0.5',
    children: [
      ...extra.map(a => jsx(RowActionButton, { action: a, onClick: () => void store.act(item, a) }, a.id)),
      junk,
      archive
    ]
  })
}

export function Section({ store }) {
  const attention = useValue(store.$attention)
  const open = useValue(store.$open)
  const focused = useValue(host.state.focusedStoredSessionId)
  const [visible, setVisible] = useState(FIRST)

  const urgentCount = attention.filter(e => e.unread || e.kind === 'ask').length || attention.length
  const rows = attention.length
    ? attention.slice(0, visible).map(entry => {
        if (entry.kind === 'inbox' && entry.category !== 'tweets') {
          const item = entry.raw
          const who = posterShort(item.poster)
          return jsx(
            SidebarSectionRow,
            {
              label: entry.title,
              tip: [entry.title, entry.origin && `from ${entry.origin}`].filter(Boolean).join(' — '),
              accentColor: entry.unread ? 'var(--accent)' : 'var(--ui-text-tertiary)',
              strong: !!entry.unread,
              muted: !!item.hub,
              icon: item.hub ? (isPending(item) ? 'sync' : 'cloud') : undefined,
              active: focused === item.session_id,
              meta: item.hub ? rowMeta(item) : [ago(entry.updated_at), who].filter(Boolean).join(' · '),
              actions: jsx(RowActions, { store, item }),
              onSelect: () => store.openInAttention(entry.uid)
            },
            entry.uid
          )
        }
        return jsx(
          SidebarSectionRow,
          {
            label: entry.title,
            tip: `${entry.archetypeLabel} · ${entry.origin} — ★ ${entry.recommended.label}`,
            accentColor: entry.category === 'handson' ? '#f59e0b' : entry.kind === 'ask' ? '#ef4444' : 'var(--accent)',
            strong: entry.unread || entry.kind === 'ask',
            icon: entry.category === 'tweets' ? 'comment-discussion' : entry.category === 'handson' ? 'terminal' : 'bell',
            active: focused === entry.session_id,
            meta: [ago(entry.updated_at), entry.archetypeLabel].filter(Boolean).join(' · '),
            onSelect: () => store.openInAttention(entry.uid)
          },
          entry.uid
        )
      })
    : [
        jsx(
          SidebarSectionRow,
          {
            label: 'Nothing to review',
            muted: true,
            tip: 'Hermes posts asks, social drafts, and proposals here',
            onSelect: () => void store.refresh()
          },
          'inbox-empty'
        )
      ]

  return jsx(SidebarSection, {
    label: 'Inbox',
    ...(urgentCount > 0 ? { count: urgentCount } : {}),
    open,
    onToggle: () => store.setOpen(!open),
    hiddenCount: Math.max(0, attention.length - visible),
    loadMoreStep: STEP,
    onLoadMore: () => setVisible(n => n + STEP),
    children: [
      jsx(
        SidebarSectionRow,
        {
          label: 'Open Attention Inbox',
          icon: 'inbox',
          meta: `${attention.length} total`,
          tip: 'Open full-page Unified Attention Inbox (/attention)',
          onSelect: () => host.navigate?.(ATTENTION_PATH)
        },
        'open-attention-inbox'
      ),
      ...rows
    ]
  })
}

const BTN =
  'inline-flex h-6 shrink-0 items-center gap-1 whitespace-nowrap rounded-md border border-(--border) px-2 text-[0.75rem] transition-colors hover:bg-(--chrome-action-hover) disabled:opacity-50'

const ACCENT = { background: 'var(--accent)', color: 'var(--accent-foreground, white)', borderColor: 'var(--accent)' }
const DANGER = { color: 'var(--destructive, #e5484d)', borderColor: 'var(--destructive, #e5484d)' }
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

function ActionButton({ action, disabled, title, hint, onClick }) {
  return jsxs('button', {
    type: 'button',
    className: BTN,
    'data-inbox-action': action.id,
    style: action.style === 'primary' ? ACCENT : action.style === 'danger' ? DANGER : undefined,
    disabled,
    title: title || action.label,
    'aria-keyshortcuts': hint ? hintAria(hint) : undefined,
    onClick,
    children: [
      action.icon ? jsx('span', { className: `codicon codicon-${action.icon}`, 'aria-hidden': true }) : null,
      action.label,
      hint ? jsx('kbd', { 'data-slot': 'inbox-key-hint', className: 'ml-0.5 font-sans text-[0.6875rem] opacity-60', children: hint }) : null
    ]
  })
}

export const hintAria = h => h.replace('⌥', 'Alt+').replace('⌘⇧', 'Meta+Shift+').replace('Ctrl+', 'Control+').replace('⏎', 'Enter')

/** Inline editor for an action with `input` (controlled; Bar owns the text). */
export function Editor({ item, action, value, disabled, onChange, onSave, onCancel }) {
  const spec = action.input || {}
  const max = spec.max || 0
  const over = max && charCount(value) > max
  const empty = spec.required !== false && !str(value).trim()
  const save = () => {
    if (!over && !empty && !disabled) onSave(str(value))
  }
  const onKeyDown = e => {
    if (e.key === 'Escape') {
      e.preventDefault()
      onCancel()
    } else if (e.key === 'Enter' && !e.isComposing && (e.metaKey || e.ctrlKey || !spec.multiline)) {
      e.preventDefault()
      save()
    }
  }
  const field = spec.multiline
    ? jsx('textarea', {
        autoFocus: true,
        rows: 4,
        value: str(value),
        placeholder: spec.placeholder || '',
        'data-slot': 'inbox-editor-input',
        className: 'w-full resize-y rounded-md border border-(--border) bg-transparent px-2 py-1 text-[0.8125rem] leading-snug outline-none focus:border-(--accent)',
        onChange: e => onChange(e.target.value),
        onKeyDown
      })
    : jsx('input', {
        autoFocus: true,
        type: 'text',
        value: str(value),
        placeholder: spec.placeholder || '',
        'data-slot': 'inbox-editor-input',
        className: 'h-6 min-w-0 flex-1 rounded-md border border-(--border) bg-transparent px-2 text-[0.8125rem] outline-none focus:border-(--accent)',
        onChange: e => onChange(e.target.value),
        onKeyDown
      })
  return jsxs('div', {
    'data-slot': 'inbox-editor',
    'data-selectable-text': 'true',
    tabIndex: -1,
    onMouseDown: keepTextSelectable,
    onKeyDown: onScopedSelectAllKeyDown,
    style: { userSelect: 'text', WebkitUserSelect: 'text', outline: 'none' },
    className: 'flex w-full flex-col gap-1 px-2 pb-1.5 pt-1 text-[0.75rem]',
    children: [
      jsx('span', { className: 'text-(--ui-text-tertiary)', children: `${action.label}${item.type_label ? ` · ${item.type_label}` : ''}` }),
      field,
      jsxs('div', {
        className: 'flex items-center gap-2',
        children: [
          jsx('span', {
            'data-slot': 'inbox-editor-count',
            className: 'flex-1 tabular-nums',
            style: { color: over ? 'var(--destructive, #e5484d)' : 'var(--ui-text-tertiary)' },
            children: counterText(value, max)
          }),
          jsx('span', { className: 'text-(--ui-text-tertiary)', children: spec.multiline ? '⌘↵ save · esc cancel' : '↵ save · esc cancel' }),
          jsx(ActionButton, { action: { id: 'cancel', label: 'Cancel' }, onClick: onCancel }),
          jsx(ActionButton, {
            action: { id: 'save', label: 'Save', style: 'primary', icon: 'check' },
            disabled: disabled || over || empty,
            onClick: save
          })
        ]
      })
    ]
  })
}

export function Bar({ store }) {
  const items = useValue(store.$items)
  const busy = useValue(store.$busy)
  const focused = useValue(host.state.focusedStoredSessionId)
  const editing = useValue(store.$editing)
  const selected = useValue(store.$selected)
  const setEditing = v => store.$editing.set(v)
  const item = itemFor(items, focused)
  if (!item) return null
  const disabled = busy === item.session_id
  const edit = editing && editing.sid === item.session_id ? editing : null
  if (edit) {
    return jsx(Editor, {
      item,
      action: edit.action,
      value: edit.value,
      disabled,
      onChange: value => setEditing({ ...edit, value }),
      onCancel: () => setEditing(null),
      onSave: value =>
        void store.act(item, edit.action, value).then(ok => {
          if (ok) setEditing(null)
        })
    })
  }
  const run = action => store.run(item, action)
  const label = item.type_label && item.type !== 'default' ? item.type_label : 'Inbox proposal'
  return jsxs('div', {
    'data-slot': 'inbox-bar',
    'data-selectable-text': 'true',
    tabIndex: -1,
    onMouseDown: keepTextSelectable,
    onKeyDown: onScopedSelectAllKeyDown,
    style: { userSelect: 'text', WebkitUserSelect: 'text', outline: 'none' },
    className: 'flex w-full flex-wrap items-center gap-2 px-2 pb-1.5 pt-1 text-[0.75rem]',
    children: [
      jsx('span', { className: 'codicon codicon-inbox', style: { color: 'var(--accent)' }, 'aria-hidden': true }),
      jsx('span', {
        className: 'min-w-0 flex-1 truncate text-(--ui-text-tertiary)',
        title: item.accept_prompt,
        children: `${label}${item.poster ? ` from ${item.poster}` : ''}`
      }),
      ...socialBarActions(item, selected).map(action =>
        jsx(ActionButton, {
          action,
          disabled,
          title: action.id === 'do_it' ? item.accept_prompt : action.kind === 'prompt' || action.kind === 'task' ? str(action.prompt) || action.label : action.label,
          hint: keyHint(item, action, IS_MAC, selected),
          onClick: () => run(action)
        }, action.id)
      )
    ]
  })
}

// ── ::social-card ───────────────────────────────────────────────────────────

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

export function SocialCard({ store, attrs, sessionId }) {
  const sid = str(sessionId) || str(attrs && attrs.session)
  const items = useValue(store.$items)
  const cards = useValue(store.$cards)
  const selected = useValue(store.$selected)
  const item = itemFor(items, sid) || cards[sid] || null
  useEffect(() => {
    if (sid && !item) void store.fetchCard(sid)
  }, [sid, !!item])
  if (!item || item.missing || !parseThread(item)) {
    return jsx('div', { 'data-slot': 'social-card-missing', style: { fontSize: '0.75rem', color: C.muted }, children: item && item.missing ? 'Card details unavailable.' : item ? '' : 'Loading card…' })
  }
  return jsx(SocialCardView, { item, selected, onSelect: n => store.select(sid, n) })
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
    gap: 10,
    padding: '12px 18px',
    borderBottom: `1px solid ${C.border}`
  },
  filterBar: {
    display: 'flex',
    flexWrap: 'wrap',
    alignItems: 'center',
    gap: 6,
    padding: '8px 18px',
    borderBottom: `1px solid ${C.border}`
  },
  pillBtn: active => ({
    display: 'inline-flex',
    alignItems: 'center',
    gap: 6,
    height: 26,
    padding: '0 10px',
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
  streamWrap: {
    flex: 1,
    overflowY: 'auto',
    minHeight: 0,
    padding: '20px 24px',
    display: 'flex',
    flexDirection: 'column',
    gap: 16,
    alignItems: 'center'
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
    gap: 10,
    padding: '10px 12px',
    borderRadius: 10,
    border: `1px solid ${C.border}`,
    background: 'color-mix(in srgb, var(--foreground) 3%, transparent)'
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
          'data-action': 'riff-tweet',
          disabled,
          onClick: () => store.openInlineInput(entry, 'riff'),
          children: 'Riff with Hermes (r)'
        }),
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
            : 'No individual drafts found in this card yet. Click Peek Session or Open Working Session to inspect.'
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

function nuanceSubmitChoice(_entry, text) {
  return {
    id: 'answer',
    action: 'answer',
    isNuance: true,
    answerText: text
  }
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

  if (!entry) return null
  const tkey = discussTargetKey(entry)
  const sk = discussScopeKey(entry)
  const gw = str(entry.gateway || LOCAL)
  const thread = (sk && discussThreadsMap[sk]) || null
  const knownSid = str(thread?.sessionId || discussionsByGw?.[gw]?.[tkey] || '').trim()
  const isOpen = discussOpenMap[entry.uid] !== undefined ? Boolean(discussOpenMap[entry.uid]) : true
  const draftValue = str(discussDraftsMap[entry.uid] || '')
  const messages = Array.isArray(thread?.messages) ? thread.messages : []
  const running = Boolean(thread?.running)
  const streamingText = str(thread?.streamingText || '')
  const activeTool = str(thread?.activeTool || '').trim()
  const errorText = str(thread?.error || '').trim()

  useEffect(() => {
    if (!isOpen || !knownSid) return
    if (!thread || (!thread.loaded && !thread.loading)) {
      void store.fetchDiscuss(entry)
    }
  }, [entry.uid, knownSid, isOpen])

  const draftLines = draftValue.includes('\n') ? Math.min(5, draftValue.split('\n').length) : 1

  return jsxs('section', {
    'data-slot': 'attention-discuss',
    'data-uid': entry.uid,
    'data-running': running ? 'true' : 'false',
    style: {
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
      jsxs('div', {
        'data-slot': 'attention-discuss-header',
        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8, fontSize: '0.75rem', color: C.muted },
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
                children: '· Talk through trade-offs, inspect PRs/logs, or say what to decide'
              }),
          running
            ? jsx('span', {
                'data-slot': 'attention-discuss-status',
                style: { color: C.accent, fontWeight: 600, fontSize: '0.6875rem' },
                children: activeTool ? `· Running ${activeTool}…` : '· Thinking…'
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
                style: { padding: '2px 7px', fontSize: '0.6875rem' },
                onClick: () => store.toggleDiscuss(entry),
                children: isOpen ? 'Hide' : 'Discuss (d)'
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

              jsxs('div', {
                'data-slot': 'attention-discuss-composer',
                style: { display: 'flex', alignItems: 'flex-end', gap: 8 },
                children: [
                  jsx('textarea', {
                    rows: draftLines,
                    'data-slot': 'attention-discuss-input',
                    'data-uid': entry.uid,
                    value: draftValue,
                    placeholder: 'Ask about this decision, inspect PRs/logs, or tell Hermes what to decide… (d)',
                    className: 'min-h-8 min-w-0 flex-1 resize-y rounded-md border border-(--border) bg-transparent px-2.5 py-1.5 text-[0.8125rem] leading-snug outline-none focus:border-(--accent)',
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
        : null
    ]
  })
}

export function AttentionCardDetail({ store, entry, isActive = true }) {
  const busy = useValue(store.$busy)
  const selected = useValue(store.$selected)
  const peekOpenMap = useValue(store.$peekOpen)
  const peekCacheMap = useValue(store.$peekCache)
  const peekLoadingMap = useValue(store.$peekLoading)
  const nuanceDraft = useValue(store.$nuanceDraft)
  const verifyingMap = useValue(store.$verifying)

  if (!entry) return null
  const disabled = Boolean(entry.resolvedByAgent) || busy === entry.uid || busy === entry.session_id
  const isPeekOpen = !!peekOpenMap[entry.uid]
  const peekKey = store.peekKeyFor(entry)
  const peekMessages = peekCacheMap[peekKey] || entry.peekMessages || []
  const isPeekLoading = !!peekLoadingMap[peekKey]
  const draft = nuanceDraft && nuanceDraft.uid === entry.uid ? nuanceDraft : null
  const verifyState = verifyingMap[entry.uid] || null
  const badgeColor = CAT_ACCENT[entry.category] || C.accent

  // Build category-specific interactive body
  let interactiveBody = null
  if (entry.kind === 'ask') {
    const useChoiceCards =
      Array.isArray(entry.choices) &&
      (entry.choices.length >= 2 ||
        (entry.choices.length === 1 &&
          (charCount(entry.choices[0].label) > 48 || Boolean(entry.choices[0].hasExplicitConsequence))))

    const shortcutsActive = Boolean(isActive && !entry.resolvedByAgent)
    const choiceButtons = useChoiceCards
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
            ...entry.choices.map((choice, idx) => {
              const isRec = Boolean(choice.recommended || choice.id === entry.recommended?.choice_id)
              const recUsesEnter = isRec && entry.category !== 'handson'
              const shortcutHint = !shortcutsActive
                ? ''
                : recUsesEnter
                  ? '⏎'
                  : idx < 9
                    ? (IS_MAC ? `⌥${idx + 1}` : `Alt+${idx + 1}`)
                    : ''
              const showChoiceReason =
                Boolean(choice.reason) &&
                choice.reason.toLowerCase() !== str(entry.recommended?.why).toLowerCase()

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
                      showChoiceReason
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
                            children: `Why: ${choice.reason}`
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
                }),
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': 'reply-nuance',
                  disabled,
                  onClick: () => store.openInlineInput(entry, 'nuance'),
                  children: 'Reply with Nuance… (r)'
                })
              ]
            })
          ]
        })
      : null

    const singleDecisionBar = entry.category !== 'handson'
      ? (() => {
          const isOpenNuance = entry.recommended?.action === 'open_nuance'
          const showPrimaryBtn = !useChoiceCards
          return jsxs('div', {
            style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 },
            children: [
              showPrimaryBtn
                ? jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': isOpenNuance ? 'reply-nuance' : 'decide-recommended',
                    style: { ...WRAP_BTN_STYLE, ...ACCENT },
                    disabled,
                    onClick: () => {
                      if (isOpenNuance) store.openInlineInput(entry, 'nuance')
                      else void store.decideAsk(entry, entry.recommended)
                    },
                    children: `${entry.recommended.label} (⏎)`
                  })
                : null,
              !isOpenNuance
                ? jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'reply-nuance',
                    disabled,
                    onClick: () => store.openInlineInput(entry, 'nuance'),
                    children: 'Reply with Nuance… (r)'
                  })
                : null
            ]
          })
        })()
      : null

    interactiveBody = jsxs('div', {
      'data-slot': 'attention-actions',
      style: { display: 'flex', flexDirection: 'column', gap: 10 },
      children: [
        choiceButtons,
        handsOnBox,
        singleDecisionBar,
        draft && draft.mode === 'nuance'
          ? jsxs('div', {
              'data-slot': 'attention-nuance-box',
              style: { display: 'flex', alignItems: 'center', gap: 8 },
              children: [
                jsx('input', {
                  type: 'text',
                  autoFocus: true,
                  'data-slot': 'attention-nuance-input',
                  value: draft.value,
                  placeholder: 'Add nuance or custom instruction to unblock…',
                  className: 'h-7 min-w-0 flex-1 rounded-md border border-(--border) bg-transparent px-2 text-[0.8125rem] outline-none focus:border-(--accent)',
                  onChange: e => store.$nuanceDraft.set({ ...draft, value: e.target.value }),
                  onKeyDown: e => {
                    if (e.key === 'Escape') {
                      e.preventDefault()
                      store.$nuanceDraft.set(null)
                    } else if (e.key === 'Enter' && !e.isComposing && str(draft.value).trim()) {
                      e.preventDefault()
                      void store.decideAsk(entry, nuanceSubmitChoice(entry, str(draft.value).trim()))
                    }
                  }
                }),
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': 'submit-nuance',
                  style: ACCENT,
                  disabled: disabled || !str(draft.value).trim(),
                  onClick: () => void store.decideAsk(entry, nuanceSubmitChoice(entry, str(draft.value).trim())),
                  children: 'Send & Unblock'
                }),
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  onClick: () => store.$nuanceDraft.set(null),
                  children: 'Cancel'
                })
              ]
            })
          : null
      ]
    })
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
          ? jsxs('div', {
              'data-slot': 'attention-tweet-editor',
              style: { display: 'flex', flexDirection: 'column', gap: 6, padding: '10px 12px', borderRadius: 10, border: `1px solid ${C.accent}` },
              children: [
                jsx('textarea', {
                  rows: 4,
                  autoFocus: true,
                  'data-slot': 'attention-edit-textarea',
                  value: str(draft.value),
                  className: 'w-full resize-y rounded-md border border-(--border) bg-transparent px-2 py-1 text-[0.8125rem] outline-none focus:border-(--accent)',
                  onChange: e => store.$nuanceDraft.set({ ...draft, value: e.target.value }),
                  onKeyDown: e => {
                    if (e.key === 'Escape') {
                      e.preventDefault()
                      store.$nuanceDraft.set(null)
                    } else if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !editOver && str(draft.value).trim()) {
                      e.preventDefault()
                      if (isLiveSocialPublishAction(entry, draft.action)) {
                        store.schedulePublishWithUndo(entry, draft.action, str(draft.value))
                      } else if (entry.raw) {
                        void store.act(entry.raw, draft.action, str(draft.value)).then(ok => {
                          if (ok) store.$nuanceDraft.set(null)
                        })
                      }
                    }
                  }
                }),
                jsxs('div', {
                  style: { display: 'flex', alignItems: 'center', gap: 8 },
                  children: [
                    jsx('span', {
                      'data-slot': 'attention-edit-count',
                      style: { flex: 1, fontSize: '0.75rem', fontVariantNumeric: 'tabular-nums', color: editOver ? 'var(--destructive, #e5484d)' : C.muted },
                      children: counterText(draft.value, editMax)
                    }),
                    jsx('button', {
                      type: 'button',
                      className: BTN,
                      onClick: () => store.$nuanceDraft.set(null),
                      children: 'Cancel'
                    }),
                    jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'submit-tweet-edit',
                      style: ACCENT,
                      disabled: disabled || !!editOver || !str(draft.value).trim(),
                      onClick: () => {
                        if (isLiveSocialPublishAction(entry, draft.action)) {
                          store.schedulePublishWithUndo(entry, draft.action, str(draft.value))
                        } else if (entry.raw) {
                          void store.act(entry.raw, draft.action, str(draft.value)).then(ok => {
                            if (ok) store.$nuanceDraft.set(null)
                          })
                        }
                      },
                      children: 'Post (5s Undo)'
                    })
                  ]
                })
              ]
            })
          : null,
        draft && draft.mode === 'riff'
          ? jsxs('div', {
              'data-slot': 'attention-riff-box',
              style: { display: 'flex', alignItems: 'center', gap: 8 },
              children: [
                jsx('input', {
                  type: 'text',
                  autoFocus: true,
                  'data-slot': 'attention-riff-input',
                  value: draft.value,
                  placeholder: 'Steer Hermes inline (e.g. shorter, punchier, reference benchmark)…',
                  className: 'h-7 min-w-0 flex-1 rounded-md border border-(--border) bg-transparent px-2 text-[0.8125rem] outline-none focus:border-(--accent)',
                  onChange: e => store.$nuanceDraft.set({ ...draft, value: e.target.value }),
                  onKeyDown: e => {
                    if (e.key === 'Escape') {
                      e.preventDefault()
                      store.$nuanceDraft.set(null)
                    } else if (e.key === 'Enter' && !e.isComposing && str(draft.value).trim()) {
                      e.preventDefault()
                      void store.riffItem(entry, draft.value)
                    }
                  }
                }),
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': 'submit-riff',
                  style: ACCENT,
                  disabled: disabled || !str(draft.value).trim(),
                  onClick: () => void store.riffItem(entry, draft.value),
                  children: 'Send Riff'
                }),
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  onClick: () => store.$nuanceDraft.set(null),
                  children: 'Cancel'
                })
              ]
            })
          : null,
        !isWeeklyBatch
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
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': 'riff-tweet',
                  style: entry.kind === 'social_session' ? ACCENT : undefined,
                  disabled,
                  onClick: () => store.openInlineInput(entry, 'riff'),
                  children: 'Riff with Hermes (r)'
                }),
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
          ? jsxs('div', {
              'data-slot': 'attention-proposal-editor',
              style: { display: 'flex', flexDirection: 'column', gap: 6, padding: '10px 12px', borderRadius: 10, border: `1px solid ${C.accent}` },
              children: [
                jsx('textarea', {
                  rows: 3,
                  autoFocus: true,
                  'data-slot': 'attention-edit-textarea',
                  value: str(draft.value),
                  className: 'w-full resize-y rounded-md border border-(--border) bg-transparent px-2 py-1 text-[0.8125rem] outline-none focus:border-(--accent)',
                  onChange: e => store.$nuanceDraft.set({ ...draft, value: e.target.value }),
                  onKeyDown: e => {
                    if (e.key === 'Escape') {
                      e.preventDefault()
                      store.$nuanceDraft.set(null)
                    } else if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !propEditOver && !propEditEmpty) {
                      e.preventDefault()
                      if (entry.raw && draft.action) {
                        void store.act(entry.raw, draft.action, str(draft.value)).then(ok => {
                          if (ok) store.$nuanceDraft.set(null)
                        })
                      }
                    }
                  }
                }),
                jsxs('div', {
                  style: { display: 'flex', alignItems: 'center', gap: 8 },
                  children: [
                    jsx('span', {
                      'data-slot': 'attention-edit-count',
                      style: { flex: 1, fontSize: '0.75rem', fontVariantNumeric: 'tabular-nums', color: propEditOver ? 'var(--destructive, #e5484d)' : C.muted },
                      children: counterText(draft.value, propEditMax)
                    }),
                    jsx('button', {
                      type: 'button',
                      className: BTN,
                      onClick: () => store.$nuanceDraft.set(null),
                      children: 'Cancel'
                    }),
                    jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'submit-proposal-edit',
                      style: ACCENT,
                      disabled: disabled || !!propEditOver || propEditEmpty,
                      onClick: () => {
                        if (entry.raw && draft.action) {
                          void store.act(entry.raw, draft.action, str(draft.value)).then(ok => {
                            if (ok) store.$nuanceDraft.set(null)
                          })
                        }
                      },
                      children: str(draft.action?.label || 'Submit')
                    })
                  ]
                })
              ]
            })
          : null,
        draft && draft.mode === 'nuance'
          ? jsxs('div', {
              'data-slot': 'attention-nuance-box',
              style: { display: 'flex', alignItems: 'center', gap: 8 },
              children: [
                jsx('input', {
                  type: 'text',
                  autoFocus: true,
                  'data-slot': 'attention-nuance-input',
                  value: draft.value,
                  placeholder: 'Steer Hermes inline on this proposal…',
                  className: 'h-7 min-w-0 flex-1 rounded-md border border-(--border) bg-transparent px-2 text-[0.8125rem] outline-none focus:border-(--accent)',
                  onChange: e => store.$nuanceDraft.set({ ...draft, value: e.target.value }),
                  onKeyDown: e => {
                    if (e.key === 'Escape') {
                      e.preventDefault()
                      store.$nuanceDraft.set(null)
                    } else if (e.key === 'Enter' && !e.isComposing && str(draft.value).trim()) {
                      e.preventDefault()
                      void store.riffItem(entry, draft.value)
                    }
                  }
                }),
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': 'submit-proposal-riff',
                  style: ACCENT,
                  disabled: disabled || !str(draft.value).trim(),
                  onClick: () => void store.riffItem(entry, draft.value),
                  children: 'Send Riff'
                }),
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  onClick: () => store.$nuanceDraft.set(null),
                  children: 'Cancel'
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
              'data-action': 'riff-proposal',
              disabled,
              onClick: () => store.openInlineInput(entry, 'nuance'),
              children: 'Riff with Hermes (r)'
            }),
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
    onClick: e => {
      if (hasSelectionWithin(e) || isInteractiveTarget(e?.target)) return
      if (store.$layout?.get?.() === 'stream' && store.$selectedUid?.get?.() !== entry.uid) {
        store.$selectedUid.set(entry.uid)
      }
    },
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
          jsx('span', { 'data-slot': 'attention-origin', children: entry.origin }),
          ago(entry.updated_at || entry.created_at) ? jsx('span', { children: `· ${ago(entry.updated_at || entry.created_at)}` }) : null,
          jsx('span', {
            'data-slot': 'attention-impact',
            style: { padding: '1px 7px', borderRadius: 999, border: `1px solid ${C.border}`, fontSize: '0.6875rem' },
            children: entry.impact
          }),
          jsxs('div', {
            style: { marginLeft: 'auto', display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
            children: [
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'peek-session',
                'aria-expanded': isPeekOpen ? 'true' : 'false',
                onClick: () => store.togglePeek(entry),
                children: 'Peek Session (p)'
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'open-working-session',
                onClick: () => store.openWorkingSession(entry),
                children: 'Open Working Session ↗'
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

      // 2. ★ Recommended Callout
      jsxs('div', {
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
      }),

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
          jsxs('div', {
            style: {
              ...AI_STYLES.briefCol,
              gridColumn: '1 / -1',
              paddingTop: 8,
              borderTop: `1px solid ${C.border}`,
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
        ]
      }),

      // 4. Inline Interactive Body & Actions
      interactiveBody,

      // 4b. Inline Discussion Session (per-card hidden chat with Hermes)
      jsx(AttentionDiscussSection, { store, entry }),

      // 5. Inline Peek Drawer
      isPeekOpen
        ? jsxs('section', {
            'data-slot': 'attention-peek',
            style: {
              marginTop: 4,
              padding: '10px 12px',
              borderRadius: 10,
              border: `1px solid ${C.border}`,
              background: 'color-mix(in srgb, var(--foreground) 4%, transparent)',
              display: 'flex',
              flexDirection: 'column',
              gap: 8,
              maxHeight: 280,
              overflowY: 'auto'
            },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', gap: 8, fontSize: '0.75rem', color: C.muted },
                children: [
                  jsx('strong', { style: { color: 'var(--foreground)' }, children: `Transcript Peek · ${entry.peekSessionId || entry.session_id}` }),
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    style: { marginLeft: 'auto' },
                    onClick: () => void store.fetchPeek(entry),
                    children: 'Refresh'
                  })
                ]
              }),
              isPeekLoading && !peekMessages.length
                ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: 'Loading transcript…' })
                : !peekMessages.length
                  ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: 'No transcript messages available.' })
                  : peekMessages.map((msg, idx) =>
                      jsxs('div', {
                        'data-slot': 'attention-peek-message',
                        style: { padding: '6px 8px', borderRadius: 6, border: `1px solid ${C.border}`, fontSize: '0.75rem' },
                        children: [
                          jsx('div', {
                            style: { fontWeight: 600, fontSize: '0.6875rem', color: C.muted, textTransform: 'uppercase', marginBottom: 2 },
                            children: str(msg.role || 'assistant')
                          }),
                          jsx('div', { style: { whiteSpace: 'pre-wrap' }, children: str(msg.content ?? msg.text ?? '') })
                        ]
                      }, idx)
                    )
            ]
          })
        : null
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
  const layout = useValue(store.$layout)
  const calmSidebar = useValue(store.$calmSidebar)
  const selected = useValue(store.$selected)
  const discussionsByGw = useValue(store.$discussionsByGw)
  const discussThreadsMap = useValue(store.$discussThreads)

  const counts = categoryCounts(attention)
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

  const focusDiscussInput = (pageEl, uid) => {
    if (!pageEl || typeof pageEl.querySelector !== 'function') return
    const sel = uid
      ? `[data-slot="attention-discuss-input"][data-uid="${String(uid).replace(/"/g, '\\"')}"]`
      : '[data-slot="attention-discuss-input"]'
    const input = pageEl.querySelector(sel) || pageEl.querySelector('[data-slot="attention-discuss-input"]')
    input?.focus?.()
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
    const idx = activeEntry ? filtered.findIndex(x => x.uid === activeEntry.uid) : 0
    if (e.key === 'j' || e.key === 'ArrowDown') {
      e.preventDefault()
      const next = filtered[Math.min(filtered.length - 1, idx + 1)]
      if (next) store.$selectedUid.set(next.uid)
    } else if (e.key === 'k' || e.key === 'ArrowUp') {
      e.preventDefault()
      const prev = filtered[Math.max(0, idx - 1)]
      if (prev) store.$selectedUid.set(prev.uid)
    } else if (e.key === 'd' && activeEntry) {
      e.preventDefault()
      const pageEl = e.currentTarget
      store.$discussOpen.set({ ...(store.$discussOpen.get() || {}), [activeEntry.uid]: true })
      focusDiscussInput(pageEl, activeEntry.uid)
      if (typeof setTimeout === 'function') setTimeout(() => focusDiscussInput(pageEl, activeEntry.uid), 0)
    } else if (e.key === 'p' && activeEntry) {
      e.preventDefault()
      store.togglePeek(activeEntry)
    } else if (e.key === 'r' && activeEntry && !activeEntry.resolvedByAgent) {
      e.preventDefault()
      store.openInlineInput(activeEntry, activeEntry.category === 'tweets' ? 'riff' : 'nuance')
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
        else void store.decideAsk(activeEntry, activeEntry.recommended)
      } else if (activeEntry.category === 'tweets' && activeEntry.kind === 'inbox') {
        const primary = recommendedInboxAction(activeEntry, selected)
        if (primary) store.runAttentionAction(activeEntry, primary)
      } else if (activeEntry.category === 'tweets' && activeEntry.kind === 'social_session') {
        store.openInlineInput(activeEntry, 'riff')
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
      // Top Header
      jsxs('div', {
        'data-slot': 'attention-header',
        style: AI_STYLES.topBar,
        children: [
          jsx('span', { className: 'codicon codicon-inbox', style: { color: C.accent, fontSize: '1rem' }, 'aria-hidden': true }),
          jsx('h1', { style: { margin: 0, fontSize: '1rem', fontWeight: 700 }, children: 'Attention Inbox' }),
          jsx('span', {
            'data-slot': 'attention-total-count',
            style: { fontSize: '0.75rem', color: C.muted },
            children: counts.all ? `${counts.all} needing you` : 'All clear'
          }),
          jsxs('div', {
            style: { marginLeft: 'auto', display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 },
            children: [
              jsxs('div', {
                'data-slot': 'attention-layout-toggle',
                style: { display: 'inline-flex', borderRadius: 8, border: `1px solid ${C.border}`, overflow: 'hidden' },
                children: [
                  jsx('button', {
                    type: 'button',
                    'data-layout': 'split',
                    'aria-pressed': layout === 'split' ? 'true' : 'false',
                    onClick: () => store.setLayout('split'),
                    style: {
                      padding: '4px 10px',
                      border: 0,
                      fontSize: '0.75rem',
                      cursor: 'pointer',
                      background: layout === 'split' ? 'color-mix(in srgb, var(--accent) 16%, transparent)' : 'transparent',
                      color: layout === 'split' ? 'var(--foreground)' : C.muted
                    },
                    children: 'Split Triage'
                  }),
                  jsx('button', {
                    type: 'button',
                    'data-layout': 'stream',
                    'aria-pressed': layout === 'stream' ? 'true' : 'false',
                    onClick: () => store.setLayout('stream'),
                    style: {
                      padding: '4px 10px',
                      border: 0,
                      borderLeft: `1px solid ${C.border}`,
                      fontSize: '0.75rem',
                      cursor: 'pointer',
                      background: layout === 'stream' ? 'color-mix(in srgb, var(--accent) 16%, transparent)' : 'transparent',
                      color: layout === 'stream' ? 'var(--foreground)' : C.muted
                    },
                    children: 'Focused Stream'
                  })
                ]
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-slot': 'calm-sidebar-toggle',
                'aria-pressed': calmSidebar ? 'true' : 'false',
                title: 'Quiet red/amber session status stripes in the sidebar so attention lives in one calm place',
                onClick: () => store.setCalmSidebar(!calmSidebar),
                children: calmSidebar ? 'Calm Sidebar: On' : 'Calm Sidebar: Off'
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'refresh-attention',
                onClick: () => void store.refresh(),
                children: 'Refresh'
              })
            ]
          })
        ]
      }),

      // Category Filter Bar
      jsx('div', {
        'data-slot': 'attention-filter-bar',
        style: AI_STYLES.filterBar,
        children: CATEGORIES.map(cat => {
          const active = category === cat.id
          return jsxs('button', {
            type: 'button',
            'data-category': cat.id,
            'aria-pressed': active ? 'true' : 'false',
            style: AI_STYLES.pillBtn(active),
            onClick: () => store.setCategory(cat.id),
            children: [
              jsx('span', { children: cat.label }),
              jsx('span', {
                'data-slot': `attention-count-${cat.id}`,
                style: { fontVariantNumeric: 'tabular-nums', opacity: 0.8 },
                children: String(counts[cat.id] ?? 0)
              })
            ]
          }, cat.id)
        })
      }),

      // Main Body: Empty / Split Triage / Focused Stream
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
                  category !== 'all'
                    ? jsx('button', {
                        type: 'button',
                        className: BTN,
                        onClick: () => store.setCategory('all'),
                        children: 'Show All Needs You'
                      })
                    : null
                ]
              })
            ]
          })
        : layout === 'stream'
          ? jsx('div', {
              'data-slot': 'attention-stream-view',
              style: AI_STYLES.streamWrap,
              children: filtered.map(entry =>
                jsx(
                  AttentionCardDetail,
                  { store, entry, isActive: Boolean(activeEntry && activeEntry.uid === entry.uid) },
                  entry.uid
                )
              )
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

// ── Auto-Vetter UI (Titlebar Chip, History Panel, Per-Card Vetting Badge) ───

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

export function VetterSpark({ values = [], w = 28, h = 14 }) {
  const list = Array.isArray(values) && values.length ? values.map(x => Number(x) || 0) : [0, 0]
  const ptsArr = list.length === 1 ? [list[0], list[0]] : list
  const mn = Math.min(...ptsArr, 0)
  const mx = Math.max(...ptsArr, 1e-9)
  const span = Math.max(mx - mn, 1e-9)
  const pts = ptsArr
    .map((x, i) => `${((i / Math.max(ptsArr.length - 1, 1)) * w).toFixed(1)},${(h - 1 - ((x - mn) / span) * (h - 2)).toFixed(1)}`)
    .join(' ')
  return jsx('svg', {
    width: w,
    height: h,
    viewBox: `0 0 ${w} ${h}`,
    'aria-hidden': 'true',
    'data-slot': 'vetter-spark',
    className: 'hermes-vet-spark',
    children: jsx('polyline', {
      points: pts,
      fill: 'none',
      stroke: 'currentColor',
      strokeWidth: 1.4
    })
  })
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
      padding: '8px 10px',
      borderRadius: 8,
      border: `1px solid ${C.border}`,
      background: 'color-mix(in srgb, var(--foreground) 3%, transparent)',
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

export function VetterHistoryPanel({ store }) {
  const range = useValue(store.$vettingRange)
  const filter = useValue(store.$vettingFilter)
  const summary = useValue(store.$vettingSummary)
  const summaryLoading = useValue(store.$vettingSummaryLoading)
  const summaryError = useValue(store.$vettingSummaryError)
  const history = useValue(store.$vettingHistory)
  const historyLoading = useValue(store.$vettingHistoryLoading)
  const historyError = useValue(store.$vettingHistoryError)
  const expandedMap = useValue(store.$vettingExpanded)
  const disagreeDraft = useValue(store.$vettingDisagreeDraft)
  const feedbackBusy = useValue(store.$vettingFeedbackBusy)
  const feedbackError = useValue(store.$vettingFeedbackError)

  const m = extractVettingMetrics(summary)
  const health = vettingHealthStatus(summary, { error: summaryError })

  const metricBoxStyle = {
    display: 'flex',
    flexDirection: 'column',
    gap: 2,
    padding: '7px 9px',
    borderRadius: 8,
    border: `1px solid ${C.border}`,
    background: 'color-mix(in srgb, var(--foreground) 3%, transparent)',
    minWidth: 0
  }

  return jsxs('div', {
    'data-slot': 'vetter-history-panel',
    'data-selectable-text': 'true',
    tabIndex: -1,
    onKeyDown: onScopedSelectAllKeyDown,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 10,
      padding: 12,
      fontSize: '0.8125rem',
      color: 'var(--foreground)',
      userSelect: 'text',
      WebkitUserSelect: 'text',
      outline: 'none'
    },
    children: [
      // Header + Range Selector
      jsxs('div', {
        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', gap: 6, fontWeight: 650, fontSize: '0.875rem' },
            children: [
              jsx('span', { className: 'hermes-vet-dot', 'data-health': health, 'aria-hidden': 'true' }),
              jsx('span', { children: 'Auto-Vetter' }),
              jsx('span', {
                style: { fontSize: '0.75rem', fontWeight: 500, color: C.muted, fontVariantNumeric: 'tabular-nums' },
                children: formatVetRate(summary, { loading: summaryLoading, error: summaryError })
              })
            ]
          }),
          jsxs('div', {
            'data-slot': 'vetter-range-selector',
            role: 'group',
            'aria-label': 'Vetter time range',
            style: { marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 4 },
            children: [
              ...VETTING_RANGES.map(r =>
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': `vetter-range-${r}`,
                  'aria-pressed': range === r ? 'true' : 'false',
                  style: range === r ? { ...ACCENT, padding: '2px 7px', fontSize: '0.6875rem' } : { padding: '2px 7px', fontSize: '0.6875rem' },
                  onClick: () => store.setVettingRange(r),
                  children: r
                }, r)
              ),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'vetter-refresh',
                style: { padding: '2px 7px', fontSize: '0.6875rem' },
                onClick: () => {
                  void store.fetchVettingSummary()
                  void store.fetchVettingHistory()
                },
                children: '↻'
              })
            ]
          })
        ]
      }),

      summaryError
        ? jsx('div', {
            'data-slot': 'vetter-summary-error',
            style: { padding: '6px 9px', borderRadius: 6, border: '1px solid #ef4444', color: '#ef4444', fontSize: '0.75rem' },
            children: `Summary unavailable: ${summaryError}`
          })
        : null,

      // Health Strip (5 compact metrics)
      jsxs('div', {
        'data-slot': 'vetter-health-strip',
        style: {
          display: 'grid',
          gridTemplateColumns: 'repeat(5, minmax(0, 1fr))',
          gap: 6
        },
        children: [
          // 1. Auto-resolved %
          jsxs('div', {
            'data-slot': 'vetter-metric-autoresolved',
            style: metricBoxStyle,
            children: [
              jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Auto-resolved' }),
              jsx('div', { style: { fontSize: '0.95rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: formatVetPct(m.deflectionPct) }),
              jsx('div', { style: { fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${m.autoResolved}/${m.total} · ${m.escalated} esc · ${m.failed} fail` })
            ]
          }),
          // 2. Queue & Latency
          jsxs('div', {
            'data-slot': 'vetter-metric-queue',
            style: metricBoxStyle,
            children: [
              jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Queue & p50' }),
              jsx('div', { style: { fontSize: '0.95rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: formatVetLatency(m.p50Ms, m.p50Sec) }),
              jsx('div', { style: { fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${m.queued}q · ${m.inFlight} active` })
            ]
          }),
          // 3. Token Spend & Cost
          jsxs('div', {
            'data-slot': 'vetter-metric-cost',
            style: metricBoxStyle,
            children: [
              jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Spend' }),
              jsx('div', { style: { fontSize: '0.95rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: `${formatVetCost(m.costUsd)}` }),
              jsx('div', { style: { fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${formatVetTokens(m.totalTokens)} · ${formatVetTokens(m.avgTokens)} / ${formatVetCost(m.avgCostUsd)}` })
            ]
          }),
          // 4. Stick Rate & Re-approvals
          jsxs('div', {
            'data-slot': 'vetter-metric-stick',
            style: metricBoxStyle,
            children: [
              jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Stick Rate' }),
              jsx('div', { style: { fontSize: '0.95rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: formatVetPct(m.stickRatePct) }),
              jsx('div', { style: { fontSize: '0.6875rem', color: m.reapprovedCount > 0 ? '#f59e0b' : C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${m.reapprovedCount} re-approved 2×+` })
            ]
          }),
          // 5. Your Agreement Rate
          jsxs('div', {
            'data-slot': 'vetter-metric-agreement',
            style: metricBoxStyle,
            children: [
              jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Agreement' }),
              jsx('div', { style: { fontSize: '0.95rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: formatVetPct(m.agreementPct) }),
              jsx('div', { style: { fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `👍 ${m.agreedCount} · 👎 ${m.disagreedCount}` })
            ]
          })
        ]
      }),

      // Filter Pills
      jsx('div', {
        'data-slot': 'vetter-filters',
        style: { display: 'flex', flexWrap: 'wrap', gap: 5 },
        children: VETTING_FILTERS.map(f =>
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': `vetter-filter-${f.id}`,
            'aria-pressed': filter === f.id ? 'true' : 'false',
            style: filter === f.id ? { ...ACCENT, padding: '2px 8px', fontSize: '0.6875rem' } : { padding: '2px 8px', fontSize: '0.6875rem' },
            onClick: () => store.setVettingFilter(f.id),
            children: f.label
          }, f.id)
        )
      }),

      // History List
      jsxs('div', {
        'data-slot': 'vetter-history-list',
        style: { display: 'flex', flexDirection: 'column', gap: 6, maxHeight: 380, overflowY: 'auto' },
        children: [
          historyError
            ? jsx('div', {
                'data-slot': 'vetter-history-error',
                style: { padding: '6px 9px', borderRadius: 6, border: '1px solid #ef4444', color: '#ef4444', fontSize: '0.75rem' },
                children: `History unavailable: ${historyError}`
              })
            : null,
          historyLoading && !history.length
            ? jsx('div', { style: { padding: 12, textAlign: 'center', color: C.muted, fontSize: '0.75rem' }, children: 'Loading vetter history…' })
            : !history.length
              ? jsx('div', { 'data-slot': 'vetter-history-empty', style: { padding: 12, textAlign: 'center', color: C.muted, fontSize: '0.75rem' }, children: 'No vetting runs match this filter.' })
              : history.map((run, idx) => {
                  const runId = str(run.run_id || run.id || `run-${idx}`).trim()
                  const cardTitle = str(run.card_title || run.title || run.card_id || runId)
                  const cardId = str(run.card_id || '').trim()
                  const lane = str(run.lane || run.repo || '').trim()
                  const session = str(run.owning_session_id || run.session_id || '').trim()
                  const outcome = vettingOutcomeMeta(run)
                  const downstream = vettingDownstreamMeta(run)
                  const reapprovalCount = finiteNum(run.reapproval_count) ?? 0
                  const passNum = finiteNum(run.pass_number ?? run.vetting_passes ?? run.pass_count) ?? 1
                  const passes = Math.max(reapprovalCount, passNum, 1)
                  const isReapproved = passes >= 2
                  const latText = formatVetLatency(run.latency_ms, run.latency_s)
                  const runTotalTokens = finiteNum(run.total_tokens ?? run.tokens)
                    ?? ((finiteNum(run.input_tokens) != null || finiteNum(run.output_tokens) != null)
                      ? (finiteNum(run.input_tokens) || 0) + (finiteNum(run.output_tokens) || 0)
                      : null)
                  const tokText = formatVetTokens(runTotalTokens)
                  const costText = formatVetCost(run.cost_usd)
                  const expanded = Boolean(expandedMap[runId])
                  const fbVerdict = str(run.human_verdict ?? run.feedback_verdict ?? run.human_feedback?.verdict ?? '').trim().toLowerCase()
                  const fbNote = str(run.human_note ?? run.feedback_note ?? run.human_feedback?.note ?? '').trim()
                  const recalled = Boolean(run.recalled_to_inbox ?? run.human_feedback?.recall_to_inbox)
                  const isDisagreeOpen = disagreeDraft && disagreeDraft.run_id === runId
                  const busy = Boolean(feedbackBusy[runId])
                  const rowErr = feedbackError[runId]
                  const sources = Array.isArray(run.context_sources)
                    ? run.context_sources
                    : Array.isArray(run.sources)
                      ? run.sources
                      : []
                  const question = str(run.worker_question || run.question || run.original_question || '').trim()
                  const rationale = str(run.rationale || run.vetter_rationale || run.why_agent_could_not_decide || run.summary || '').trim()

                  return jsxs('div', {
                    'data-slot': 'vetter-history-row',
                    'data-run-id': runId,
                    style: {
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 6,
                      padding: '8px 10px',
                      borderRadius: 8,
                      border: `1px solid ${C.border}`,
                      background: 'color-mix(in srgb, var(--foreground) 2%, transparent)'
                    },
                    children: [
                      // Top row: title, metadata, badges
                      jsxs('div', {
                        style: { display: 'flex', alignItems: 'flex-start', gap: 8 },
                        children: [
                          jsxs('button', {
                            type: 'button',
                            'data-action': 'vetter-toggle-row',
                            'aria-expanded': expanded ? 'true' : 'false',
                            onClick: e => {
                              if (hasSelectionWithin(e)) return
                              store.toggleVettingRow(runId)
                            },
                            style: {
                              flex: 1,
                              minWidth: 0,
                              textAlign: 'left',
                              background: 'transparent',
                              border: 0,
                              padding: 0,
                              cursor: 'pointer',
                              color: 'inherit',
                              display: 'flex',
                              flexDirection: 'column',
                              gap: 3,
                              userSelect: 'text',
                              WebkitUserSelect: 'text'
                            },
                            children: [
                              jsxs('div', {
                                style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 5 },
                                children: [
                                  jsx('span', { style: { fontWeight: 600, fontSize: '0.8125rem' }, children: cardTitle }),
                                  jsx('span', { 'data-slot': 'vetter-outcome-badge', style: vetBadgeStyle(outcome.tone), children: outcome.label }),
                                  jsx('span', {
                                    'data-slot': 'vetter-pass-badge',
                                    style: vetBadgeStyle(isReapproved ? 'amber' : 'muted'),
                                    children: isReapproved ? `${passes}× re-approved` : '1st pass'
                                  }),
                                  downstream
                                    ? jsx('span', {
                                        'data-slot': 'vetter-downstream-badge',
                                        style: vetBadgeStyle(downstream.tone),
                                        children: downstream.label
                                      })
                                    : null
                                ]
                              }),
                              jsxs('div', {
                                style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                                children: [
                                  cardId ? jsx('span', { children: cardId }) : null,
                                  lane ? jsx('span', { children: `· ${lane}` }) : null,
                                  session ? jsx('span', { children: `· ${session}` }) : null,
                                  jsx('span', { 'data-slot': 'vetter-row-cost', children: `· ${latText} · ${tokText} tok · ${costText}` }),
                                  ago(run.ended_at || run.started_at || run.created_at || run.completed_at) ? jsx('span', { children: `· ${ago(run.ended_at || run.started_at || run.created_at || run.completed_at)}` }) : null
                                ]
                              })
                            ]
                          }),

                          // Spot-check controls
                          jsxs('div', {
                            'data-slot': 'vetter-feedback-controls',
                            style: { display: 'flex', alignItems: 'center', gap: 4, flexShrink: 0 },
                            children: [
                              jsx('button', {
                                type: 'button',
                                className: BTN,
                                'data-action': 'vetter-agree',
                                'aria-pressed': fbVerdict === 'agree' ? 'true' : 'false',
                                disabled: busy,
                                style: fbVerdict === 'agree'
                                  ? { ...vetBadgeStyle('green'), padding: '2px 7px' }
                                  : { padding: '2px 7px', fontSize: '0.6875rem' },
                                onClick: () => void store.submitVettingFeedback(runId, { verdict: 'agree' }),
                                children: fbVerdict === 'agree' ? '👍 Agreed' : '👍 Agree'
                              }),
                              jsx('button', {
                                type: 'button',
                                className: BTN,
                                'data-action': 'vetter-disagree',
                                'aria-pressed': fbVerdict === 'disagree' || isDisagreeOpen ? 'true' : 'false',
                                disabled: busy,
                                style: fbVerdict === 'disagree'
                                  ? { ...vetBadgeStyle('red'), padding: '2px 7px' }
                                  : { padding: '2px 7px', fontSize: '0.6875rem' },
                                onClick: () => isDisagreeOpen ? store.closeVettingDisagree() : store.openVettingDisagree(runId),
                                children: fbVerdict === 'disagree' ? '👎 Disagreed' : '👎 Disagree'
                              })
                            ]
                          })
                        ]
                      }),

                      // Existing feedback note / recall status
                      fbVerdict === 'disagree' && (fbNote || recalled)
                        ? jsx('div', {
                            'data-slot': 'vetter-feedback-summary',
                            style: { fontSize: '0.6875rem', color: '#ef4444' },
                            children: [fbNote ? `Note: ${fbNote}` : '', recalled ? 'Recalled to Inbox' : ''].filter(Boolean).join(' · ')
                          })
                        : null,

                      rowErr
                        ? jsx('div', {
                            'data-slot': 'vetter-feedback-error',
                            style: { fontSize: '0.6875rem', color: '#ef4444' },
                            children: `Feedback error: ${rowErr}`
                          })
                        : null,

                      // Inline Disagree form
                      isDisagreeOpen
                        ? jsxs('div', {
                            'data-slot': 'vetter-disagree-form',
                            style: {
                              display: 'flex',
                              flexWrap: 'wrap',
                              alignItems: 'center',
                              gap: 6,
                              padding: '6px 8px',
                              borderRadius: 6,
                              border: `1px solid ${C.border}`,
                              background: 'color-mix(in srgb, var(--foreground) 4%, transparent)'
                            },
                            children: [
                              jsx('input', {
                                type: 'text',
                                'data-slot': 'vetter-disagree-note',
                                value: disagreeDraft.note,
                                placeholder: 'Why do you disagree? (optional 1-line note)…',
                                className: 'h-7 min-w-0 flex-1 rounded-md border border-(--border) bg-transparent px-2 text-[0.75rem] outline-none focus:border-(--accent)',
                                onChange: e => store.updateVettingDisagree({ note: e.target.value })
                              }),
                              jsxs('label', {
                                style: { display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: '0.6875rem', cursor: 'pointer', whiteSpace: 'nowrap' },
                                children: [
                                  jsx('input', {
                                    type: 'checkbox',
                                    'data-slot': 'vetter-disagree-recall',
                                    checked: Boolean(disagreeDraft.recall_to_inbox),
                                    onChange: e => store.updateVettingDisagree({ recall_to_inbox: Boolean(e.target.checked) })
                                  }),
                                  jsx('span', { children: 'Recall card to Inbox' })
                                ]
                              }),
                              jsx('button', {
                                type: 'button',
                                className: BTN,
                                'data-action': 'vetter-disagree-submit',
                                style: ACCENT,
                                disabled: busy,
                                onClick: () =>
                                  void store.submitVettingFeedback(runId, {
                                    verdict: 'disagree',
                                    note: disagreeDraft.note,
                                    recall_to_inbox: disagreeDraft.recall_to_inbox
                                  }),
                                children: 'Submit'
                              }),
                              jsx('button', {
                                type: 'button',
                                className: BTN,
                                'data-action': 'vetter-disagree-cancel',
                                onClick: () => store.closeVettingDisagree(),
                                children: 'Cancel'
                              })
                            ]
                          })
                        : null,

                      // Expanded details: worker's original question, Vetter's rationale, context sources consulted
                      expanded
                        ? jsxs('div', {
                            'data-slot': 'vetter-row-details',
                            style: {
                              display: 'flex',
                              flexDirection: 'column',
                              gap: 6,
                              paddingTop: 6,
                              borderTop: `1px dashed ${C.border}`,
                              fontSize: '0.75rem'
                            },
                            children: [
                              question
                                ? jsxs('div', {
                                    'data-slot': 'vetter-detail-question',
                                    children: [
                                      jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Worker Question' }),
                                      jsx('div', { style: { whiteSpace: 'pre-wrap' }, children: question })
                                    ]
                                  })
                                : null,
                              rationale
                                ? jsxs('div', {
                                    'data-slot': 'vetter-detail-rationale',
                                    children: [
                                      jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Vetter Rationale' }),
                                      jsx('div', { style: { whiteSpace: 'pre-wrap' }, children: rationale })
                                    ]
                                  })
                                : null,
                              sources.length
                                ? jsxs('div', {
                                    'data-slot': 'vetter-detail-sources',
                                    children: [
                                      jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Context Sources Consulted' }),
                                      jsx('div', {
                                        style: { display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 2 },
                                        children: sources.map((src, sIdx) =>
                                          jsx('span', {
                                            style: { padding: '1px 6px', borderRadius: 4, border: `1px solid ${C.border}`, fontSize: '0.6875rem', color: C.muted },
                                            children: typeof src === 'string' ? src : str(src?.label || src?.name || src?.path || src?.kind || JSON.stringify(src))
                                          }, sIdx)
                                        )
                                      })
                                    ]
                                  })
                                : null
                            ]
                          })
                        : null
                    ]
                  }, runId)
                })
        ]
      })
    ]
  })
}

export function VetterTitlebarChip({ store, placement = 'titlebar' }) {
  const summary = useValue(store.$vettingSummary)
  const loading = useValue(store.$vettingSummaryLoading)
  const error = useValue(store.$vettingSummaryError)
  const open = useValue(store.$vettingOpen)

  useEffect(() => {
    void store.fetchVettingSummary()
    const timer = typeof setInterval === 'function'
      ? setInterval(() => { if (!isHidden()) void store.fetchVettingSummary() }, VETTING_POLL_MS)
      : null
    const onToggle = () => store.toggleVettingOpen()
    const onShow = () => store.setVettingOpen(true)
    if (typeof window !== 'undefined' && window.addEventListener) {
      window.addEventListener(VETTER_TOGGLE_EVENT, onToggle)
      window.addEventListener(VETTER_SHOW_EVENT, onShow)
    }
    return () => {
      if (timer != null && typeof clearInterval === 'function') clearInterval(timer)
      if (typeof window !== 'undefined' && window.removeEventListener) {
        window.removeEventListener(VETTER_TOGGLE_EVENT, onToggle)
        window.removeEventListener(VETTER_SHOW_EVENT, onShow)
      }
    }
  }, [store])

  const health = vettingHealthStatus(summary, { error })
  const rateText = formatVetRate(summary, { loading, error })
  const q = vettingQueueCounts(summary)
  const sparkVals = vettingSparkValues(summary)
  const tip = vettingTooltipText(summary, { loading, error })
  const inTitlebar = placement === 'titlebar'

  const chipNode = jsxs(inTitlebar ? 'span' : 'button', {
    ...(inTitlebar ? {} : { type: 'button', onClick: () => store.toggleVettingOpen() }),
    className: 'hermes-vet-tbchip',
    'data-slot': 'vetter-titlebar-chip',
    'data-health': health,
    'aria-label': `Auto-Vetter: ${rateText}`,
    title: tip,
    children: [
      jsx('span', { className: 'hermes-vet-dot', 'data-slot': 'vetter-health-dot', 'data-health': health, 'aria-hidden': 'true' }),
      jsx(VetterSpark, { values: sparkVals }),
      jsx('span', { 'data-slot': 'vetter-rate', children: rateText }),
      q.total > 0
        ? jsx('span', { className: 'hermes-vet-queue', 'data-slot': 'vetter-queue', children: `· ${q.total}q` })
        : null
    ]
  })

  const PopoverComp = sdk.Popover
  const PopoverTriggerComp = sdk.PopoverTrigger
  const PopoverContentComp = sdk.PopoverContent
  if (PopoverComp && PopoverTriggerComp && PopoverContentComp) {
    const stop = e => e.stopPropagation()
    return jsxs(PopoverComp, {
      open,
      onOpenChange: v => store.setVettingOpen(v),
      children: [
        jsx(PopoverTriggerComp, { asChild: true, children: chipNode }),
        jsx(PopoverContentComp, {
          onOpenAutoFocus: e => e.preventDefault(),
          side: inTitlebar ? 'bottom' : 'top',
          align: 'end',
          sticky: 'always',
          'aria-label': 'Auto-Vetter History',
          onFocus: stop,
          onClick: stop,
          onPointerDown: stop,
          onPointerMove: stop,
          onPointerUp: stop,
          onKeyDown: e => { if (e.key !== 'Escape') e.stopPropagation() },
          onFocusOutside: e => e.preventDefault(),
          style: { width: 'min(680px, calc(100vw - 24px))', maxHeight: '84vh', overflowY: 'auto', padding: 0 },
          children: jsx(VetterHistoryPanel, { store })
        })
      ]
    })
  }

  return jsxs('span', {
    'data-slot': 'vetter-chip-wrap',
    children: [
      chipNode,
      open ? jsx(VetterHistoryPanel, { store }) : null
    ]
  })
}

export function vetterTitlebarTool(store) {
  return {
    id: 'vetter',
    label: 'Auto-Vetter',
    title: 'Auto-Vetter rate & history. Click to inspect decisions and spot-check.',
    span: VETTER_TITLEBAR_SPAN,
    className: 'hermes-vet-tool',
    icon: jsx(VetterTitlebarChip, { store, placement: 'titlebar' }),
    onSelect: event => {
      if (!event || event.detail === 0 || (event.currentTarget && event.target === event.currentTarget)) {
        if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof window.Event === 'function') {
          window.dispatchEvent(new window.Event(VETTER_TOGGLE_EVENT))
        } else {
          store.toggleVettingOpen()
        }
      }
    }
  }
}

export default {
  id: ID,
  name: 'Inbox',
  description: 'Unified Attention Inbox + left-pane Inbox of work needing you.',
  register(ctx) {
    const store = createStore(ctx)
    if (typeof window !== 'undefined') window.__inbox = { store, refresh: store.refresh }
    syncCalmSidebarStyle(store.$calmSidebar.get())
    ctx.onDispose?.(() => syncCalmSidebarStyle(false))
    syncVetterStyle(true)
    ctx.onDispose?.(() => syncVetterStyle(false))
    ctx.onDispose?.(() => store.dispose())
    void store.refresh()
    const subscribe = typeof ctx.onEvent === 'function' ? ctx.onEvent : host?.onEvent
    const offChanged = typeof subscribe === 'function' ? subscribe(CHANGED_EVENT, store.onChanged) : null
    if (typeof offChanged === 'function') ctx.onDispose?.(offChanged)
    const canSubPanel = typeof subscribe === 'function' && (typeof window !== 'undefined' || typeof host?.onEvent === 'function' || !ctx.hubRest)
    const offPanel = canSubPanel ? subscribe(SESSION_PANEL_CHANGED_EVENT, store.onPanelChanged) : null
    if (typeof offPanel === 'function') ctx.onDispose?.(offPanel)
    const offGateway = canSubPanel ? subscribe('*', store.onGatewayEvent) : null
    if (typeof offGateway === 'function') ctx.onDispose?.(offGateway)
    pollWhileVisible(ctx, () => void store.refresh(), POLL_MS, () => void store.onShow())
    // Focusing a message (from any door) marks it read.
    const unsub = host.state.focusedStoredSessionId?.listen?.(sid => store.markRead(itemFor(store.$items.get(), sid)))
    if (unsub) ctx.onDispose?.(unsub)
    // ⌘⇧A: archive + next inbox message (fork core; older cores archive via core).
    ctx.registerArchiveHotkeyHandler?.(store.archiveHotkey)
    // ⌥1…⌥9: card actions. Capture phase, so the composer never types ¡™£ for them.
    if (typeof window !== 'undefined' && window.addEventListener) {
      if (window.__inboxKeyDown) window.removeEventListener('keydown', window.__inboxKeyDown, true)
      window.__inboxKeyDown = store.onKeyDown
      window.addEventListener('keydown', store.onKeyDown, true)
      ctx.onDispose?.(() => {
        window.removeEventListener('keydown', store.onKeyDown, true)
        if (window.__inboxKeyDown === store.onKeyDown) window.__inboxKeyDown = null
      })
    }
    ctx.register({ id: 'section', area: SIDEBAR_SECTIONS_AREA, order: 5, render: () => jsx(Section, { store }) })
    ctx.register({ id: 'bar', area: COMPOSER_AREAS.top, order: -30, render: () => jsx(Bar, { store }) })
    ctx.register({ id: 'attention-page', area: ROUTES_AREA, data: { path: ATTENTION_PATH }, render: () => jsx(AttentionInboxPage, { store }) })
    ctx.register({ id: 'nav', area: SIDEBAR_NAV_AREA, data: { path: ATTENTION_PATH, label: 'Attention', codicon: 'inbox' } })
    const openAttention = () => host.navigate?.(ATTENTION_PATH)
    ctx.register({
      id: 'open-attention',
      area: PALETTE_AREA,
      data: { id: 'inbox.openAttention', action: 'inbox.openAttention', title: 'Open Attention Inbox', label: 'Open Attention Inbox', handler: openAttention, onSelect: openAttention, run: openAttention }
    })
    ctx.register({
      id: 'keybind-attention',
      area: KEYBINDS_AREA,
      data: { id: 'inbox.openAttention', label: 'Open Attention Inbox', defaultBinding: 'Mod+Shift+I', defaults: ['mod+shift+i'], category: 'navigation', handler: openAttention, run: openAttention }
    })
    if (TRANSCRIPT_DIRECTIVE_AREA) {
      ctx.register({ id: 'social-card', area: TRANSCRIPT_DIRECTIVE_AREA, data: { name: 'social-card', render: props => jsx(SocialCard, { store, ...props }) } })
    }
    // Auto-Vetter titlebar chip (right of throughput order 40, left of llm-split order 50)
    ctx.register({ id: 'vetter-titlebar-chip', area: 'titleBar.tools.right', order: 45, data: vetterTitlebarTool(store) })
    const showVetter = () => {
      if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof window.Event === 'function') {
        window.dispatchEvent(new window.Event(VETTER_SHOW_EVENT))
      } else {
        store.setVettingOpen(true)
      }
    }
    ctx.register({
      id: 'show-vetter',
      area: PALETTE_AREA,
      data: { id: 'inbox.showVetter', action: 'inbox.showVetter', title: 'Show Auto-Vetter History', label: 'Show Auto-Vetter History', keywords: ['vetter', 'autovet', 'vet', 'history', 'inbox'], handler: showVetter, onSelect: showVetter, run: showVetter }
    })
    log('registered')
  }
}
