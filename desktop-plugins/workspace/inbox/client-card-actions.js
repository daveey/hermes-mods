import { str } from './client-shared.js'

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

export const ARCHIVE = { id: 'archive', label: 'Archive', icon: 'archive', kind: 'archive' }

// Owner reports a card as noise: archive + mute its poster family + file a five-whys Kanban card.
export const JUNK = { id: 'junk', label: 'Junk (mute poster, file five-whys)', icon: 'trash', kind: 'junk' }

export const IS_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(str(navigator.platform || navigator.userAgent))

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

export const isEditable = el =>
  !!el && (!!el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(str(el.tagName)))

/** True when the user dragged a non-empty text selection inside `e.currentTarget` (suppress accidental click-toggle). */
export function hasSelectionWithin(e) {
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

export const isInteractiveTarget = el => {
  if (isEditable(el)) return true
  if (!el) return false
  const tag = str(el.tagName).toUpperCase()
  if (tag === 'BUTTON' || tag === 'A' || tag === 'SUMMARY') return true
  if (typeof el.closest === 'function') {
    return !!el.closest('button, a[href], summary, [role="button"], [role="link"], [role="menuitem"], [role="option"], [role="tab"], [role="dialog"], [role="alertdialog"]')
  }
  return false
}

export const VALID_CHOICE_ACTIONS = new Set(['release', 'retry', 'archive', 'keep_parked', 'select_value'])

export const recommendedInboxAction = (entry, selectedMap) => {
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

export function isWeeklyDraftsItem(item) {
  if (!item || typeof item !== 'object') return false
  const t = str(item.type).trim().toLowerCase()
  if (t === 'x-weekly-drafts') return true
  const f = item.fields || {}
  return Boolean(f.drafts)
}
