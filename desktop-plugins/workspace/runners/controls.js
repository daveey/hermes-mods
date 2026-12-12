// Split from runners/view.js: controls
import { createElement as h, useEffect, useMemo, useRef, useState } from 'react'
import { Popover, PopoverContent, PopoverTrigger, StatusDot, host, useQuery, useQueryClient } from '@hermes/plugin-sdk'
import { BAR, FLEET_EVENT, GatewayHead, POLL_CLOSED_MS, POLL_OPEN_MS, PUSH_TRUST_MS, SAFETY_MS, SNAPSHOT_EVENT, SNAPSHOT_STALE_MS, THROTTLE_PATH, ThrottleBar, ago, bridge, busySlots, canonicalMachine, createRepairClient, gatewaySnapshotNow, isHub, isLaunching, limitRow, problematicWorkerCount, slotLimit, summarize, text, transportFor, workerTroubleSeries, workerTroubleSummary } from './core.js'
import { RUNNERS_VERSION, SCALER_COMMIT_MS, SCALER_MAX_WORKERS, createScalerClient } from './scaler-client.js'
import { CapsControls, createCapsClient, useCaps } from './caps.js'
import { SectionNote, StoppedNote, Timeline } from './ci.js'
import { GatewayRow } from './gateway-row.js'
import { GrafanaLink } from './grafana.js'

export function ScalerControls({ client }) {
  const [source, setSource] = useState(null)
  const [draft, setDraft] = useState(null)
  const [error, setError] = useState(null)
  const [saving, setSaving] = useState(false)
  const current = useRef(null), pending = useRef(null), busy = useRef(false)
  const timer = useRef(null), revision = useRef(0), generation = useRef(0)
  useEffect(() => {
    generation.current++
    busy.current = false; pending.current = null; current.current = null
    setSaving(false); setDraft(null); setSource(null); setError(null)
    let disposed = false, readSequence = 0, acceptedRead = 0
    const acceptRead = (rev, read) => {
      if (disposed || rev !== revision.current || read <= acceptedRead) return false
      acceptedRead = read
      return true
    }
    const load = async () => {
      if (busy.current || pending.current || document.visibilityState === 'hidden') return
      const rev = revision.current, read = ++readSequence
      try {
        const next = await client.read()
        if (acceptRead(rev, read)) { current.current = next; setSource(next); setError(null) }
      } catch (e) {
        if (acceptRead(rev, read)) { setError(text(e?.message || e)); current.current = null; setSource(null) }
      }
    }
    load()
    const poll = setInterval(load, POLL_OPEN_MS)
    return () => { disposed = true; generation.current++; clearInterval(poll); clearTimeout(timer.current) }
  }, [client])
  const change = (key, value) => {
    if (busy.current || !current.current) return
    clearTimeout(timer.current)
    revision.current++
    const next = { ...(pending.current || current.current.limits), [key]: Number(value) }
    if (key === 'min') next.max = Math.max(next.min, next.max)
    else next.min = Math.min(next.min, next.max)
    pending.current = { min: next.min, max: next.max }
    setDraft(pending.current)
  }
  const commit = () => {
    clearTimeout(timer.current)
    if (busy.current || !pending.current || !current.current) return
    const epoch = generation.current
    const isCurrent = () => epoch === generation.current
    timer.current = setTimeout(async () => {
      const next = pending.current, owner = current.current
      if (!next || !owner || !isCurrent()) return
      if (next.min === owner.limits.min && next.max === owner.limits.max) {
        pending.current = null; setDraft(null); return
      }
      busy.current = true; setSaving(true); setError(null)
      revision.current++
      try {
        const readback = await client.write(owner, next)
        if (isCurrent()) { current.current = readback; setSource(readback) }
      } catch (e) {
        if (isCurrent()) {
          current.current = null; setSource(null)
          setError(`Limits not confirmed: ${text(e?.message || e)}. Refresh before retrying.`)
        }
      } finally {
        if (isCurrent()) {
          busy.current = false; pending.current = null
          setSaving(false); setDraft(null)
        }
      }
    }, SCALER_COMMIT_MS)
  }
  if (!source && !error) return null // older/non-scaler gateways: unsupported, not a broken slider
  const limits = draft || source?.limits
  return h('div', { className: 'hermes-fleet-scaler', 'data-slot': 'runners-scaler' },
    limits ? ['min', 'max'].map((key) => h('label', { key },
      `${key === 'min' ? 'Min' : 'Max'} workers `,
      h('input', { type: 'range', min: 0, max: SCALER_MAX_WORKERS, step: 1, value: limits[key],
        'aria-label': `${key === 'min' ? 'Min' : 'Max'} workers`, disabled: saving,
        onChange: (e) => change(key, e.target.value), onPointerUp: commit, onKeyUp: commit, onBlur: commit }),
      h('output', null, String(limits[key])))) : null,
    source ? h('span', { role: 'status' }, `ACTIVE ${source.limits.active}${saving ? ' · Saving…' : ''}`) : null,
    error ? h('span', { role: 'alert', 'data-state': 'degraded', className: 'hermes-fleet-warning', title: 'Worker limits degraded: response did not match the expected schema' }, `Limits degraded: ${error}`) : null)
}

export function Panel({ view, now, repairClient, throttle = null, onThrottle, throttleError, scalerClient, capsClient, refreshing = false, onRefresh = null }) {
  const caps = useCaps(capsClient)
  const snapshotNow = gatewaySnapshotNow(view, now)
  const s = summarize(view, throttle, now)
  const stopped = view.gateways.machines.filter((m) => m.state === 'stopped')
  const updatedAt = typeof view.gateways?.at === 'number' && Number.isFinite(view.gateways.at) ? view.gateways.at : view.at
  const snapshotAgeMs = typeof updatedAt === 'number' && Number.isFinite(updatedAt) ? Math.max(0, now - updatedAt) : 0
  const producerAgeMs = view.gateways.snapshot_at ? now - Date.parse(view.gateways.snapshot_at) : 0
  const snapshotStale = view.gateways.state === 'stale' || snapshotAgeMs > SNAPSHOT_STALE_MS || producerAgeMs > 30000
  const staleAgeText = ago(Math.max(snapshotAgeMs, Number.isFinite(producerAgeMs) ? producerAgeMs : 0)).replace(/ ago$/, '')
  return h('div', { className: 'hermes-fleet', 'data-runners-version': RUNNERS_VERSION, 'data-selectable-text': 'true', style: { userSelect: 'text', WebkitUserSelect: 'text' } },
    h('div', { className: 'hermes-fleet-head' },
      h('span', null, 'Gateway workers',
        refreshing ? h('span', { className: 'hermes-fleet-refreshing', 'data-slot': 'runners-refreshing' }, ' · Refreshing…') : null),
      h('span', null, `${s.gBusy} / ${s.gSlots} slots busy`,
        s.gWaiting != null ? h('span', { title: 'Unleased ready cards assigned to gateway-dispatched profiles, counted once across board replicas. Excludes non-dispatched assignees; some cards cannot run on every machine.' }, ` · ${s.gWaiting} waiting`) : null)),
    snapshotStale
      ? h('div', { className: 'hermes-fleet-stale-banner', role: 'status', 'data-slot': 'runners-stale-banner' },
          h('span', null, `Cached snapshot (${staleAgeText === 'just now' ? 'stale' : `${staleAgeText} old`})${view.gateways.reason ? ` · ${text(view.gateways.reason)}` : ' · not live'}`),
          onRefresh ? h('button', {
            type: 'button',
            className: 'hermes-fleet-retry',
            disabled: refreshing,
            onClick: onRefresh
          }, refreshing ? 'Refreshing…' : 'Retry') : null)
      : h(SectionNote, { section: view.gateways }),
    h('div', { className: 'hermes-fleet-unmatched', 'data-slot': 'runners-unmatched' },
      ...Object.entries(view.gateways.unmatched_ready_by_reason || {}).filter(([, n]) => Number.isInteger(n) && n > 0)
        .map(([reason, n]) => h('span', { key: reason, 'data-reason': reason, className: 'hermes-fleet-trouble',
          title: 'Canonical scheduler observation; not launch authorization' }, `${text(reason)}: ${n}`))),
    h(ThrottleBar, { throttle, onThrottle, error: throttleError }),
    h('div', { className: 'hermes-fleet-scaler-group' },
      scalerClient ? h(ScalerControls, { client: scalerClient }) : null,
      h(CapsControls, { caps })),
    h('div', { className: `hermes-fleet-gw${snapshotStale ? ' is-snapshot-stale' : ''}` },
      h(GatewayHead),
      ...view.gateways.machines.filter((m) => m.state !== 'stopped').map((m) => h(GatewayRow, { key: m.name, m, now, snapshotNow, limit: limitRow(throttle, m.name), caps }))),
    h(Timeline, { events: view.gateways.events, now }),
    h(StoppedNote, { machines: stopped, now, hiddenProbes: view.gateways.hidden_probes, hiddenStopped: view.gateways.hidden_stopped }),
    h('div', { className: 'hermes-fleet-foot' }, `Updated ${ago(now - updatedAt)} · every ${POLL_OPEN_MS / 1000}s`)
  )
}
export function useVisible() {
  const [visible, setVisible] = useState(() => document.visibilityState !== 'hidden')
  useEffect(() => {
    const on = () => setVisible(document.visibilityState !== 'hidden')
    document.addEventListener('visibilitychange', on)
    return () => document.removeEventListener('visibilitychange', on)
  }, [])
  return visible
}
export function useNow(active) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    if (!active) return
    setNow(Date.now())
    const t = setInterval(() => setNow(Date.now()), 5000)
    return () => clearInterval(t)
  }, [active])
  return now
}

// Track = capacity, fill = scheduled. Green while there is room, red once every slot is taken.
export function meterTone(m) {
  if (!m.slots) return 'none'
  return m.busy >= Math.min(m.slots, m.usable ?? m.slots) ? 'full' : 'ok'
}

// Pure status-chip model; the panel keeps its existing slot rendering.
export function pipGroups(view, throttle = null, now = Date.now()) {
  const totals = summarize(view, throttle, now)
  const troubleNow = gatewaySnapshotNow(view, now)
  const typical = Number.isFinite(view.gateways.launch_ready_s) && view.gateways.launch_ready_s > 0
    ? view.gateways.launch_ready_s : 34 * 60
  return (view.gateways.machines || [])
    .filter((m) => m.state !== 'stopped' && Number.isInteger(m.slots) && m.slots > 0)
    .sort((a, b) => Number(isHub(b)) - Number(isHub(a)) || a.name.localeCompare(b.name))
    .map((m) => {
      const hub = isHub(m), busy = busySlots(m), launching = isLaunching(m)
      const limit = slotLimit(m, limitRow(throttle, m.name))
      const throttled = limit?.throttled || 0
      const launchEvent = (view.gateways.events || []).filter((e) => e.worker === m.name && e.kind === 'launched').sort((a, b) => b.at - a.at)[0]
      const age = Math.max(0, now / 1000 - (m.launched_at ?? launchEvent?.at ?? now / 1000))
      const lit = Math.round(Math.min(1, age / typical) * m.slots)
      const full = meterTone(hub ? totals.hub : totals.workers) === 'full'
      const trouble = workerTroubleSummary(m, troubleNow)
      const pips = Array.from({ length: m.slots }, (_, i) => {
        if (launching) return i < lit ? 'booted' : 'boot'
        if (i < busy) return m.state === 'draining' ? 'drain' : m.state === 'lost' || full ? 'lost' : 'busy'
        if (m.state === 'draining') return 'gone'
        if (canonicalMachine(m)) return i < busy + m.free_schedulable_slots ? 'free' : 'thr'
        return i >= m.slots - throttled ? 'thr' : 'free'
      })
      const baseTitle = launching
        ? `${m.name}: launching, ${Math.floor(age / 60)} min in (ready in ~${Math.max(0, Math.round((typical - age) / 60))})`
        : m.state === 'draining' ? `${m.name}: draining, ${busy} card${busy === 1 ? '' : 's'} finishing`
          : m.state === 'lost' ? `${m.name}: lost, holding ${busy} cards`
            : `${m.name}: ${busy}/${m.slots} busy${throttled ? `, ${throttled} throttled` : ''}`
      const title = trouble ? `${baseTitle} · ${trouble.badge} (${trouble.tooltip})` : baseTitle
      return {
        name: m.name, hub, state: launching ? 'launching' : m.state, lost: m.state === 'lost',
        trouble: trouble?.severity || null, troubleText: trouble?.tooltip || null,
        pips, title
      }
    })
}

export function WorkerTroubleSparkline({ series, count, tone }) {
  const raw = Array.isArray(series) && series.length ? series.slice(-12) : []
  const items = raw.map((p) => ({
    at: p?.at || 0,
    count: typeof p?.count === 'number' && Number.isFinite(p.count) ? Math.max(0, p.count) : 0
  }))
  while (items.length < 12) items.unshift({ at: 0, count: 0 })
  const safeCount = typeof count === 'number' && Number.isFinite(count) ? Math.max(0, Math.round(count)) : 0
  const width = 46, height = 14, barW = 2.5, gap = 1.3, zeroH = 1.5, minProblemH = 4, maxH = 13
  const maxVal = Math.max(2, ...items.map((p) => p.count))
  const barTone = tone === 'warn' ? 'warn' : 'bad'
  const chipTone = safeCount > 0 ? barTone : (tone === 'warn' ? 'warn' : 'ok')
  return h('span', { className: 'hermes-workers-chip', 'data-workers-tone': chipTone },
    h('span', { className: 'hermes-workers-chip-label' }, 'workers'),
    h('svg', {
      className: 'hermes-workers-spark',
      'data-spark': 'workers-trouble',
      width, height, viewBox: `0 0 ${width} ${height}`,
      'aria-hidden': true
    }, ...items.map((p, i) => {
      const c = p.count
      const hPx = c === 0 ? zeroH : Math.min(maxH, minProblemH + ((c - 1) / Math.max(1, maxVal - 1)) * (maxH - minProblemH))
      const x = +(i * (barW + gap)).toFixed(2)
      const y = +(height - hPx).toFixed(2)
      return h('rect', {
        key: i,
        x, y, width: barW, height: +hPx.toFixed(2), rx: 0.75,
        'data-spark-bar': i,
        'data-count': c,
        className: c > 0 ? `hermes-workers-spark-bar is-${barTone}` : 'hermes-workers-spark-bar is-zero'
      })
    })),
    h('span', {
      className: `hermes-workers-chip-count${chipTone === 'ok' ? ' is-zero' : ` is-${chipTone}`}`,
      'data-workers-trouble-count': safeCount
    }, String(safeCount))
  )
}

export function PipChip({ groups }) {
  return h('span', { className: 'hermes-fleet-chipgroups', 'aria-hidden': true },
    ...[true, false].map((hub) => h('span', { key: String(hub), className: 'hermes-fleet-chippool' },
      ...groups.filter((g) => g.hub === hub).map((g) => h('span', {
        key: g.name, 'data-pip-machine': g.name, 'data-pip-trouble': g.trouble || undefined, title: g.title,
        className: `hermes-fleet-chipgroup${g.hub ? ' is-hub' : ''}${g.lost ? ' is-lost' : ''}${g.trouble ? ` is-trouble-${g.trouble}` : ''}${g.state === 'launching' ? ' is-launching' : ''}`
      }, ...g.pips.map((state, i) => h('span', { key: i, className: `hermes-fleet-pip is-${state}` })))))))
}

// The React Query cache keeps the last view across refetches (no flicker, no spinner);
// one poll runs at a time and polling stops while the window is hidden.
// The gateway stream (ctx.onEvent; older hosts: host.onEvent). Returns a disposer, or null without one.
export function onPush(ctx, type, fn) {
  const subscribe = typeof ctx?.onEvent === 'function' ? ctx.onEvent : typeof host?.onEvent === 'function' ? host.onEvent : null
  return subscribe ? subscribe(type, fn) : null
}

export function Runners({ ctx }) {
  const [open, setOpen] = useState(false)
  const visible = useVisible()
  const transport = useMemo(() => transportFor(ctx), [ctx])
  const client = useQueryClient()
  const throttleLive = useRef(-Infinity)
  const forceNext = useRef(false)
  const wasVisible = useRef(visible)
  const mounted = useRef(true)
  const refreshSeq = useRef(0)
  const [refreshing, setRefreshing] = useState(false)
  const repairClient = useMemo(() => createRepairClient(ctx), [ctx])
  const scalerClient = useMemo(() => createScalerClient(ctx), [ctx])
  const capsClient = useMemo(() => createCapsClient(ctx), [ctx])
  const query = useQuery({
    queryKey: ['runners', 'fleet'],
    queryFn: () => {
      const force = forceNext.current
      forceNext.current = false
      return transport.poll({ force })
    },
    refetchInterval: visible ? (open ? POLL_OPEN_MS : POLL_CLOSED_MS) : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: 5000
  })
  const triggerRefresh = () => {
    const seq = ++refreshSeq.current
    forceNext.current = true
    setRefreshing(true)
    Promise.resolve(query.refetch()).finally(() => {
      if (mounted.current && refreshSeq.current === seq) setRefreshing(false)
    })
  }
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  useEffect(() => {
    const show = () => setOpen(true)
    window.addEventListener('hermes-show-runners', show)
    return () => window.removeEventListener('hermes-show-runners', show)
  }, [])
  useEffect(() => {
    if (open && visible) triggerRefresh()
  }, [open])
  useEffect(() => {
    const resumed = !wasVisible.current && visible
    wasVisible.current = visible
    if (resumed) triggerRefresh()
  }, [visible])
  useEffect(() => {
    const offFleet = onPush(ctx, FLEET_EVENT, (ev) => {
      if (transport.applyPush(ev?.payload)) client.setQueryData(['runners', 'fleet'], transport.view())
    })
    const offThrottle = onPush(ctx, SNAPSHOT_EVENT, (ev) => {
      const p = ev?.payload
      const cur = client.getQueryData(['runners', 'throttle'])
      if (!p?.feed || !cur || cur.feed !== p.feed || !p.throttle || typeof p.throttle.percent !== 'number') return
      throttleLive.current = Date.now()
      client.setQueryData(['runners', 'throttle'], p.throttle)
    })
    return () => { offFleet?.(); offThrottle?.() }
  }, [ctx, transport, client])
  const now = useNow(visible)
  const view = query.data || transport.view()
  // The token throttle and per-gateway slot limits (throughput plugin). Absent or failing: nothing is crossed out.
  const tq = useQuery({
    queryKey: ['runners', 'throttle'],
    queryFn: async () => { try { return await bridge(THROTTLE_PATH) } catch { return null } },
    // Pushed once a minute while the gateway sees our reads: then only the safety read (which also renews interest).
    refetchInterval: visible ? (now - throttleLive.current < PUSH_TRUST_MS ? SAFETY_MS : POLL_OPEN_MS) : false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: 5000
  })
  const throttle = tq.data && typeof tq.data === 'object' && 'percent' in tq.data ? tq.data : null

  const s = view ? summarize(view, throttle, now) : null
  const groups = view ? pipGroups(view, throttle, now) : []
  const launching = groups.filter((g) => g.state === 'launching').map((g) => `${g.name} launching`)
  const label = s
    ? `hub ${s.hub.busy}/${s.hub.slots} · workers ${s.workers.busy}/${s.workers.slots}${launching.length ? ` · ${launching.join(' · ')}` : ''}`
    : 'Runners …'
  const title = s ? groups.map((g) => g.title).join(' · ') : 'Loading runners'
  return h(Popover, { open, onOpenChange: setOpen },
    h(PopoverTrigger, { asChild: true },
      h('button', { type: 'button', className: BAR, 'data-slot': 'runners-chip', 'aria-label': `Show runners: ${label}`, title },
        s && (s.tone === 'bad' || s.tone === 'warn') ? h(StatusDot, { tone: s.tone }) : null,
        s ? (groups.length ? h(PipChip, { groups }) : h('span', null, 'Workers 0'))
          : h('span', null, label))),
    h(PopoverContent, {
      side: 'top', align: 'end', sticky: 'always', 'aria-label': 'Runners',
      className: 'hermes-fleet-popover',
      'data-selectable-text': 'true',
      style: { width: 'max-content', minWidth: 'min(680px, calc(100vw - 24px))', maxWidth: 'calc(100vw - 24px)', maxHeight: '70vh', overflowY: 'auto', overflowX: 'auto', scrollbarGutter: 'stable', userSelect: 'text', WebkitUserSelect: 'text' }
    }, h(GrafanaLink), view ? h(Panel, { view, now, repairClient, scalerClient, capsClient, refreshing, onRefresh: triggerRefresh }) : h('div', { className: 'hermes-fleet-note' }, query.error ? `Unavailable: ${text(query.error.message)}` : 'Loading…'))
  )
}

export function WorkersTroubleChip({ ctx }) {
  const visible = useVisible()
  const now = useNow(visible)
  const transport = useMemo(() => transportFor(ctx), [ctx])
  const query = useQuery({
    queryKey: ['runners', 'fleet'],
    queryFn: () => transport.poll(),
    refetchInterval: false,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: 5000
  })
  const view = query.data || transport.view()
  const s = view ? summarize(view, null, now) : null
  const series = view ? workerTroubleSeries(view, now) : null
  const count = view ? problematicWorkerCount(view, now) : 0
  const peak12h = series ? Math.max(...series.map((p) => p.count)) : 0
  const title = s ? `workers: ${count} problematic (12h peak ${peak12h})` : 'Loading workers health'
  return h('button', {
    type: 'button',
    className: BAR,
    'data-slot': 'workers-trouble-chip',
    'aria-label': `Show workers: ${count} problematic`,
    title,
    onClick: () => window.dispatchEvent(new window.Event('hermes-show-runners'))
  }, s ? h(WorkerTroubleSparkline, { series, count, tone: s.tone }) : h('span', { className: 'hermes-workers-chip-label' }, 'workers …'))
}
