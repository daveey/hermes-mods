// Local Desktop Grafana configuration and external dashboard links.
import { useState, useEffect, createElement as grafanaElement } from 'react'
// All six HUD
// links read the same LOCAL Desktop setting, independent of the selected gateway.
export const GRAFANA_UID = 'hermes-fleet-throughput'
export const SWEEPER_GRAFANA_UID = 'hermes-sweeper'
export function grafanaDashboardUrl(base, uid = GRAFANA_UID) {
  if (typeof base !== 'string' || !base.trim()) return null
  try {
    const url = new URL(base.trim())
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) return null
    return `${url.href.replace(/\/+$/, '')}/d/${uid}?from=now-24h`
  } catch { return null }
}

let grafanaOs
export function GrafanaLink({ uid = GRAFANA_UID, label = 'Explore in Grafana ↗' } = {}) {
  const [url, setUrl] = useState(null)
  const [error, setError] = useState(false)
  useEffect(() => {
    let disposed = false
    Promise.resolve().then(() => globalThis.window?.hermesDesktop?.api({
      connectionId: 'local', method: 'GET', path: '/api/config'
    })).then(config => {
      if (!disposed) setUrl(grafanaDashboardUrl(config?.telemetry?.grafana_url, uid))
    }).catch(() => { if (!disposed) setUrl(null) })
    return () => { disposed = true }
  }, [uid])
  if (!url) return null
  return grafanaElement('div', { style: { marginTop: 8, fontSize: 11, color: 'var(--ui-text-secondary)' } },
    grafanaElement('a', { href: url, 'data-grafana-dashboard': uid,
      style: { textDecoration: 'underline', cursor: 'pointer' },
      onClick: async e => {
        e.preventDefault(); e.stopPropagation()
        try { setError(!await grafanaOs?.openExternal(url)) }
        catch { setError(true) }
      }
    }, label),
    error ? grafanaElement('span', { role: 'alert', style: { marginLeft: 8 } }, 'Could not open browser') : null)
}

export function setGrafanaOs(os) { grafanaOs = os }