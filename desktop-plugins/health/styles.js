export const TITLEBAR_SPAN = 5
export const STYLE_ATTR = 'data-hermes-health-style'

export const HEALTH_CSS = [
  `.hh-attrition{border:1px solid var(--border);border-radius:9px;background:var(--card);overflow:hidden}`,
  `.hh-attrition[data-status="healthy"]{--hh-attr-tone:var(--hh-ok)}.hh-attrition[data-status="degraded"]{--hh-attr-tone:var(--hh-warn)}.hh-attrition[data-status="critical"]{--hh-attr-tone:var(--hh-crit)}.hh-attrition[data-status="unknown"]{--hh-attr-tone:var(--hh-unk)}`,
  `.hh-attrition[data-status]{border-color:color-mix(in srgb,var(--hh-attr-tone) 45%,var(--border));background:color-mix(in srgb,var(--hh-attr-tone) 6%,var(--card))}`,
  `.hh-attrition-summary{display:flex;align-items:center;gap:8px;padding:8px 12px}.hh-attrition-text{flex:1;min-width:0;font-size:11.5px;overflow-wrap:anywhere}.hh-attrition-summary .hh-disclosure{flex-shrink:0}`,
  `.hh-attrition-details{padding:12px;border-top:1px solid var(--border);display:grid;gap:10px}.hh-attrition-bar{display:flex;height:16px;border-radius:4px;overflow:hidden;background:var(--border)}.hh-attrition-bar span{height:100%}`,
  `.hh-attrition [data-kind="waste"]{--segment:var(--hh-crit)}.hh-attrition [data-kind="in_flight"]{--segment:var(--hh-warn)}.hh-attrition [data-kind="interactive"]{--segment:var(--primary,#58a6ff)}.hh-attrition [data-kind="shipped"]{--segment:var(--hh-ok)}.hh-attrition-bar span{background:var(--segment)}`,
  `.hh-attrition-legend{display:flex;flex-wrap:wrap;gap:12px;font-size:11px}.hh-attrition-legend span:before{content:'';display:inline-block;width:7px;height:7px;margin-right:5px;background:var(--segment);border-radius:2px}`,
  `.hh-waterfall{width:100%;border-collapse:collapse;text-align:right;font-size:11.5px;white-space:nowrap}.hh-waterfall caption{text-align:left;font-weight:600;padding-bottom:8px}.hh-waterfall th,.hh-waterfall td{padding:6px 8px;border-bottom:1px solid var(--border)}.hh-waterfall th:first-child{text-align:left}.hh-waterfall thead,.hh-attrition-tax{color:var(--muted-foreground)}.hh-attrition-tax{font-size:11.5px;overflow-wrap:anywhere}`,

  `.hh-sla-table{width:100%;border-collapse:collapse;font-size:12px;margin:8px 0;text-align:left}`,
  `.hh-sla-table th,.hh-sla-table td{padding:6px;border-bottom:1px solid var(--border);overflow-wrap:anywhere}`,
  `.hh-sla-table caption{text-align:left;font-weight:600;padding:6px}`,

  `.hh-tool{width:max-content!important;min-width:calc(${TITLEBAR_SPAN}*var(--titlebar-control-size,24px))!important;max-width:240px!important;padding:0 6px!important}`,
  `.hh-tool:empty{display:none!important}`,
  `.hh-root,.hh-tb{--hh-ok:var(--success,#3fb950);--hh-warn:var(--warning,#e3b341);--hh-crit:var(--error,#f85149);--hh-unk:color-mix(in srgb,var(--muted-foreground,#8b949e) 42%,transparent)}`,
  `.hh-tb{display:inline-flex;align-items:center;gap:6px;height:100%;font-size:11px;font-weight:500;font-variant-numeric:tabular-nums;white-space:nowrap;user-select:none;color:var(--foreground);cursor:pointer}`,
  `.hh-dot{width:7px;height:7px;border-radius:999px;flex:0 0 auto;display:inline-block}`,
  `.hh-mini-strip{display:inline-flex;gap:1px;align-items:center;height:9px}`,
  `.hh-mini-strip i{width:2.5px;height:9px;border-radius:1px;opacity:.9;display:block}`,
  `.hh-tb-lbl{font-family:ui-monospace,"SF Mono",Menlo,monospace;font-size:10.5px}`,
  `.hh-root{height:100%;overflow-y:auto;background:var(--background);color:var(--foreground);font-size:13px;position:relative;-webkit-user-select:text;user-select:text}`,
  `.hh-root button{-webkit-user-select:none;user-select:none}`,
  `.hh-wrap{max-width:1440px;margin:0 auto;padding:16px 20px 28px;display:flex;flex-direction:column;gap:12px}`,
  `.hh-mono{font-family:ui-monospace,"SF Mono",Menlo,monospace;font-variant-numeric:tabular-nums}`,
  `.hh-topbar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;padding-bottom:12px;border-bottom:1px solid var(--border)}`,
  `.hh-brand{display:flex;align-items:center;gap:10px;min-width:0}`,
  `.hh-brand-ico{width:34px;height:34px;border-radius:8px;border:1px solid var(--border);background:var(--card);display:flex;align-items:center;justify-content:center;flex:0 0 auto}`,
  `.hh-brand-title{font-size:15px;font-weight:600;letter-spacing:-0.01em;margin:0}`,
  `.hh-subrow{display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:11px;color:var(--muted-foreground);margin-top:2px}`,
  `.hh-controls{display:flex;flex-wrap:wrap;align-items:center;gap:8px}`,
  `.hh-seg{display:inline-flex;border:1px solid var(--border);border-radius:7px;background:var(--sidebar,var(--card));padding:2px;gap:2px}`,
  `.hh-seg button{border:0;background:transparent;color:var(--muted-foreground);padding:3px 9px;border-radius:5px;font-size:11px;font-weight:500;cursor:pointer}`,
  `.hh-seg button[aria-pressed="true"]{background:var(--card);color:var(--foreground);box-shadow:0 1px 2px rgba(0,0,0,0.18)}`,
  `.hh-btn{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--border);background:var(--card);color:var(--foreground);border-radius:7px;padding:5px 10px;font-size:11.5px;font-weight:500;cursor:pointer}`,
  `.hh-btn:hover{background:var(--accent,color-mix(in srgb,var(--foreground) 7%,var(--card)))}`,
  `.hh-btn[aria-pressed="true"]{border-color:var(--primary,var(--hh-ok));background:color-mix(in srgb,var(--primary,var(--hh-ok)) 14%,var(--card))}`,
  `.hh-verdict{border:1px solid var(--border);border-radius:12px;background-color:var(--card);background-image:linear-gradient(to right,color-mix(in srgb,var(--border) 35%,transparent) 1px,transparent 1px),linear-gradient(to bottom,color-mix(in srgb,var(--border) 35%,transparent) 1px,transparent 1px);background-size:28px 28px;padding:10px 12px;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:16px}`,
  `.hh-verdict[data-status="critical"]{border-color:color-mix(in srgb,var(--hh-crit) 48%,var(--border));background-color:color-mix(in srgb,var(--hh-crit) 8%,var(--card))}`,
  `.hh-verdict[data-status="degraded"]{border-color:color-mix(in srgb,var(--hh-warn) 46%,var(--border));background-color:color-mix(in srgb,var(--hh-warn) 7%,var(--card))}`,
  `.hh-verdict[data-status="healthy"]{border-color:color-mix(in srgb,var(--hh-ok) 36%,var(--border));background-color:color-mix(in srgb,var(--hh-ok) 5%,var(--card))}`,
  `.hh-verdict-left{display:flex;align-items:center;gap:14px;min-width:0;flex:1 1 320px}`,
  `.hh-verdict-badge{width:44px;height:44px;border-radius:10px;display:flex;align-items:center;justify-content:center;font-weight:700;font-size:15px;flex:0 0 auto;border:1px solid var(--border)}`,
  `.hh-pill{display:inline-flex;align-items:center;gap:5px;border-radius:5px;padding:2px 7px;font-size:10.5px;font-weight:600;letter-spacing:0.04em;text-transform:uppercase;white-space:nowrap}`,
  `.hh-pill[data-tone="healthy"],.hh-pill[data-tone="ok"]{background:color-mix(in srgb,var(--hh-ok) 15%,transparent);color:var(--hh-ok);border:1px solid color-mix(in srgb,var(--hh-ok) 36%,transparent)}`,
  `.hh-pill[data-tone="degraded"],.hh-pill[data-tone="warn"]{background:color-mix(in srgb,var(--hh-warn) 16%,transparent);color:var(--hh-warn);border:1px solid color-mix(in srgb,var(--hh-warn) 38%,transparent)}`,
  `.hh-pill[data-tone="critical"],.hh-pill[data-tone="crit"]{background:color-mix(in srgb,var(--hh-crit) 16%,transparent);color:var(--hh-crit);border:1px solid color-mix(in srgb,var(--hh-crit) 40%,transparent)}`,
  `.hh-pill[data-tone="unknown"],.hh-pill[data-tone="neutral"]{background:color-mix(in srgb,var(--muted-foreground) 12%,transparent);color:var(--muted-foreground);border:1px solid color-mix(in srgb,var(--border) 80%,transparent)}`,
  `.hh-uptime-box{min-width:230px;flex:0 0 auto}`,
  `.hh-uptime-strip{display:grid;grid-template-columns:repeat(24,minmax(0,1fr));gap:3px;height:18px;align-items:end;margin:5px 0 3px}`,
  `.hh-uptime-bar{border-radius:2px;height:100%;cursor:pointer;transition:transform 100ms ease,opacity 100ms ease}`,
  `.hh-uptime-bar:hover{transform:scaleY(1.18);opacity:1}`,
  `.hh-lenses{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}`,
  `@media (max-width:760px){.hh-lenses{grid-template-columns:1fr}}`,
  `.hh-lens-card{text-align:left;border:1px solid var(--border);border-radius:10px;background:var(--card);padding:12px 14px;cursor:pointer;display:flex;flex-direction:column;gap:6px;transition:border-color 140ms ease,transform 140ms ease}`,
  `.hh-lens-card:hover{border-color:color-mix(in srgb,var(--foreground) 30%,var(--border));transform:translateY(-1px)}`,
  `.hh-lens-card[data-active="true"]{border-color:var(--primary,var(--hh-ok));box-shadow:0 0 0 1px color-mix(in srgb,var(--primary,var(--hh-ok)) 45%,transparent)}`,
  `.hh-lens-card[data-status="critical"]{border-left:3px solid var(--hh-crit)}.hh-lens-card[data-status="degraded"]{border-left:3px solid var(--hh-warn)}.hh-lens-card[data-status="healthy"]{border-left:3px solid var(--hh-ok)}`,
  `.hh-lens-items{margin:2px 0 0;padding:0;list-style:none;display:flex;flex-direction:column;gap:3px;font-size:11.5px;color:var(--muted-foreground)}`,
  `.hh-lens-items li{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}`,
  `.hh-panel{border:1px solid var(--border);border-radius:11px;background:var(--card);overflow:hidden}`,
  `.hh-lane-scroll{overflow-x:auto}.hh-lane-table{width:100%;border-collapse:collapse;font-size:11.5px;white-space:nowrap;text-align:right}`,
  `.hh-lane-table th,.hh-lane-table td{padding:7px 12px;border-bottom:1px solid var(--border)}.hh-lane-table th:first-child,.hh-lane-table td:nth-child(2),.hh-lane-table th:nth-child(2),.hh-lane-table th:last-child,.hh-lane-table td:last-child{text-align:left}`,
  `.hh-lane-table thead{color:var(--muted-foreground)}.hh-lane-table tbody tr:last-child>*{border-bottom:0}.hh-lane-table tbody tr:hover{background:color-mix(in srgb,var(--foreground) 4%,transparent)}`,
  `.hh-panel-hd{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;padding:10px 14px;border-bottom:1px solid var(--border);background:color-mix(in srgb,var(--sidebar,var(--card)) 60%,var(--card))}`,
  `.hh-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:8px;align-items:start}`,
  `.hh-row{display:flex;align-items:center;flex-wrap:wrap;gap:6px;padding:6px 10px;overflow-wrap:anywhere}`,
  `.hh-disclosure{background:none;border:0;color:inherit;cursor:pointer;text-align:left;padding:2px 0;font:inherit;font-weight:600}`,
  `.hh-inline-detail{padding:8px 12px;border-top:1px solid var(--border);display:grid;gap:6px;overflow-wrap:anywhere}`,
  `.hh-detail-text{white-space:pre-wrap;overflow-wrap:anywhere}.hh-detail-text a{color:var(--primary);text-decoration:underline}`,
  `.hh-lane-table .hh-lane-detail{white-space:normal;text-align:left}`,
  `.hh-chips{display:flex;flex-wrap:wrap;gap:5px}`,
  `.hh-chip{font-size:10.5px;border-radius:5px;padding:2px 6px;border:1px solid var(--border);color:var(--muted-foreground);background:color-mix(in srgb,var(--muted-foreground) 8%,transparent)}`,
  `.hh-chip[data-tone="crit"]{color:var(--hh-crit);border-color:color-mix(in srgb,var(--hh-crit) 36%,transparent);background:color-mix(in srgb,var(--hh-crit) 12%,transparent)}`,
  `.hh-chip[data-tone="warn"]{color:var(--hh-warn);border-color:color-mix(in srgb,var(--hh-warn) 36%,transparent);background:color-mix(in srgb,var(--hh-warn) 12%,transparent)}`,
  `.hh-chip[data-tone="ok"]{color:var(--hh-ok);border-color:color-mix(in srgb,var(--hh-ok) 32%,transparent);background:color-mix(in srgb,var(--hh-ok) 10%,transparent)}`,
  `.hh-drawer-backdrop{position:fixed;inset:0;z-index:60;background:color-mix(in srgb,var(--background) 62%,transparent);backdrop-filter:blur(3px);display:flex;justify-content:flex-end}`,
  `.hh-drawer{width:min(620px,94vw);height:100%;background:var(--card);border-left:1px solid var(--border);box-shadow:-12px 0 36px rgba(0,0,0,0.32);display:flex;flex-direction:column}`,
  `.hh-drawer-hd{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;padding:14px 18px;border-bottom:1px solid var(--border);background:color-mix(in srgb,var(--sidebar,var(--card)) 65%,var(--card))}`,
  `.hh-drawer-tabs{display:flex;gap:4px;padding:6px 18px 0;border-bottom:1px solid var(--border)}`,
  `.hh-drawer-tabs button{border:0;border-bottom:2px solid transparent;background:transparent;color:var(--muted-foreground);padding:6px 10px;font-size:12px;font-weight:500;cursor:pointer}`,
  `.hh-drawer-tabs button[aria-selected="true"]{border-bottom-color:var(--primary,var(--hh-ok));color:var(--foreground)}`,
  `.hh-drawer-body{flex:1;overflow-y:auto;padding:16px 18px;display:flex;flex-direction:column;gap:12px}`,
  `.hh-code{background:var(--background);border:1px solid var(--border);border-radius:8px;padding:10px 12px;font-size:11.5px;overflow-x:auto;white-space:pre-wrap;word-break:break-word;margin:0}`,
  `.hh-check{border:1px solid var(--border);border-radius:8px;padding:10px 12px;background:var(--background);display:flex;flex-direction:column;gap:5px}`,
  `.hh-warn-bar{padding:10px 14px;border-color:color-mix(in srgb,var(--hh-warn) 48%,var(--border));background:color-mix(in srgb,var(--hh-warn) 10%,var(--card));display:flex;align-items:center;justify-content:space-between;gap:10px;font-size:12px}`
].join('')

// ── pure helpers (exported for tests) ─────────────────────────────────────

export function syncHealthStyle(enabled) {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function' || !document.head) return null
  const head = document.head
  const existing = typeof head.querySelector === 'function' ? head.querySelector(`style[${STYLE_ATTR}="true"]`) : null
  if (!enabled) { existing?.remove?.(); return null }
  if (existing) { existing.textContent = HEALTH_CSS; return existing }
  const el = document.createElement('style')
  el.setAttribute?.(STYLE_ATTR, 'true')
  el.textContent = HEALTH_CSS
  head.appendChild?.(el)
  return el
}
