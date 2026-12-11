import { isHidden } from './client-feeds.js'

export const AURORA_EVENT = 'plugin.session-panel.aurora'
const TOPICS = new Set(['cards', 'lanes', 'workers', 'sessions'])

// Notifications are invalidations, never row patches. Card/session/worker IDs
// cannot reliably identify a lane, so refresh the aggregate and selected detail.
// Keep the existing polls: CP push does not cover every Inbox/loop input.
export function createAuroraInvalidation({ refresh, fetchLoops, fetchLoopView, selectedLane, selectedCampaign }) {
  let dirty = false
  let timer = null
  let running = false
  let disposed = false
  const controller = new AbortController()

  const schedule = () => {
    if (disposed || !dirty || running || timer !== null || isHidden()) return
    // Leading-edge bounded coalescing: a continuous stream cannot postpone work.
    timer = setTimeout(flush, 400)
  }
  const flush = async () => {
    timer = null
    if (disposed || isHidden()) return
    dirty = false
    running = true
    const lane = selectedLane()
    const campaign = selectedCampaign()
    await Promise.allSettled([
      Promise.resolve().then(() => !disposed && refresh()),
      Promise.resolve().then(async () => {
        // /loops?refresh=1 invalidates both portfolio and detail TTL caches.
        // Read detail afterwards so the notification cannot just return a cached
        // pre-event view. The serial scheduler bounds forced refresh concurrency.
        await fetchLoops({ silent: true, force: true, afterInflight: true, signal: controller.signal })
        if (lane && !disposed) await fetchLoopView(lane, {
          campaign, silent: true, afterInflight: true, signal: controller.signal
        })
      })
    ])
    running = false
    // An event during a read needs a trailing pass, not a join of the stale read.
    schedule()
  }
  return {
    onEvent(ev) {
      const payload = ev?.payload
      if (!payload || !(payload.topic === null || TOPICS.has(payload.topic))) return
      if (disposed) return
      dirty = true
      schedule()
    },
    onShow: schedule,
    dispose() {
      disposed = true
      controller.abort()
      dirty = false
      if (timer !== null) clearTimeout(timer)
      timer = null
    }
  }
}
