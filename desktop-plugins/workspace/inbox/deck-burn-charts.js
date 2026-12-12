import { jsx, jsxs } from 'react/jsx-runtime'
import { C, str } from './aurora-client.js'

export function LoopsBurnChart({ series = [], mode = 'burn', height = 76 }) {
  const pts = Array.isArray(series) ? series : []
  const W = 900
  const H = Math.max(64, Number(height) || 76)
  const padL = 12
  const padR = 10
  const padT = 8
  const padB = 10
  const innerW = W - padL - padR
  const innerH = H - padT - padB
  if (!pts.length) {
    return jsx('div', {
      'data-slot': 'loops-burn-chart-empty',
      style: { padding: 10, textAlign: 'center', fontSize: '0.74rem', color: C.muted, border: `1px dashed ${C.border}`, borderRadius: 6 },
      children: 'No burnup / velocity series yet for this loop.'
    })
  }
  if (mode === 'velocity') {
    const maxV = Math.max(1, ...pts.map(p => Number(p.closedWindow ?? p.velocity ?? p.delta ?? p.settled_12h ?? 0) || 0))
    const barW = Math.max(6, Math.floor(innerW / pts.length) - 4)
    return jsxs('svg', {
      'data-slot': 'loops-burn-svg',
      'data-mode': 'velocity',
      viewBox: `0 0 ${W} ${H}`,
      preserveAspectRatio: 'none',
      style: { width: '100%', height: H, display: 'block' },
      children: [
        jsx('line', { x1: padL, y1: H - padB, x2: W - padR, y2: H - padB, stroke: 'currentColor', strokeOpacity: 0.2 }),
        ...pts.map((p, i) => {
          const val = Number(p.closedWindow ?? p.velocity ?? p.delta ?? p.settled_12h ?? 0) || 0
          const added = Number(p.addedWindow ?? 0) || 0
          const bh = Math.round((val / maxV) * innerH)
          const x = padL + Math.round((i / pts.length) * innerW) + 2
          const y = H - padB - bh
          return jsxs('g', {
            children: [
              jsx('rect', { x, y, width: barW, height: Math.max(2, bh), rx: 3, fill: '#3b82f6', fillOpacity: 0.85 }),
              jsx('title', { children: `${str(p.label || p.ts || i)}: ${val} closed${added ? ` / +${added} added` : ''}` })
            ]
          }, i)
        })
      ]
    })
  }
  const ptScope = p => Number(p.scope ?? p.total ?? 0) || 0
  const ptDone = p => Number(p.done ?? p.settled ?? 0) || 0
  const ptRem = p => Number(p.rem ?? p.remaining ?? Math.max(0, ptScope(p) - ptDone(p))) || 0
  const maxY = Math.max(1, ...pts.map(p => Math.max(ptScope(p), ptDone(p), ptRem(p))))
  const toX = i => padL + (pts.length <= 1 ? innerW / 2 : (i / (pts.length - 1)) * innerW)
  const toY = v => padT + innerH - (Math.max(0, Number(v) || 0) / maxY) * innerH
  const settledLine = pts.map((p, i) => `${toX(i).toFixed(1)},${toY(ptDone(p)).toFixed(1)}`).join(' ')
  const remainingLine = pts.map((p, i) => `${toX(i).toFixed(1)},${toY(ptRem(p)).toFixed(1)}`).join(' ')
  const areaPts = `${toX(0).toFixed(1)},${H - padB} ${settledLine} ${toX(pts.length - 1).toFixed(1)},${H - padB}`
  return jsxs('svg', {
    'data-slot': 'loops-burn-svg',
    'data-mode': 'burn',
    viewBox: `0 0 ${W} ${H}`,
    preserveAspectRatio: 'none',
    style: { width: '100%', height: H, display: 'block' },
    children: [
      jsx('line', { x1: padL, y1: H - padB, x2: W - padR, y2: H - padB, stroke: 'currentColor', strokeOpacity: 0.2 }),
      jsx('polygon', { fill: '#22c55e', fillOpacity: 0.08, points: areaPts }),
      jsx('polyline', { fill: 'none', stroke: '#22c55e', strokeWidth: 2, vectorEffect: 'non-scaling-stroke', points: settledLine }),
      jsx('polyline', { fill: 'none', stroke: '#f59e0b', strokeWidth: 1.8, strokeDasharray: '4 3', vectorEffect: 'non-scaling-stroke', points: remainingLine })
    ]
  })
}

const LOOP_WINDOW_MS = {
  '1h': 3_600_000,
  '1d': 86_400_000,
  '7d': 7 * 86_400_000,
  '30d': 30 * 86_400_000
}

export function filterBurnSeriesByWindow(series, win = '7d') {
  const pts = Array.isArray(series) ? series : []
  if (pts.length < 2) return pts
  const windowMs = LOOP_WINDOW_MS[str(win)]
  if (!windowMs) return pts
  const isValidT = v => (typeof v === 'number' || (typeof v === 'string' && v.trim() !== '')) && Number.isFinite(Number(v))
  const stamped = pts
    .filter(p => p && typeof p === 'object' && isValidT(p.t))
    .sort((a, b) => Number(a.t) - Number(b.t))
  if (stamped.length < 2) return pts
  const latestT = Number(stamped[stamped.length - 1].t)
  const cutoff = latestT - windowMs
  const inWin = stamped.filter(p => Number(p.t) >= cutoff)
  if (inWin.length >= 2) return inWin
  const before = stamped.filter(p => Number(p.t) < cutoff)
  if (inWin.length === 1 && before.length >= 1) return [before[before.length - 1], inWin[0]]
  return stamped.slice(-2)
}

export function LoopsMiniSparkline({ series = [], windowLabel = '' }) {
  const pts = Array.isArray(series) ? series : []
  if (pts.length < 2) return null
  const W = 240
  const H = 40
  const padX = 4
  const padY = 4
  const innerW = W - padX * 2
  const innerH = H - padY * 2
  const ptScope = p => Number(p.scope ?? p.total ?? 0) || 0
  const ptDone = p => Number(p.done ?? p.settled ?? 0) || 0
  const ptRem = p => Number(p.rem ?? p.remaining ?? Math.max(0, ptScope(p) - ptDone(p))) || 0
  const maxY = Math.max(1, ...pts.map(p => Math.max(ptScope(p), ptDone(p), ptRem(p))))
  const toX = i => padX + (i / (pts.length - 1)) * innerW
  const toY = v => padY + innerH - (Math.max(0, Number(v) || 0) / maxY) * innerH
  const donePts = pts.map((p, i) => `${toX(i).toFixed(1)},${toY(ptDone(p)).toFixed(1)}`).join(' ')
  const remPts = pts.map((p, i) => `${toX(i).toFixed(1)},${toY(ptRem(p)).toFixed(1)}`).join(' ')
  const areaPts = `${padX},${H - padY} ${donePts} ${toX(pts.length - 1).toFixed(1)},${H - padY}`
  return jsxs('svg', {
    'data-slot': 'loop-mini-sparkline',
    'data-window': windowLabel || undefined,
    viewBox: `0 0 ${W} ${H}`,
    style: { width: '100%', height: 40, display: 'block' },
    children: [
      jsx('polygon', { fill: '#22c55e', fillOpacity: 0.1, points: areaPts }),
      jsx('polyline', { fill: 'none', stroke: '#f59e0b', strokeWidth: 1.3, strokeOpacity: 0.75, strokeDasharray: '3 2', points: remPts }),
      jsx('polyline', { fill: 'none', stroke: '#22c55e', strokeWidth: 1.8, points: donePts })
    ]
  })
}
