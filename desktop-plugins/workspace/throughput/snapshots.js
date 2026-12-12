// Query keys, payload validation and pushed snapshot cache updates.
import { GROUPS, RANGES } from './constants.js'
// ── pure helpers (exported for tests) ─────────────────────────────────────

export const validSeries = (body, by = 'gateway') =>
  !!body && Array.isArray(body.gateways) && (by !== 'model' || Array.isArray(body.models)) && !!body.series && !!body.bucket_s
export const validValue = (body) =>
  !!body && Array.isArray(body.gateways) && !!body.pos && !!body.neg && Array.isArray(body.net_rate_per_min) && Array.isArray(body.ticks) && !!body.summary && !!body.bucket_s
export const validSweeper = (body) =>
  !!body && Array.isArray(body.sweeps) && !!body.actions && !!body.tokens && !!body.summary && !!body.bucket_s
export const seriesQueryKey = (range, by = 'gateway') => by === 'model' ? ['throughput', 'series', range, 'model'] : ['throughput', 'series', range]
export const valueQueryKey = (range) => ['throughput', 'value', range]
export const sweeperQueryKey = (range) => ['throughput', 'sweeper', range]
export const valueItemQueryKey = (id) => ['throughput', 'value-item', id]

// A push counts toward liveness only when it carries every view this window shows (by name: a view too big to push is
// still named in series_keys and re-read).
export const pushCovers = (p, keys) => Array.isArray(p?.series_keys) && keys.every((k) => p.series_keys.includes(k))

// One snapshot (a push, or the watch answer) into the query cache: every series view it carries, and the throttle. A
// view sent by name only (too big to push) is re-read. True when it carried anything usable.
export function applySnapshot(client, p) {
  if (!p || typeof p !== 'object') return false
  let used = false
  for (const key of Array.isArray(p.series_keys) ? p.series_keys : []) {
    const [range, by = 'gateway'] = String(key).split('|')
    if (!RANGES.includes(range) || !GROUPS.includes(by)) continue
    const body = p.series?.[key]
    if (validSeries(body, by)) { client.setQueryData(seriesQueryKey(range, by), body); used = true }
    else client.invalidateQueries({ queryKey: seriesQueryKey(range, by), exact: true })
  }
  for (const range of Array.isArray(p.value_keys) ? p.value_keys : []) {
    if (!RANGES.includes(range)) continue
    const body = p.value?.[range]
    if (validValue(body)) { client.setQueryData(valueQueryKey(range), body); used = true }
    else client.invalidateQueries({ queryKey: valueQueryKey(range), exact: true })
  }
  if (Array.isArray(p.value_keys) && p.value_keys.length) {
    client.invalidateQueries({ queryKey: ['throughput', 'value-item'] })
  }
  if (p.throttle && typeof p.throttle.percent === 'number') { client.setQueryData(['throughput', 'throttle'], p.throttle); used = true }
  return used
}