import { host } from '@hermes/plugin-sdk'

const lanes = new WeakMap()
const now = () => globalThis.performance?.now?.() ?? Date.now()
export function startPanelTiming(action) {
  const start = now()
  let done = false
  return () => {
    if (done) return
    done = true
    try { host.rum?.action?.(action, Math.max(0, now() - start) / 1000) } catch {}
  }
}
export function beginLaneTiming(store, lane, gateway, replace = false, finish = null) {
  const previous = lanes.get(store)
  if (!replace && previous?.lane === lane && previous.gateway === gateway) return previous
  const pending = { lane, gateway, finish: finish || startPanelTiming('lane_deck_load') }
  lanes.set(store, pending)
  return pending
}
export function cancelLaneTiming(store, pending) {
  if (!pending || lanes.get(store) === pending) lanes.delete(store)
}
export function finishLaneTiming(store, pending, view) {
  if (lanes.get(store) !== pending || !view || view.gateway !== pending.gateway ||
      (view.lane && view.lane !== pending.lane) || view.view_stale ||
      !Array.isArray(view.active) || !Array.isArray(view.telemetry?.groups) ||
      !Array.isArray(view.telemetry?.dagNodes)) return
  pending.finish()
}
