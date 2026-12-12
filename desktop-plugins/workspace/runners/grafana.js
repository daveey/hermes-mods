// Split from runners/view.js: grafana
import { createElement as grafanaElement, useEffect, useState } from 'react'

// Desktop disk plugins are single-file modules (no relative imports). All six HUD
// links read the same LOCAL Desktop setting, independent of the selected gateway.
export const GRAFANA_UID = 'hermes-worker-capacity'
export function grafanaDashboardUrl(base) {
  if (typeof base !== 'string' || !base.trim()) return null
  try {
    const url = new URL(base.trim())
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) return null
    return `${url.href.replace(/\/+$/, '')}/d/${GRAFANA_UID}?from=now-24h`
  } catch { return null }
}

let grafanaOs
export const setGrafanaOs = os => { grafanaOs = os }
export function GrafanaLink() {
  const [url, setUrl] = useState(null)
  const [error, setError] = useState(false)
  useEffect(() => {
    let disposed = false
    Promise.resolve().then(() => globalThis.window?.hermesDesktop?.api({
      connectionId: 'local', method: 'GET', path: '/api/config'
    })).then(config => {
      if (!disposed) setUrl(grafanaDashboardUrl(config?.telemetry?.grafana_url))
    }).catch(() => { if (!disposed) setUrl(null) })
    return () => { disposed = true }
  }, [])
  if (!url) return null
  return grafanaElement('div', { style: { marginTop: 8, fontSize: 11, color: 'var(--ui-text-secondary)' } },
    grafanaElement('a', { href: url, 'data-grafana-dashboard': GRAFANA_UID,
      style: { textDecoration: 'underline', cursor: 'pointer' },
      onClick: async e => {
        e.preventDefault(); e.stopPropagation()
        try { setError(!await grafanaOs?.openExternal(url)) }
        catch { setError(true) }
      }
    }, 'Explore in Grafana ↗'),
    error ? grafanaElement('span', { role: 'alert', style: { marginLeft: 8 } }, 'Could not open browser') : null)
}
// End Grafana link
