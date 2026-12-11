/**
 * Account Usage — status-bar chips + popover for pooled subscription & hermes-llm vault accounts.
 * - Reads gateway `model.options` plus `/last`, `/disabled`, `/forecast`, and `/vault/accounts` (when served).
 * - Exposes inline Pause (2h / indefinite), Resume, Remove, and Add account controls backed by `hermes-llm`,
 *   falling back cleanly to `model.options` rendering whenever `/vault/accounts` is unavailable.
 * - Push-driven (`plugin.account-usage.changed`, debounced by EVENT_GAP_MS + FOLLOWUP_MS), idle while hidden.
 */

import { atom, cn, host, Popover, PopoverContent, PopoverTrigger, STATUSBAR_AREAS, useValue } from '@hermes/plugin-sdk'
import { createElement as grafanaElement, useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

// Desktop disk plugins are single-file modules (no relative imports). All six HUD
// links read the same LOCAL Desktop setting, independent of the selected gateway.
export const GRAFANA_UID = 'hermes-llm-quota'
export function grafanaDashboardUrl(base) {
  if (typeof base !== 'string' || !base.trim()) return null
  try {
    const url = new URL(base.trim())
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) return null
    return `${url.href.replace(/\/+$/, '')}/d/${GRAFANA_UID}?from=now-24h`
  } catch { return null }
}

let grafanaOs
export function GrafanaLink() {
  const [url, setUrl] = useState(null)
  const [error, setError] = useState(false)
  useEffect(() => {
    let disposed = false
    Promise.resolve().then(() => globalThis.window?.hermesDesktop?.api({
      connectionId: 'local', method: 'GET', path: '/api/config'
    })).then(config => {
      if (!disposed) setUrl(grafanaDashboardUrl(config?.telemetry?.grafana_url))
    }).catch(() => { if (!disposed) setUrl(null) })
    return () => { disposed = true }
  }, [])
  if (!url) return null
  return grafanaElement('div', { style: { marginTop: 8, fontSize: 11, color: 'var(--ui-text-secondary)' } },
    grafanaElement('a', { href: url, 'data-grafana-dashboard': GRAFANA_UID,
      style: { textDecoration: 'underline', cursor: 'pointer' },
      onClick: async e => {
        e.preventDefault(); e.stopPropagation()
        try { setError(!await grafanaOs?.openExternal(url)) }
        catch { setError(true) }
      }
    }, 'Explore in Grafana ↗'),
    error ? grafanaElement('span', { role: 'alert', style: { marginLeft: 8 } }, 'Could not open browser') : null)
}
// End Grafana link


const ID = 'account-usage'
// Safety net; pushes drive the live updates (was 30 s, which also drove a provider usage fetch every 2 min).
const POLL_MS = 5 * 60_000
export const CHANGED_EVENT = 'plugin.account-usage.changed'
// A busy chat pushes once a minute per provider; several providers still mean one read per this gap.
export const EVENT_GAP_MS = 30_000
// The read after a push/show read that shows the provider fetch the first one started.
export const FOLLOWUP_MS = 8_000
const WARN_PCT = 80
// A credential that served a call within this window is "in use" (pulses); older = "last used" (ring).
const ACTIVE_MS = 10 * 60_000

const CSS = `
@keyframes hermes-au-pulse { 0% { transform: scale(1); opacity: .7 } 50% { transform: scale(1.65); opacity: 0 } 100% { transform: scale(1); opacity: 0 } }
.hermes-au-dot { position: relative }
.hermes-au-dot[data-mark='active'] { outline: 1.5px solid var(--au-c); outline-offset: 1px }
.hermes-au-dot[data-mark='active']::after { content: ''; position: absolute; inset: 0; border-radius: inherit; border: 1.5px solid var(--au-c); pointer-events: none; will-change: transform, opacity; animation: hermes-au-pulse 1.8s ease-in-out infinite }
.hermes-au-dot[data-mark='last'] { outline: 1.5px solid currentColor; outline-offset: 1px; opacity: .95 }
.hermes-au-row { width: 100%; text-align: left; border: 1px solid transparent; border-radius: 4px; padding: 5px 3px; background: transparent; color: inherit; cursor: pointer }
.hermes-au-row:hover { background: var(--chrome-action-hover) }
.hermes-au-row:focus-visible { outline: 2px solid var(--ui-accent); outline-offset: 2px }
.hermes-au-row:disabled { cursor: wait }
.hermes-au-row[data-unavailable]:disabled { cursor: not-allowed }
.hermes-au-fix { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 0 3px 5px 21px; font-size: 10.5px }
.hermes-au-fix button { color: var(--ui-accent, var(--accent)); border: 1px solid currentColor; border-radius: 3px; padding: 1px 7px; background: transparent; cursor: pointer; font-size: 10.5px }
.hermes-au-fix button:disabled { cursor: wait; opacity: .6 }
.hermes-au-fix code { overflow-wrap: anywhere; opacity: .8 }
.hermes-au-term { flex-basis: 100%; margin: 2px 0; padding: 5px 7px; max-height: 190px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; font: 10.5px/1.35 var(--font-mono, ui-monospace, monospace); border: 1px solid color-mix(in srgb, currentColor 22%, transparent); border-radius: 4px; user-select: text }
.hermes-au-termin { display: flex; gap: 6px; flex-basis: 100% }
.hermes-au-termin input { flex: 1; min-width: 0; font: inherit; padding: 2px 6px; color: inherit; background: transparent; border: 1px solid color-mix(in srgb, currentColor 30%, transparent); border-radius: 3px }
.hermes-au-line { display: flex; align-items: center; gap: 2px }
.hermes-au-line > .hermes-au-row { flex: 1; min-width: 0 }
.hermes-au-more { flex: none; width: 18px; height: 18px; border: 0; border-radius: 3px; padding: 0; background: transparent; color: var(--au-c, currentColor); cursor: pointer; font-size: 10px; line-height: 18px; opacity: .8; transition: transform .12s }
.hermes-au-more:hover { background: var(--chrome-action-hover); opacity: 1 }
.hermes-au-more[aria-expanded='true'] { transform: rotate(90deg) }
.hermes-au-more:focus-visible { outline: 2px solid var(--ui-accent); outline-offset: 1px }
.hermes-au-gap { flex: none; width: 18px }
.hermes-au-details { margin: 0 20px 4px 21px; padding: 4px 6px; border-left: 2px solid var(--au-c, var(--border)); font-size: 10.5px; display: flex; flex-direction: column; gap: 3px }
.hermes-au-details .hermes-au-fix { padding: 0 }
.hermes-au-pill { justify-self: start; font-size: 10px; padding: 0 5px; border-radius: 3px; border: 1px solid currentColor; color: var(--au-c); white-space: nowrap }
.hermes-au-next { display: inline-block; white-space: nowrap; color: var(--ui-accent); border: 1px solid currentColor; border-radius: 3px; padding: 0 4px; font-size: 10px; margin-left: 5px }
.hermes-au-signin { display: inline-block; white-space: nowrap; color: #f85149; border: 1px solid currentColor; border-radius: 3px; padding: 0 4px; font-size: 10px; margin-left: 5px }
.hermes-au-disc { display: inline-block; white-space: nowrap; color: #d29922; border: 1px solid currentColor; border-radius: 3px; padding: 0 4px; font-size: 10px; margin-left: 5px }
.hermes-au-chip { display: inline-flex; align-items: center; gap: 5px; margin-right: 4px; padding: 0 4px; border-radius: 3px; white-space: nowrap; flex: none }
.hermes-au-tag { font: 600 9.5px/1 ui-monospace, SFMono-Regular, Menlo, monospace; letter-spacing: .04em; padding: 2px 3px; border-radius: 3px; border: 1px solid color-mix(in srgb, currentColor 35%, transparent) }
.hermes-au-chip[data-hl='true'] { background: var(--chrome-action-hover); color: var(--foreground) }
.hermes-au-fc { width: 100%; border-collapse: collapse; font-size: 11px }
.hermes-au-fc th { font-weight: 500; text-align: left; opacity: .6; font-size: 10px; padding: 0 6px 4px 3px }
.hermes-au-fc { table-layout: auto }
.hermes-au-fc td { padding: 4px 6px 4px 3px; border-top: 1px solid color-mix(in srgb, var(--border) 60%, transparent); white-space: nowrap }
.hermes-au-fc td.hermes-au-verdict { white-space: nowrap }
.hermes-au-fc tr[data-hl='true'] td { background: var(--chrome-action-hover) }
.hermes-au-fc tr[data-hl='true'] td:first-child { box-shadow: inset 2px 0 0 var(--ui-accent, var(--accent)) }
.hermes-au-fc tbody tr { cursor: pointer }
.hermes-au-fc button { all: unset; cursor: pointer; font-weight: 600 }
.hermes-au-fc button:focus-visible { outline: 2px solid var(--ui-accent); outline-offset: 1px }
@media (prefers-reduced-motion: reduce) { .hermes-au-dot[data-mark='active']::after { animation: none; opacity: 0 } }
`

const PROVIDERS = [
  { slug: 'anthropic', name: 'Claude', tag: 'ANT', title: 'Claude Max' },
  { slug: 'openai-codex', name: 'GPT', tag: 'GPT', title: 'ChatGPT (Codex)' },
  // xAI publishes no subscription-usage API; the backend reports API access (team_blocked) only.
  { slug: 'xai-oauth', name: 'Grok', tag: 'GRK', title: 'Grok (xAI)', statusOnly: true },
  // Gemini AI Studio API keys: status only (key valid / rejected). A future Gemini subscription
  // provider gets its own entry here (e.g. slug 'gemini-oauth'), not a change to this one.
  { slug: 'gemini', name: 'Gemini', tag: 'GEM', title: 'Gemini (AI Studio key)', statusOnly: true, statusOk: 'API key valid · no usage windows (AI Studio has no usage API)', statusBad: 'key rejected', statusBadHint: 'key rejected · check the key at aistudio.google.com/apikey' }
]

const COLORS = { ready: '#3fb950', warn: '#d29922', cooldown: '#e3b341', limited: '#f85149', unknown: 'var(--ui-text-tertiary, #888)', unavailable: 'var(--ui-text-tertiary, #888)', disabled: 'var(--ui-text-tertiary, #888)' }

// Pooled providers whose accounts can be switched off (backend DISABLE_PROVIDERS).
const DISABLE_SLUGS = new Set(['anthropic', 'openai-codex', 'xai-oauth'])

const REASONS = { quota_window: 'quota used up', billing: 'billing / credits', usage_limit: 'usage limit reached', rate_limit: 'rate limited', auth: 'auth error', cooldown: 'cooling down' }

const BAR_CLASS =
  'inline-flex h-full items-center gap-1.5 rounded-none px-1.5 text-[0.6875rem] text-(--ui-text-tertiary) transition-colors hover:bg-(--chrome-action-hover) hover:text-foreground'

// ── pure helpers (exported for tests) ─────────────────────────────────────

// Model-family windows (scope 'model', or a Fable label) cap one model, never the pool.
// The sparkline is the account-wide weekly forecast; a Fable week must not become that line.
const FABLE_WINDOW = /fable/i
export function poolWindow(w) {
  return !!(w && w.scope !== 'model' && !FABLE_WINDOW.test(String(w.label || '')))
}

export function pickWindow(windows, kind) {
  const re = kind === 'session' ? /session|5.?h|hour/i : /week/i
  return (windows || []).find(w => poolWindow(w) && re.test(String(w.label || ''))) || null
}

export function tone(account) {
  if (account.disabled) return 'disabled'
  // Only an explicit backend 'cooldown' verdict turns a limited account amber.
  if (account.state === 'limited') return account.limit_kind === 'cooldown' ? 'cooldown' : 'limited'
  if (account.state !== 'ready') return account.state === 'unavailable' ? 'unavailable' : 'unknown'
  const hi = Math.max(...(account.windows || []).filter(poolWindow).map(w => Number(w.used_percent) || 0), 0)
  return hi >= WARN_PCT ? 'warn' : 'ready'
}

export function fmtReset(iso, now = Date.now()) {
  if (!iso) return '—'
  const t = Date.parse(iso)
  if (!Number.isFinite(t)) return '—'
  const ms = t - now
  if (ms <= 0) return 'now'
  const mins = Math.round(ms / 60_000)
  if (mins < 60) return `${mins}m`
  if (mins < 24 * 60) return `${Math.floor(mins / 60)}h ${String(mins % 60).padStart(2, '0')}m`
  // Round to the minute: resets land a few ms either side of the hour (13:59:59.6Z), and the
  // hour-only format truncates, which would show the reset an hour early.
  return new Date(Math.round(t / 60_000) * 60_000).toLocaleString(undefined, { weekday: 'short', hour: 'numeric' })
}

export function describe(account, now = Date.now()) {
  if (!account) return ''
  if (account.paused) return `paused · ${account.pausedUntil ? `back ${fmtReset(account.pausedUntil, now)}` : 'until resumed'}`
  if (account.disabled) return 'disabled · not used until you enable it'
  const parts = []
  if (account.state === 'limited' && account.status_bad) {
    parts.push(account.status_bad)
  } else if (account.state === 'limited') {
    parts.push(account.limit_kind === 'cooldown' ? 'cooling down' : 'out of quota')
    const why = REASONS[account.reason]
    if (why && why !== parts[0]) parts.push(why)
    const until = account.limit_kind === 'cooldown' ? account.cooldown_until || account.resets_at : account.resets_at || account.cooldown_until
    if (until) parts.push(`back ${fmtReset(until, now)}`)
  } else if (account.state === 'unavailable') {
    parts.push(account.signedOut ? 'signed out · removed from the pool' : account.reason === 'auth' ? 'sign-in needed' : 'unavailable')
  }
  const models = (account.model_cooldowns || []).filter(m => m && m.model && Date.parse(m.until) > now)
  if (models.length) parts.push(models.map(m => `${m.model} cooling ${fmtReset(m.until, now)}`).join(', '))
  return parts.join(' · ')
}

// Fable has its own allowance per Claude account, separate from the 5-hour and weekly bars: an account
// can be ready for Opus with no Fable left. The pool records that as a per-model cooldown; the Fable
// column shows it so "ready" is never read as "Fable ready".
const FABLE_MODEL = /^claude-fable/i
export function fableColumn(g) {
  return !!g && g.slug === 'anthropic' && !g.statusOnly
}

function fableUntil(account, now) {
  const live = (account.model_cooldowns || [])
    .filter(m => m && FABLE_MODEL.test(String(m.model || '')) && Date.parse(m.until) > now)
    .map(m => m.until)
  return live.length ? live.reduce((a, b) => (Date.parse(a) >= Date.parse(b) ? a : b)) : null
}

// {tone, text}: 'ok' when this account can serve Fable now, its Fable reset when benched for Fable,
// '—' when the account itself is out, disabled or unchecked (the row's own cue says why).
export function fableCell(account, now = Date.now()) {
  if (!account || account.disabled || account.state !== 'ready') return { tone: 'unknown', text: '—' }
  const until = fableUntil(account, now)
  return until ? { tone: 'limited', text: fmtReset(until, now) } : { tone: 'ready', text: 'ok' }
}

// Enabled accounts that can serve Fable now, of all enabled ones, and the earliest time one can again:
// a Fable-benched account is back at its Fable reset; an account that is itself out is back at the
// later of its own reset and its Fable reset.
export function fableSummary(g, now = Date.now()) {
  const enabled = (g.accounts || []).filter(a => !a.disabled)
  const ready = enabled.filter(a => fableCell(a, now).text === 'ok').length
  const later = (a, b) => (!a ? b : !b ? a : Date.parse(a) >= Date.parse(b) ? a : b)
  const backs = enabled.filter(a => fableCell(a, now).text !== 'ok').map(a => {
    const own = a.state === 'ready' ? null : a.limit_kind === 'cooldown' ? a.cooldown_until || a.resets_at : a.resets_at || a.cooldown_until
    const back = later(own && Date.parse(own) > now ? own : null, fableUntil(a, now))
    return back
  }).filter(Boolean)
  const nextBack = backs.length ? backs.reduce((a, b) => (Date.parse(a) <= Date.parse(b) ? a : b)) : null
  return { ready, total: enabled.length, nextBack }
}

// The group header's Fable segment: "Fable 2/10", or "Fable 0/10 · back Sat 8 AM" when none can serve it.
export function fableHeader(g, now = Date.now()) {
  const f = fableSummary(g, now)
  return `Fable ${f.ready}/${f.total}${!f.ready && f.nextBack ? ` · back ${fmtReset(f.nextBack, now)}` : ''}`
}

// Status-only providers (Grok, Gemini) say "rejected"/"blocked" ONLY for a real failed check (state limited).
// An account with no fresh check yet (state unknown: cold start, or the 15-min snapshot went stale and the
// background recheck hasn't landed) is "not checked yet", never "key rejected".
// Chip count colour: red only when something is actually limited; all-unchecked stays grey.
export function countColor(g) {
  if (g.ready > 0) return undefined
  if (g.limited) return COLORS.limited
  if (g.cooling) return COLORS.cooldown
  return COLORS.unknown
}

// Status-only chips (Grok, Gemini) stay out of the bar while healthy: they appear only when an enabled
// account is red (blocked) or yellow (warn / cooling down). Not-checked and sign-in states stay hidden too.
// The popover table always lists every provider. Usage providers (Claude, GPT) always show.
export function chipVisible(g) {
  if (!g.statusOnly) return true
  return (g.accounts || []).some(a => !a.disabled && ['limited', 'cooldown', 'warn'].includes(tone(a)))
}

// The one- or two-word status a status-only row shows in its table cell; statusHint is the detail.
export function statusLabel(g, a) {
  if (a.state === 'ready') return 'ok'
  if (a.state === 'limited') return g.statusBad || 'blocked'
  if (a.state === 'unavailable') return 'sign-in needed'
  return 'not checked'
}

export function hasDetails(g, a) {
  return !!g.statusOnly || !!g.canDisable || !!a?.vaultId || !!describe(a) || needsReconnect(a, g.slug)
}

export function statusHint(g, a) {
  if (a.state === 'ready') return g.statusOk || 'API access ok · no usage windows (xAI has no usage API)'
  if (a.state === 'limited') return g.statusBadHint || 'API blocked · add credits at console.x.ai'
  if (a.state === 'unavailable') return 'credential unavailable · sign in again'
  return 'not checked yet · rechecks in a few seconds'
}

export function vaultToAccount(v, existing = null) {
  const q = (v && v.quota_snapshot) || {}
  const qWins = []
  if (q.remaining_5h_pct != null) qWins.push({ label: '5h session', scope: 'account', used_percent: Math.max(0, Math.min(100, 100 - Number(q.remaining_5h_pct))), resets_at: q.resets_5h_at || null })
  if (q.remaining_7d_pct != null) qWins.push({ label: 'Weekly', scope: 'account', used_percent: Math.max(0, Math.min(100, 100 - Number(q.remaining_7d_pct))), resets_at: q.resets_7d_at || null })
  const windows = qWins.length ? qWins : (existing?.windows || [])
  const paused = v.status === 'paused', spent = windows.some(w => poolWindow(w) && Number(w.used_percent) >= 100)
  const state = v.status === 'needs_reauth' ? 'unavailable' : (v.status === 'cooldown' || spent) ? 'limited' : (existing?.state && existing.state !== 'unknown' && !qWins.length ? existing.state : 'ready')
  const limit_kind = v.status === 'cooldown' ? 'cooldown' : spent ? 'quota' : (state === 'limited' ? existing?.limit_kind || 'quota' : null)
  const reason = v.status === 'needs_reauth' ? 'auth' : v.status === 'cooldown' ? 'cooldown' : spent ? 'quota_window' : (existing?.reason || null)
  return { ...(existing || {}), id: existing?.id || v.id, vaultId: v.id, vaultStatus: v.status, label: v.label || existing?.label || v.id,
    windows, state, disabled: paused || !!existing?.disabled, paused, pausedUntil: v.paused_until || null, pauseReason: v.pause_reason || '',
    limit_kind, reason, cooldown_until: v.cooldown_until || existing?.cooldown_until || null, resets_at: q.resets_5h_at || q.resets_7d_at || existing?.resets_at || null,
    tokPerMin: v.tok_per_min || 0, activeStreams: v.active_streams || 0 }
}

export function summarize(payload, last = {}, now = Date.now(), disabled = null, vault = null) {
  const rows = (payload && payload.providers) || []
  const off = (disabled && disabled.supported && disabled.accounts) || {}
  return PROVIDERS.map(p => {
    const row = rows.find(r => r && r.slug === p.slug)
    let accounts = row && row.usage && Array.isArray(row.usage.accounts) ? row.usage.accounts : null
    if (!accounts && row && row.usage && Array.isArray(row.usage.windows)) {
      const limited = row.usage.windows.some(w => poolWindow(w) && Number(w.used_percent) >= 100)
      const reason = limited ? (p.statusBad ? 'auth' : p.statusOnly ? 'billing' : 'quota_window') : null
      accounts = [{ id: p.slug, selectable: false, label: row.name || p.title, windows: row.usage.windows, state: limited ? 'limited' : 'ready', resets_at: null, limit_kind: limited ? 'quota' : null, reason, ...(limited && p.statusBad ? { status_bad: p.statusBad } : {}) }]
    }
    const vRows = Array.isArray(vault) ? vault.filter(v => v && v.provider === p.slug && v.status !== 'archived') : null
    if (vRows && vRows.length) {
      const prev = accounts || []
      accounts = vRows.map(v => vaultToAccount(v, prev.find(a => a && (a.id === v.id || (v.label && a.label === v.label))) || null))
    }
    if (!accounts || !accounts.length) return null
    if (p.statusBad) accounts = accounts.map(a => (a.state === 'limited' ? { ...a, reason: 'auth', status_bad: p.statusBad } : a))
    const offIds = new Set(Array.isArray(off[p.slug]) ? off[p.slug] : [])
    if (offIds.size) accounts = accounts.map(a => (offIds.has(a.id) ? { ...a, disabled: true } : a))
    const canDisable = !!(disabled && disabled.supported) && DISABLE_SLUGS.has(p.slug)
    const ready = accounts.filter(a => a.state === 'ready' && !a.disabled).length
    const off_ = accounts.filter(a => a.disabled).length
    const cooling = accounts.filter(a => tone(a) === 'cooldown').length
    const limited = accounts.filter(a => tone(a) === 'limited').length
    const nextBack = accounts.filter(a => a.state === 'limited' && !a.disabled && a.resets_at).map(a => a.resets_at).sort()[0] || null
    let rec = last && last[p.slug]
    if (!rec && vRows && vRows.length) {
      const live = vRows.filter(v => v.active_streams > 0 || v.last_used_at).sort((a, b) => (b.active_streams - a.active_streams) || ((Date.parse(b.last_used_at) || 0) - (Date.parse(a.last_used_at) || 0)))[0]
      if (live) { const ts = live.active_streams > 0 ? now : Date.parse(live.last_used_at); if (Number.isFinite(ts)) rec = { account_id: live.id, label: live.label, at: ts / 1000 } }
    }
    let markId = null, mark = null
    const named = rec && typeof rec.account_id === 'string' && rec.account_id ? rec.account_id : null
    if (rec && (named || rec.label)) {
      const same = named ? accounts.filter(a => a.id === named || a.vaultId === named) : accounts.filter(a => a.label === rec.label)
      const hit = same.length === 1 ? same[0] : null
      if (hit) { markId = hit.id; mark = now - rec.at * 1000 < ACTIVE_MS ? 'active' : 'last' }
    }
    return { ...p, accounts, ready, cooling, limited, disabled: off_, canDisable, total: accounts.length, nextBack, markId, mark, markAt: rec ? rec.at * 1000 : null }
  }).filter(Boolean)
}

const RECONNECT_SLUGS = new Set(['anthropic', 'openai-codex'])
const TERMINAL_SLUGS = new Set(['anthropic'])
const OUTPUT_KEEP = 6000

export function appendOutput(text, chunk) {
  const clean = String(chunk || '')
    .replace(/\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g, '')
    .replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, '')
    .replace(/\x1b[@-_]/g, '')
    .replace(/\r\n?/g, '\n')
    .replace(/[^\n\t\x20-\x7e\u00a0-\uffff]/g, '')
  return (String(text || '') + clean).slice(-OUTPUT_KEEP)
}

export function signInUrl(text) {
  const m = /https:\/\/[^\s<>"']+/.exec(String(text || ''))
  return m ? m[0] : null
}

export function recoveryRefusal(reason) {
  if (reason === 'no-shell') return 'This gateway has no terminal connection from Desktop — connect to it over SSH (Settings › Gateway) to sign in from here'
  if (reason === 'missing') return 'This gateway is no longer configured in Desktop'
  if (reason === 'no-runtime') return 'Hermes is not installed on this device yet'
  if (reason === 'unsupported') return 'Sign-in from the panel is not available for this gateway\'s system'
  return 'Sign-in could not start for this account'
}

export function needsReconnect(account, slug) {
  if (slug !== undefined && !RECONNECT_SLUGS.has(slug)) return false
  return !!account && !account.disabled && (account.state === 'unavailable' || account.reason === 'auth')
}

export function signInConfirmed(account, st, slug) {
  if (deadFollowed(st, account, slug)) return true
  if (!needsReconnect(account, slug)) return false
  if (settledFor(st, account)) return false
  return account.state === 'unavailable' || !!account.signedOut || !!(st && st.needsSignIn && (!st.id || st.id === account.id))
}

const reconnectKey = (provider, id) => `${provider}\u0000${id}`

export const scopeOf = route => `${route?.connectionId ?? ''}\u0000${route?.profile ?? ''}`
export function scopedFix(reconnectState, route = ownerRoute()) {
  const scope = scopeOf(route)
  return Object.fromEntries(Object.entries(reconnectState || {}).filter(([, st]) => st && st.scope === scope))
}

export function rowFix(reconnectState, slug, a) {
  const own = reconnectState[reconnectKey(slug, a.id)]
  if (own) return own
  return Object.values(reconnectState).filter(st => st && st.provider === slug && st.resolvedId && st.resolvedId === a.id)
    .reduce((best, st) => !best || (st.seq || 0) > (best.seq || 0) ? st : best, null) || {}
}

export function deadFollowed(st, a, slug) {
  if (slug !== undefined && !RECONNECT_SLUGS.has(slug)) return false
  return !!(st && a && !a.disabled && st.rowDead && st.resolvedId && st.resolvedId === a.id && st.id !== a.id)
}

// Does a settled answer (the backend said the stored row is out of quota or disabled, not signed
// out) hold for this row? Always for the row it was asked from. For the account id the backend
// named it holds while that row needs no sign-in, or when usage already listed it as signed out at
// the moment the backend answered (`staleAuth`: usage was behind). A named row that turns
// signed-out afterwards is a new problem: the answer is spent and sign-in is offered again.
export function settledFor(st, a) {
  if (!st || !st.settled || !a) return false
  if (st.id === a.id) return true
  if (!st.resolvedId || st.resolvedId !== a.id) return false
  return !needsReconnect(a) || !!st.staleAuth
}

// {signIn, disconnected} for one provider group. `reconnectState` = the reconnect store's atom value.
export function authCounts(g, reconnectState = {}) {
  let signIn = 0, disconnected = 0
  for (const a of (g && g.accounts) || []) {
    const st = rowFix(reconnectState, g.slug, a)
    const dead = deadFollowed(st, a, g.slug)
    if (!needsReconnect(a, g.slug) && !dead) continue
    if (settledFor(st, a)) continue // quota or disabled per the backend: no auth problem to count
    // Usage lists the stored row under both its old and its new account id: counted once, on the old.
    if (dead && g.accounts.some(b => b && b.id === st.id && needsReconnect(b, g.slug))) continue
    if (signInConfirmed(a, st, g.slug)) signIn++
    else disconnected++
  }
  return { signIn, disconnected }
}

export function signInCount(groups, reconnectState = {}) {
  return (groups || []).reduce((n, g) => n + authCounts(g, reconnectState).signIn, 0)
}

// Closed-bar text for a provider's auth problems, worded by what is known.
export function authLabel({ signIn, disconnected }) {
  return [signIn > 1 ? `${signIn} sign-in` : signIn === 1 ? 'sign-in' : '',
    disconnected > 1 ? `${disconnected} disconnected` : disconnected === 1 ? 'disconnected' : ''].filter(Boolean).join(' · ')
}

// Core drops a Codex device_code row whose grant died, so the account vanishes from the next
// model.options read. Keep it on the panel (as a signed-out row) until sign-in is verified,
// otherwise the only place to sign in again disappears with it.
export function withSignedOut(groups, reconnectState = {}) {
  let out = groups || []
  for (const st of Object.values(reconnectState)) {
    if (!st || !st.removed || st.done || !st.provider || !RECONNECT_SLUGS.has(st.provider)) continue
    const g = out.find(row => row.slug === st.provider)
    // Listed under its own id, or under the account id its answer followed to: no second row.
    const taken = g && g.accounts.some(a => a.id === st.id || (!!st.resolvedId && a.id === st.resolvedId))
    if (taken) continue
    const ghost = { id: st.id, label: st.label || 'Signed-out account', state: 'unavailable', reason: 'auth', signedOut: true, selectable: false, windows: [] }
    if (g) out = out.map(row => (row === g ? { ...g, accounts: [...g.accounts, ghost], total: g.total + 1 } : row))
    else {
      const p = PROVIDERS.find(row => row.slug === st.provider)
      out = [...out, { ...p, accounts: [ghost], ready: 0, cooling: 0, limited: 0, disabled: 0, canDisable: false, total: 1, nextBack: null, markId: null, mark: null, markAt: null, forecast: null }]
        .sort((a, b) => PROVIDERS.findIndex(x => x.slug === a.slug) - PROVIDERS.findIndex(x => x.slug === b.slug))
    }
  }
  return out
}

export function ownerRoute() {
  return { connectionId: host.state.connectionId?.get(), profile: host.state.profile?.get() }
}

export function reconnectOutcome(r) {
  if (r && r.ok) return 'renewed'
  if (r && typeof r.status === 'string' && r.status) return r.status
  if (r && r.needs_sign_in) return 'needs_sign_in'
  return 'transient'
}

// Which stored row a new sign-in must repair, as the backend named it in a /reconnect reply:
// {mode:'target', credentialId} | {mode:'singleton'} | {mode:'unsupported'}. A reply without a
// usable answer (an older backend) is 'unknown': the panel then starts no sign-in at all.
export function signInRoute(r) {
  const s = r && r.sign_in
  if (s && s.mode === 'target' && typeof s.credential_id === 'string' && s.credential_id) return { mode: 'target', credentialId: s.credential_id }
  if (s && (s.mode === 'singleton' || s.mode === 'unsupported')) return { mode: s.mode }
  return { mode: 'unknown' }
}

// Display labels are neither unique nor authenticated identity. If a token-fingerprint id changes,
// only an explicit backend identity mapping can certify its replacement; a matching label cannot.
export function findAccount(groups, provider, id) {
  const g = (groups || []).find(row => row.slug === provider)
  return (g?.accounts || []).find(row => row.id === id) || null
}
export function accountHealth(groups, provider, id, label) {
  const a = findAccount(groups, provider, id, label)
  if (!a) return 'missing'
  if (a.disabled) return 'disabled'
  if (a.state === 'unavailable') return 'needs_sign_in'
  if (a.reason === 'auth') return 'disconnected'
  if (a.state === 'limited' && a.limit_kind !== 'cooldown') return 'quota'
  if (a.state === 'ready' || a.state === 'limited') return 'ok'
  return 'unchecked'
}

// Status-bar text for a failed model.options read. After a core update the Desktop-owned backend refuses it
// with core's stale-code 503 ("Restart required: This process is running code from <old> but the checkout on
// disk is now <new> ...", hermes_cli/web_routers/models.py) until it restarts; a bare "usage ?" hid that.
const STALE_BACKEND_RE = /Restart required:|running code from \S+ but the checkout on disk is now/i
export const STALE_BACKEND_LABEL = 'backend on old code: restart'
export function unavailableLabel(error) {
  const text = String(error || '')
  if (STALE_BACKEND_RE.test(text)) {
    return { label: STALE_BACKEND_LABEL, title: `Account usage unavailable: ${STALE_BACKEND_LABEL} (use Restart backend in Hermes Desktop, or quit and reopen the app). ${text}` }
  }
  return { label: 'usage ?', title: `Account usage unavailable: ${text}` }
}

// ── forecast (pure, exported for tests) ──────────────────────────────────

const VERDICT_COLOR = { ok: COLORS.ready, tight: COLORS.warn, short: COLORS.limited }

// What the backend's /forecast needs per account: weekly used % and its reset, plus the spent account's back-time.
export function forecastRequest(groups) {
  return { providers: groups.filter(g => !g.statusOnly).map(g => ({ slug: g.slug, accounts: g.accounts.map(a => {
    const w = pickWindow(a.windows, 'week')
    return { id: String(a.id || ''), label: String(a.label || ''), state: a.state, disabled: !!a.disabled,
      week_used: w && Number.isFinite(Number(w.used_percent)) ? Number(w.used_percent) : null,
      week_resets_at: (w && w.resets_at) || null, resets_at: a.resets_at || null }
  }) })) }
}

export function fmtHours(h) {
  if (h < 1) return `${Math.max(1, Math.round(h * 60))}m`
  if (h < 48) return `${Math.round(h)}h`
  return `${Math.round(h / 24)}d`
}

function atHour(h, now) {
  return new Date(now + h * 3600_000).toLocaleString(undefined, { weekday: 'short', hour: 'numeric' })
}

// Short verdict for the status bar.
export function verdictText(f) {
  if (!f) return ''
  if (f.verdict === 'learning') return 'learning…'
  // Short: hours until it runs dry. Dry this minute is "out" only when nothing comes back
  // inside the week; a session block with weekly quota left says when that quota returns.
  if (f.verdict === 'short') {
    if (f.runout_h !== 0) return fmtHours(f.runout_h)
    const end = f.gaps && f.gaps[0] && f.gaps[0].end_h
    if (Number.isFinite(end) && end > 0 && end < 168) return `back ${fmtHours(end)}`
    return 'out'
  }
  // tight / ok: the sparkline colour (yellow / green) already says it; no word in the bar.
  return ''
}

// Longer forecast sentence for the popover table.
export function forecastText(f, now = Date.now()) {
  if (!f) return 'no forecast (backend too old)'
  if (f.verdict === 'error') return 'forecast failed'
  if (f.verdict === 'learning') return `learning… ${Math.round((f.history_h || 0) * 10) / 10}h of 2h history`
  if (f.verdict === 'short') {
    const g = f.gaps[0]
    // Several dry spells: when it first runs out and how much of the week is dry in total.
    if (f.gaps.length > 1) return `out ${atHour(g.start_h, now)} · dry ${fmtHours(f.gaps.reduce((n, x) => n + (x.end_h - x.start_h), 0))} of 7d`
    return `out ${atHour(g.start_h, now)} → ${g.end_h >= 168 ? 'past 7d' : atHour(g.end_h, now)}`
  }
  const pace = f.pace == null ? '' : ` · ${Math.round(f.pace * 100)}% of supply`
  if (f.verdict !== 'tight') return `lasts the week${pace}`
  // Tight on timing (a near miss before a refill) rather than on the week's total.
  if (f.pace != null && f.pace <= 0.9 && f.burn_per_h > 0 && Array.isArray(f.curve) && f.curve.length)
    return `tight · ~${fmtHours(Math.min(...f.curve) / f.burn_per_h)} spare`
  return `tight${pace}`
}

export function leftText(f) {
  return f && Number.isFinite(f.left) ? `${(f.left / 100).toFixed(1)} acct` : '—'
}

// Fuel curve as SVG: line + fill, red bands where it is dry, ticks at resets.
// Centered moving average over `k` hours: hides the hourly refill sawtooth, keeps the trend.
export function smoothCurve(curve, k) {
  if (!Array.isArray(curve) || k <= 1) return curve
  const r = Math.floor(k / 2)
  return curve.map((_, i) => {
    let sum = 0, n = 0
    for (let j = Math.max(0, i - r); j <= Math.min(curve.length - 1, i + r); j++) { sum += Math.max(0, curve[j]); n++ }
    return sum / n
  })
}

// Smooth SVG path through points (Catmull-Rom as cubic Béziers), clamped to the box.
export function smoothPath(pts, h) {
  if (pts.length < 2) return ''
  const c = v => Math.min(h, Math.max(0, v))
  let d = `M${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)}`
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[i - 1] || pts[i], p1 = pts[i], p2 = pts[i + 1], p3 = pts[i + 2] || p2
    const c1 = [p1[0] + (p2[0] - p0[0]) / 6, c(p1[1] + (p2[1] - p0[1]) / 6)]
    const c2 = [p2[0] - (p3[0] - p1[0]) / 6, c(p2[1] - (p3[1] - p1[1]) / 6)]
    d += ` C${c1[0].toFixed(1)},${c1[1].toFixed(1)} ${c2[0].toFixed(1)},${c2[1].toFixed(1)} ${p2[0].toFixed(1)},${p2[1].toFixed(1)}`
  }
  return d
}

// The popover (ticks) draws dry spells as a red strip; the bar leaves them out so an empty provider reads as one line.
export function Sparkline({ f, w = 64, h = 14, ticks = false, k = 13 }) {
  if (!f || !Array.isArray(f.curve) || f.curve.length < 2) return null
  const n = f.curve.length - 1
  const curve = smoothCurve(f.curve, k)
  const max = Math.max(100, ...curve)
  const x = i => (i / n) * w
  const top = h - 3 // the bottom 2px carry the dry-spell strip
  const y = v => top - (Math.max(0, v) / max) * (top - 1)
  // ~1 point per 2px is plenty for a smooth line this size.
  const stride = Math.max(1, Math.round(n / (w / 2)))
  const idx = curve.map((_, i) => i).filter(i => i % stride === 0 || i === n)
  const line = smoothPath(idx.map(i => [x(i), y(curve[i])]), top)
  const col = VERDICT_COLOR[f.verdict] || 'currentColor'
  return jsxs('svg', { width: w, height: h, viewBox: `0 0 ${w} ${h}`, 'aria-hidden': true, style: { flex: 'none', overflow: 'visible' }, children: [
    jsx('path', { d: `${line} L${w},${top} L0,${top} Z`, fill: col, opacity: 0.16 }),
    ...(ticks ? f.gaps || [] : []).map((g, i) => jsx('rect', { key: `g${i}`, x: x(g.start_h), width: Math.max(1.5, x(g.end_h) - x(g.start_h)), y: h - 2, height: 2, rx: 1, fill: COLORS.limited })),
    ...(ticks ? (f.resets_h || []).filter(r => r >= 0 && r <= n).map((r, i) => jsx('line', { key: `t${i}`, x1: x(r), x2: x(r), y1: top - 2, y2: top, stroke: 'currentColor', opacity: 0.4 })) : []),
    jsx('path', { d: line, fill: 'none', stroke: col, strokeWidth: 1.3, strokeLinecap: 'round', strokeLinejoin: 'round', opacity: f.verdict === 'learning' ? 0.45 : 1 })
  ] })
}

function ForecastTable({ groups, hl, onPick }) {
  const now = Date.now()
  return jsxs('table', { className: 'hermes-au-fc', children: [
    jsx('thead', { children: jsxs('tr', { children: ['Provider', 'Ready', 'Left', 'Next 7 days', 'Forecast'].map(t => jsx('th', { key: t, children: t })) }) }),
    jsx('tbody', { children: groups.map(g => {
      const f = g.forecast
      return jsxs('tr', { key: g.slug, 'data-hl': g.slug === hl ? 'true' : undefined, 'data-provider': g.slug, onClick: () => onPick(g.slug), children: [
        jsx('td', { children: jsx('button', { type: 'button', 'aria-label': `Show ${g.title} accounts`, 'aria-pressed': g.slug === hl, onFocus: () => onPick(g.slug), children: g.name }) }),
        jsx('td', { style: { color: countColor(g) }, children: `${g.ready}/${g.total}` }),
        g.statusOnly
          ? jsx('td', { colSpan: 3, style: { opacity: 0.65 }, children: g.ready ? 'up · no usage API' : g.limited ? `down · ${g.statusBad || 'blocked'}` : 'not checked yet' })
          : null,
        g.statusOnly ? null : jsx('td', { children: leftText(f) }),
        g.statusOnly ? null : jsx('td', { children: jsx(Sparkline, { f, w: 96, h: 14, ticks: true, k: 13 }) }),
        g.statusOnly ? null : jsx('td', { className: 'hermes-au-verdict', style: { color: VERDICT_COLOR[f?.verdict], opacity: f && VERDICT_COLOR[f.verdict] ? 1 : 0.65 }, children: forecastText(f, now) })
      ].filter(Boolean) })
    }) })
  ] })
}

// ── state ─────────────────────────────────────────────────────────────────

async function readLast(ctx) { try { return await ctx.rest('/last') || {} } catch { return {} } }
async function readDisabled(ctx) { try { return await ctx.rest('/disabled') || null } catch { return null } }
async function readVault(ctx) {
  try { const r = await ctx.rest('/vault/accounts'); return r && Array.isArray(r.accounts) ? r.accounts : null } catch { return null }
}

export async function attachForecast(ctx, groups) {
  const req = forecastRequest(groups)
  if (!req.providers.length) return groups
  let out = null
  try { out = await ctx.rest('/forecast', { method: 'POST', body: req }) } catch { out = null }
  return groups.map(g => ({ ...g, forecast: (out && out[g.slug]) || null }))
}

export function createStore(ctx) {
  const empty = () => ({ groups: [], vaultAvailable: false, fetchedAt: 0, loading: false, error: null })
  const $state = atom(empty())
  const key = () => JSON.stringify([host.state.connectionId?.get(), host.state.profile.get()])
  let scope = key(), epoch = 0, inflight = null, disposed = false
  const sync = () => { if (key() !== scope) { scope = key(); epoch++; inflight = null; $state.set(empty()) } }
  for (const name of ['connectionId', 'profile']) {
    const unsub = host.state[name]?.subscribe(sync)
    if (unsub) ctx.onDispose(unsub)
  }
  ctx.onDispose(() => { disposed = true; epoch++ })
  const refresh = () => {
    sync()
    if (disposed) return
    if (inflight) return inflight
    const e = epoch, current = () => { sync(); return !disposed && epoch === e }
    $state.set({ ...$state.get(), loading: true })
    inflight = Promise.all([host.request('model.options', {}, 30_000).catch(err => ({ __err: err })), readLast(ctx), readDisabled(ctx), readVault(ctx)])
      .then(async ([payload, last, disabled, vault]) => {
        if (payload && payload.__err && vault === null) throw payload.__err
        const src = payload && payload.__err ? {} : payload
        return { groups: await attachForecast(ctx, summarize(src, last || {}, Date.now(), disabled, vault)), vaultAvailable: vault !== null }
      })
      .then(({ groups, vaultAvailable }) => { if (current()) $state.set({ groups, vaultAvailable, fetchedAt: Date.now(), loading: false, error: null }) })
      .catch(err => { if (current()) $state.set({ ...$state.get(), loading: false, error: String(err?.message || err) }) })
      .finally(() => { if (current()) inflight = null })
    return inflight
  }
  return { $state, refresh }
}

// ctx.rest routes through the ambient gateway. Never retarget with only ?profile.
// Older SDKs without authoritative focused ownership fail closed for mutations.
function focusScope() {
  const get = name => host.state[name]?.get()
  const owner = get('focusedSessionOwner')
  const session = get('focusedSessionId')
  const connection = get('connectionId')
  const profile = get('profile')
  const key = JSON.stringify([session, owner, connection, profile, get('model')])
  const valid = !!session && !!owner?.connectionId && !!owner?.profile &&
    owner.connectionId === connection && owner.profile === profile
  return { key, session, profile, valid }
}

// Session selection is separate from provider-global last-used observations.
export function createSelectionStore(ctx) {
  const empty = () => ({ selection: null, loading: false, busy: false, error: null })
  const $state = atom(empty())
  let scope = focusScope(), epoch = 0, read = 0, disposed = false
  const locks = new Set()
  const sync = () => {
    const next = focusScope()
    if (scope.key !== next.key) { scope = next; epoch++; read++; $state.set(empty()) }
    return scope
  }
  for (const name of ['focusedSessionId', 'focusedSessionOwner', 'connectionId', 'profile', 'model']) {
    const unsub = host.state[name]?.subscribe(sync)
    if (unsub) ctx.onDispose(unsub)
  }
  ctx.onDispose(() => { disposed = true; epoch++; read++ })
  const current = (s, e) => !disposed && sync().key === s.key && epoch === e
  const path = s => `/selection?session_id=${encodeURIComponent(s.session)}&profile=${encodeURIComponent(s.profile)}`
  const check = (row, s) => {
    if (!row || row.session_id !== s.session || !Number.isSafeInteger(row.revision) || row.revision < 0 ||
        !row.provider || !row.model || !['none', 'pending', 'cancelled', 'consumed', 'rejected', 'empty'].includes(row.state))
      throw new Error('Invalid selection response; refresh before trying again')
    return row
  }
  const explain = e => {
    let msg = String(e?.message || e || 'Account selection unavailable')
    const jsonIdx = msg.indexOf('{')
    if (jsonIdx >= 0) {
      try {
        const parsed = JSON.parse(msg.slice(jsonIdx))
        if (typeof parsed?.detail === 'string' && parsed.detail.trim()) return parsed.detail.trim()
      } catch { /* fall through to regex cleanup */ }
    }
    msg = msg.replace(/^Error invoking remote method '[^']+':\s*/i, '').replace(/^Error:\s*\d{3}:\s*/i, '')
    return msg || 'Account selection unavailable'
  }
  const isUnattached = msg => /not owned by this runtime|requires a live main chat/i.test(msg || '')
  const refresh = async () => {
    const s = sync(), e = epoch
    if (disposed || locks.has(s.key)) return
    if (!s.valid) { $state.set({ ...empty(), error: 'Focus a chat owned by the current gateway connection and profile to select an account.' }); return }
    const r = ++read
    $state.set({ ...$state.get(), loading: true })
    try {
      const row = check(await ctx.rest(path(s)), s)
      if (current(s, e) && read === r) $state.set({ ...empty(), selection: row, error: row.error || (row.state === 'rejected' ? 'Selection rejected; choose an available account again.' : null) })
    } catch (err) {
      if (current(s, e) && read === r) {
        const msg = explain(err)
        $state.set(isUnattached(msg) ? { ...empty(), notice: 'No live chat attached — reconnect or focus a chat to pick a next account.' } : { ...empty(), error: msg })
      }
    }
  }
  const mutate = async (provider, account) => {
    const s = sync(), e = epoch
    if (disposed || locks.has(s.key)) return
    const refuse = message => $state.set({ ...$state.get(), error: message })
    if (!s.valid) { refuse('Focus a chat owned by the current gateway connection and profile to select an account.'); return }
    const row = $state.get().selection
    if (!row || $state.get().loading) { refuse('Selection is loading; refresh before trying again.'); return }
    if (account && provider !== row.provider) { refuse(`This chat uses ${row.provider}; selecting another provider would change its route.`); return }
    if (account && account.disabled) { refuse('Account is disabled; enable it first.'); return }
    if (account && (account.state !== 'ready' || !account.id || account.selectable === false)) {
      const why = describe(account)
      refuse(`Account unavailable (${account.state || 'unknown'}${why ? `: ${why}` : ''}). Cooldowns are not reset.`); return
    }
    if (!account && row.state !== 'pending') { refuse('No pending selection to cancel.'); return }
    locks.add(s.key); ++read
    $state.set({ ...$state.get(), busy: true, error: null })
    try {
      // Capture target/revision before awaiting. Backend owns provider/model validation.
      if (account) await ctx.rest(`/selection?profile=${encodeURIComponent(s.profile)}`, { method: 'PUT', body: {
        session_id: s.session, provider, account_id: account.id, expected_revision: row.revision
      } })
      else await ctx.rest(`${path(s)}&expected_revision=${row.revision}`, { method: 'DELETE' })
      // No follow-up transport call once focus changes: ctx.rest is ambient-routed.
      if (!current(s, e)) return
      const verified = check(await ctx.rest(path(s)), s)
      if (!current(s, e)) return
      const expected = verified.revision === row.revision + 1 && verified.provider === row.provider && verified.model === row.model &&
        (account ? verified.state === 'pending' && verified.account_id === account.id : verified.state === 'cancelled' && verified.account_id === null)
      $state.set({ ...empty(), selection: verified, error: expected ? null : verified.error || 'Selection changed before confirmation; review the current state.' })
    } catch (err) {
      // Clear stale CAS metadata; explicit refresh required, never auto-retry a write.
      if (current(s, e)) $state.set({ ...empty(), error: `${explain(err)}. Refresh selection before retrying.` })
    } finally {
      locks.delete(s.key)
      if (current(s, e)) $state.set({ ...$state.get(), busy: false })
    }
  }
  return { $state, refresh, select: mutate, cancel: () => mutate() }
}

// Reconnect = renew the account's OAuth grant in place (backend force-refresh). A dead grant
// launches the provider's supported sign-in on the gateway that owns the chips: Codex device-code
// in the panel, Anthropic through Desktop's recovery terminal for that one stored row (core forbids
// a dashboard login). Never a pasted command, never Settings, never a code typed into chat. "Reconnected" is only shown for a health the backend
// or a fresh panel read confirmed; a failed or empty readback says so.
const HEALTH = {
  ok: { done: true, message: 'Reconnected' },
  quota: { done: true, message: 'Signed in · out of quota until it resets' },
  disabled: { done: true, message: 'Signed in · account is disabled' },
  unchecked: { done: true, message: 'Signed in · usage not checked yet' },
  needs_sign_in: { error: true, needsSignIn: true, message: 'Still needs sign-in' },
  disconnected: { error: true, retry: true, message: 'Signed in, but the account is still disconnected — retry' },
  missing: { error: true, needsSignIn: true, unverified: true, message: 'Sign-in finished, but this account is not in the pool — another account may have signed in' }
}
const POLL_GAP_MS = 500

// What an in-flight action on a stored row keeps from the last answer about it: the account id
// that answer is shown on, and what it said (still signed out / quota or disabled). A re-check or
// a sign-in that is running, fails to reach the backend, or cannot start has learned nothing new,
// so the visible row keeps its label, count and re-check until a newer answer replaces them.
export function followOf(prior, accountId) {
  if (!prior) return {}
  return { ...(prior.resolvedId && prior.resolvedId !== accountId ? { resolvedId: prior.resolvedId } : {}),
    ...(prior.rowDead ? { rowDead: true } : {}), ...(prior.settled ? { settled: true } : {}), ...(prior.staleAuth ? { staleAuth: true } : {}) }
}

export function createReconnectStore(ctx, onDone = () => {}) {
  const $state = atom({})
  const key = reconnectKey
  const who = new Map() // key -> {provider, id, label}: lets a row core removed stay on the panel
  const flows = new Map() // key -> token of the one live sign-in flow; a superseded flow never writes state
  const track = (provider, account) => {
    const k = key(provider, account.id)
    who.set(k, { provider, id: account.id, label: account.label || '' })
    return k
  }
  const restOpts = route => route?.connectionId ? { connectionId: route.connectionId, profile: route.profile } : {}
  const desktopApi = () => (typeof window !== 'undefined' && window.hermesDesktop?.api) || ctx.api
  const drop = async (api, sessionId, route) => {
    try {
      await api({ path: `/api/providers/oauth/sessions/${encodeURIComponent(sessionId)}`, method: 'DELETE',
        connectionId: route?.connectionId, profile: route?.profile })
    } catch { /* cancelling a server session is best-effort */ }
  }
  let seq = 0 // order of answers, for rowFix
  const owners = new Map() // key -> {scope, route}: the gateway + profile whose actions own the key's state
  // The state of `k` as seen from `route`: another gateway's entry under the same id is not ours.
  const cur = (k, route = ownerRoute()) => {
    const st = $state.get()[k]
    return st && st.scope === scopeOf(route) ? st : null
  }
  // Start an action on `route`. Taking the key over from another gateway retires that gateway's
  // flow, deletes its server sign-in session and clears its state.
  const begin = (provider, account, route) => {
    const k = track(provider, account)
    const scope = scopeOf(route)
    const prev = owners.get(k)
    if (!prev || prev.scope !== scope) {
      const { [k]: old, ...rest } = $state.get()
      flows.delete(k)
      const api = desktopApi()
      if (prev && old?.sessionId && api) void drop(api, old.sessionId, prev.route)
      $state.set(rest)
      owners.set(k, { scope, route })
    }
    return k
  }
  // A writer bound to the key's owner at the time the action started: once another gateway takes
  // the key over, a late result from this action is dropped instead of landing in that gateway's state.
  const writer = k => {
    const me = owners.get(k)
    const put = v => {
      if (owners.get(k) !== me) return
      const prev = $state.get()[k]
      // A row core removed cannot be asked about again (its id is gone from the pool): it keeps
      // both its place on the panel and the backend's answer about where its sign-in belongs.
      $state.set({ ...$state.get(), [k]: { ...who.get(k), scope: me.scope, seq: ++seq,
        ...(prev?.removed ? { removed: true, ...(prev.signInRoute ? { signInRoute: prev.signInRoute } : {}) } : {}), ...v } })
    }
    put.scope = me.scope
    put.owned = () => owners.get(k) === me
    return put
  }
  // Read the panel back and report the account's actual health. `keep` carries the flow fields
  // (external / opened) across a result that leaves the row needing action.
  const verify = async (put, provider, account, live = () => true, keep = {}, nowId = account.id) => {
    let groups = null, failed = false
    try { groups = await onDone() } catch { failed = true }
    if (!live()) return
    // If the panel now shows another gateway, its rows say nothing about this account.
    if (failed || !Array.isArray(groups) || scopeOf(ownerRoute()) !== put.scope) {
      put({ ...keep, error: true, unverified: true, check: true, message: 'Could not confirm the account — check again' })
      return
    }
    const row = findAccount(groups, provider, nowId, account.label)
    const health = accountHealth(groups, provider, nowId, account.label)
    const result = HEALTH[health]
    put(result.done ? { ...result, ...(row && row.id !== account.id ? { resolvedId: row.id } : {}) }
      : { ...keep, ...result, ...(health === 'missing' ? { removed: true } : {}) })
  }
  const reconnect = async (provider, account, route = ownerRoute()) => {
    if (cur(reconnectKey(provider, account.id), route)?.busy) return
    const put = writer(begin(provider, account, route))
    put({ busy: true })
    try {
      const r = await ctx.rest('/reconnect', { method: 'POST', body: { provider, account_id: account.id }, ...restOpts(route) })
      const status = reconnectOutcome(r)
      if (status === 'renewed') {
        // The backend re-read the pool row after the refresh: this renewal is confirmed there.
        // Refresh first, so the row does not briefly show both "Reconnected" and a stale auth state.
        try { await onDone() } catch { /* refresh is best-effort after a confirmed renew */ }
        put({ done: true, message: 'Reconnected' })
        return
      }
      if (status === 'transient') { put({ error: true, retry: true, message: 'Reconnect failed — retry' }); return }
      if (status === 'quota') { put({ error: true, message: 'Out of quota — not a sign-in problem' }); return }
      if (status === 'disabled') { put({ error: true, message: 'Account is disabled' }); return }
      if (status === 'needs_sign_in') {
        put({ needsSignIn: true, authFlow: TERMINAL_SLUGS.has(provider) ? 'terminal' : r?.auth_flow, ...(r?.removed ? { removed: true } : {}),
          signInRoute: signInRoute(r), message: 'Saved sign-in expired — sign in again' })
        return
      }
      put({ error: true, message: 'Reconnect is not available for this account' })
    } catch (err) {
      put({ error: true, retry: true, message: `Reconnect failed: ${String(err?.message || err)}` })
    }
  }
  const pollAuth = async (put, provider, account, sessionId, route, expiresIn, live, target = null) => {
    const api = desktopApi()
    const deadline = Date.now() + Math.min(Math.max(Number(expiresIn) || 900, 30) * 1000, 15 * 60 * 1000)
    let errors = 0
    while (Date.now() < deadline) {
      if (!live()) return
      let poll = null
      try {
        poll = await api({
          path: `/api/providers/oauth/${encodeURIComponent(provider)}/poll/${encodeURIComponent(sessionId)}?wait=25`,
          timeoutMs: 45000,
          connectionId: route?.connectionId, profile: route?.profile
        })
        errors = 0
      } catch (err) {
        if (!live()) return
        // One dropped poll says nothing about the sign-in; three in a row ends the flow.
        if (++errors >= 3) throw err
      }
      if (!live()) return
      if (poll?.status === 'approved') {
        // A bound sign-in must report the row it was bound to; anything else was saved elsewhere.
        if (target && poll.credential_id !== target) {
          put({ error: true, needsSignIn: true, unverified: true, signInRoute: { mode: 'target', credentialId: target },
            message: 'Sign-in finished, but not for this account — check again' })
          return
        }
        put({ busy: true, needsSignIn: true, message: 'Checking account…' })
        await verify(put, provider, account, live)
        return
      }
      if (poll?.status && poll.status !== 'pending') {
        put({ error: true, needsSignIn: true, ...(target ? { signInRoute: { mode: 'target', credentialId: target } } : {}),
          message: poll.status === 'cancelled' ? 'Sign-in cancelled'
            : poll.reason === 'reauth_conflict' ? 'That sign-in was for a different account, or this account changed — nothing was saved'
              : 'Sign-in did not complete' })
        return
      }
      await new Promise(ok => setTimeout(ok, POLL_GAP_MS))
    }
    if (!live()) return
    await drop(api, sessionId, route)
    if (live()) put({ error: true, needsSignIn: true, message: 'Sign-in timed out' })
  }
  // ── Terminal sign-in (Anthropic): Desktop runs the fixed recovery command for one stored row ──
  const terminalApi = () => (typeof window !== 'undefined' && window.hermesDesktop?.terminal) || null
  const sessions = new Map() // key -> {id, off[], text}: the one live recovery terminal of a row
  const endTerminal = async k => {
    const session = sessions.get(k)
    if (!session) return
    sessions.delete(k)
    for (const off of session.off) { try { off() } catch { /* already unsubscribed */ } }
    session.text = ''
    try { await terminalApi()?.dispose(session.id) } catch { /* the command may already have exited */ }
  }
  // The command's exit proves nothing. Ask the backend what the stored row is now (by row id: its
  // account id changes with the token), then read the panel back for that exact account.
  const afterRecovery = async (put, provider, account, route, bound, live, cancelled = false) => {
    const keep = { needsSignIn: true, authFlow: 'terminal', signInRoute: bound }
    // The account id an earlier answer about this stored row was shown on (a re-check from that row).
    const prior = cur(reconnectKey(provider, account.id), route)
    const shownOn = prior?.resolvedId
    const follow = followOf(prior, account.id)
    put({ ...keep, ...follow, busy: true, message: 'Checking account…' })
    let seen = null
    try {
      seen = await ctx.rest('/credential-health', { method: 'POST', body: { provider, credential_id: bound.credentialId }, ...restOpts(route) })
    } catch {
      if (live()) put({ ...keep, ...follow, error: true, unverified: true, check: true, message: 'Could not confirm the account — check again' })
      return
    }
    if (!live()) return
    if (!seen || seen.found !== true) {
      // The pool no longer has the stored row, so no listed account id is known to be it: the
      // answer stays on the stored row's own (ghost) line and follows nowhere.
      put({ error: true, needsSignIn: true, authFlow: 'terminal', unverified: true, removed: true, signInRoute: { mode: 'unsupported' },
        message: 'This account is no longer in the pool — nothing was saved' })
      return
    }
    if (seen.status === 'needs_sign_in' || !seen.account_id) {
      // Still signed out. If usage lists this stored row under another account id (the one the
      // backend names now, else the one an earlier answer was shown on), the answer is shown on
      // that row with a re-check. Only an account id the backend itself names for a needs_sign_in
      // row is labelled sign-in needed and offered sign-in (`rowDead`). Never settled.
      const named = seen.account_id || shownOn
      put({ ...keep, ...(cancelled ? { cancelled: true } : { error: true }), message: cancelled ? 'Sign-in cancelled' : 'Sign-in did not finish — nothing was saved',
        ...(named && named !== account.id ? { resolvedId: named, unverified: true, check: true, ...(seen.account_id && seen.status === 'needs_sign_in' ? { rowDead: true } : {}) } : {}) })
      return
    }
    // The backend's row status decides what may be said. Quota and disabled are that row's own
    // state, whatever the usage panel shows (it may still hold the old account id, or a stale
    // "ready"): they are reported as such and are not a sign-in problem (`settled`).
    if (seen.status === 'quota' || seen.status === 'disabled') {
      let groups = null
      try { groups = await onDone() } catch { /* the row's state is already known; the refresh is best-effort */ }
      if (!live()) return
      // Usage that already lists the named account as signed out is behind the backend's answer.
      const listed = Array.isArray(groups) && scopeOf(ownerRoute()) === put.scope
        ? (groups.find(g => g && g.slug === provider)?.accounts || []).find(a => a && a.id === seen.account_id) : null
      const settled = { settled: true, check: true, authFlow: 'terminal', signInRoute: bound,
        ...(seen.account_id !== account.id ? { resolvedId: seen.account_id, ...(needsReconnect(listed, provider) ? { staleAuth: true } : {}) } : {}) }
      put(seen.status === 'quota' ? { ...settled, done: true, message: HEALTH.quota.message }
        : { ...settled, error: true, message: 'Account is disabled' })
      return
    }
    // Anything but `ok` (unknown, a status this panel does not know) confirms nothing.
    if (seen.status !== 'ok') {
      put({ ...keep, error: true, unverified: true, check: true, message: 'Could not confirm the account — check again',
        ...(seen.account_id !== account.id ? { resolvedId: seen.account_id } : {}) })
      return
    }
    // The backend vouched for this row and its account id; a panel that has not loaded that
    // account yet is waiting for usage, not looking at a different account.
    // Until usage confirms it, the caveat shows on the account id the backend named.
    const at = seen.account_id !== account.id ? { resolvedId: seen.account_id } : {}
    const report = st => put(st.done ? st : st.removed
      ? { ...keep, ...at, check: true, message: 'Signed in — usage has not updated yet, check again' } : { ...st, ...at })
    report.scope = put.scope
    await verify(report, provider, account, live, { ...keep, check: true }, seen.account_id)
  }
  const check = async (provider, account, route = ownerRoute()) => {
    const st = cur(reconnectKey(provider, account.id), route) || {}
    if (st.busy) return
    const put = writer(begin(provider, account, route))
    if (st.authFlow === 'terminal' && st.signInRoute?.mode === 'target') {
      await afterRecovery(put, provider, account, route, st.signInRoute, put.owned)
      return
    }
    const keep = { ...(st.needsSignIn ? { needsSignIn: true } : {}), ...(st.authFlow ? { authFlow: st.authFlow } : {}), ...(st.signInRoute ? { signInRoute: st.signInRoute } : {}) }
    put({ ...keep, busy: true, message: 'Checking account…' })
    await verify(put, provider, account, () => true, keep)
  }
  const signInTerminal = async (provider, account, route, bound) => {
    const prior = cur(reconnectKey(provider, account.id), route)
    const k = begin(provider, account, route)
    const put = writer(k)
    // Started from the account id an answer followed to: every state of this sign-in shows there.
    const keep = { ...followOf(prior, account.id), needsSignIn: true, authFlow: 'terminal', signInRoute: bound }
    if (bound.mode !== 'target') {
      put({ ...keep, error: true, message: bound.mode === 'unknown'
        ? 'Restart this gateway to sign in to this account again'
        : 'This sign-in is managed outside this profile — renew it where it was created' })
      return
    }
    const term = terminalApi()
    if (typeof term?.startRecovery !== 'function') {
      put({ ...keep, error: true, message: 'Update Hermes Desktop to sign in to this account from here' })
      return
    }
    if (!route?.connectionId) { put({ ...keep, error: true, message: 'Pick the gateway this account lives on, then sign in again' }); return }
    if (sessions.has(k)) await endTerminal(k)
    const token = {}
    flows.set(k, token)
    const live = () => flows.get(k) === token && put.owned()
    put({ ...keep, busy: true, message: 'Starting sign-in…' })
    try {
      let started = null
      try {
        started = await term.startRecovery({ connectionId: route.connectionId, ...(route.profile ? { profile: route.profile } : {}),
          provider, credentialId: bound.credentialId, cols: 96, rows: 24 })
      } catch { started = null }
      // Anything but a recovery session Desktop itself marked as one is ended, never shown.
      if (!started || started.recovery !== true || !started.id || started.unavailable) {
        if (started?.id) { try { await term.dispose(started.id) } catch { /* nothing to end */ } }
        if (live()) put({ ...keep, error: true, message: recoveryRefusal(started?.unavailable) })
        return
      }
      const session = { id: started.id, off: [], text: '' }
      if (!live()) { try { await term.dispose(session.id) } catch { /* nothing to end */ } return }
      sessions.set(k, session)
      const show = () => { if (live() && sessions.get(k) === session) put({ ...keep, terminal: true, output: session.text, message: 'Follow the steps below to sign in' }) }
      session.off.push(term.onData(session.id, chunk => { session.text = appendOutput(session.text, chunk); show() }))
      const exited = new Promise(done => { session.off.push(term.onExit(session.id, done)) })
      show()
      await term.attach(session.id)
      await exited
      // Cancel (or a newer sign-in) already ended this terminal and reports for itself.
      if (sessions.get(k) !== session) return
      await endTerminal(k)
      if (live()) await afterRecovery(put, provider, account, route, bound, live)
    } finally {
      if (flows.get(k) === token) flows.delete(k)
    }
  }
  // The user's answer to the command's prompt (confirmation word, authorization code). It goes to
  // the terminal and nowhere else: not into panel state, storage, logs or chat.
  const sendInput = async (provider, account, text) => {
    const session = sessions.get(reconnectKey(provider, account.id))
    const term = terminalApi()
    if (!session || !term) return false
    try { return !!(await term.write(session.id, `${String(text ?? '')}\r`)) } catch { return false }
  }
  const signIn = async (provider, account, route = ownerRoute()) => {
    let seen = cur(reconnectKey(provider, account.id), route)
    if (seen?.busy) return
    // The backend names the stored row a sign-in must repair. Without that answer nothing is
    // started: an unbound login could add a second row beside the dead one.
    if (!seen?.signInRoute) {
      // A followed answer without a bound row cannot be re-asked by this (old) account id.
      if (seen?.resolvedId && seen.resolvedId !== account.id) return
      await reconnect(provider, account, route)
      seen = cur(reconnectKey(provider, account.id), route)
      if (!seen?.needsSignIn || !seen.signInRoute) return
    }
    const bound = seen.signInRoute
    if (TERMINAL_SLUGS.has(provider)) { await signInTerminal(provider, account, route, bound); return }
    const target = bound.mode === 'target' ? bound.credentialId : null
    const k = begin(provider, account, route)
    const put = writer(k)
    if (bound.mode !== 'target' && bound.mode !== 'singleton') {
      put({ error: true, needsSignIn: true, signInRoute: bound, message: bound.mode === 'unknown'
        ? 'Restart this gateway to sign in to this account again'
        : 'This sign-in is managed outside this profile — renew it where it was created' })
      return
    }
    const api = desktopApi()
    if (!api) { put({ error: true, needsSignIn: true, signInRoute: bound, message: 'Secure sign-in is unavailable on this Desktop' }); return }
    const token = {}
    flows.set(k, token)
    // Live = not cancelled, not superseded by a newer sign-in, and the key is still this gateway's.
    const live = () => flows.get(k) === token && put.owned()
    const keep = { busy: true, needsSignIn: true, signInRoute: bound }
    put({ ...keep, message: 'Starting sign-in…' })
    let sessionId = null // a started server session: every path that abandons it deletes it
    let settled = false // the server session reached a terminal state (approved / denied / cancelled)
    try {
      const start = await api({
        path: `/api/providers/oauth/${encodeURIComponent(provider)}/start`,
        method: 'POST', body: target ? { credential_id: target } : {}, timeoutMs: 30000,
        connectionId: route?.connectionId, profile: route?.profile
      })
      sessionId = start?.session_id || null
      if (!live()) return
      if (start?.flow !== 'device_code' || !start.verification_url || !sessionId) {
        put({ error: true, needsSignIn: true, signInRoute: bound, message: 'This gateway cannot start this sign-in' })
        return
      }
      // A gateway that ignored the target started an ordinary login. It is deleted (finally), not shown.
      if (target && (start.target_bound !== true || start.credential_id !== target)) {
        put({ error: true, needsSignIn: true, signInRoute: bound, message: 'Update this gateway to sign in to this account again' })
        return
      }
      // Recorded before the browser opens, so Cancel can always reach the server session.
      put({ ...keep, launching: true, sessionId, userCode: start.user_code,
        verificationUrl: start.verification_url, message: 'Opening the sign-in page…' })
      let opened = false
      try { opened = ctx.os?.openExternal ? !!(await ctx.os.openExternal(start.verification_url)) : false } catch { opened = false }
      if (!live()) return
      put({ ...keep, launching: true, sessionId, userCode: start.user_code,
        verificationUrl: start.verification_url, message: opened ? 'Complete sign-in in the browser' : 'Open the sign-in page to continue' })
      await pollAuth(put, provider, account, sessionId, route, start.expires_in, live, target)
      settled = live() && !$state.get()[k]?.launching
    } catch (err) {
      if (!live()) return
      const msg = String(err?.message || err)
      put({ error: true, needsSignIn: true, signInRoute: bound, message: /external CLI|Unsupported flow/i.test(msg)
        ? 'This gateway cannot start this sign-in' : `Sign-in failed: ${msg}` })
    } finally {
      // Whoever leaves a started session unfinished deletes it (cancelled, superseded, taken over by
      // another gateway, failed): core would otherwise keep polling and could still save a sign-in
      // the panel no longer shows. Deleting a session that already ended is a no-op.
      if (sessionId && !settled) await drop(api, sessionId, route)
      if (flows.get(k) === token) flows.delete(k)
    }
  }
  const cancelAuth = async (provider, account, route = ownerRoute()) => {
    const st = cur(reconnectKey(provider, account.id), route)
    if (!st) return
    const k = track(provider, account)
    // Retire the flow first: its poll loop may be parked in a 25 s long-poll and must not write
    // state when that returns, least of all over a sign-in started after this cancel.
    flows.delete(k)
    if (sessions.has(k)) {
      // Ending the terminal stops the command. If it had already saved, the readback says so.
      await endTerminal(k)
      const put = writer(k)
      await afterRecovery(put, provider, account, route, st.signInRoute, put.owned, true)
      return
    }
    writer(k)({ needsSignIn: true, cancelled: true, ...(st.authFlow ? { authFlow: st.authFlow } : {}), ...(st.signInRoute ? { signInRoute: st.signInRoute } : {}), message: 'Sign-in cancelled' })
    const api = desktopApi()
    if (api && st.sessionId) await drop(api, st.sessionId, route)
  }
  return { $state, key, reconnect, signIn, cancelAuth, sendInput, check, openPage: url => ctx.os?.openExternal && url ? ctx.os.openExternal(url) : Promise.resolve(false) }
}

// Disable / Enable one account (every pooled row of it). onDone refreshes the usage store.
export function createDisableStore(ctx, onDone = () => {}) {
  const $state = atom({})
  const key = (provider, id) => `${provider}\u0000${id}`
  const put = (k, v) => $state.set({ ...$state.get(), [k]: v })
  const toggle = async (provider, account) => {
    const k = key(provider, account.id)
    if ($state.get()[k]?.busy) return
    const want = !account.disabled
    put(k, { busy: true })
    try {
      const r = await ctx.rest('/disabled', { method: 'POST', body: { provider, account_id: account.id, disabled: want } })
      put(k, r && r.ok
        ? { message: want ? 'Disabled · not used until enabled' : 'Enabled' }
        : { error: true, message: want ? 'Not disabled; refresh and retry' : 'Still disabled by the main Hermes home (run hermes auth enable there)' })
      await onDone()
    } catch (err) {
      put(k, { error: true, message: `${want ? 'Disable' : 'Enable'} failed: ${String(err?.message || err)}` })
    }
  }
  return { $state, key, toggle }
}

export function createVaultStore(ctx, onDone = () => {}) {
  const $state = atom({})
  const put = (k, v) => $state.set({ ...$state.get(), [k]: v })
  const act = async (k, path, opts, message) => {
    if (!k || $state.get()[k]?.busy) return false
    put(k, { busy: true })
    try { await ctx.rest(path, opts); put(k, { message }); await onDone(); return true }
    catch (err) { put(k, { error: true, message: String(err?.message || err) }); return false }
  }
  const add = async ({ id, provider, label, authKind, secret, refreshSecret }) => {
    const tok = String(secret || '').trim(), prov = String(provider || 'anthropic').trim()
    if (!tok) { put('_add', { error: true, message: 'Credential token or API key is required' }); return false }
    const acctId = String(id || label || '').trim().replace(/[^A-Za-z0-9._:@-]+/g, '-') || `${prov}-${Date.now()}`
    const kind = authKind || (prov === 'gemini' ? 'api_key' : 'oauth')
    const credentials = kind === 'api_key' ? { api_key: tok } : { access_token: tok, ...(String(refreshSecret || '').trim() ? { refresh_token: String(refreshSecret).trim() } : {}) }
    return act('_add', '/vault/accounts', { method: 'POST', body: { id: acctId, provider: prov, auth_kind: kind, label: String(label || acctId).trim(), credentials } }, `Added ${label || acctId}`)
  }
  return {
    $state,
    pause: (id, sec = null) => act(id, `/vault/accounts/${encodeURIComponent(id)}/pause`, { method: 'POST', body: sec ? { duration_sec: sec } : {} }, sec ? `Paused ${Math.round(sec / 3600)}h` : 'Paused'),
    resume: id => act(id, `/vault/accounts/${encodeURIComponent(id)}/resume`, { method: 'POST', body: {} }, 'Resumed'),
    remove: id => act(id, `/vault/accounts/${encodeURIComponent(id)}`, { method: 'DELETE' }, 'Removed'),
    add
  }
}

// ── UI ────────────────────────────────────────────────────────────────────

function Dot({ t, size = 7, mark = null }) {
  return jsx('i', { 'aria-hidden': true, className: 'hermes-au-dot', 'data-mark': mark || undefined,
    style: { display: 'inline-block', width: size, height: size, borderRadius: '50%', background: COLORS[t], flex: 'none', '--au-c': COLORS[t] } })
}

function since(ts) {
  if (!ts) return ''
  const m = Math.round((Date.now() - ts) / 60_000)
  if (m < 1) return 'just now'
  if (m < 60) return `${m}m ago`
  if (m < 48 * 60) return `${Math.round(m / 60)}h ago`
  return `${Math.round(m / 1440)}d ago`
}

function MarkBadge({ g }) {
  const active = g.mark === 'active'
  return jsx('span', { style: { display: 'inline-block', whiteSpace: 'nowrap', fontSize: 9.5, padding: '0 4px', marginLeft: 5, borderRadius: 3, border: '1px solid var(--border)',
    color: active ? COLORS.ready : undefined, opacity: active ? 1 : 0.7 }, title: `${active ? 'in use' : 'last used'} ${since(g.markAt)}`, children: active ? 'in use' : 'last' })
}

function Meter({ win }) {
  if (!win) return jsx('span', { style: { fontSize: 10, opacity: 0.5 }, children: '—' })
  const pct = Math.max(0, Math.min(100, Number(win.used_percent) || 0))
  const t = pct >= 100 ? 'limited' : pct >= WARN_PCT ? 'warn' : 'ready'
  return jsxs('div', { style: { display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 }, children: [
    jsxs('span', { style: { display: 'flex', justifyContent: 'space-between', fontSize: 10, gap: 6 }, children: [
      jsx('b', { style: { color: pct >= 100 ? COLORS.limited : undefined, fontWeight: 600 }, children: `${Math.round(pct)}%` }),
      jsx('span', { style: { opacity: 0.65, whiteSpace: 'nowrap' }, children: pct >= 100 ? `back ${fmtReset(win.resets_at)}` : fmtReset(win.resets_at) })
    ] }),
    jsx('div', { style: { height: 4, borderRadius: 2, background: 'color-mix(in srgb, currentColor 18%, transparent)', overflow: 'hidden' }, children:
      jsx('div', { style: { height: '100%', width: `${pct}%`, background: COLORS[t] } }) })
  ] })
}

// minmax(0, …) lets long cause text wrap instead of widening the popover.
const GRID = { display: 'grid', gridTemplateColumns: '10px minmax(0,1.3fr) minmax(0,1fr) minmax(0,1fr)', gap: 8, alignItems: 'center' }
// Claude rows add a narrow Fable column (fableColumn).
const GRID_FABLE = { ...GRID, gridTemplateColumns: '10px minmax(0,1.2fr) minmax(0,1fr) minmax(0,1fr) minmax(0,0.55fr)' }
const gridFor = g => (fableColumn(g) ? GRID_FABLE : GRID)
const PANEL_STYLE = { width: 'min(460px, calc(100vw - 24px))', maxWidth: 'calc(100vw - 24px)', maxHeight: 'min(80vh, 680px)', overflowY: 'auto', overflowX: 'hidden', userSelect: 'text', WebkitUserSelect: 'text' }

function DisableLine({ g, a, disableStore, disableState }) {
  if (!g.canDisable || !disableStore) return null
  const st = disableState[disableStore.key(g.slug, a.id)] || {}
  const name = a.label || a.id
  return jsxs('div', { className: 'hermes-au-fix', children: [
    jsx('button', { type: 'button', 'aria-label': `${a.disabled ? 'Enable' : 'Disable'} ${name}`, disabled: !!st.busy,
      title: a.disabled ? 'Let Hermes use this account again' : 'Stop Hermes from using this account (it stays signed in)',
      onClick: () => disableStore.toggle(g.slug, a), children: st.busy ? 'Saving…' : a.disabled ? 'Enable account' : 'Disable account' }),
    st.message ? jsx('span', { style: { color: st.error ? COLORS.limited : undefined, opacity: st.error ? 1 : 0.8 }, children: st.message }) : null
  ] })
}

export function ReconnectLine({ g, a, reconnectStore, reconnectState }) {
  const seen = rowFix(reconnectState, g.slug, a)
  // The backend said the stored row behind this account id is still signed out.
  const dead = deadFollowed(seen, a, g.slug)
  const wanted = needsReconnect(a, g.slug) || dead
  // A finished result is spent once the row needs action again (the grant died later in the session).
  // A settled answer (the backend said this row is out of quota or disabled) is not spent by a
  // usage panel that still lists the row as signed out: it shows that answer and a re-check.
  // An answer followed here from the row's earlier account id is spent the same way.
  const settled = settledFor(seen, a)
  const followed = !!seen.id && seen.id !== a.id
  const st = wanted && !dead && !settled && (seen.done || seen.settled || followed) ? {} : seen
  if (!wanted && !st.message) return null
  const route = ownerRoute()
  const name = a.label || a.id
  // A re-check of a followed answer asks about the stored row it was given for.
  const asked = followed ? { id: seen.id, label: seen.label || a.label } : a
  const children = []
  const say = (text, color) => children.push(jsx('span', { className: 'hermes-au-fixmsg', style: color ? { color } : undefined, children: text }))
  if (st.terminal) {
    // The recovery command's own prompts, and one masked field for the answers it asks for.
    const url = signInUrl(st.output)
    const send = input => { if (!input) return; const value = input.value; input.value = ''; void reconnectStore.sendInput(g.slug, asked, value) }
    children.push(jsx('button', { type: 'button', 'aria-label': `Cancel sign-in for ${name}`,
      onClick: () => reconnectStore.cancelAuth(g.slug, asked, route), children: 'Cancel sign-in' }))
    if (url) children.push(jsx('button', { type: 'button', 'aria-label': `Open sign-in page for ${name}`,
      onClick: () => reconnectStore.openPage(url), children: 'Open sign-in page' }))
    if (st.message) say(st.message)
    children.push(jsx('pre', { className: 'hermes-au-term', 'aria-label': `Sign-in steps for ${name}`, 'aria-live': 'polite', children: st.output || 'Starting…' }))
    children.push(jsxs('span', { className: 'hermes-au-termin', children: [
      jsx('input', { type: 'password', autoComplete: 'off', spellCheck: false, 'aria-label': `Answer for ${name} sign-in`, placeholder: 'Type the answer it asks for (hidden), then Enter',
        onKeyDown: e => { if (e.key === 'Enter') { e.preventDefault(); send(e.currentTarget) } } }),
      jsx('button', { type: 'button', 'aria-label': `Send answer for ${name}`, onClick: e => send(e.currentTarget.previousElementSibling), children: 'Send' })
    ] }))
  } else if (st.launching && st.sessionId) {
    children.push(jsx('button', { type: 'button', 'aria-label': `Cancel sign-in for ${name}`,
      onClick: () => reconnectStore.cancelAuth(g.slug, a, route), children: 'Cancel sign-in' }))
    if (st.userCode) children.push(jsx('span', { children: `Code ${st.userCode}` }))
    if (st.verificationUrl) children.push(jsx('button', { type: 'button', 'aria-label': `Open sign-in page for ${name}`,
      onClick: () => reconnectStore.openPage(st.verificationUrl), children: 'Open sign-in page' }))
    if (st.message) say(st.message)
  } else if (dead) {
    // Sign-in and the re-check both act on the stored row this answer is about (it is already
    // bound to that row's id): a failure then lands on that row's state, which this line shows.
    children.push(jsx('button', { type: 'button', 'aria-label': `Sign in to ${name} again`, disabled: !!st.busy,
      onClick: () => reconnectStore.signIn(g.slug, asked, route), children: 'Sign in again…' }))
    children.push(jsx('button', { type: 'button', 'aria-label': `Check sign-in for ${name}`, disabled: !!st.busy,
      onClick: () => reconnectStore.check(g.slug, asked), children: 'Check sign-in' }))
    say(st.message, COLORS.limited)
  } else if (settled || (followed && !st.done && !!st.message)) {
    // Quota or disabled per the backend, or an unconfirmed answer shown on the account it named:
    // a re-check only, never a sign-in offer.
    children.push(jsx('button', { type: 'button', 'aria-label': `Check sign-in for ${name}`, disabled: !!st.busy,
      onClick: () => reconnectStore.check(g.slug, asked), children: st.busy ? 'Checking…' : 'Check again' }))
    say(st.message, st.done ? COLORS.ready : COLORS.limited)
  } else if (st.done) {
    say(st.message, COLORS.ready)
  } else {
    const confirmed = signInConfirmed(a, st, g.slug) || (!!st.needsSignIn && RECONNECT_SLUGS.has(g.slug))
    if (confirmed) {
      children.push(jsx('button', { type: 'button', 'aria-label': `Sign in to ${name} again`, disabled: !!st.busy,
        onClick: () => reconnectStore.signIn(g.slug, a, route), children: st.busy ? 'Starting…' : 'Sign in again…' }))
      if (st.check) children.push(jsx('button', { type: 'button', 'aria-label': `Check sign-in for ${name}`, disabled: !!st.busy,
        onClick: () => reconnectStore.check(g.slug, a), children: 'Check sign-in' }))
    } else if (st.check) {
      children.push(jsx('button', { type: 'button', 'aria-label': `Check sign-in for ${name}`, disabled: !!st.busy,
        onClick: () => reconnectStore.check(g.slug, a), children: st.busy ? 'Checking…' : 'Check again' }))
    } else if (wanted || st.retry) {
      children.push(jsx('button', { type: 'button', 'aria-label': `Reconnect ${name}`, disabled: !!st.busy,
        onClick: () => reconnectStore.reconnect(g.slug, a, route), children: st.busy ? 'Reconnecting…' : st.retry ? 'Retry' : 'Reconnect' }))
    }
    const text = st.message || (confirmed ? 'Saved sign-in expired — sign in again' : '')
    if (text) say(text, st.error ? COLORS.limited : undefined)
  }
  return jsxs('div', { className: 'hermes-au-fix', children })
}

function FableCell({ a }) {
  const c = fableCell(a)
  return jsx('span', { 'data-fable': c.tone, title: c.tone === 'limited' ? `No Fable left on this account · back ${c.text}` : c.tone === 'ready' ? 'Fable available on this account' : 'Account not ready',
    style: { fontSize: 10.5, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', color: c.tone === 'limited' ? COLORS.limited : c.tone === 'ready' ? COLORS.ready : undefined, opacity: c.tone === 'unknown' ? 0.5 : 1 },
    children: c.text })
}

export function VaultLine({ a, vaultStore, vaultState = {} }) {
  if (!a?.vaultId || !vaultStore) return null
  const st = vaultState[a.vaultId] || {}, name = a.label || a.vaultId
  return jsxs('div', { className: 'hermes-au-fix', 'data-vault-id': a.vaultId, children: [
    a.paused
      ? jsx('button', { type: 'button', 'aria-label': `Resume ${name}`, disabled: !!st.busy, onClick: () => vaultStore.resume(a.vaultId), children: st.busy ? 'Saving…' : 'Resume' })
      : jsx('button', { type: 'button', 'aria-label': `Pause ${name} for 2h`, disabled: !!st.busy, onClick: () => vaultStore.pause(a.vaultId, 7200), children: 'Pause 2h' }),
    a.paused ? null : jsx('button', { type: 'button', 'aria-label': `Pause ${name}`, disabled: !!st.busy, onClick: () => vaultStore.pause(a.vaultId, null), children: 'Pause' }),
    jsx('button', { type: 'button', 'aria-label': `Remove ${name}`, disabled: !!st.busy, onClick: () => vaultStore.remove(a.vaultId), children: 'Remove' }),
    st.message ? jsx('span', { style: { color: st.error ? COLORS.limited : undefined, opacity: st.error ? 1 : 0.8 }, children: st.message }) : null
  ] })
}

export function VaultAdd({ defaultProvider = 'anthropic', vaultStore, vaultState = {} }) {
  const [open, setOpen] = useState(false)
  const [provider, setProvider] = useState(defaultProvider)
  const [authKind, setAuthKind] = useState(defaultProvider === 'gemini' ? 'api_key' : 'oauth')
  const [label, setLabel] = useState('')
  const [secret, setSecret] = useState('')
  const [refreshSecret, setRefreshSecret] = useState('')
  if (!vaultStore) return null
  const st = vaultState._add || {}
  const inp = { font: 'inherit', fontSize: 10.5, padding: '2px 5px', color: 'inherit', background: 'transparent', border: '1px solid var(--border)', borderRadius: 3 }
  if (!open) return jsxs('div', { className: 'hermes-au-fix', style: { padding: 0 }, children: [
    jsx('button', { type: 'button', 'aria-label': 'Add vault account', onClick: () => { setProvider(defaultProvider); setAuthKind(defaultProvider === 'gemini' ? 'api_key' : 'oauth'); setOpen(true) }, children: '+ Add account' }),
    st.message && !st.error ? jsx('span', { style: { opacity: 0.8 }, children: st.message }) : null
  ] })
  const submit = async () => {
    if (await vaultStore.add({ provider, authKind, label, secret, refreshSecret })) { setLabel(''); setSecret(''); setRefreshSecret(''); setOpen(false) }
  }
  return jsxs('div', { className: 'hermes-au-details', style: { margin: 0 }, children: [
    jsxs('div', { style: { display: 'flex', gap: 5, flexWrap: 'wrap' }, children: [
      jsx('select', { 'aria-label': 'Vault provider', value: provider, style: inp, onChange: e => { const p = e.target.value; setProvider(p); setAuthKind(p === 'gemini' ? 'api_key' : 'oauth') },
        children: PROVIDERS.map(p => jsx('option', { key: p.slug, value: p.slug, children: p.name })) }),
      jsx('select', { 'aria-label': 'Auth kind', value: authKind, style: inp, onChange: e => setAuthKind(e.target.value),
        children: [jsx('option', { key: 'oauth', value: 'oauth', children: 'OAuth' }), jsx('option', { key: 'api_key', value: 'api_key', children: 'API key' })] }),
      jsx('input', { type: 'text', 'aria-label': 'Account label', placeholder: 'Label / ID', value: label, style: { ...inp, flex: 1, minWidth: 90 }, onChange: e => setLabel(e.target.value) })
    ] }),
    jsx('input', { type: 'password', autoComplete: 'off', 'aria-label': 'Credential token or API key', placeholder: authKind === 'api_key' ? 'API key' : 'Access token', value: secret, style: inp, onChange: e => setSecret(e.target.value) }),
    authKind === 'oauth' ? jsx('input', { type: 'password', autoComplete: 'off', 'aria-label': 'Refresh token (optional)', placeholder: 'Refresh token (optional)', value: refreshSecret, style: inp, onChange: e => setRefreshSecret(e.target.value) }) : null,
    jsxs('div', { className: 'hermes-au-fix', style: { padding: 0 }, children: [
      jsx('button', { type: 'button', disabled: !!st.busy, onClick: submit, children: st.busy ? 'Adding…' : 'Add' }),
      jsx('button', { type: 'button', disabled: !!st.busy, onClick: () => setOpen(false), children: 'Cancel' }),
      st.message ? jsx('span', { style: { color: st.error ? COLORS.limited : undefined }, children: st.message }) : null
    ] })
  ] })
}

export function AccountRow({ g, a, open, onToggle, selectionStore, selectionState, reconnectStore, reconnectState, disableStore = null, disableState = {}, vaultStore = null, vaultState = {} }) {
  const t = tone(a), name = a.label || a.id, why = describe(a)
  const refused = a.disabled ? (a.paused ? 'paused' : 'disabled') : typeof selectionState.selection?.unavailable === 'string' ? selectionState.selection.unavailable : ''
  const fix = rowFix(reconnectState, g.slug, a), details = hasDetails(g, a)
  const signIn = needsReconnect(a, g.slug) || deadFollowed(fix, a, g.slug)
  const settled = settledFor(fix, a), confirmed = signInConfirmed(a, fix, g.slug)
  const vMsg = a.vaultId && vaultState[a.vaultId]?.message
  const shown = (details && (open || signIn)) || !!fix.message || !!vMsg || !!(disableStore && disableState[disableStore.key(g.slug, a.id)]?.message)
  const cue = t === 'ready' || t === 'unknown' ? undefined : COLORS[t]
  return jsxs('div', { children: [
    jsxs('div', { className: 'hermes-au-line', children: [
      jsxs('button', { type: 'button', className: 'hermes-au-row',
        'aria-label': refused ? `${name}: ${refused}` : `Try ${name} next`, disabled: selectionState.busy || selectionState.loading || !!refused,
        'aria-disabled': refused ? 'true' : undefined, 'data-unavailable': refused ? 'true' : undefined,
        onClick: refused ? undefined : () => selectionStore.select(g.slug, a),
        style: { ...gridFor(g), opacity: a.disabled ? 0.45 : a.state === 'ready' || a.id === g.markId ? 1 : 0.6, ...(refused ? { cursor: 'not-allowed' } : {}) },
        title: refused ? `${name} · ${why || a.state} · ${refused}` : `${name} · ${why || a.state} · Next request in the focused chat only`, children: [
        jsx(Dot, { t, mark: a.id === g.markId ? g.mark : null }),
        jsxs('span', { style: { display: 'flex', alignItems: 'center', minWidth: 0, fontSize: 11.5, fontWeight: a.id === g.markId ? 600 : undefined }, children: [
          jsx('span', { style: { minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: name }), a.id === g.markId ? jsx(MarkBadge, { g }) : null,
          signIn && !settled ? jsx('span', { className: confirmed ? 'hermes-au-signin' : 'hermes-au-disc', 'data-auth': confirmed ? 'sign-in' : 'disconnected',
            title: confirmed ? 'The saved sign-in is dead: sign in again' : 'Benched for an auth error: Reconnect renews it if the saved sign-in is still good',
            children: confirmed ? 'sign-in needed' : 'disconnected' }) : null,
          selectionState.selection?.state === 'pending' && selectionState.selection.provider === g.slug && selectionState.selection.account_id === a.id
            ? jsx('span', { className: 'hermes-au-next', children: 'Next to try' }) : null] }),
        ...(g.statusOnly
          ? [jsx('span', { className: 'hermes-au-pill', style: { gridColumn: 'span 2', '--au-c': COLORS[t] }, children: statusLabel(g, a) })]
          : [jsx(Meter, { win: pickWindow(a.windows, 'session') }), jsx(Meter, { win: pickWindow(a.windows, 'week') })]),
        ...(fableColumn(g) ? [jsx(FableCell, { a })] : [])
      ] }),
      details
        ? jsx('button', { type: 'button', className: 'hermes-au-more', 'aria-label': `Details for ${name}`, 'aria-expanded': shown,
          style: { '--au-c': cue }, onClick: onToggle, children: '▶' })
        : jsx('span', { className: 'hermes-au-gap' })
    ] }),
    shown ? jsxs('div', { className: 'hermes-au-details', 'data-account': name, style: { '--au-c': cue }, children: [
      why && !settled ? jsx('span', { className: 'hermes-au-why', 'data-tone': t, style: { color: cue }, children: why }) : null,
      g.statusOnly ? jsx('span', { style: { opacity: 0.8 }, children: statusHint(g, a) }) : null,
      a.disabled ? null : jsx(ReconnectLine, { g, a, reconnectStore, reconnectState }),
      jsx(VaultLine, { a, vaultStore, vaultState }),
      a.signedOut ? null : jsx(DisableLine, { g, a, disableStore, disableState })
    ] }) : null
  ] })
}

function GroupPanel({ g, selectionStore, selectionState, reconnectStore, reconnectState, disableStore, disableState, vaultStore, vaultState }) {
  const [open, setOpen] = useState(() => new Set())
  const toggle = id => setOpen(prev => { const next = new Set(prev); next.has(id) ? next.delete(id) : next.add(id); return next })
  const limited = g.limited, cooling = g.cooling, off = g.disabled || 0
  const unknown = g.total - g.ready - limited - cooling - off
  const parts = [`${g.ready} ready`, limited && `${limited} ${g.statusBad || 'out of quota'}`, cooling && `${cooling} cooling down`, off && `${off} disabled`, unknown && `${unknown} unknown`].filter(Boolean)
  if (fableColumn(g) && g.accounts.length) parts.push(fableHeader(g))
  return jsxs('div', { style: { display: 'flex', flexDirection: 'column', gap: 4 }, children: [
    jsxs('div', { style: { display: 'flex', justifyContent: 'space-between', alignItems: 'baseline' }, children: [
      jsx('b', { style: { fontSize: 12 }, children: g.title }),
      jsx('span', { style: { fontSize: 10.5, opacity: 0.65 }, children: parts.join(' · ') })
    ] }),
    g.statusOnly ? null : jsxs('div', { className: 'hermes-au-line', style: { fontSize: 10, opacity: 0.5 }, children: [
      jsxs('div', { style: { ...gridFor(g), flex: 1, padding: '0 3px' }, children: [jsx('span', {}), jsx('span', { children: 'Account' }), jsx('span', { children: '5-hour' }), jsx('span', { children: 'Weekly' }),
        ...(fableColumn(g) ? [jsx('span', { children: 'Fable' })] : [])] }),
      jsx('span', { className: 'hermes-au-gap' })
    ] }),
    ...g.accounts.map(a => jsx(AccountRow, { key: a.id, g, a, open: open.has(a.id), onToggle: () => toggle(a.id), selectionStore, selectionState, reconnectStore, reconnectState, disableStore, disableState, vaultStore, vaultState }))
  ] })
}

function ago(ts) {
  if (!ts) return 'never'
  const s = Math.round((Date.now() - ts) / 1000)
  return s < 60 ? `${s}s ago` : `${Math.round(s / 60)}m ago`
}

function UsageBar({ store, selectionStore, reconnectStore, disableStore, vaultStore = null }) {
  const { groups: polled, vaultAvailable, fetchedAt, loading, error } = useValue(store.$state)
  const reconnectState = scopedFix(useValue(reconnectStore.$state))
  const groups = withSignedOut(polled, reconnectState)
  const disableState = useValue(disableStore.$state)
  const vaultState = vaultStore ? useValue(vaultStore.$state) : {}
  const selectionState = useValue(selectionStore.$state)
  const focused = useValue(host.state.focusedSessionId)
  const owner = useValue(host.state.focusedSessionOwner || host.state.profile)
  const connection = useValue(host.state.connectionId || host.state.profile)
  const profile = useValue(host.state.profile)
  const model = useValue(host.state.model)
  const [open, setOpen] = useState(false)
  const [hl, setHl] = useState(null)
  useEffect(() => { store.refresh() }, [connection, profile, store])
  useEffect(() => { if (open) selectionStore.refresh() }, [open, focused, owner, connection, profile, model, selectionStore])
  if (!groups.length && !vaultAvailable) {
    if (!error) return null
    const { label, title } = unavailableLabel(error)
    return jsx('span', { className: BAR_CLASS, title, children: label })
  }
  const shown = groups.find(g => g.slug === hl) || groups[0] || { ...PROVIDERS[0], accounts: [], ready: 0, total: 0, limited: 0, cooling: 0, disabled: 0 }
  const show = slug => { if (slug) setHl(slug); if (!open) { setOpen(true); store.refresh() } }
  const close = () => setOpen(false)
  const step = d => { if (!groups.length) return; const i = groups.findIndex(g => g.slug === shown.slug); setHl(groups[(i + d + groups.length) % groups.length].slug) }
  return jsxs(Popover, { open, onOpenChange: v => { if (v) show(null); else close() }, children: [
    jsx(PopoverTrigger, { asChild: true, children: jsx('button', { type: 'button', className: cn(BAR_CLASS, open && 'text-foreground'), 'aria-label': 'Account usage',
      'aria-expanded': open,
      onClick: e => { e.preventDefault(); if (open) close(); else show(e.target.closest?.('.hermes-au-chip')?.dataset.provider || null) },
      onKeyDown: e => {
        if (e.key === 'Escape' && open) { e.preventDefault(); close() }
        else if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') { e.preventDefault(); if (!open) show(null); step(e.key === 'ArrowRight' ? 1 : -1) }
      },
      children: groups.length ? groups.filter(chipVisible).map(g => {
        const f = g.forecast, auth = authCounts(g, reconnectState), authText = authLabel(auth)
        const tip = `${g.title}: ${g.ready} of ${g.total} ready${auth.signIn ? ` · ${auth.signIn} need sign-in (click to sign in)` : ''}${auth.disconnected ? ` · ${auth.disconnected} disconnected (click to reconnect)` : ''}${g.limited ? ` · ${g.limited} ${g.statusBad || 'out of quota'}` : ''}${g.cooling ? ` · ${g.cooling} cooling down` : ''}${g.disabled ? ` · ${g.disabled} disabled` : ''}${f && !g.statusOnly ? ` · ${leftText(f)} left · ${forecastText(f)}` : ''}${g.markId ? ` · ${g.mark === 'active' ? 'in use' : 'last used'}: ${(g.accounts.find(a => a.id === g.markId) || {}).label} (${since(g.markAt)})` : ''}${g.nextBack ? ` · next back ${fmtReset(g.nextBack)}` : ''}`
        return jsxs('span', { key: g.slug, className: 'hermes-au-chip', 'data-provider': g.slug, 'data-hl': open && g.slug === shown.slug ? 'true' : undefined,
          title: open ? undefined : tip, children: [
          jsx('b', { className: 'hermes-au-tag', 'aria-label': g.name, children: g.tag || g.name }),
          f && !g.statusOnly ? jsx(Sparkline, { f })
            : jsx('span', { style: { display: 'inline-flex', gap: 2.5 }, children: g.accounts.map(a => jsx(Dot, { key: a.id, t: tone(a), size: 6, mark: a.id === g.markId ? g.mark : null })) }),
          jsx('span', { style: { color: countColor(g) }, children: `${g.ready}/${g.total}` }),
          authText ? jsx('span', { className: 'hermes-au-vb', 'data-signin': auth.signIn ? 'true' : undefined, 'data-disconnected': auth.disconnected ? 'true' : undefined,
            style: { color: auth.signIn ? COLORS.limited : COLORS.warn }, children: authText })
            : (f && !g.statusOnly && verdictText(f) ? jsx('span', { className: 'hermes-au-vb', style: { color: VERDICT_COLOR[f.verdict], opacity: VERDICT_COLOR[f.verdict] ? 1 : 0.6 }, children: verdictText(f) }) : null)
        ] })
      }) : jsx('span', { className: 'hermes-au-chip', children: 'Vault 0/0' })
    }) }),
    jsx(PopoverContent, { side: 'top', align: 'end', className: 'w-[480px]', 'data-selectable-text': 'true', style: PANEL_STYLE,
      onOpenAutoFocus: e => e.preventDefault(), onCloseAutoFocus: e => e.preventDefault(), onFocusOutside: e => e.preventDefault(),
      children:
      jsxs('div', { 'data-selectable-text': 'true', style: { display: 'flex', flexDirection: 'column', gap: 10, padding: 4, fontSize: 12, userSelect: 'text', WebkitUserSelect: 'text' }, children: [
        jsx(GrafanaLink, {}),
        groups.length ? jsx(ForecastTable, { groups, hl: shown.slug, onPick: setHl }) : null,
        jsx('div', { style: { borderTop: '1px solid var(--border)' } }),
        jsx(GroupPanel, { key: shown.slug, g: shown, selectionStore, selectionState, reconnectStore, reconnectState, disableStore, disableState, vaultStore, vaultState }),
        vaultAvailable ? jsx(VaultAdd, { defaultProvider: shown.slug, vaultStore, vaultState }) : null,
        jsx('div', { style: { borderTop: '1px solid var(--border)' } }),
        jsxs('div', { role: 'status', 'aria-live': 'polite', style: { fontSize: 10.5, opacity: 0.75 },
          title: 'Click an account for this chat’s next request only. Provider and model stay unchanged; other chats and global priority are unaffected. In use / last used is a provider-global observation, not this chat’s queued account.', children: [
          selectionState.busy ? 'Saving selection…' : selectionState.loading ? 'Loading selection…' : selectionState.selection ? `${selectionState.selection.provider} · ${selectionState.selection.model}` : (selectionState.notice || 'Selection not loaded.'),
          selectionState.selection?.state === 'pending' ? jsx('button', { type: 'button', 'aria-label': 'Cancel next account', disabled: selectionState.busy || selectionState.loading, onClick: () => selectionStore.cancel(), style: { marginLeft: 8, textDecoration: 'underline' }, children: 'Cancel next account' }) : null,
          jsx('button', { type: 'button', disabled: selectionState.busy || selectionState.loading, onClick: () => selectionStore.refresh(), style: { marginLeft: 8, textDecoration: 'underline' }, children: 'Refresh selection' })
        ] }),
        selectionState.error ? jsx('div', { role: 'alert', style: { color: 'var(--ui-text-primary)', border: '1px solid var(--ui-stroke-secondary)', padding: 7, overflowWrap: 'anywhere' }, children: selectionState.error }) : null,
        jsxs('div', { style: { display: 'flex', justifyContent: 'space-between', gap: 8, fontSize: 10.5, opacity: 0.7 }, children: [
          jsx('span', { children: error ? `Refresh failed: ${error}` : `Updated ${ago(fetchedAt)} · forecast = weekly quota at the last-24h pace` }),
          jsx('button', { type: 'button', onClick: () => store.refresh(), style: { color: 'var(--accent)', cursor: 'pointer', whiteSpace: 'nowrap' }, children: loading ? 'Refreshing…' : '↻ Refresh' })
        ] })
      ] })
    })
  ] })
}

const isHidden = () => typeof document !== 'undefined' && !!document.hidden

/** Push-driven reads: `onChanged` reads at once, or once EVENT_GAP_MS after the last read; while hidden it
 *  only marks the state stale, and `onShow` reads then (or when the last read is older than EVENT_GAP_MS).
 *  A push or show read is followed by one more read FOLLOWUP_MS later: model.options only STARTS the provider
 *  usage fetch, so the first read still shows the cached numbers (the load path does the same). `tick` is
 *  the safety poll (skipped while hidden, no follow-up). Exported for tests (`now`/`schedule` are seams). */
export function createRefresher(read, { now = () => Date.now(), schedule = (fn, ms) => setTimeout(fn, ms), cancel = t => clearTimeout(t) } = {}) {
  let last = -Infinity, timer = null, follow = null, stale = false
  const run = followUp => {
    timer = null
    stale = false
    last = now()
    if (follow) { cancel(follow); follow = null }
    if (followUp) follow = schedule(() => { follow = null; if (!isHidden()) read() }, FOLLOWUP_MS)
    return read()
  }
  const onChanged = () => {
    if (isHidden()) { stale = true; return }
    if (timer) return
    const wait = last + EVENT_GAP_MS - now()
    if (wait <= 0) run(true)
    else timer = schedule(() => run(true), wait)
  }
  const tick = () => { if (!isHidden()) run(false) }
  // Shown again: read if something changed meanwhile or the last read is older than the gap (alt-tabbing is free).
  const onShow = () => {
    if (isHidden() || (!stale && now() - last < EVENT_GAP_MS)) return
    if (timer) { cancel(timer); timer = null }
    run(true)
  }
  const dispose = () => {
    if (timer) cancel(timer)
    if (follow) cancel(follow)
    timer = follow = null
  }
  return { onChanged, tick, onShow, dispose, isStale: () => stale }
}

/** True when a push came over the active connection. Core tags an event with the registry connection whose
 *  socket delivered it, and leaves the local/legacy primary untagged; `ctx.rest`/`host.request` read the
 *  active one, so a push from another gateway (the hub's own chats) must not cost a read here. */
export function eventForActive(ev, active, gateways) {
  const localId = (Array.isArray(gateways) ? gateways : []).find(g => g && g.kind === 'local')?.id
  const norm = id => (!id || id === 'local' || id === localId ? 'local' : id)
  return norm(ev && ev.connectionId) === norm(active)
}

export default {
  id: ID,
  name: 'Account Usage',
  description: 'Status-bar chips with per-account Claude / ChatGPT subscription usage, plus Grok (xAI) API status.',
  register(ctx) {
    grafanaOs = ctx.os
    const style = document.createElement('style')
    style.textContent = CSS
    document.head.append(style)
    ctx.onDispose(() => style.remove())
    const store = createStore(ctx)
    const selectionStore = createSelectionStore(ctx)
    // Twice: a poll already in flight resolves with the pre-sign-in state; the second read is fresh.
    // A failed read throws, so the readback reports "could not confirm" instead of judging stale rows.
    const reconnectStore = createReconnectStore(ctx, async () => {
      await store.refresh(); await store.refresh()
      const now = store.$state.get()
      if (now.error) throw new Error(now.error)
      return now.groups
    })
    const disableStore = createDisableStore(ctx, async () => { await store.refresh(); await store.refresh() })
    const vaultStore = createVaultStore(ctx, async () => { await store.refresh(); await store.refresh() })
    store.refresh()
    // Second read shortly after: the first call kicks background usage fetches.
    ctx.setTimeout(() => store.refresh(), 8_000)
    const refresher = createRefresher(() => { store.refresh(); selectionStore.refresh() })
    ctx.onDispose(refresher.dispose)
    ctx.setInterval(refresher.tick, POLL_MS)
    const subscribe = typeof ctx.onEvent === 'function' ? ctx.onEvent : host?.onEvent
    const onPush = ev => { if (eventForActive(ev, host.state.connectionId?.get?.(), host.state.gateways?.get?.())) refresher.onChanged() }
    const offChanged = typeof subscribe === 'function' ? subscribe(CHANGED_EVENT, onPush) : null
    if (typeof offChanged === 'function') ctx.onDispose(offChanged)
    if (typeof document !== 'undefined' && document.addEventListener) {
      document.addEventListener('visibilitychange', refresher.onShow)
      ctx.onDispose(() => document.removeEventListener('visibilitychange', refresher.onShow))
    }
    ctx.register({ id: 'chips', area: STATUSBAR_AREAS.right, order: 5, render: () => jsx(UsageBar, { store, selectionStore, reconnectStore, disableStore, vaultStore }) })
  }
}
