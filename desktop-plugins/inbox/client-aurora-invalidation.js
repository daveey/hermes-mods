import { isHidden, routedGateway } from './client-feeds.js'

export const AURORA_EVENT = 'plugin.session-panel.aurora'
const TOPICS = new Set(['cards', 'lanes', 'workers', 'sessions'])

// Notifications are invalidations, never row patches. Card/session/worker IDs
// cannot reliably identify a lane, so refresh the aggregate and selected detail.
// Keep non-CP Inbox polls and a safety loop poll for inputs outside this stream.
export function createAuroraInvalidation({ refresh, fetchLoops, fetchLoopView, selectedLane, selectedCampaign, loopsGateway }) {
  let dirty = false
  let timer = null
  let running = false
  let disposed = false
  let healthyAt = null
  let healthyRoute = null
  let lastSafetyPoll = Date.now()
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
      Promise.resolve().then(() => !disposed && refresh({ force: true, afterInflight: true, signal: controller.signal })),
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
      if (!payload || disposed) return
      const validTopic = payload.topic === null || TOPICS.has(payload.topic)
      if (!validTopic && payload.topic !== 'health') return
      // The host stamps the gateway on the event envelope. Never attribute a
      // foreign/legacy heartbeat to whichever route happens to be active now.
      const source = typeof ev.connectionId === 'string' ? ev.connectionId.trim() : ''
      if (source && source === routedGateway()) {
        if (payload.healthy === true) {
          healthyAt = Date.now()
          healthyRoute = source
        } else if (payload.healthy === false) healthyAt = null
      }
      // A health heartbeat renews a lease, never invalidates canonical data.
      if (!validTopic) return
      dirty = true
      schedule()
    },
    shouldPollLoops() {
      const now = Date.now()
      const route = routedGateway()
      const lease = healthyAt !== null && now >= healthyAt && now - healthyAt < 25_000
        && route === healthyRoute && (!loopsGateway?.() || loopsGateway() === route)
      if (lease && now - lastSafetyPoll >= 0 && now - lastSafetyPoll < 60_000) return false
      lastSafetyPoll = now
      return !disposed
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
