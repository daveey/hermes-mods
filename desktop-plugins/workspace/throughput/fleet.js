// Fleet hub discovery and safe read-only fallback routing.

import * as sdk from '@hermes/plugin-sdk'


export function pickHubConnectionId(list) {
  const items = Array.isArray(list)
    ? list.map((g) => (typeof g === 'string' ? { id: g } : g)).filter((g) => g && typeof g.id === 'string' && g.id.trim())
    : []
  const exact = items.find((g) => g.id === 'hermes-hub')
  if (exact) return exact.id
  const named = items.find(
    (g) => g.kind !== 'local' && g.mode !== 'local' && g.id !== 'local' && /\bhub\b/i.test(`${g.id} ${g.label || ''} ${g.name || ''} ${g.host || ''}`)
  )
  return named ? named.id : null
}

export async function resolveFleetConnectionId(hostRef = sdk.host, win = globalThis.window) {
  try {
    const fromGws = pickHubConnectionId(hostRef?.state?.gateways?.get?.())
    if (fromGws) return fromGws
  } catch {}
  try {
    const conns = win?.hermesDesktop?.connections
    if (Array.isArray(conns)) {
      const hit = pickHubConnectionId(conns)
      if (hit) return hit
    } else if (Array.isArray(conns?.list)) {
      const hit = pickHubConnectionId(conns.list)
      if (hit) return hit
    } else if (typeof conns?.list === 'function') {
      const listed = await conns.list()
      const hit = pickHubConnectionId(Array.isArray(listed) ? listed : listed?.connections)
      if (hit) return hit
    }
  } catch {}
  try {
    if (typeof hostRef?.profileRoutes === 'function') {
      const routes = await hostRef.profileRoutes()
      const hit = pickHubConnectionId(
        Array.isArray(routes) ? routes.map((r) => ({ id: r?.connectionId, mode: r?.mode })) : []
      )
      if (hit) return hit
    }
  } catch {}
  return null
}

function isReadOrWatch(path, opts) {
  const method = String(opts?.method || 'GET').toUpperCase()
  return method === 'GET' || path === '/v1/watch'
}

export async function fleetRest(ctx, path, opts = {}) {
  if (opts && opts.connectionId) return ctx.rest(path, opts)
  const connId = await resolveFleetConnectionId()
  if (!connId) return ctx.rest(path, opts)
  try {
    return await ctx.rest(path, { ...opts, connectionId: connId })
  } catch (err) {
    // Never retry a state-mutating request on another gateway: a timeout/5xx may have already landed on the hub.
    if (!isReadOrWatch(path, opts) || path === '/v1/burn-tokens') throw err
    const status = err?.status ?? err?.statusCode
    const msg = String(err?.message || '')
    if (status === 400 || status === 409 || status === 422 || /^(400|409|422)\b/.test(msg)) throw err
    return ctx.rest(path, opts)
  }
}