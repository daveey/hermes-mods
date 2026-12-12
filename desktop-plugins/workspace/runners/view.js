// Runners: machines with a fixed number of slots, and what is running in them.
// Gateway workers (card runs) and CI workers (GitHub Actions) from GET /v1/fleet.
import { createElement as h, useEffect, useMemo, useState } from 'react'
import { PALETTE_AREA, Popover, PopoverContent, PopoverTrigger, STATUSBAR_AREAS, useQuery } from '@hermes/plugin-sdk'
import { Runners, WorkersTroubleChip, useNow, useVisible } from './controls.js'
import { CiChip, CiPanel, ciModel } from './ci.js'
import { BAR, createRepairClient, text, transportFor } from './core.js'
import { RUNNERS_VERSION } from './scaler-client.js'
import { setGrafanaOs } from './grafana.js'
import { CSS } from './styles.js'
export { GRAFANA_UID, GrafanaLink, grafanaDashboardUrl, setGrafanaOs } from './grafana.js'
export { BACKOFF_MAX_MS, FLEET_EVENT, POLL_CLOSED_MS, POLL_OPEN_MS, PUSH_TRUST_MS, REQUEST_TIMEOUT_MS, SAFETY_MS, SNAPSHOT_EVENT, SNAPSHOT_STALE_MS, THROTTLE_PATH, TROUBLE_SPARKLINE_HOURS, ThrottleBar, ago, createRepairClient, createTransport, fmtTokens, gatewaySnapshotNow, holdWord, limitRow, loadParts, merge, parseCapK, pickHubConnectionId, problematicWorkerCount, resolveFleetConnectionId, slotLimit, summarize, throttleLine, transportFor, workerTroubleSeries, workerTroubleSummary, workerTroubles } from './core.js'
export { CI_GROUPS, CI_HISTORY_MAX_MS, CI_STALE_MS, CiChip, CiPanel, EVENT_WORDS, TIMELINE_GAP, TIMELINE_LANES, TIMELINE_WINDOW_MS, Timeline, ciCategory, ciModel, clockTime, eventTip, groupCi, timelineAxis, timelineTicks, timelineX } from './ci.js'
export { RUNNERS_VERSION, SCALER_COMMIT_MS, SCALER_MAX_WORKERS, SCALER_PEER_WAIT_MS, SCALER_READ_TIMEOUT_MS, createScalerClient } from './scaler-client.js'
export { createCapsClient } from './caps.js'
export { Panel, PipChip, Runners, ScalerControls, WorkerTroubleSparkline, WorkersTroubleChip, meterTone, onPush, pipGroups } from './controls.js'
export { CSS } from './styles.js'

export function CI({ ctx }) {
  const [open, setOpen] = useState(false)
  const visible = useVisible()
  const now = useNow(visible)
  const transport = useMemo(() => transportFor(ctx), [ctx])
  const repairClient = useMemo(() => createRepairClient(ctx), [ctx])
  // Runners owns the shared cache's polling interval. CI observes it and refreshes on open,
  // rather than adding a second observer timer (deduplication only covers in-flight reads).
  const query = useQuery({ queryKey: ['runners', 'fleet'], queryFn: () => transport.poll(),
    refetchInterval: false, refetchIntervalInBackground: false,
    refetchOnWindowFocus: false, retry: false, staleTime: 5000 })
  useEffect(() => {
    const show = () => setOpen(true)
    window.addEventListener('hermes-show-ci', show)
    return () => window.removeEventListener('hermes-show-ci', show)
  }, [])
  useEffect(() => { if (open && visible) query.refetch() }, [open])
  const view = query.data
  const model = ciModel(view?.ci || { state: 'unknown', machines: [] }, now)
  return h(Popover, { open, onOpenChange: setOpen },
    h(PopoverTrigger, { asChild: true }, h('button', { type: 'button', className: BAR,
      'data-slot': 'ci-chip', 'aria-label': `Show CI: ${model.title}`, title: model.title }, h(CiChip, { model }))),
    h(PopoverContent, { side: 'top', align: 'end', sticky: 'always', 'aria-label': 'CI (GitHub Actions)',
      'data-selectable-text': 'true',
      className: 'hermes-ci-popover', style: { width: '620px', maxWidth: 'calc(100vw - 24px)', maxHeight: '70vh', overflowY: 'auto', userSelect: 'text', WebkitUserSelect: 'text' } },
    view ? h(CiPanel, { view, now, repairClient }) : h('div', { className: 'hermes-fleet-note' }, query.error ? `Unavailable: ${text(query.error.message)}` : 'Loading…')))
}

export default {
  id: 'runners',
  version: RUNNERS_VERSION,
  name: 'Runners',
  description: 'Gateway and CI workers: fixed slots per machine and what is running in them.',
  register(ctx) {
    setGrafanaOs(ctx.os)
    const style = document.createElement('style')
    style.textContent = CSS
    document.head.append(style)
    ctx.onDispose(() => style.remove())
    ctx.register({ id: 'workers-trouble-chip', area: STATUSBAR_AREAS.right, order: 5, render: () => h(WorkersTroubleChip, { ctx }) })
    ctx.register({ id: 'chip', area: STATUSBAR_AREAS.right, order: 6, render: () => h(Runners, { ctx }) })
    ctx.register({ id: 'ci-chip', area: STATUSBAR_AREAS.right, order: 7, render: () => h(CI, { ctx }) })
    ctx.register({ id: 'show-ci', area: PALETTE_AREA, data: {
      id: 'show-ci', label: 'Show CI', keywords: ['ci', 'github', 'actions', 'builds'],
      run: () => window.dispatchEvent(new window.Event('hermes-show-ci'))
    } })
    ctx.register({
      id: 'show-runners',
      area: PALETTE_AREA,
      data: {
        id: 'show-runners', label: 'Show runners', keywords: ['runners', 'workers', 'slots', 'gateways'],
        run: () => window.dispatchEvent(new window.Event('hermes-show-runners'))
      }
    })
  }
}
