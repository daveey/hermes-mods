// Pure throttle, budget, subscription runway and forecast models.
import { UNIT_S } from './constants.js'
import { fmt, timeLabel } from './series.js'
// ── throttle + runway (pure) ──────────────────────────────────────────────

export const THROTTLE_RED = '#ef4444'
const POOL_NAMES = { anthropic: 'Claude', 'openai-codex': 'GPT', 'xai-oauth': 'Grok' }

// The cap as a rate in the chosen unit; null = no cap (0 %, or no 24-hour peak to scale yet).
export function capRate(throttle, unit) {
  const c = throttle?.cap_per_s
  return c == null || !Number.isFinite(c) ? null : c * UNIT_S[unit]
}

export function fmtDuration(s) {
  if (s == null || !Number.isFinite(s) || s < 0) return '\u2013'
  if (s >= 2 * 86400) return (s / 86400).toFixed(1) + ' d'
  if (s >= 2 * 3600) return (s / 3600).toFixed(1) + ' h'
  return Math.max(1, Math.round(s / 60)) + ' min'
}

// The fleet's burn slows by cap/rate when the cap is under the measured rate; 0 = paused, 1 = unchanged.
export function burnScale(throttle) {
  const cap = throttle?.cap_per_s, rate = throttle?.rate_per_s
  if (cap == null) return 1
  if (cap <= 0) return 0
  return rate != null && rate > cap ? cap / rate : 1
}

// Where the level applies: the whole fleet through the hub link (with how many running gateways have acknowledged
// the current setting), or this gateway alone on a host without the link.
export function scopeText(throttle) {
  if (!throttle) return ''
  if (!throttle.fleet) return throttle.scope ? `applies to ${throttle.scope} only` : ''
  const all = throttle.gateways || []
  if (throttle.set_at == null || !all.length) return 'applies to all gateways'
  return `applies to all gateways \u00b7 ${all.filter((g) => g.seen).length} of ${all.length} have this level`
}

export function scopeTitle(throttle) {
  if (!throttle?.fleet) return 'The level applies only to this gateway; legacy fleet propagation is retired.'
  const waiting = (throttle.gateways || []).filter((g) => !g.seen).map((g) => g.name)
  const by = throttle.set_by ? `Set on ${throttle.set_by}. ` : ''
  const lag = 'A new level reaches each gateway through the hub link within a few minutes.'
  return `${by}${lag}${waiting.length && throttle.set_at != null ? ` Not acknowledged yet: ${waiting.join(', ')}.` : ''}`
}

// ── budget pacing switch (pure) ───────────────────────────────────────────

// The switch's state from the payload's `pacing` (null on an older backend without the switch).
export const pacingState = (throttle) => {
  const s = throttle?.pacing?.state
  return ['on', 'off', 'pending', 'unavailable'].includes(s) ? s : null
}
export const pacingIsOff = (throttle) => pacingState(throttle) === 'off'

// ── token tiles (pure) ────────────────────────────────────────────────────

// What a person chose: `budget` (the subscription budget alone), `limit` (a number of their own, 0 included) or
// `no_limit` (nothing: budget pacing off and no cap). From the payload's level, budget pacing switch and own cap.
export const budgetOffered = (throttle) => showPacing(throttle)
export function limitChoice(throttle) {
  if (!throttle) return null
  if ((throttle.percent ?? 0) >= 100) return 'limit'
  const own = typeof throttle.user_cap_per_s === 'number' ? throttle.user_cap_per_s : null
  if (pacingIsOff(throttle)) return own != null || typeof throttle.cap_per_s === 'number' ? 'limit' : 'no_limit'
  if (own != null) return 'limit'
  if (budgetOffered(throttle)) return 'budget'
  return typeof throttle.cap_per_s === 'number' ? 'limit' : 'no_limit'
}

export const CHOICE_LABEL = { budget: 'subscription budget', limit: 'your limit', no_limit: 'no limit' }

// The three tiles' numbers. `state`: unlimited | under | at | holding.
export function tiles(throttle, unit) {
  const choice = limitChoice(throttle)
  const rate = throttle?.rate_per_s == null ? null : throttle.rate_per_s * UNIT_S[unit]
  const cap = capRate(throttle, unit)
  const holding = (throttle?.percent ?? 0) >= 100 || cap === 0
  const state = holding ? 'holding' : cap == null ? 'unlimited' : rate != null && rate > cap ? 'at' : 'under'
  const f = burstFactor(throttle)
  const ps = pacingState(throttle)
  const limitNote = state === 'holding' ? 'every call held' : state === 'at' ? 'at the limit, calls queue'
    : choice === 'budget' && ps === 'pending' ? 'budget starting (a few minutes)'
      : choice === 'budget' && ps === 'unavailable' ? 'no hub is publishing a budget'
        : state === 'unlimited' ? 'nothing limits spend' : 'under the limit'
  const g = throttle?.slot_gate
  const slots = !g ? null : g.allowed == null
    ? { big: typeof g.running === 'number' ? String(g.running) : '–', of: null, note: 'running here · no slot limit' }
    : { big: typeof g.running === 'number' ? String(g.running) : '–', of: String(g.allowed), note: 'running · open on this gateway' }
  return {
    choice, state, rate, cap, slots,
    limitLabel: `Limit · ${CHOICE_LABEL[choice] || 'none'}${f > 1 ? ` · raised ${fmtFactor(f)}` : ''}`,
    limitBig: holding ? '0' : cap == null ? (choice === 'budget' && ps === 'pending' ? '\u2026' : 'None') : fmt(cap), limitNote
  }
}

// One subscription row: one block per account (filled = still usable), how long what is left lasts, a state.
// `state`: ok | tight (runs out before the next refill) | paced (quota pacing starts fewer cards) | held (quota pacing
// holds card starts; chats still run) | used (every account has used its week). The runway is scaled by the
// fleet-wide limit/rate ratio: an estimate, the limit is not split per pool.
export function accountRow(pool, throttle, now = Date.now() / 1000) {
  const name = POOL_NAMES[pool.provider] || pool.provider
  const total = typeof pool.accounts === 'number' ? pool.accounts : null
  const usable = total == null ? null : Math.max(0, total - (pool.exhausted ?? 0))
  const scale = burnScale(throttle)
  const runway = pool.runway_s == null || scale === 0 ? null : pool.runway_s / scale
  const left = pool.runway_s == null ? 'idle' : scale === 0 ? 'paused' : fmtDuration(runway)
  let state = 'ok'
  if (usable === 0) state = 'used'
  else if (pool.pacing === 'held') state = 'held'
  else if (runway != null && pool.next_reset_at && runway < pool.next_reset_at - now) state = 'tight'
  else if (pool.pacing === 'paced') state = 'paced'
  const why = { used: 'every account has used its week', held: 'quota pacing holds card starts; chats still run',
    tight: 'runs out before the next refill', paced: 'quota pacing starts fewer cards', ok: null }[state]
  const refill = pool.next_reset_at ? `next refill ${timeLabel(pool.next_reset_at, '7d')}` : null
  const text = total == null ? left : `${usable} of ${total} · ${left}`
  const title = [`${name}: ${state === 'ok' ? 'ok' : why}`, total == null ? null : `${usable} of ${total} accounts usable`,
    pool.runway_s == null ? 'not in use' : `lasts ${left} at ${scale < 1 ? 'the limit' : 'this pace'}`, refill].filter(Boolean).join('\n')
  return { provider: pool.provider, name, total, usable, text, state, title }
}

// Thousands of tokens per minute typed in the limit field: '150' or '150k' = 150 000, '1.5m' = 1 500 000; undefined
// for anything else.
export function parseLimitK(raw) {
  const m = String(raw ?? '').trim().toLowerCase().match(/^([0-9]+(?:\.[0-9]+)?)\s*([km]?)$/)
  return m ? Number(m[1]) * (m[2] === 'm' ? 1e6 : 1e3) : undefined
}

// ── budget chart + burst (pure) ───────────────────────────────────────────

export const BURST_FACTORS = [1.5, 2, 3]
export const BURST_HOURS = [0.5, 1, 2, 4]
export const DEFAULT_BURST = { factor: 2, hours: 1 }
// The Desktop theme's own colours (light and dark each define them), with fallbacks that keep at least 3:1 against
// a white or a near-black background for a host without them. Capacity is a darker green than the chip's, which is
// too faint on white.
export const BUDGET_COLORS = {
  spent: 'var(--ui-blue, #3b82f6)', capacity: 'var(--ui-green, #1f8a65)', reset: 'var(--ui-green, #1f8a65)',
  reset_early: 'var(--ui-orange, #d9822b)', account_added: 'var(--ui-purple, #8b6fd6)',
  account_removed: 'var(--ui-text-tertiary, #8a909c)', burst_start: 'var(--ui-red, #dc3545)', burst_end: 'var(--ui-red, #dc3545)'
}
const MARK_LABEL = {
  reset: 'refill', reset_early: 'early refill', account_added: 'account added', account_removed: 'account removed',
  burst_start: 'raise starts', burst_end: 'raise ends'
}
export const poolName = (p) => (p == null ? 'All pools' : POOL_NAMES[p] || p)
export const fmtFactor = (f) => `${f}\u00d7`
export const fmtHours = (h) => (h < 1 ? `${Math.round(h * 60)} min` : `${h} h`)

// The factor a burst multiplies the budget caps by right now (1 = none). The server's budget says which burst is in
// force; a payload without it falls back to the burst's own `active`.
export function burstFactor(throttle) {
  const f = throttle?.budget?.burst_factor
  if (typeof f === 'number' && Number.isFinite(f)) return f
  const b = throttle?.burst
  return b?.active && typeof b.factor === 'number' ? b.factor : 1
}

// "Burst 2× · 42 min left"; null without a running burst.
export function burstText(burst, now) {
  if (!burst || !(burst.until > now)) return null
  return `Raised ${fmtFactor(burst.factor)} \u00b7 ${fmtDuration(burst.until - now)} left`
}

// One pool's cost of a `factor` x burst (budget_view.project): `{text, warn, warn5h}`. `warn`: the pool would hit
// its reserve before the burst ends; `warn5h`: the burst rate is above the pool's 5-hour cap (core's rate_cap_5h).
export function projectionText(provider, pr, factor = null) {
  const name = poolName(provider)
  if (!pr || pr.rate_now == null) return { text: `${name}: rate unknown, the raise cannot be costed`, warn: null, warn5h: null }
  if (pr.rate_now <= 0) return { text: `${name}: planned at 0 tok/s (at reserve or idle), a raise adds nothing`, warn: null, warn5h: null }
  const text = `${name}: runs out ~${fmtDuration(pr.earlier_s)} earlier at today\u2019s rate \u00b7 after the raise the planner slows to ${fmt(pr.rate_after)} tok/s (now ${fmt(pr.rate_now)})`
  const warn = pr.exhausts_during_burst_at == null ? null
    : `${name} would hit its reserve during the raise, at ${timeLabel(pr.exhausts_during_burst_at, '7d')}`
  const warn5h = !pr.exceeds_5h_cap ? null
    : `${name} would run over its 5-hour cap (${fmt(pr.rate_cap_5h)} tok/s${factor ? ` against ${fmt(factor * pr.rate_now)} tok/s` : ''}): accounts reach their 5-hour reserve and wait for the window to reset`
  return { text, warn, warn5h }
}

// A step curve's value at t: the last point at or before t (the first point before the curve starts).
function stepAt(points, t) {
  let v = points.length ? points[0][1] : 0
  for (const p of points) { if (p[0] <= t) v = p[1]; else break }
  return v
}
// A piecewise-linear curve's value at t, held flat beyond its ends.
function lineAt(points, t) {
  if (!points.length) return 0
  if (t <= points[0][0]) return points[0][1]
  for (let i = 1; i < points.length; i++) {
    const [t1, v1] = points[i], [t0, v0] = points[i - 1]
    if (t <= t1) return t1 === t0 ? v1 : v0 + ((v1 - v0) * (t - t0)) / (t1 - t0)
  }
  return points[points.length - 1][1]
}

// What one budget chart draws, in epoch seconds and tokens. `pool` null = the total of every budget pool.
// History: the measured cumulative spend from 7 days ago (0) to now. Forward: core's curve (capacity steps and the
// planned cumulative spend from its computed_at), lifted by the spend so far so both continue the history line.
// Marks: v2 events, the curve's future resets, and the burst (running, or `preview` = {factor, hours} from now).
export function chartSeries(budget, pool, { burst = null, preview = null, now = budget?.now } = {}) {
  const pools = pool == null ? Object.keys(budget?.pools || {}) : [pool]
  const h = budget?.history || {}
  const hp = h.providers || {}
  const hist = []
  if (Array.isArray(h.t) && h.t.length) {
    hist.push([h.since ?? h.t[0], 0])
    h.t.forEach((t0, i) => {
      let v = 0
      for (const p of pools) v += hp[p]?.cumulative?.[i] || 0
      hist.push([Math.min(t0 + (h.bucket_s || 3600), h.until ?? Infinity), v])
    })
  }
  const base = hist.length ? hist[hist.length - 1][1] : 0
  const curves = pools.map((p) => (budget?.curve?.[p] || []).filter((pt) => Array.isArray(pt) && pt.length === 3))
  const times = [...new Set(curves.flatMap((c) => c.map((pt) => pt[0])))].sort((a, b) => a - b)
  const capOf = curves.map((c) => c.map((pt) => [pt[0], pt[1]]))
  const planOf = curves.map((c) => c.map((pt) => [pt[0], pt[2]]))
  const cap = times.map((t) => [t, base + capOf.reduce((s, c) => s + (c.length ? stepAt(c, t) : 0), 0)])
  const plan = times.map((t) => [t, base + planOf.reduce((s, c) => s + lineAt(c, t), 0)])
  const x0 = h.since ?? now - 7 * 86400
  const x1 = Math.max(times.length ? times[times.length - 1] : now + 86400, now + 3600)
  const marks = []
  for (const e of budget?.events || []) {
    if (pools.includes(e.provider) && e.ts >= x0 && e.ts <= x1 && MARK_LABEL[e.type]) {
      marks.push({ t: e.ts, type: e.type, label: `${poolName(e.provider)} ${MARK_LABEL[e.type]}${e.kind === 'five_hour' ? ' (5 h window)' : ''}` })
    }
  }
  for (let i = 1; i < cap.length; i++) {
    if (cap[i][1] > cap[i - 1][1] + 1e-6 && cap[i][0] > now) marks.push({ t: cap[i][0], type: 'reset', label: 'weekly refill (planned)' })
  }
  const running = burst && burst.until > now
  const span = running ? [burst.set_at ?? now, burst.until] : preview ? [now, now + preview.hours * 3600] : null
  if (span) {
    marks.push({ t: span[0], type: 'burst_start', label: MARK_LABEL.burst_start, preview: !running })
    marks.push({ t: span[1], type: 'burst_end', label: MARK_LABEL.burst_end, preview: !running })
  }
  const ymax = Math.max(1, ...hist.map((p) => p[1]), ...cap.map((p) => p[1]), ...plan.map((p) => p[1]))
  return { x0, x1, now, hist, cap, plan, marks, burst: span, base, ymax }
}

// Shown when the panel offers Budget (a budget publisher exists or existed lately; hidden on an older backend).
export const showPacing = (throttle) => {
  const state = pacingState(throttle)
  return !!state && !(state === 'unavailable' && throttle?.pacing?.budget_seen === false)
}