import { jsx, jsxs } from 'react/jsx-runtime'
import {
  ACCENT,
  BTN,
  C,
  str
} from './aurora-client.js'
import { LoopsBurnChart } from './deck-burn-charts.js'
import { WaitingGraphBadge } from './deck-dag.js'
import { buildLaneMilestoneRows } from './deck-lane-progress-model.js'
import { extractPrNum, loopToneColor } from './deck-status.js'

export function renderProgressTab({
  settled,
  total,
  pct,
  running,
  inCiCount,
  maxConc,
  mqCount,
  prCiCount,
  cbTripped,
  nextGate,
  nextGateKey,
  store,
  nextGateHumanHold,
  nextGateUnblocks,
  nextGateGroups,
  setEtaMode,
  etaMode,
  etaDisplay,
  addSoak,
  setAddSoak,
  soakDays,
  rootBlockers,
  chartMode,
  setChartMode,
  telemetry,
  groups,
  view,
  inFlight,
  cardSt,
  cardRc,
  cardMr,
  cardPr,
  cardWait,
  cardWk,
  attention
}) {
  return jsxs('div', {
    'data-slot': 'loops-tab-progress',
    style: { display: 'flex', flexDirection: 'column', gap: 8 },
    children: [
      // 4 Compact KPI Cards
      jsxs('div', {
        'data-slot': 'loops-kpi-grid',
        style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 6 },
        children: [
          // KPI 1: Cards Settled (3-segment bar)
          jsxs('div', {
            'data-slot': 'kpi-cards-settled',
            style: { padding: '6px 9px', borderRadius: 7, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 3 },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 6 },
                children: [
                  jsx('span', { style: { fontSize: '0.64rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: 'Cards Settled' }),
                  jsx('span', { style: { fontSize: '0.92rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: `${settled}/${total} (${pct}%)` })
                ]
              }),
              jsxs('div', {
                'data-slot': 'settled-3seg-bar',
                style: { display: 'flex', height: 5, borderRadius: 999, overflow: 'hidden', background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', marginTop: 2 },
                children: [
                  jsx('div', { style: { width: `${total ? (settled / total) * 100 : 0}%`, background: '#22c55e' } }),
                  jsx('div', { style: { width: `${total ? (running / total) * 100 : 0}%`, background: '#3b82f6' } }),
                  inCiCount > 0 ? jsx('div', { style: { width: `${total ? (inCiCount / total) * 100 : 0}%`, background: '#a855f7' } }) : null
                ]
              })
            ]
          }),
          // KPI 2: Live Execution (Running + PR/CI + CB tripped)
          jsxs('div', {
            'data-slot': 'kpi-live-exec',
            style: { padding: '6px 9px', borderRadius: 7, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 3 },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'baseline', justifyContent: 'space-between', gap: 6 },
                children: [
                  jsx('span', { style: { fontSize: '0.64rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: 'Live Execution' }),
                  jsx('span', { style: { fontSize: '0.92rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: `${running}/${maxConc} active` })
                ]
              }),
              jsxs('div', {
                style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, fontSize: '0.68rem', fontVariantNumeric: 'tabular-nums' },
                children: [
                  jsx('span', {
                    'data-slot': 'kpi-running-count',
                    style: { color: running > 0 ? '#3b82f6' : C.muted, fontWeight: 600 },
                    children: `${running} running`
                  }),
                  jsx('span', { style: { color: C.muted }, children: '·' }),
                  jsx('span', {
                    'data-slot': 'kpi-ci-count',
                    style: { color: inCiCount > 0 ? '#a855f7' : C.muted, fontWeight: 600 },
                    children: mqCount > 0 && prCiCount > 0
                      ? `${prCiCount} PR/CI · ${mqCount} MQ`
                      : (mqCount > 0 ? `${inCiCount} in PR/CI (${mqCount} MQ)` : `${inCiCount} in PR/CI`)
                  }),
                  jsx('span', { style: { color: C.muted }, children: '·' }),
                  jsx('span', { style: { color: cbTripped > 0 ? '#f59e0b' : C.muted }, children: cbTripped > 0 ? `${cbTripped} CB tripped` : '0 CB tripped' })
                ]
              })
            ]
          }),
          // KPI 3: Clickable Next Fan-Out Gate
          jsxs('button', {
            type: 'button',
            'data-slot': 'kpi-next-gate',
            'data-action': 'jump-next-gate',
            onClick: () => {
              if (nextGate && nextGateKey) {
                store.$selectedDagKey.set(nextGateKey)
                store.$selectedLoopTab.set('dag')
              }
            },
            style: { textAlign: 'left', padding: '6px 9px', borderRadius: 7, border: `1px solid ${nextGate ? 'color-mix(in srgb, #f59e0b 45%, var(--border))' : C.border}`, background: 'transparent', color: 'inherit', cursor: nextGate ? 'pointer' : 'default', display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', gap: 5, fontSize: '0.64rem', color: '#f59e0b', textTransform: 'uppercase', fontWeight: 650 },
                children: [
                  jsx('span', { children: 'Next Fan-Out Gate' }),
                  nextGateHumanHold ? jsx('span', { style: { padding: '0 4px', borderRadius: 999, border: '1px solid #f59e0b', fontSize: '0.58rem' }, children: 'Human Hold' }) : null
                ]
              }),
              jsx('div', { style: { fontSize: '0.76rem', fontWeight: 650, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: nextGate ? str(nextGate.title || nextGateKey) : 'None' }),
              jsx('div', {
                style: { fontSize: '0.66rem', color: C.muted, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
                children: nextGate
                  ? `Unblocks ${nextGateUnblocks} cards${nextGateGroups.length ? ` (${nextGateGroups.join(', ')})` : ''} → DAG`
                  : 'No gated fan-out'
              })
            ]
          }),
          // KPI 4: Est. Code-Complete
          jsxs('div', {
            'data-slot': 'kpi-eta',
            style: { padding: '6px 9px', borderRadius: 7, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 3 },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', fontSize: '0.64rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 },
                children: [
                  jsx('span', { children: 'Est. Code-Complete' }),
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'eta-mode-toggle',
                    style: { height: 16, padding: '0 5px', fontSize: '0.6rem' },
                    onClick: () => setEtaMode(m => (m === 'burst' ? 'rolling' : 'burst')),
                    children: etaMode === 'burst' ? 'Burst' : '72h Rolling'
                  })
                ]
              }),
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                children: [
                  jsx('div', { 'data-slot': 'kpi-eta-value', style: { fontSize: '0.92rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: etaDisplay }),
                  jsxs('label', {
                    style: { display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: '0.66rem', color: C.muted, cursor: 'pointer' },
                    children: [
                      jsx('input', { type: 'checkbox', 'data-action': 'eta-soak-toggle', checked: addSoak, onChange: e => setAddSoak(e.target.checked) }),
                      jsx('span', { children: `Add ${soakDays}d soak` })
                    ]
                  })
                ]
              })
            ]
          })
        ]
      }),

      // Top Transitive Root Blockers (compact)
      rootBlockers.length > 0
        ? jsxs('div', {
            'data-slot': 'loops-root-blockers',
            style: { display: 'flex', flexDirection: 'column', gap: 5, padding: '6px 10px', borderRadius: 7, border: `1px solid ${C.border}` },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
                children: [
                  jsx('strong', { style: { fontSize: '0.74rem' }, children: 'Top Transitive Root Blockers' }),
                  jsx('span', { style: { fontSize: '0.66rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${rootBlockers.length} leaf blocker${rootBlockers.length === 1 ? '' : 's'}` })
                ]
              }),
              jsx('div', {
                style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(230px, 1fr))', gap: 4 },
                children: rootBlockers.map((b, idx) => {
                  const bKey = str(b.nodeKey ?? b.cardId ?? b.id ?? b.key ?? b.card_id)
                  const bTitle = str(b.title || bKey || `Blocker ${idx + 1}`)
                  const bSt = str(b.st ?? b.status ?? 'todo').toLowerCase()
                  const bHold = Boolean(b.hold ?? b.hasHumanHold)
                  const bUnblocks = Number(b.transitiveUnblocks ?? b.fanout ?? b.downstreamCount ?? b.unblocks ?? 0) || 0
                  const bPr = extractPrNum(b)
                  let badgeLabel = bSt
                  let badgeColor = loopToneColor(bSt)
                  if (bHold) {
                    badgeColor = '#ef4444'
                    badgeLabel = typeof b.hold === 'string' && b.hold
                      ? `${bSt} · ${b.hold}`
                      : (bSt === 'triage' ? 'triage · HOLD' : `${bSt} · HOLD`)
                  } else if (bSt === 'scheduled' && b.wait?.kind) {
                    badgeLabel = b.wait.kind === 'merge_queue' ? 'MQ' : str(b.wait.kind)
                  }
                  return jsxs('button', {
                    type: 'button',
                    'data-slot': 'root-blocker-row',
                    'data-action': 'jump-root-blocker',
                    'data-blocker-key': bKey,
                    onClick: () => {
                      if (bKey) {
                        store.$selectedDagKey.set(bKey)
                        store.$selectedLoopTab.set('dag')
                      }
                    },
                    style: {
                      display: 'flex',
                      alignItems: 'center',
                      gap: 5,
                      padding: '3px 7px',
                      borderRadius: 6,
                      border: `1px solid ${bHold ? 'color-mix(in srgb, #ef4444 45%, var(--border))' : C.border}`,
                      background: 'transparent',
                      color: 'inherit',
                      cursor: bKey ? 'pointer' : 'default',
                      textAlign: 'left',
                      fontSize: '0.71rem',
                      minWidth: 0
                    },
                    children: [
                      jsx('span', {
                        'data-slot': 'root-blocker-unblocks',
                        style: { padding: '0 4px', borderRadius: 4, border: `1px solid ${C.border}`, fontWeight: 700, fontSize: '0.63rem', color: bUnblocks >= 3 ? '#f59e0b' : 'var(--foreground)', fontVariantNumeric: 'tabular-nums', flexShrink: 0 },
                        children: `Unblocks ${bUnblocks}`
                      }),
                      jsx('span', {
                        'data-slot': 'root-blocker-badge',
                        style: { padding: '0 5px', borderRadius: 999, border: `1px solid ${badgeColor}`, color: badgeColor, fontSize: '0.61rem', fontWeight: 650, flexShrink: 0 },
                        children: badgeLabel
                      }),
                      bPr ? jsx('span', { style: { fontSize: '0.64rem', color: C.accent, flexShrink: 0 }, children: `#${bPr}` }) : null,
                      jsx('span', { style: { fontWeight: 600, flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: bTitle })
                    ]
                  }, bKey || idx)
                })
              })
            ]
          })
        : null,

      // Dual-Mode SVG Chart (long & compact)
      jsxs('div', {
        'data-slot': 'loops-burn-chart',
        style: { padding: '6px 10px', borderRadius: 7, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 4 },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between' },
            children: [
              jsx('strong', { style: { fontSize: '0.74rem' }, children: chartMode === 'burn' ? 'Burnup + Burndown' : '12h Velocity Bars' }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'chart-mode-toggle',
                style: { height: 20, padding: '0 6px', fontSize: '0.68rem' },
                onClick: () => setChartMode(m => (m === 'burn' ? 'velocity' : 'burn')),
                children: chartMode === 'burn' ? 'Switch to 12h Velocity' : 'Switch to Burnup + Burndown'
              })
            ]
          }),
          jsx(LoopsBurnChart, { series: telemetry.burnSeries, mode: chartMode, height: 76 })
        ]
      }),

      // Clickable Milestone / Subsystem Swimlanes (compact multi-column grid)
      groups.length > 0
        ? jsxs('div', {
            'data-slot': 'loops-swimlanes',
            style: { display: 'flex', flexDirection: 'column', gap: 4 },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                children: [
                  jsx('strong', { style: { fontSize: '0.74rem' }, children: 'Milestone & Subsystem Swimlanes' }),
                  jsx('span', { style: { fontSize: '0.66rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${groups.length}` })
                ]
              }),
              jsx('div', {
                style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))', gap: '4px 6px' },
                children: buildLaneMilestoneRows(view, { includeEmpty: true }).map((ms, idx) =>
                  jsxs('button', {
                    type: 'button',
                    'data-slot': 'loops-swimlane-row',
                    title: `${ms.label}: ${ms.done}/${ms.total} (${ms.pct}%)`,
                    onClick: () => {
                      store.$explorerGroupFilter.set(ms.id)
                      store.$selectedLoopTab.set('explorer')
                    },
                    style: { display: 'flex', alignItems: 'center', gap: 6, padding: '3px 7px', borderRadius: 5, border: `1px solid ${C.border}`, background: 'transparent', color: 'inherit', cursor: 'pointer', fontSize: '0.71rem', minWidth: 0 },
                    children: [
                      jsx('span', { style: { width: 76, flexShrink: 0, textAlign: 'left', fontWeight: 600, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: ms.label }),
                      jsx('div', {
                        style: { flex: 1, minWidth: 36, height: 5, borderRadius: 999, background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', overflow: 'hidden', display: 'flex' },
                        children: [
                          jsx('div', { style: { width: `${ms.donePct}%`, height: '100%', background: '#22c55e' } }, 'done'),
                          ms.runningPct > 0 ? jsx('div', { style: { width: `${ms.runningPct}%`, height: '100%', background: '#3b82f6' } }, 'run') : null,
                          ms.ciQueuePct > 0 ? jsx('div', { style: { width: `${ms.ciQueuePct}%`, height: '100%', background: '#f59e0b' } }, 'ciq') : null
                        ]
                      }),
                      jsx('span', { style: { fontVariantNumeric: 'tabular-nums', color: C.muted, fontSize: '0.66rem', flexShrink: 0, whiteSpace: 'nowrap', textAlign: 'right' }, children: `${ms.done}/${ms.total} (${ms.pct}%)` })
                    ]
                  }, ms.id || idx)
                )
              })
            ]
          })
        : null,

      // In Flight Right Now Feed (compact)
      jsxs('div', {
        'data-slot': 'loops-inflight-feed',
        style: { display: 'flex', flexDirection: 'column', gap: 4 },
        children: [
          jsx('strong', { style: { fontSize: '0.74rem' }, children: `In Flight Right Now (${inFlight.length})` }),
          !inFlight.length
            ? jsx('div', { style: { fontSize: '0.72rem', color: C.muted }, children: 'No cards actively running right now.' })
            : inFlight.map((c, idx) => {
                const cid = str(c.id || c.card_id || idx)
                const st = cardSt(c)
                const runs = cardRc(c)
                const maxR = cardMr(c)
                const prNum = cardPr(c)
                const waitNote = cardWait(c)
                const wk = cardWk(c)
                const askMatch = attention.find(e => e.card_id && str(e.card_id) === cid)
                return jsxs('div', {
                  'data-slot': 'inflight-card-row',
                  style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, padding: '4px 8px', borderRadius: 6, border: `1px solid ${C.border}`, fontSize: '0.73rem' },
                  children: [
                    jsx('span', { style: { width: 6, height: 6, borderRadius: '50%', background: loopToneColor(st), flexShrink: 0 } }),
                    jsx('span', { style: { fontWeight: 600, flex: '1 1 200px', minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: str(c.title || cid) }),
                    jsx(WaitingGraphBadge, { card: c, view }),
                    wk ? jsx('span', { style: { fontSize: '0.66rem', color: C.muted }, children: wk }) : null,
                    jsx('span', {
                      'data-slot': 'run-heat-squares',
                      title: `Runs ${runs}/${maxR}`,
                      style: { display: 'inline-flex', gap: 2 },
                      children: Array.from({ length: Math.min(maxR, 8) }, (_, i) =>
                        jsx('span', { style: { width: 6, height: 6, borderRadius: 2, background: i < runs ? (runs >= maxR - 1 ? '#f59e0b' : '#3b82f6') : 'color-mix(in srgb, var(--foreground) 12%, transparent)' } }, i)
                      )
                    }),
                    prNum ? jsx('span', { style: { fontSize: '0.66rem', color: C.accent }, children: `#${prNum}` }) : null,
                    waitNote ? jsx('span', { style: { fontSize: '0.66rem', color: C.muted }, children: waitNote }) : null,
                    askMatch
                      ? jsx('button', { type: 'button', className: BTN, 'data-action': 'inflight-decide', style: { ...ACCENT, height: 20, padding: '0 6px', fontSize: '0.68rem' }, onClick: () => store.openInAttention?.(askMatch.uid), children: 'Decide ↑' })
                      : null,
                    jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'inflight-worker',
                      style: { height: 20, padding: '0 6px', fontSize: '0.68rem' },
                      onClick: () => void store.openCardWorkingSession?.({ cardId: cid, workerSessionId: c.working_session_id || c.worker_session_id || '' }),
                      children: 'Worker Session ↗'
                    })
                  ]
                }, cid)
              })
        ]
      })
    ]
  })
}
