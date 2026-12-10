import { jsx, jsxs } from 'react/jsx-runtime'
import {
  ACCENT,
  BTN,
  C,
  str
} from './aurora-client.js'

export const ROLE_COLOR_MAP = {
  builder: '#3b82f6',
  vetter: '#a855f7',
  shepherd: '#06b6d4',
  judge: '#f59e0b',
  scout: '#22c55e',
  critic: '#ec4899',
  promoter: '#14b8a6',
  intake: '#6366f1',
  manager: '#6366f1',
  accelerate: '#f97316',
  retro: '#10b981'
}

export function roleColor(role) {
  return ROLE_COLOR_MAP[str(role).toLowerCase()] || '#71717a'
}

export function fmtRoleMinutes(mins) {
  const m = Number(mins) || 0
  if (m >= 600) return `${Math.round(m / 60)}h`
  if (m >= 60) return `${(m / 60).toFixed(1)}h`
  if (m > 0) return `${Math.round(m)}m`
  return '0m'
}

export function fmtRoleTokens(tok) {
  const t = Number(tok) || 0
  if (t >= 1_000_000) return `${(t / 1_000_000).toFixed(1)}M`
  if (t >= 1_000) return `${Math.round(t / 1_000)}K`
  return String(Math.round(t))
}

export function roleMetricVal(row, metric) {
  if (!row || typeof row !== 'object') return 0
  if (metric === 'tokens') return Number(row.tokens ?? ((Number(row.input_tokens) || 0) + (Number(row.output_tokens) || 0))) || 0
  if (metric === 'cost') return Number(row.cost_usd ?? row.costUsd ?? 0) || 0
  return Number(row.active_minutes ?? row.activeMinutes ?? 0) || 0
}

export function roleMetricPct(row, metric, totalVal = 0) {
  if (!row || typeof row !== 'object') return 0
  if (metric === 'tokens' && Number.isFinite(Number(row.tokens_pct))) return Number(row.tokens_pct)
  if (metric === 'cost' && Number.isFinite(Number(row.cost_pct))) return Number(row.cost_pct)
  if (metric === 'time' && Number.isFinite(Number(row.time_pct))) return Number(row.time_pct)
  if (totalVal > 0) return Math.round((roleMetricVal(row, metric) / totalVal) * 1000) / 10
  return 0
}

export function RoleMixSparkline({ series = [], metric = 'time', color = '#3b82f6', width = 92, height = 22 }) {
  const pts = Array.isArray(series) ? series : []
  if (pts.length < 2) return null
  const padX = 2
  const padY = 2
  const innerW = width - padX * 2
  const innerH = height - padY * 2
  const vals = pts.map(p => Math.max(0, roleMetricVal(p, metric)))
  const maxV = Math.max(...vals, 0)
  const toX = i => padX + (i / (pts.length - 1)) * innerW
  const toY = v => (maxV > 0 ? padY + innerH - (v / maxV) * innerH : height - padY)
  const linePts = vals.map((v, i) => `${toX(i).toFixed(1)},${toY(v).toFixed(1)}`).join(' ')
  const areaPts = `${padX},${height - padY} ${linePts} ${toX(pts.length - 1).toFixed(1)},${height - padY}`
  return jsxs('svg', {
    'data-slot': 'role-mix-sparkline',
    'data-metric': metric,
    viewBox: `0 0 ${width} ${height}`,
    style: { width, height, display: 'block', flexShrink: 0 },
    children: [
      maxV > 0 ? jsx('polygon', { fill: color, fillOpacity: 0.16, points: areaPts }) : null,
      jsx('polyline', { fill: 'none', stroke: color, strokeWidth: 1.6, strokeOpacity: maxV > 0 ? 0.95 : 0.35, points: linePts })
    ]
  })
}

export function RoleMixPanel({
  roleMix,
  metric = 'time',
  onMetricChange,
  title = 'Work Mix by Role (7d)',
  minimized = false,
  onToggleMinimized = null,
  windowLabel = '7d'
}) {
  const rows = Array.isArray(roleMix?.by_role) ? roleMix.by_role : []
  if (!rows.length) return null
  const totalMetric = rows.reduce((s, r) => s + roleMetricVal(r, metric), 0)
  const totals = roleMix?.totals || {}
  const sorted = [...rows].sort((a, b) => roleMetricVal(b, metric) - roleMetricVal(a, metric))
  const activeRows = sorted.filter(r => (Number(r.runs) || 0) > 0 || roleMetricVal(r, metric) > 0)
  const displayRows = activeRows.length ? activeRows : sorted
  const fullTooltip = displayRows
    .map(r => `${str(r.role)} ${roleMetricPct(r, metric, totalMetric).toFixed(1)}% (${fmtRoleMinutes(r.active_minutes)}, ${fmtRoleTokens(r.tokens)} tok, $${(Number(r.cost_usd) || 0).toFixed(2)})`)
    .join('\n')

  if (minimized) {
    const topInline = displayRows.slice(0, 4)
    return jsxs('div', {
      'data-slot': 'loops-role-mix-panel',
      'data-minimized': 'true',
      style: {
        display: 'flex',
        alignItems: 'center',
        gap: 10,
        padding: '7px 12px',
        borderRadius: 10,
        border: `1px solid ${C.border}`,
        background: 'color-mix(in srgb, var(--foreground) 2%, transparent)',
        fontSize: '0.74rem',
        fontVariantNumeric: 'tabular-nums',
        overflow: 'hidden'
      },
      children: [
        jsxs('button', {
          type: 'button',
          'data-action': 'toggle-role-mix-minimize',
          'aria-expanded': 'false',
          onClick: () => onToggleMinimized?.(),
          style: {
            display: 'inline-flex',
            alignItems: 'center',
            gap: 5,
            background: 'transparent',
            border: 'none',
            padding: 0,
            color: 'var(--foreground)',
            fontWeight: 700,
            fontSize: '0.78rem',
            cursor: 'pointer',
            whiteSpace: 'nowrap',
            flexShrink: 0
          },
          children: [
            jsx('span', { style: { color: C.muted, fontSize: '0.72rem' }, children: '▸' }),
            jsx('span', { children: title })
          ]
        }),
        jsxs('div', {
          'data-slot': 'role-mix-stacked-bar',
          title: fullTooltip,
          style: { display: 'flex', flex: '0 1 160px', minWidth: 72, height: 7, borderRadius: 999, overflow: 'hidden', background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', gap: 1 },
          children: displayRows.map(r => {
            const pct = roleMetricPct(r, metric, totalMetric)
            if (pct <= 0) return null
            return jsx('div', {
              title: `${str(r.role)}: ${pct.toFixed(1)}%`,
              style: { width: `${pct}%`, minWidth: 2, height: '100%', background: roleColor(r.role) }
            }, str(r.role))
          })
        }),
        jsx('div', {
          'data-slot': 'role-mix-inline-summary',
          title: fullTooltip,
          style: { display: 'inline-flex', alignItems: 'center', gap: 8, color: C.muted, fontSize: '0.7rem', overflow: 'hidden', whiteSpace: 'nowrap', textOverflow: 'ellipsis', flex: 1, minWidth: 0 },
          children: topInline.map(r => {
            const pct = roleMetricPct(r, metric, totalMetric)
            const pctStr = pct >= 10 ? `${Math.round(pct)}%` : `${pct.toFixed(1)}%`
            return jsxs('span', {
              style: { display: 'inline-flex', alignItems: 'center', gap: 4, flexShrink: 0 },
              children: [
                jsx('span', { style: { width: 6, height: 6, borderRadius: '50%', background: roleColor(r.role) } }),
                jsx('span', { children: `${str(r.role)} ${pctStr}` })
              ]
            }, str(r.role))
          })
        }),
        jsx('span', {
          style: { fontSize: '0.7rem', color: C.muted, whiteSpace: 'nowrap', flexShrink: 0 },
          children: `${fmtRoleMinutes(totals.active_minutes)} · ${fmtRoleTokens(totals.tokens)} tok · $${(Number(totals.cost_usd) || 0).toFixed(2)} · ${Number(totals.runs) || 0} runs`
        })
      ]
    })
  }

  return jsxs('div', {
    'data-slot': 'loops-role-mix-panel',
    'data-minimized': 'false',
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 10,
      padding: 12,
      borderRadius: 10,
      border: `1px solid ${C.border}`,
      background: 'color-mix(in srgb, var(--foreground) 2%, transparent)'
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 8 },
        children: [
          onToggleMinimized
            ? jsxs('button', {
                type: 'button',
                'data-action': 'toggle-role-mix-minimize',
                'aria-expanded': 'true',
                onClick: () => onToggleMinimized?.(),
                style: {
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 5,
                  background: 'transparent',
                  border: 'none',
                  padding: 0,
                  color: 'var(--foreground)',
                  fontWeight: 700,
                  fontSize: '0.82rem',
                  cursor: 'pointer'
                },
                children: [
                  jsx('span', { style: { color: C.muted, fontSize: '0.72rem' }, children: '▾' }),
                  jsx('span', { children: title })
                ]
              })
            : jsx('strong', { style: { fontSize: '0.82rem' }, children: title }),
          jsx('span', {
            style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
            children: `${fmtRoleMinutes(totals.active_minutes)} · ${fmtRoleTokens(totals.tokens)} tok · $${(Number(totals.cost_usd) || 0).toFixed(2)} · ${Number(totals.runs) || 0} runs`
          }),
          jsxs('div', {
            style: { marginLeft: 'auto', display: 'inline-flex', gap: 4 },
            children: [
              { id: 'time', label: 'Time' },
              { id: 'tokens', label: 'Tokens' },
              { id: 'cost', label: 'Cost' }
            ].map(opt =>
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-role-metric': opt.id,
                'aria-pressed': metric === opt.id ? 'true' : 'false',
                style: {
                  height: 22,
                  padding: '0 8px',
                  fontSize: '0.7rem',
                  ...(metric === opt.id ? ACCENT : {})
                },
                onClick: () => onMetricChange?.(opt.id),
                children: opt.label
              }, opt.id)
            )
          })
        ]
      }),

      // Stacked proportional bar
      jsxs('div', {
        'data-slot': 'role-mix-stacked-bar',
        title: fullTooltip,
        style: { display: 'flex', height: 8, borderRadius: 999, overflow: 'hidden', background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', gap: 1 },
        children: displayRows.map(r => {
          const pct = roleMetricPct(r, metric, totalMetric)
          if (pct <= 0) return null
          return jsx('div', {
            title: `${str(r.role)}: ${pct.toFixed(1)}%`,
            style: { width: `${pct}%`, minWidth: 3, height: '100%', background: roleColor(r.role) }
          }, str(r.role))
        })
      }),

      // Per-role grid with consistent columns (Role | Share | Bar | Trend | Time | Tokens | Cost | Runs)
      (() => {
        const ROLE_GRID_COLS = 'minmax(110px, 1fr) 52px 96px 96px 64px 86px 76px 74px'
        return jsx('div', {
          style: { overflowX: 'auto' },
          children: jsxs('div', {
            'data-slot': 'role-mix-grid',
            style: { display: 'flex', flexDirection: 'column', minWidth: 640 },
            children: [
              jsxs('div', {
                'data-slot': 'role-mix-header',
                style: {
                  display: 'grid',
                  gridTemplateColumns: ROLE_GRID_COLS,
                  alignItems: 'center',
                  columnGap: 10,
                  padding: '2px 0 6px',
                  borderBottom: `1px solid ${C.border}`,
                  fontSize: '0.65rem',
                  fontWeight: 650,
                  textTransform: 'uppercase',
                  letterSpacing: '0.03em',
                  color: C.muted
                },
                children: [
                  jsx('span', { children: 'Role' }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Share' }),
                  jsx('span', { children: 'Bar' }),
                  jsx('span', { children: `${windowLabel} Trend` }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Time' }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Tokens' }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Cost' }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Runs' })
                ]
              }),
              ...displayRows.map(r => {
                const rName = str(r.role)
                const col = roleColor(rName)
                const pct = roleMetricPct(r, metric, totalMetric)
                const hasSpark = Array.isArray(r.series) && r.series.length >= 2
                return jsxs('div', {
                  'data-slot': 'role-mix-row',
                  'data-role': rName,
                  style: {
                    display: 'grid',
                    gridTemplateColumns: ROLE_GRID_COLS,
                    alignItems: 'center',
                    columnGap: 10,
                    padding: '6px 0',
                    borderBottom: `1px solid color-mix(in srgb, ${C.border} 45%, transparent)`,
                    fontSize: '0.75rem',
                    fontVariantNumeric: 'tabular-nums'
                  },
                  children: [
                    jsxs('div', {
                      style: { display: 'inline-flex', alignItems: 'center', gap: 6, minWidth: 0 },
                      children: [
                        jsx('span', { style: { width: 8, height: 8, borderRadius: '50%', background: col, flexShrink: 0 } }),
                        jsx('span', { style: { fontWeight: 650, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: rName })
                      ]
                    }),
                    jsx('span', {
                      'data-slot': 'role-mix-pct',
                      style: { textAlign: 'right', fontWeight: 700, color: pct > 0 ? 'var(--foreground)' : C.muted },
                      children: `${pct.toFixed(1)}%`
                    }),
                    jsx('div', {
                      style: { width: '100%', height: 6, borderRadius: 999, overflow: 'hidden', background: 'color-mix(in srgb, var(--foreground) 10%, transparent)' },
                      children: jsx('div', { style: { width: `${Math.min(100, pct)}%`, height: '100%', background: col } })
                    }),
                    hasSpark
                      ? jsx(RoleMixSparkline, { series: r.series, metric, color: col, width: 92, height: 22 })
                      : jsx('span', { style: { width: 92, fontSize: '0.65rem', color: C.muted, textAlign: 'center' }, children: '—' }),
                    jsx('span', { style: { textAlign: 'right', fontSize: '0.72rem', color: metric === 'time' ? 'var(--foreground)' : C.muted, fontWeight: metric === 'time' ? 650 : 400, whiteSpace: 'nowrap' }, children: fmtRoleMinutes(r.active_minutes) }),
                    jsx('span', { style: { textAlign: 'right', fontSize: '0.72rem', color: metric === 'tokens' ? 'var(--foreground)' : C.muted, fontWeight: metric === 'tokens' ? 650 : 400, whiteSpace: 'nowrap' }, children: `${fmtRoleTokens(r.tokens)} tok` }),
                    jsx('span', { style: { textAlign: 'right', fontSize: '0.72rem', color: metric === 'cost' ? 'var(--foreground)' : C.muted, fontWeight: metric === 'cost' ? 650 : 400, whiteSpace: 'nowrap' }, children: `$${(Number(r.cost_usd) || 0).toFixed(2)}` }),
                    jsx('span', { style: { textAlign: 'right', fontSize: '0.72rem', color: C.muted, whiteSpace: 'nowrap' }, children: `${Number(r.runs) || 0} runs` })
                  ]
                }, rName)
              })
            ]
          })
        })
      })()
    ]
  })
}
