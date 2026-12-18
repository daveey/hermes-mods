// Throughput controller: queries, push subscriptions, controls and chip UI.
import { useState, useEffect, createElement as h, useRef } from 'react'
import { ContextMenuItem, ContextMenuCheckboxItem, ContextMenuSeparator, useQueryClient, useQuery, Popover, ContextMenu, ContextMenuTrigger, PopoverTrigger, ContextMenuContent, PopoverContent } from '@hermes/plugin-sdk'
import { DEFAULT_BURST, budgetOffered, burstText, limitChoice, pacingIsOff, pacingState } from './throttle-model.js'
import { chipNumbers, fmt, fmtSigned, fmtTok, loadView, saveView } from './series.js'
import { fleetRest } from './fleet.js'
import { BAR, POLL_MS, PUSH_TRUST_MS, REQUEST_TIMEOUT_MS, REWATCH_MS, SAFETY_MS, SHOW_EVENT, SNAPSHOT_EVENT, TB_CHIP, TOGGLE_EVENT } from './constants.js'
import { applySnapshot, pushCovers, sweeperQueryKey, validSeries, validSweeper, validValue, valueQueryKey } from './snapshots.js'
import { Spark } from './charts.js'
import { Panel } from './panel.js'
import { GrafanaLink } from './grafana.js'
import { burnTokenRates, freshSpend } from './burn-rate.js'
import { attritionWindowForRange, fetchHealthAttrition, hasAttritionMetrics, validAttrition } from './waste.js'
function useVisible() {
  const [visible, setVisible] = useState(() => globalThis.document?.visibilityState !== 'hidden')
  useEffect(() => {
    const f = () => setVisible(document.visibilityState !== 'hidden')
    document.addEventListener('visibilitychange', f)
    return () => document.removeEventListener('visibilitychange', f)
  }, [])
  return visible
}

// The chip's right-click menu: what limits spend (Budget, Limit… opens the panel, No limit) and a raise of the budget
// (2× or 3× for an hour, or End while one runs). The same actions as the panel; nothing to show until the limit loads.
export function ChipMenu({ throttle, failed = false, busy = false, error = null, onLimit, onBurst, onEndBurst, openPanel }) {
  if (!throttle) return h(ContextMenuItem, { disabled: true, 'data-menu': 'loading' }, failed ? 'Limit unavailable' : 'Loading the limit\u2026')
  const choice = limitChoice(throttle)
  const now = Date.now() / 1000
  const burst = throttle.burst?.active ? throttle.burst : null
  const canRaise = throttle.mode === 'auto' && !pacingIsOff(throttle) && !!onBurst
  const own = typeof throttle.user_cap_per_s === 'number' ? ` (${fmt(throttle.user_cap_per_s * 60)}/min)` : ''
  return [
    error ? h(ContextMenuItem, { key: 'err', disabled: true, 'data-menu': 'error', className: 'hermes-tp-warn' }, `\u26a0 ${error}`) : null,
    budgetOffered(throttle) ? h(ContextMenuCheckboxItem, { key: 'budget', disabled: busy, checked: choice === 'budget', 'data-menu': 'budget', onSelect: () => choice !== 'budget' && onLimit?.('budget', null) }, 'Budget') : null,
    h(ContextMenuCheckboxItem, { key: 'limit', checked: choice === 'limit', 'data-menu': 'limit', onSelect: openPanel }, `Limit${choice === 'limit' ? own : ''}…`),
    h(ContextMenuCheckboxItem, { key: 'no_limit', disabled: busy, checked: choice === 'no_limit', 'data-menu': 'no_limit', onSelect: () => choice !== 'no_limit' && onLimit?.('no_limit', null) }, 'No limit'),
    burst || canRaise ? h(ContextMenuSeparator, { key: 'sep' }) : null,
    burst ? h(ContextMenuItem, { key: 'end', 'data-menu': 'end-raise', onSelect: () => onEndBurst?.() }, `End raise (${burstText(burst, now)})`) : null,
    !burst && canRaise ? h(ContextMenuItem, { key: 'r2', 'data-menu': 'raise-2', onSelect: () => onBurst({ factor: 2, hours: 1 }) }, 'Raise 2× for 1 h') : null,
    !burst && canRaise ? h(ContextMenuItem, { key: 'r3', 'data-menu': 'raise-3', onSelect: () => onBurst({ factor: 3, hours: 1 }) }, 'Raise 3× for 1 h') : null
  ]
}

export function Throughput({ ctx, placement = 'bar' }) {
  const [open, setOpen] = useState(false)
  const triggerRef = useRef(null), panelRef = useRef(null)
  useEffect(() => {
    if (!open) return
    // Radix's document pointerdown bookkeeping can miss a bubbling event stopped by
    // the titlebar button (including portaled panel events). Capture the actual outside
    // click, without dismissing on focus/movement or treating the button's padding as outside.
    const outside = (e) => {
      const trigger = triggerRef.current?.closest('button') || triggerRef.current
      if (!trigger?.contains(e.target) && !panelRef.current?.contains(e.target)) setOpen(false)
    }
    document.addEventListener('click', outside, true)
    return () => document.removeEventListener('click', outside, true)
  }, [open])
  const [menuOpen, setMenuOpen] = useState(false)
  const [activeTab, setActiveTab] = useState('overview')
  const [view, setViewState] = useState(loadView)
  const [filter, setFilter] = useState({ solo: null, hidden: [] })
  const [modelFilter, setModelFilter] = useState({ solo: null, hidden: [] })
  const setView = (v) => { setViewState(v); saveView(v) }
  const visible = useVisible()
  const fetchRange = (range, by = 'gateway') => async () => {
    const body = await fleetRest(ctx, `/v1/series?range=${encodeURIComponent(range)}${by === 'model' ? '&by=model' : ''}`, { timeoutMs: REQUEST_TIMEOUT_MS })
    if (!validSeries(body, by)) throw Error('Invalid throughput response')
    return body
  }
  const client = useQueryClient()
  // Push: the gateway's feed id (from the watch answer) and when its last push arrived.
  const feed = useRef(null)
  // This window's views as the gateway names them; a push that leaves one out (the gateway keeps the 4 most recently
  // watched views, and another window or a hover prefetch may have pushed ours out) is not trusted, and we re-watch.
  const want = useRef([])
  want.current = [`${view.range}|gateway`, ...(view.by === 'model' ? [`${view.range}|model`] : [])]
  const rewatch = useRef(() => {})
  const [liveAt, setLiveAt] = useState(-Infinity)
  const [clock, setClock] = useState(() => Date.now())
  const live = clock - liveAt < PUSH_TRUST_MS
  const poll = (on) => (visible && on ? (live ? SAFETY_MS : POLL_MS) : false)
  useEffect(() => {
    const subscribe = typeof ctx?.onEvent === 'function' ? ctx.onEvent : null
    const off = subscribe ? subscribe(SNAPSHOT_EVENT, (ev) => {
      const p = ev?.payload
      if (!p?.feed || p.feed !== feed.current) return // another gateway's, or before our watch answered
      applySnapshot(client, p)
      if (!pushCovers(p, want.current)) { rewatch.current(); return }
      const t = Date.now()
      setLiveAt(t); setClock(t)
    }) : null
    return () => { if (typeof off === 'function') off() }
  }, [ctx, client])
  useEffect(() => { // re-evaluate liveness while shown (so polling resumes when pushes stop)
    if (!visible) return undefined
    setClock(Date.now()) // shown again: judge liveness now, not at the next tick
    const t = setInterval(() => setClock(Date.now()), 15000)
    return () => clearInterval(t)
  }, [visible])
  const advisory = open || menuOpen
  useEffect(() => { // register this window's views; renewed every SAFETY_MS while shown
    if (!visible || typeof ctx?.onEvent !== 'function') return undefined // no event stream: pushes cannot reach us
    let gone = false
    const watch = async () => {
      const series = [{ range: view.range, by: 'gateway' }, ...(view.by === 'model' ? [{ range: view.range, by: 'model' }] : [])]
      try {
        const body = await fleetRest(ctx, '/v1/watch', { method: 'POST', body: { series, advisory }, timeoutMs: REQUEST_TIMEOUT_MS })
        if (gone || typeof body?.feed !== 'string') return
        feed.current = body.feed
        applySnapshot(client, body)
      } catch { /* an older gateway without /v1/watch: the polls below carry on */ }
    }
    let lastAt = -Infinity
    rewatch.current = () => { // at most every REWATCH_MS: two windows with different views must not ping-pong
      if (Date.now() - lastAt < REWATCH_MS) return
      lastAt = Date.now(); void watch()
    }
    rewatch.current()
    const t = setInterval(() => { lastAt = Date.now(); void watch() }, SAFETY_MS)
    return () => { gone = true; clearInterval(t); rewatch.current = () => {} }
  }, [ctx, client, visible, view.range, view.by, advisory])
  // Hovering a range button fetches it ahead of the click, so switching is usually instant.
  const fetchValueRange = (range) => async () => {
    const body = await fleetRest(ctx, `/v1/value?range=${encodeURIComponent(range)}`, { timeoutMs: REQUEST_TIMEOUT_MS })
    if (!validValue(body)) throw Error('Invalid value response')
    return body
  }
  const fetchSweeperRange = (range) => async () => {
    const body = await fleetRest(ctx, `/v1/sweeper?range=${encodeURIComponent(range)}`, { timeoutMs: REQUEST_TIMEOUT_MS })
    if (!validSweeper(body)) throw Error('Invalid sweeper response')
    return body
  }
  const query = useQuery({
    queryKey: ['throughput', 'series', view.range],
    queryFn: fetchRange(view.range),
    refetchInterval: poll(true),
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: 10000,
    placeholderData: (prev) => prev
  })
  const spendQuery = useQuery({
    queryKey: ['throughput', 'spend'],
    queryFn: async () => {
      const body = await fleetRest(ctx, '/v1/spend', { timeoutMs: REQUEST_TIMEOUT_MS })
      if (body?.source !== 'cp_run_usage' || !Array.isArray(body.lanes) || !body.total) throw Error('Invalid spend response')
      return body
    },
    refetchInterval: visible ? POLL_MS : false, refetchIntervalInBackground: false,
    refetchOnWindowFocus: false, retry: false, staleTime: 10000
  })
  const spendPayload = spendQuery.isError ? null : freshSpend(spendQuery.data, clock)
  const tokenQuery = useQuery({
    queryKey: ['throughput', 'burn-tokens'],
    queryFn: () => fleetRest(ctx, '/v1/burn-tokens', { timeoutMs: REQUEST_TIMEOUT_MS }),
    refetchInterval: visible ? POLL_MS : false, refetchIntervalInBackground: false,
    refetchOnWindowFocus: false, retry: false, staleTime: 10000
  })
  const burnTokens = burnTokenRates(tokenQuery.isError ? null : freshSpend(tokenQuery.data, clock))
  const attritionWin = attritionWindowForRange(view.range)
  const attritionQuery = useQuery({
    queryKey: ['throughput', 'attrition', attritionWin],
    queryFn: () => fetchHealthAttrition(ctx, attritionWin),
    refetchInterval: visible ? POLL_MS : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: 10000
  })
  const attritionPayload = !attritionQuery.isError && validAttrition(attritionQuery.data) && attritionQuery.data.window === attritionWin
    ? attritionQuery.data
    : null
  const hasValueApi = !!query.data?.value_summary
  const hasSweeperApi = !!query.data?.sweeper_api
  const prefetch = (range) => {
    if (range !== view.range) {
      if (hasValueApi) client.prefetchQuery({ queryKey: valueQueryKey(range), queryFn: fetchValueRange(range), staleTime: 10000 }).catch(() => {})
      if (hasSweeperApi) client.prefetchQuery({ queryKey: sweeperQueryKey(range), queryFn: fetchSweeperRange(range), staleTime: 10000 }).catch(() => {})
      client.prefetchQuery({ queryKey: ['throughput', 'series', range], queryFn: fetchRange(range), staleTime: 10000 }).catch(() => {})
      if (view.by === 'model') client.prefetchQuery({ queryKey: ['throughput', 'series', range, 'model'], queryFn: fetchRange(range, 'model'), staleTime: 10000 }).catch(() => {})
    }
  }
  const valueQuery = useQuery({
    queryKey: valueQueryKey(view.range),
    queryFn: fetchValueRange(view.range),
    enabled: open && hasValueApi,
    refetchInterval: poll(open && hasValueApi),
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: 10000,
    placeholderData: (prev) => prev
  })
  const needSinks = open && activeTab === 'breakdowns' && hasValueApi
  const sinkQuery = useQuery({
    queryKey: valueQueryKey('24h'),
    queryFn: fetchValueRange('24h'),
    enabled: needSinks,
    refetchInterval: poll(needSinks),
    refetchIntervalInBackground: false, refetchOnWindowFocus: false, retry: false, staleTime: 10000
  })
  const sinkPayload = !sinkQuery.isError && sinkQuery.data?.range === '24h' ? sinkQuery.data : null
  const sinkStatus = sinkQuery.error ? 'Token sinks (24h) unavailable: request failed' : !sinkPayload ? 'Loading token sinks (24h)…' : null
  const sweeperQuery = useQuery({
    queryKey: sweeperQueryKey(view.range),
    queryFn: fetchSweeperRange(view.range),
    enabled: open && hasSweeperApi,
    refetchInterval: poll(open && hasSweeperApi),
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: 10000,
    placeholderData: (prev) => prev
  })
  const onCalibrationCandidates = () => fleetRest(ctx, '/v1/value/calibration-candidates?limit=12', { timeoutMs: REQUEST_TIMEOUT_MS })
  const [overrideBusy, setOverrideBusy] = useState(false)
  const [overrideError, setOverrideError] = useState(null)
  const onOverride = async (body) => {
    setOverrideBusy(true)
    setOverrideError(null)
    try {
      await fleetRest(ctx, '/v1/value/override', { method: 'POST', body, timeoutMs: REQUEST_TIMEOUT_MS })
      client.invalidateQueries({ queryKey: ['throughput', 'value'] })
      client.invalidateQueries({ queryKey: ['throughput', 'series'] })
      return true
    } catch (e) {
      setOverrideError(String(e?.message || e).slice(0, 200))
      return false
    } finally {
      setOverrideBusy(false)
    }
  }
  const needModels = view.by === 'model' || (open && activeTab === 'breakdowns')
  const modelQuery = useQuery({
    queryKey: ['throughput', 'series', view.range, 'model'],
    queryFn: fetchRange(view.range, 'model'),
    enabled: needModels,
    refetchInterval: poll(needModels),
    refetchIntervalInBackground: false, refetchOnWindowFocus: false, retry: false, staleTime: 10000,
    placeholderData: (prev) => prev
  })
  const throttleQuery = useQuery({
    queryKey: ['throughput', 'throttle'],
    queryFn: async () => {
      const body = await fleetRest(ctx, '/v1/throttle', { timeoutMs: REQUEST_TIMEOUT_MS })
      if (!body || typeof body.percent !== 'number') throw Error('Invalid throttle response')
      return body
    },
    enabled: open || menuOpen, refetchInterval: poll(open || menuOpen),
    refetchIntervalInBackground: false, refetchOnWindowFocus: false, retry: false, staleTime: 5000
  })
  const [throttleError, setThrottleError] = useState(null)
  // Budget / Limit / No limit onto the backend: a limit is PUT /v1/throttle {cap_per_min}; Budget clears an own cap
  // and switches budget pacing on; No limit clears it and switches pacing off (PUT /v1/throttle/pacing).
  const putThrottle = async (path, body) => {
    const b = await fleetRest(ctx, path, { method: 'PUT', body, timeoutMs: REQUEST_TIMEOUT_MS })
    if (!b || typeof b.percent !== 'number') throw Error('Invalid throttle response')
    client.setQueryData(['throughput', 'throttle'], b)
    return b
  }
  const [limitBusy, setLimitBusy] = useState(false)
  const busyRef = useRef(false)
  const onLimit = async (choice, capPerMin) => {
    if (busyRef.current) return // one change at a time: a second click waits for the first to land
    busyRef.current = true
    setLimitBusy(true)
    let done = []
    try {
      // Decide from the limit as it is now, not from a cached copy (the menu may open on an old one).
      let t = (await throttleQuery.refetch()).data || throttleQuery.data
      if (!t) throw Error('limit unavailable')
      const own = typeof t.user_cap_per_s === 'number' || (t.mode === 'manual' && typeof t.cap_per_s === 'number') || (t.percent ?? 0) >= 100
      const state = pacingState(t)
      const budgetHere = budgetOffered(t) || state === 'on' || state === 'pending'
      if (choice === 'limit') { t = await putThrottle('/v1/throttle', { cap_per_min: capPerMin }); done.push('limit set') }
      else {
        if (own) { t = await putThrottle('/v1/throttle', { cap_per_min: null }); done.push('your cap cleared') }
        const off = pacingIsOff(t)
        // Pacing is only switched where a budget exists: on a fleet without a publisher an Off would fake one.
        if (choice === 'budget' && off) t = await putThrottle('/v1/throttle/pacing', { on: true })
        if (choice === 'no_limit' && !off && budgetHere) t = await putThrottle('/v1/throttle/pacing', { on: false })
      }
      client.invalidateQueries({ queryKey: ['throughput', 'budget'] })
      setThrottleError(null)
    } catch (e) {
      const msg = String(e?.message || e).slice(0, 200)
      setThrottleError(done.length ? `partly saved (${done.join(', ')}); the rest failed: ${msg}` : msg)
    } finally {
      busyRef.current = false
      setLimitBusy(false)
    }
  }
  const [burstPick, setBurstPick] = useState(DEFAULT_BURST)
  const [burstError, setBurstError] = useState(null)
  const auto = throttleQuery.data?.mode === 'auto'
  // The charts (history, curve, events) and the cost of the picked burst are two requests: changing the pick asks
  // only `projection_only`, which reads no series on the server.
  const budgetQuery = useQuery({
    queryKey: ['throughput', 'budget'],
    queryFn: async () => {
      const body = await fleetRest(ctx, '/v1/budget', { timeoutMs: REQUEST_TIMEOUT_MS })
      if (!body || typeof body.pools !== 'object' || !body.history) throw Error('Invalid budget response')
      return body
    },
    enabled: open && !!throttleQuery.data, refetchInterval: visible && open ? POLL_MS : false,
    refetchIntervalInBackground: false, refetchOnWindowFocus: false, retry: false, staleTime: 10000
  })
  const projectionQuery = useQuery({
    queryKey: ['throughput', 'budget', 'projection', burstPick.factor, burstPick.hours],
    queryFn: async () => {
      const q = `?factor=${encodeURIComponent(burstPick.factor)}&hours=${encodeURIComponent(burstPick.hours)}&projection_only=1`
      const body = await fleetRest(ctx, `/v1/budget${q}`, { timeoutMs: REQUEST_TIMEOUT_MS })
      if (!body || !body.projection) throw Error('Invalid projection response')
      return body
    },
    enabled: open && auto && !!budgetQuery.data, refetchInterval: visible && open && auto ? POLL_MS : false,
    refetchIntervalInBackground: false, refetchOnWindowFocus: false, retry: false, staleTime: 10000,
    placeholderData: (prev) => prev
  })
  const budget = budgetQuery.data ? { ...budgetQuery.data, projection: projectionQuery.data?.projection ?? null } : null
  const changeBurst = async (opts) => {
    try {
      const body = await fleetRest(ctx, '/v1/throttle/burst', { ...opts, timeoutMs: REQUEST_TIMEOUT_MS })
      if (!body || typeof body.percent !== 'number') throw Error('Invalid throttle response')
      client.setQueryData(['throughput', 'throttle'], body)
      client.invalidateQueries({ queryKey: ['throughput', 'budget'] })
      setBurstError(null)
    } catch (e) { setBurstError(String(e?.message || e).slice(0, 200)) }
  }
  const onBurst = (pick) => changeBurst({ method: 'PUT', body: { factor: pick.factor, hours: pick.hours } })
  const onEndBurst = () => changeBurst({ method: 'DELETE' })
  const lastModel = useRef(null)
  if (modelQuery.data) lastModel.current = modelQuery.data
  const modelPayload = modelQuery.data && !modelQuery.isPlaceholderData && modelQuery.data.range === view.range ? modelQuery.data : null
  const modelStatus = modelQuery.error
    ? `Models ${view.range} unavailable: ${String(modelQuery.error.message || modelQuery.error).slice(0, 200)}`
    : `Loading models ${view.range}…`
  useEffect(() => {
    const show = () => setOpen(true)
    const toggle = () => setOpen((value) => !value)
    window.addEventListener(SHOW_EVENT, show)
    window.addEventListener(TOGGLE_EVENT, toggle)
    return () => { window.removeEventListener(SHOW_EVENT, show); window.removeEventListener(TOGGLE_EVENT, toggle) }
  }, [])
  // The chip and the legend keep the last good payload (any range) through a range switch or a failed poll;
  // the charts draw only the selected range's own data.
  const last = useRef(null)
  if (query.data) last.current = query.data
  const frame = last.current
  const payload = query.data && !query.isPlaceholderData && query.data.range === view.range ? query.data : null
  const status = payload ? null : query.error
    ? `${view.range} unavailable: ${String(query.error.message || query.error).slice(0, 200)}`
    : `Loading ${view.range}\u2026`
  const valuePayload = valueQuery.data && !valueQuery.isPlaceholderData && valueQuery.data.range === view.range ? valueQuery.data : null
  const sweeperPayload = sweeperQuery.data && !sweeperQuery.isPlaceholderData && sweeperQuery.data.range === view.range ? sweeperQuery.data : null
  const n = frame ? chipNumbers(frame, view) : null
  const tokText = n ? fmtTok(n) : null
  const tokNote = n?.tokUnknown?.length ? ` (tokens not reported by ${n.tokUnknown.join(', ')})` : ''
  const cardNoun = n?.hasProductSplit ? 'prod cards' : 'cards'
  const valMtokPart = n && n.valPerMtok != null ? ` (${fmtSigned(n.valPerMtok)}/Mtok)` : ''
  const ceremonyPct = n?.ceremonyRatioPct ?? n?.overheadRatioPct ?? null
  const ceremonyLabel = n?.ceremonyRatioPct != null ? 'ceremony' : 'meta'
  const metaPart = ceremonyPct != null ? ` \u00b7 ${ceremonyLabel} ${Math.round(ceremonyPct)}%` : ''
  const label = n
    ? (n.val != null
        ? `${tokText} tok/${view.unit}${tokNote} \u00b7 ${fmt(n.cards)} ${cardNoun}/${view.unit} \u00b7 ${fmtSigned(n.val)} val/${view.unit}${valMtokPart}${metaPart}`
        : `${tokText} tok/${view.unit}${tokNote} \u00b7 ${fmt(n.cards)} ${cardNoun}/${view.unit}${n.valPerMtok != null ? ` \u00b7 ${fmtSigned(n.valPerMtok)} val/Mtok` : ''}${metaPart}`)
    : 'Throughput \u2026'
  const legacyChipTitle = n?.hasProductSplit
    ? `Net product value/Mtok, product cards done (Hermes/meta overhead excluded), and meta overhead ratio per ${{ s: 'second', m: 'minute', h: 'hour' }[view.unit]} (rate now)` +
      (n.overheadRatioPct != null ? ` \u00b7 meta overhead: ${Math.round(n.overheadRatioPct)}% (${n.overheadCardsTotal ?? 0} ov / ${n.productCardsTotal ?? 0} prod)` : '') +
      ' \u00b7 right-click: limit and raise'
    : 'Throughput: tokens, cards done and value per ' + { s: 'second', m: 'minute', h: 'hour' }[view.unit] + ' (rate now) \u00b7 right-click: limit and raise'
  const chipTitle = (n?.ceremonyRatioPct != null
    ? `Net value/Mtok · product / platform / ceremony: ${n.productCardsTotal ?? '\u2013'} / ${n.platformCardsTotal ?? '\u2013'} / ${n.ceremonyCardsTotal ?? '\u2013'} cards · ceremony ${Math.round(n.ceremonyRatioPct)}% · right-click: limit and raise`
    : legacyChipTitle) +
    ` · classified run share ${n?.wasteTokenSharePct == null ? '\u2013' : `${Math.round(n.wasteTokenSharePct)}%`} (CP whole runs intersecting 1h; includes support roles, not avoidable waste)` +
    (hasAttritionMetrics(attritionPayload) ? ` · direct waste ${attritionPayload.direct_waste_pct.toFixed(1)}% (${attritionPayload.window})` : '')
  // In the titlebar the chip sits inside the titlebar tool's own <button>: render a span trigger, not a nested button.
  const inTitlebar = placement === 'titlebar'
  const chip = h(inTitlebar ? 'span' : 'button', { ref: triggerRef, ...(inTitlebar ? {} : { type: 'button' }), className: inTitlebar ? TB_CHIP : BAR, 'data-slot': 'throughput-chip', 'aria-label': `Show throughput: ${label}`, title: chipTitle },
    h('span', { 'data-chip-usd': '' }, spendPayload?.total?.coverage === 'complete' && Number.isFinite(spendPayload.total.usd_per_hour) && spendPayload.total.usd_per_hour >= 0 ? `$${spendPayload.total.usd_per_hour.toFixed(2)}/hr · ` : null),
    n ? h(Spark, { values: n.spark, kind: 'tokens' }) : null,
    n ? h('span', { className: `hermes-tp-chiptext${n.tokUnknown?.length ? ' is-partial' : ''}`, 'data-tok-unknown': n.tokUnknown?.length ? n.tokUnknown.join(' ') : undefined, title: tokNote ? `Token rate${tokNote}` : undefined }, `${tokText} tok/${view.unit}`) : null,
    n ? h('span', { className: 'hermes-tp-chipsep', 'aria-hidden': true }, ' \u00b7 ') : null,
    n ? h(Spark, { values: n.cardsSpark, kind: 'cards', className: 'hermes-tp-spark-cards' }) : null,
    n ? h('span', { className: 'hermes-tp-chiptext', 'data-chip-cards': '' }, `${fmt(n.cards)} ${cardNoun}/${view.unit}`) : h('span', { className: 'hermes-tp-chiptext' }, label),
    n && n.val != null ? h('span', { className: 'hermes-tp-chipsep', 'aria-hidden': true }, ' \u00b7 ') : null,
    n && n.val != null && n.valSpark ? h(Spark, { values: n.valSpark, kind: 'value', className: n.val < 0 ? 'hermes-tp-spark-val is-neg' : 'hermes-tp-spark-val' }) : null,
    n && n.val != null ? h('span', { className: 'hermes-tp-chiptext' }, `${fmtSigned(n.val)} val/${view.unit}`) : null,
    n && n.valPerMtok != null ? h('span', {
      className: `hermes-tp-chip-valmtok ${n.valPerMtok > 0 ? 'is-pos' : n.valPerMtok < 0 ? 'is-neg' : ''}`.trim(),
      'data-chip-val-mtok': ''
    }, n.val != null ? ` (${fmtSigned(n.valPerMtok)}/Mtok)` : ` \u00b7 ${fmtSigned(n.valPerMtok)} val/Mtok`) : null,
    n && ceremonyPct != null ? h('span', {
      className: `hermes-tp-chip-meta${ceremonyPct >= 75 ? ' is-warn' : ''}`,
      'data-chip-overhead': ''
    }, ` \u00b7 ${ceremonyLabel} ${Math.round(ceremonyPct)}%`) : null)
  // Portaled panel/menu events bubble through the titlebar button's React tree, not its DOM tree: stop them so
  // moving or acting inside the panel/menu never triggers the outer titlebar Tooltip or button handlers.
  const stop = (e) => e.stopPropagation()
  // Moving straight from the titlebar button into a portaled child stays inside the button's React tree, so React
  // skips TooltipTrigger's onPointerLeave; dismiss the trigger tooltip explicitly on portal entry.
  const leaveTriggerTip = inTitlebar ? (e) => {
    const btn = triggerRef.current?.closest('button')
    if (!btn || btn === triggerRef.current) return
    const fromBtn = e.relatedTarget instanceof Node && btn.contains(e.relatedTarget)
    const tipState = btn.getAttribute('data-state')
    if ((fromBtn || (tipState && tipState !== 'closed')) && typeof PointerEvent === 'function') {
      btn.dispatchEvent(new PointerEvent('pointerout', { bubbles: true, relatedTarget: document.body }))
    }
  } : undefined
  return h(Popover, { open, onOpenChange: setOpen },
    h(ContextMenu, { onOpenChange: setMenuOpen },
      h(ContextMenuTrigger, { asChild: true }, h(PopoverTrigger, { asChild: true }, chip)),
      h(ContextMenuContent, {
        className: 'hermes-tp-menu', 'data-slot': 'throughput-menu',
        onFocus: stop, onClick: stop, onPointerDown: stop, onPointerMove: stop, onPointerUp: stop,
        onPointerEnter: leaveTriggerTip
      },
        h(ChipMenu, { throttle: throttleQuery.data || null, failed: throttleQuery.isError && !throttleQuery.data, busy: limitBusy, error: throttleError || burstError, onLimit, onBurst, onEndBurst, openPanel: () => { setActiveTab('controls'); setOpen(true) } }))),
    h(PopoverContent, {
      ref: panelRef,
      'data-selectable-text': 'true',
      // Keep focus on the titlebar trigger; portal autofocus otherwise bubbles into its Tooltip.
      onOpenAutoFocus: (e) => e.preventDefault(),
      side: inTitlebar ? 'bottom' : 'top', align: 'end', sticky: 'always', 'aria-label': 'Throughput', className: 'hermes-tp-popover',
      onFocus: stop,
      onClick: stop,
      onPointerDown: stop,
      onPointerMove: stop,
      onPointerUp: stop,
      onPointerEnter: leaveTriggerTip,
      onKeyDown: (e) => { if (e.key !== 'Escape') e.stopPropagation() },
      // Close on an outside click (or Escape, or the chip), never because focus or the pointer moved away.
      onFocusOutside: (e) => e.preventDefault(),
      style: { width: 'min(740px, calc(100vw - 24px))', maxHeight: '84vh', overflowY: 'auto', userSelect: 'text', WebkitUserSelect: 'text' }
    }, frame
      ? h(Panel, { spend: spendPayload, burnTokens, attrition: attritionPayload, payload, frame, status, modelPayload, modelFrame: lastModel.current, modelStatus, modelFilter, setModelFilter, onHoverRange: prefetch, view, setView, filter, setFilter, throttle: throttleQuery.data || null, onLimit, limitBusy, throttleError, budget, burstPick, setBurstPick, onBurst, onEndBurst, burstError, valuePayload, sinkPayload, sinkStatus, sweeperPayload, onOverride, onCalibrationCandidates, overrideBusy, overrideError, activeTab, setActiveTab, grafanaLink: h(GrafanaLink) })
      : [h(GrafanaLink, { key: 'grafana' }), h('div', { key: 'note', className: 'hermes-tp-note' }, query.error ? `Unavailable: ${String(query.error.message || query.error).slice(0, 200)}` : 'Loading\u2026')]))
}