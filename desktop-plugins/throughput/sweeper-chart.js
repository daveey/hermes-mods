// Compression and sweeper source presentation.
import { createElement as h, useState } from 'react'
import { validSweeper } from './snapshots.js'
import { fmt, timeLabel } from './series.js'
import { Seg, W } from './charts.js'
import { VALUE_AMBER, VALUE_GREEN } from './constants.js'
import { GrafanaLink, SWEEPER_GRAFANA_UID } from './grafana.js'
// Hermes's own context compression/session rotation and the external Antigravity (agy-sweeper) supervisor are separate
// systems that happen to share one /v1/sweeper payload, so each gets its own card: one never hides the other's outage.
const SWEEPER_SOURCES = {
  hermes: {
    chart: 'compression',
    title: 'Hermes Compression',
    aria: 'Hermes context compression and session rotation',
    modes: [['combined', 'Both'], ['tokens', 'Tokens'], ['activity', 'Events']],
    actions: [
      ['hermes_compaction', 'Compact', '#d982f0'],
      ['session_rotate', 'Session rotate', '#5fd4e6']
    ],
    tokens: [
      ['hermes_compacted', 'Compacted', '#d982f0'],
      ['hermes_rotated', 'Rotated', '#5fd4e6']
    ],
    sweeps: false,
    staged: false
  },
  agy: {
    chart: 'agy-sweeper',
    title: 'Antigravity Sweeper',
    aria: 'Antigravity agy-sweeper activity',
    modes: [['combined', 'Both'], ['tokens', 'Tokens'], ['activity', 'Sweeps']],
    actions: [
      ['prestage_handoff', 'Handoff', '#7aa2ff'],
      ['auto_resume_transient', 'Resume', '#3ddc97'],
      ['completion_nudge', 'Nudge', '#f59e0b'],
      ['auto_rotate_session', 'Rotate', '#c9d36a'],
      ['model_fallback_503', '503 fallback', '#ef7b7b']
    ],
    tokens: [['agy_rotated', 'Rotated', '#3ddc97']],
    sweeps: true,
    staged: true
  }
}
const SWH = 114
const sumArr = (a) => (a || []).reduce((acc, v) => acc + (v || 0), 0)

// True when the payload carries any Antigravity sweeper signal; a host that never ran agy-sweeper shows no card.
export function hasAgySweeper(sweeper) {
  if (!validSweeper(sweeper)) return false
  const sum = sweeper.summary || {}
  if (sum.agy_up || (sum.sweeps_total || 0) > 0 || (sum.agy_prestaged_tokens || 0) > 0) return true
  if ((sweeper.sweeps || []).some((v) => v > 0)) return true
  return SWEEPER_SOURCES.agy.actions.some(([k]) => (sweeper.actions?.[k] || []).some((v) => v > 0)) ||
    SWEEPER_SOURCES.agy.tokens.some(([k]) => (sweeper.tokens?.[k] || []).some((v) => v > 0))
}

function sweeperKpis(source, sweeper, view) {
  const sum = sweeper.summary || {}
  const tile = (key, label, val, sub, pos = false) => h('div', { key, className: 'hermes-tp-swkpi', 'data-swkpi': key },
    h('span', { className: 'hermes-tp-kpi-lbl' }, label),
    h('span', { className: `hermes-tp-swkpi-val${pos ? ' is-pos' : ''}` }, val),
    h('span', { className: 'hermes-tp-kpi-sub' }, sub))
  if (source === 'hermes') {
    const comp = sumArr(sweeper.tokens?.hermes_compacted)
    const rot = sumArr(sweeper.tokens?.hermes_rotated)
    const compSess = sum.hermes_compaction_sessions_affected || 0
    const rotSess = sum.hermes_rotation_sessions_affected || 0
    const events = sumArr(sweeper.actions?.hermes_compaction) + sumArr(sweeper.actions?.session_rotate)
    return [
      tile('compacted', 'Reclaimed', `${fmt(comp + rot)} tok`, `${fmt(comp)} compact \u00b7 ${fmt(rot)} rotate`, true),
      tile('events', 'Events', String(Math.round(events)), `in ${view.range} \u00b7 ${sum.compactions_total ?? 0}c / ${sum.rotations_total ?? 0}r all-time`),
      tile('sessions', 'Sessions Affected', `${compSess + rotSess}`, `${compSess} compact \u00b7 ${rotSess} rotate`),
      tile('hits', 'Hits / Session', sum.hermes_hits_avg != null ? `avg ${Number(sum.hermes_hits_avg).toFixed(1)}` : '0', `max ${sum.hermes_hits_max || 0}x`)
    ]
  }
  const up = !!sum.agy_up
  const agyActions = SWEEPER_SOURCES.agy.actions.reduce((acc, [k]) => acc + sumArr(sweeper.actions?.[k]), 0)
  return [
    tile('status', 'Status', up ? 'Up' : 'Down',
      sum.last_sweep_duration_s ? `last sweep ${Number(sum.last_sweep_duration_s).toFixed(1)}s` : 'no recent sweep', up),
    tile('cadence', 'Sweep Cadence',
      sum.sweep_interval_s ? `every ${Math.round(sum.sweep_interval_s)}s` : (sum.sweeps_in_window > 0 ? `${fmt(sum.sweeps_in_window)} sweeps` : '\u2013'),
      `${fmt(sum.sweeps_in_window ?? 0)} in ${view.range} \u00b7 ${sum.sessions_monitored ?? 0} live`),
    tile('sessions', 'Sessions Affected', `${sum.agy_sessions_affected ?? 0}`, `${Math.round(agyActions)} actions in ${view.range}`),
    tile('hits', 'Hits / Session', sum.agy_hits_avg != null ? `avg ${Number(sum.agy_hits_avg).toFixed(1)}` : '0', `max ${sum.agy_hits_max || 0}x`)
  ]
}

export function SweeperChart({ sweeper, view, source = 'hermes', syncIdx = null, onSyncIdx = null }) {
  const [mode, setMode] = useState('combined')
  const [hover, setHover] = useState(null)
  if (!validSweeper(sweeper) || !sweeper.has_series) return null
  const spec = SWEEPER_SOURCES[source] || SWEEPER_SOURCES.hermes

  const t0 = sweeper.since, bs = sweeper.bucket_s
  const sweeps = spec.sweeps ? (sweeper.sweeps || []) : []
  const len = Math.max((sweeper.sweeps || []).length, 2)
  const sum = sweeper.summary || {}
  const x = (i) => (i / Math.max(len - 1, 1)) * W
  const topPad = 14, botPad = 16
  const mid = SWH - botPad
  const series = (specs, from) => specs
    .map(([k, label, color]) => ({ key: k, label, color, v: Array.from({ length: len }, (_, i) => from?.[k]?.[i] || 0) }))
    .filter((s) => s.v.some((v) => v > 0))

  const tokLayers = series(spec.tokens, sweeper.tokens)
  const tokSavedBucket = Array.from({ length: len }, (_, i) => tokLayers.reduce((acc, s) => acc + s.v[i], 0))
  const tokPrestaged = Array.from({ length: len }, (_, i) => (spec.staged ? sweeper.tokens?.agy_prestaged?.[i] || 0 : 0))
  const actionSeries = series(spec.actions, sweeper.actions)
  const actionTotal = Array.from({ length: len }, (_, i) => actionSeries.reduce((acc, s) => acc + s.v[i], 0))

  const actMax = Math.max(...sweeps, ...actionTotal, 1)
  const tokMax = Math.max(...tokSavedBucket, ...tokPrestaged, 1)
  const yAct = (v) => mid - (v / actMax) * (mid - topPad)
  const yTok = (v) => mid - (v / tokMax) * (mid - topPad)
  const line = (arr, yFn) => arr.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${yFn(v).toFixed(1)}`).join('')

  const paths = []
  const stackArea = (layers, yFn, opacity) => {
    let base = new Array(len).fill(0)
    for (const l of layers) {
      const top = base.map((b, i) => b + (l.v[i] || 0))
      const d = 'M' + top.map((v, i) => `${x(i).toFixed(1)},${yFn(v).toFixed(1)}`).join('L') + 'L' +
        base.map((_, j) => `${x(len - 1 - j).toFixed(1)},${yFn(base[len - 1 - j]).toFixed(1)}`).join('L') + 'Z'
      paths.push(h('path', { key: `sw-${l.key}`, d, fill: l.color, fillOpacity: opacity, 'data-sweeper-layer': l.key }))
      base = top
    }
  }
  const stagedLine = (w) => {
    if (tokPrestaged.some((v) => v > 0)) {
      paths.push(h('path', { key: 'pre-line', 'data-line': 'agy-prestaged', d: line(tokPrestaged, yTok), fill: 'none', stroke: VALUE_AMBER, strokeWidth: w, strokeDasharray: '3 3', vectorEffect: 'non-scaling-stroke' }))
    }
  }

  if (mode === 'tokens') {
    stackArea(tokLayers, yTok, 0.65)
    stagedLine(1.45)
  } else {
    if (sweeps.some((v) => v > 0)) {
      const dSw = line(sweeps, yAct)
      paths.push(h('path', { key: 'sw-area', d: `${dSw}L${x(len - 1).toFixed(1)},${mid.toFixed(1)}L${x(0).toFixed(1)},${mid.toFixed(1)}Z`, fill: '#7aa2ff', fillOpacity: 0.12 }))
      paths.push(h('path', { key: 'sw-line', 'data-line': 'sweeps', d: dSw, fill: 'none', stroke: '#7aa2ff', strokeOpacity: 0.72, strokeWidth: 1.3, vectorEffect: 'non-scaling-stroke' }))
    }
    stackArea(actionSeries, yAct, 0.78)
    if (mode === 'combined') {
      if (tokSavedBucket.some((v) => v > 0)) {
        paths.push(h('path', { key: 'tok-saved-line', 'data-line': 'tokens-reclaimed', d: line(tokSavedBucket, yTok), fill: 'none', stroke: VALUE_GREEN, strokeWidth: 1.75, vectorEffect: 'non-scaling-stroke' }))
      }
      stagedLine(1.35)
    }
  }

  const onMove = (e) => {
    const r = e.currentTarget.getBoundingClientRect()
    if (!r.width) return
    const i = Math.round(((e.clientX - r.left) / r.width) * (len - 1))
    const vh = typeof window === 'undefined' ? 0 : window.innerHeight || 0
    const upDir = vh > 0 && r.top + r.height / 2 > vh / 2
    if (i >= 0 && i < len) {
      setHover({ i, px: e.clientX - r.left, w: r.width, up: upDir })
      onSyncIdx?.(i)
    } else {
      setHover(null)
      onSyncIdx?.(null)
    }
  }
  const onLeave = () => { setHover(null); onSyncIdx?.(null) }
  const activeIdx = hover ? hover.i : (syncIdx != null && syncIdx >= 0 && syncIdx < len ? syncIdx : null)
  const ticksAxis = [0, Math.floor(len / 2), len - 1]
  const actLabel = spec.sweeps ? 'sweeps/actions' : 'events'

  const headline = source === 'hermes'
    ? [fmt((sum.hermes_compacted_tokens_total ?? 0) + (sum.hermes_rotated_tokens_total ?? 0)), 'tok saved']
    : [fmt(sum.agy_prestaged_tokens ?? 0), `tok staged (${sum.agy_prestaged_handoffs || 0})`]

  return h('section', { className: 'hermes-tp-chart hermes-tp-card hermes-tp-swchart', 'data-chart': spec.chart },
    h('div', { className: 'hermes-tp-chead' },
      h('h3', null, spec.title),
      h('span', { className: 'hermes-tp-now' },
        h('span', { className: `hermes-tp-big${source === 'hermes' ? ' is-pos' : ''}`, 'data-now': `${spec.chart}-headline` }, headline[0]),
        h('span', { className: 'hermes-tp-lbl' }, headline[1])),
      source === 'agy' && !sum.agy_up ? h('span', { className: 'hermes-tp-ovbadge', 'data-sweeper-down': '' }, 'down') : null,
      source === 'agy' && (sum.agy_rotated_tokens_total || 0) > 0 ? h('span', { className: 'hermes-tp-ovbadge', 'data-sweeper-rotated': '' },
        `${fmt(sum.agy_rotated_tokens_total)} rotated`) : null,
      h('span', { className: 'hermes-tp-chead-right' },
        h('span', { className: 'hermes-tp-grafinline' }, h(GrafanaLink, { uid: SWEEPER_GRAFANA_UID, label: 'Grafana ↗' })),
        h(Seg, { label: `${spec.title} chart mode`, value: mode, options: spec.modes.map(([k]) => k), onPick: setMode, render: (k) => spec.modes.find(([id]) => id === k)?.[1] || k }))),
    h('div', { className: 'hermes-tp-swkpis', 'data-slot': 'sweeper-kpis' }, sweeperKpis(source, sweeper, view)),
    h('div', { className: 'hermes-tp-plot', onMouseMove: onMove, onMouseLeave: onLeave },
      h('svg', { viewBox: `0 0 ${W} ${SWH}`, preserveAspectRatio: 'none', height: SWH, width: '100%', role: 'img', 'aria-label': spec.aria },
        h('line', { x1: 0, x2: W, y1: topPad + (mid - topPad) * 0.5, y2: topPad + (mid - topPad) * 0.5, className: 'hermes-tp-grid' }),
        h('line', { x1: 0, x2: W, y1: mid, y2: mid, stroke: 'var(--ui-stroke-secondary, #2a2f39)' }),
        paths,
        h('text', { x: 2, y: 11, className: 'hermes-tp-axis' },
          mode === 'tokens' ? `tokens \u2191 peak ${fmt(tokMax)}` : `${actLabel} \u2191 peak ${fmt(actMax)}`),
        mode === 'combined' && tokMax > 1 ? h('text', { x: W - 2, y: 11, textAnchor: 'end', className: 'hermes-tp-axis hermes-tp-axis-amber' },
          `tok peak ${fmt(tokMax)}`) : null,
        activeIdx != null ? h('line', { x1: x(activeIdx), x2: x(activeIdx), y1: 0, y2: SWH - 12, stroke: 'var(--ui-text-secondary, #8a909c)', strokeWidth: 0.9, strokeDasharray: hover ? undefined : '2 2' }) : null),
      h('div', { className: 'hermes-tp-ticks' }, ticksAxis.map((i, idx) => h('span', { key: idx }, timeLabel(t0 + i * bs, view.range)))),
      hover ? h('div', {
        className: 'hermes-tp-tip', role: 'tooltip',
        style: {
          ...(hover.px > hover.w / 2 ? { right: `${hover.w - hover.px + 10}px` } : { left: `${hover.px + 10}px` }),
          ...(hover.up ? { bottom: '16px' } : { top: '4px' })
        }
      },
        h('div', { className: 'hermes-tp-tiptime' }, `${timeLabel(t0 + hover.i * bs, view.range)} (${bs / 60}m)`),
        spec.sweeps ? h('div', { className: 'hermes-tp-tiprow' },
          h('span', { className: 'hermes-tp-sw', style: { background: '#7aa2ff' } }),
          h('span', null, 'Sweeps'),
          h('span', { className: 'hermes-tp-num' }, fmt(sweeps[hover.i] || 0))) : null,
        actionSeries.filter((s) => s.v[hover.i] > 0).map((s) => h('div', { key: s.key, className: 'hermes-tp-tiprow' },
          h('span', { className: 'hermes-tp-sw', style: { background: s.color } }),
          h('span', null, s.label),
          h('span', { className: 'hermes-tp-num' }, fmt(s.v[hover.i])))),
        tokSavedBucket[hover.i] > 0 ? h('div', { className: 'hermes-tp-tiprow' },
          h('span', { className: 'hermes-tp-sw', style: { background: VALUE_GREEN } }),
          h('span', null, 'Tokens reclaimed'),
          h('span', { className: 'hermes-tp-num is-pos' }, fmt(tokSavedBucket[hover.i]))) : null,
        tokPrestaged[hover.i] > 0 ? h('div', { className: 'hermes-tp-tiprow' },
          h('span', { className: 'hermes-tp-sw', style: { background: VALUE_AMBER } }),
          h('span', null, 'Pre-staged'),
          h('span', { className: 'hermes-tp-num' }, fmt(tokPrestaged[hover.i]))) : null) : null),
    h('div', { className: 'hermes-tp-legend hermes-tp-sublegend', 'aria-label': `${spec.title} series legend` },
      spec.sweeps && mode !== 'tokens' ? h('span', { className: 'hermes-tp-bkey' }, h('span', { className: 'hermes-tp-sw', style: { background: '#7aa2ff' } }), 'Sweeps') : null,
      ...(mode !== 'tokens' ? actionSeries.map((s) => h('span', { key: s.key, className: 'hermes-tp-bkey' },
        h('span', { className: 'hermes-tp-sw', style: { background: s.color } }), s.label)) : []),
      mode !== 'activity' && tokLayers.length ? h('span', { className: 'hermes-tp-bkey' }, h('span', { className: 'hermes-tp-sw', style: { background: VALUE_GREEN } }), 'Tokens reclaimed') : null,
      mode !== 'activity' && tokPrestaged.some((v) => v > 0) ? h('span', { className: 'hermes-tp-bkey' },
        h('span', { className: 'hermes-tp-dash', style: { borderColor: VALUE_AMBER } }), 'Staged') : null))
}