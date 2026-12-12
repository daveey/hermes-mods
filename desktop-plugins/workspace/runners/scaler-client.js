// Split from runners/view.js: scaler-client
import { host } from '@hermes/plugin-sdk'
import { REQUEST_TIMEOUT_MS, deadline, resolveFleetConnectionId } from './core.js'

export const RUNNERS_VERSION = '1.1.0'
export const SCALER_COMMIT_MS = 200
export const SCALER_READ_TIMEOUT_MS = REQUEST_TIMEOUT_MS
export const SCALER_PEER_WAIT_MS = 1500
export const SCALER_MAX_WORKERS = 10
const SCALER_PATH = '/v1/scaler/limits'

function validLimits(body) {
  if (body?.contract_version !== 1 || body.ok !== true ||
      !['min', 'max', 'active', 'asg_max'].every((k) => Number.isInteger(body[k]) && body[k] >= 0 && body[k] <= SCALER_MAX_WORKERS) ||
      body.min > body.max) throw Error('Invalid scaler response')
  return body
}

// Only the primary hub owns scaler controls. A POST is never retried or sent to a peer.
export function createScalerClient(ctx, hostRef = host, path = SCALER_PATH, validate = validLimits, options = {}) {
  const { readTimeoutMs = SCALER_READ_TIMEOUT_MS, writeTimeoutMs = 60000 } = options
  const request = async (route, opts, ms) => validate(await deadline(ctx.rest(
    `${path}?profile=${encodeURIComponent(route.targetProfile)}`,
    { connectionId: route.connectionId, timeoutMs: ms, ...opts }), ms))
  return {
    async read() {
      const connectionId = await resolveFleetConnectionId(hostRef)
      if (!connectionId) throw Error('Primary hub unavailable')
      const route = { connectionId, targetProfile: 'default' }
      try { return { route, limits: await request(route, {}, readTimeoutMs) } }
      catch (e) {
        if ((e?.status ?? e?.statusCode) === 404 || /^404:/.test(e?.message || '')) return null
        throw e
      }
    },
    async write(source, limits) {
      if (source.route.connectionId !== await resolveFleetConnectionId(hostRef)) throw Error('Primary hub changed; reload controls')
      return { route: source.route, limits: await request(source.route, { method: 'POST', body: limits }, writeTimeoutMs) }
    }
  }
}
