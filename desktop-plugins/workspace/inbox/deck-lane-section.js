import { jsx, jsxs } from 'react/jsx-runtime'
import { C, str } from './aurora-client.js'

export function fmtDeckEta(v) {
  if (v == null || v === '' || !Number.isFinite(Number(v))) return ''
  return `${Number(Number(v).toFixed(1))}d`
}

/** One collapsible Lane Deck panel: a one-line header (title + summary) that expands into details. */
export function renderDeckSummaryParts(parts) {
  const valid = (Array.isArray(parts) ? parts : []).filter(p => p && str(p.text).trim())
  if (!valid.length) return ''
  const out = []
  valid.forEach((p, idx) => {
    if (idx > 0) out.push(jsx('span', { style: { color: C.muted }, children: ' · ' }, `sep-${idx}`))
    out.push(jsx('span', {
      'data-summary-part': p.key || undefined,
      style: { ...(p.color ? { color: p.color } : {}), ...(p.bold ? { fontWeight: 650 } : {}) },
      children: p.text
    }, p.key || `p-${idx}`))
  })
  return out
}

export function LaneDeckSection({ id, title, summary, open, onToggle, borderColor, children }) {
  return jsxs('div', {
    'data-slot': 'lane-deck-section',
    'data-section': id,
    'data-open': open ? 'true' : 'false',
    style: { display: 'flex', flexDirection: 'column', borderRadius: 9, border: `1px solid ${borderColor || C.border}`, minWidth: 0 },
    children: [
      jsxs('button', {
        type: 'button',
        'data-slot': 'lane-deck-section-toggle',
        'data-section': id,
        'aria-expanded': open ? 'true' : 'false',
        onClick: onToggle,
        style: { display: 'flex', alignItems: 'center', gap: 6, width: '100%', minWidth: 0, padding: '6px 9px', border: 0, borderRadius: 9, background: 'transparent', color: 'var(--foreground)', cursor: 'pointer', textAlign: 'left' },
        children: [
          jsx('span', { style: { width: 10, flexShrink: 0, fontSize: '0.62rem', color: C.muted }, children: open ? '▾' : '▸' }),
          jsx('strong', { style: { fontSize: '0.74rem', flexShrink: 0 }, children: title }),
          jsx('span', {
            'data-slot': 'lane-deck-section-summary',
            'data-section': id,
            style: { flex: 1, minWidth: 0, fontSize: '0.66rem', color: C.muted, fontVariantNumeric: 'tabular-nums', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', textAlign: 'right' },
            children: summary
          })
        ]
      }),
      open
        ? jsx('div', { 'data-slot': 'lane-deck-section-body', 'data-section': id, style: { display: 'flex', flexDirection: 'column', gap: 8, padding: '0 9px 9px', minWidth: 0 }, children })
        : null
    ]
  })
}
