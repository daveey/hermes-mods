import { jsx, jsxs } from 'react/jsx-runtime'
import { C } from './aurora-client.js'
import { workerLabel } from './client-fleet-projection.js'

/** Worker strip from the canonical fleet projection; unavailable is stated, never inferred. */
export function renderFleetStrip({ fleet, slotName, pad = '2px 7px', labelSize = '0.65rem', fontSize = '0.7rem', gap = 6 }) {
  const t = fleet?.totals
  const chip = (key, children, title) => jsx('span', {
    style: { padding: pad, borderRadius: 6, border: `1px solid ${C.border}`, fontVariantNumeric: 'tabular-nums' },
    title,
    children
  }, key)
  const kids = fleet?.available
    ? [
        ...fleet.workers.map(w => chip(w.name, workerLabel(w),
          `${w.busy} busy of ${w.schedulable} schedulable slots${w.waiting != null ? ` · ${w.waiting} waiting ready cards` : ''}${w.troubleReason ? ` · ${w.troubleReason}` : ''}`)),
        t?.unmatchedReady ? chip('unmatched', `${t.unmatchedReady} unmatched ready`, 'Ready cards no worker can take') : null
      ]
    : [chip('unavailable', 'unavailable', `Fleet capacity unavailable: ${fleet?.reason || 'not_loaded'}`)]
  return jsxs('div', {
    'data-slot': slotName,
    'data-fleet-state': fleet?.available ? 'ready' : 'unavailable',
    style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap, fontSize, color: C.muted },
    children: [
      jsx('span', { style: { fontWeight: 650, textTransform: 'uppercase', fontSize: labelSize, marginRight: 2 }, children: 'Fleet:' }),
      ...kids
    ]
  })
}
