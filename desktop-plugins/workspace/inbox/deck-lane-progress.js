import { jsx, jsxs } from 'react/jsx-runtime'
import { C, str } from './aurora-client.js'
import { LoopsBurnChart } from './deck-burn-charts.js'
import { LoopsDagView } from './deck-dag.js'
import { classifyMilestoneCard, isMilestoneComplete } from './deck-lane-progress-model.js'
import { LaneDeckSection } from './deck-lane-section.js'
import { extractPrNum } from './deck-status.js'

const DONE_STACK_TEXT_COLOR = 'color-mix(in srgb, #16a34a 76%, var(--foreground))'

const MILESTONE_COLOR_LEGEND = [
  ['#3b82f6', 'Running'],
  ['#06b6d4', 'Ready'],
  ['#a855f7', 'Sched'],
  ['#f59e0b', 'CI/Q'],
  ['#6b7280', 'Dep-Gated'],
  ['#22c55e', 'Done']
]

export function renderLaneBurndown({ burndownSummary, deckSections, toggleSection, burnSeries }) {
  return jsx(LaneDeckSection, {
    id: 'burndown',
    title: 'Burndown',
    summary: burndownSummary,
    open: deckSections.burndown,
    onToggle: toggleSection('burndown'),
    children: jsx('div', {
      'data-slot': 'lane-deck-burndown',
      style: { display: 'flex', flexDirection: 'column', gap: 6 },
      children: burnSeries.length > 0
        ? jsx(LoopsBurnChart, { series: burnSeries, mode: 'burn', height: 110 })
        : jsx('div', { style: { fontSize: '0.72rem', color: C.muted }, children: 'No burndown series recorded yet for this lane.' })
    })
  })
}

export function renderLaneMilestones({
  milestonesSummary,
  deckSections,
  toggleSection,
  view,
  milestoneRows,
  laneKey,
  expandedMilestones,
  unstackedCompletedMilestones = {},
  unstackedMilestoneDoneCards = {},
  store
}) {
  const stackKey = str(laneKey || 'default').trim() || 'default'
  const completeMilestones = milestoneRows.filter(isMilestoneComplete)
  const activeMilestones = milestoneRows.filter(ms => !isMilestoneComplete(ms))
  const canStackMilestones = completeMilestones.length >= 2
  const isMilestonesUnstacked = Boolean(unstackedCompletedMilestones?.[stackKey])
  const isMilestonesStacked = canStackMilestones && !isMilestonesUnstacked
  const completedDoneSum = completeMilestones.reduce((s, m) => s + (Number(m.done) || 0), 0)
  const completedTotalSum = completeMilestones.reduce((s, m) => s + (Number(m.total) || 0), 0)
  const visibleMilestones = isMilestonesStacked ? activeMilestones : milestoneRows

  const renderMilestoneCardRow = (c, idx) => {
    const cid = str(c?.id || c?.card_id || idx)
    const cls = classifyMilestoneCard(c)
    const title = str(c?.title || cid).trim()
    const prNum = extractPrNum(c)
    const worker = str(c?.wk || c?.worker || c?.lease?.owner || c?.lease?.worker_id || '').trim()
    const rc = Number(c?.rc ?? c?.runs ?? c?.run_count ?? 0) || 0
    const mr = Number(c?.mr ?? c?.max_runs ?? 0) || 0
    const workingSessionId = str(c?.working_session_id || c?.worker_session_id || '').trim()
    const runsLabel = rc > 0 ? (mr > 0 ? `${rc}/${mr}` : `#${rc}`) : ''
    const cardTip = [
      title,
      `${cls.label}${worker ? ` · ${worker}` : ''}${prNum ? ` · PR #${prNum}` : ''}${runsLabel ? ` · Runs ${runsLabel}` : ''}`,
      'Click to open card session'
    ].filter(Boolean).join('\n')
    return jsxs('button', {
      type: 'button',
      'data-slot': 'lane-deck-milestone-card-row',
      'data-card-id': cid,
      'data-bucket': cls.bucket,
      title: cardTip,
      onClick: () => void store.openCardWorkingSession?.({ cardId: cid, workerSessionId: workingSessionId }),
      onMouseEnter: e => { e.currentTarget.style.background = 'color-mix(in srgb, var(--foreground) 6%, transparent)' },
      onMouseLeave: e => { e.currentTarget.style.background = 'transparent' },
      style: { display: 'flex', alignItems: 'center', gap: 5, padding: '2px 4px', borderRadius: 4, border: 'none', background: 'transparent', color: 'inherit', cursor: 'pointer', textAlign: 'left', minWidth: 0, width: '100%', fontSize: '0.62rem', lineHeight: 1.25, fontVariantNumeric: 'tabular-nums', opacity: cls.bucket === 'done' ? 0.68 : 1 },
      children: [
        jsx('span', {
          style: {
            width: 6,
            height: 6,
            borderRadius: 2,
            border: `1.2px solid ${cls.color}`,
            background: `color-mix(in srgb, ${cls.color} 28%, transparent)`,
            flexShrink: 0
          }
        }),
        jsx('span', { style: { flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', fontWeight: cls.bucket === 'running' ? 600 : 450 }, children: title }),
        prNum
          ? jsx('span', { style: { fontSize: '0.58rem', color: C.accent, flexShrink: 0 }, children: `#${prNum}` })
          : null,
        cls.bucket === 'running' && worker
          ? jsx('span', { style: { fontSize: '0.57rem', color: '#3b82f6', fontFamily: 'monospace', maxWidth: 64, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flexShrink: 0 }, children: worker })
          : null,
        runsLabel
          ? jsx('span', { style: { fontSize: '0.56rem', color: C.muted, flexShrink: 0 }, children: runsLabel })
          : null
      ]
    }, cid)
  }

  return jsx(LaneDeckSection, {
    id: 'milestones',
    title: 'Milestone Architecture Progress',
    summary: milestonesSummary,
    open: deckSections.milestones,
    onToggle: toggleSection('milestones'),
    children: jsxs('div', {
      'data-slot': 'lane-deck-milestones',
      style: { display: 'flex', flexDirection: 'column', gap: 2 },
      children: [
        jsx('div', {
          'data-slot': 'lane-deck-milestone-legend',
          title: 'Click any milestone row to expand its cards inline',
          style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: '0.58rem', color: C.muted, padding: '0 4px 2px' },
          children: MILESTONE_COLOR_LEGEND.map(([bg, lbl]) => jsxs('span', {
            style: { display: 'inline-flex', alignItems: 'center', gap: 3 },
            children: [
              jsx('span', {
                style: {
                  width: 6,
                  height: 6,
                  borderRadius: 2,
                  border: `1.2px solid ${bg}`,
                  background: `color-mix(in srgb, ${bg} 26%, transparent)`
                }
              }),
              lbl
            ]
          }, lbl))
        }),
        !view
          ? jsx('div', { style: { fontSize: '0.72rem', color: C.muted }, children: 'Loading milestones…' })
          : milestoneRows.length === 0
            ? jsx('div', { style: { fontSize: '0.72rem', color: C.muted }, children: 'No milestones or tracks recorded for this lane.' })
            : [
                canStackMilestones
                  ? jsxs('button', {
                      type: 'button',
                      'data-slot': 'lane-deck-milestone-done-stack',
                      'data-action': 'toggle-completed-milestones-stack',
                      'data-completed-count': completeMilestones.length,
                      'aria-expanded': isMilestonesStacked ? 'false' : 'true',
                      title: [
                        `Completed (${completeMilestones.length}): ${completeMilestones.map(m => m.label).join(', ')}`,
                        `${completedDoneSum}/${completedTotalSum} done (100%)`,
                        isMilestonesStacked ? 'Click to unstack completed milestones' : 'Click to collapse completed milestones into a stack'
                      ].join('\n'),
                      onClick: () => store.toggleCompletedMilestonesStack?.(stackKey),
                      style: {
                        display: 'flex',
                        alignItems: 'center',
                        gap: 6,
                        padding: '2px 6px',
                        marginBottom: isMilestonesStacked ? 2 : 1,
                        borderRadius: 5,
                        border: '1px solid color-mix(in srgb, #22c55e 38%, var(--border))',
                        background: 'color-mix(in srgb, #22c55e 8%, transparent)',
                        boxShadow: isMilestonesStacked ? '2px 2px 0 0 color-mix(in srgb, #22c55e 24%, transparent)' : 'none',
                        color: 'inherit',
                        cursor: 'pointer',
                        textAlign: 'left',
                        minWidth: 0,
                        width: '100%',
                        fontSize: '0.63rem',
                        lineHeight: 1.3,
                        fontVariantNumeric: 'tabular-nums'
                      },
                      children: [
                        jsx('span', { 'aria-hidden': 'true', style: { fontSize: '0.56rem', color: DONE_STACK_TEXT_COLOR, flexShrink: 0 }, children: isMilestonesStacked ? '▸' : '▾' }),
                        jsx('span', {
                          style: { fontWeight: 650, color: DONE_STACK_TEXT_COLOR, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
                          children: isMilestonesStacked
                            ? `✓ ${completeMilestones.length} completed milestones`
                            : `Stack ${completeMilestones.length} completed milestones`
                        }),
                        isMilestonesStacked
                          ? jsx('span', {
                              style: { flex: '1 1 auto', minWidth: 24, height: 4, borderRadius: 999, background: '#22c55e', opacity: 0.85 }
                            })
                          : jsx('span', { style: { flex: 1 } }),
                        jsx('span', {
                          style: { color: C.muted, flexShrink: 0, whiteSpace: 'nowrap' },
                          children: `${completedDoneSum}/${completedTotalSum} · 100%`
                        })
                      ]
                    }, '__completed_milestones_stack__')
                  : null,
                ...visibleMilestones.map(ms => {
                  // One line per milestone: chevron · label · (sub) · bar · done/total · running/CI chips · pct.
                  // Clicking expands/collapses its cards inline inside the Lane Deck (never navigates the center pane).
                  const msKey = `${laneKey}:${ms.id}`
                  const isExpanded = Boolean(expandedMilestones[msKey])
                  const sub = ms.sub && ms.sub !== `Track ${ms.label}` && ms.sub !== ms.label ? ms.sub : ''
                  const tip = [
                    `${ms.label}${ms.sub && ms.sub !== ms.label ? ` — ${ms.sub}` : ''}`,
                    `${ms.done}/${ms.total} done (${ms.pct}%)`,
                    ms.running > 0 ? `${ms.running} running` : '',
                    ms.ciQueue > 0 ? `${ms.ciQueue} in CI / queue` : '',
                    isExpanded ? 'Click to collapse cards' : 'Click to expand cards inline'
                  ].filter(Boolean).join('\n')
                  const sortedCards = isExpanded && Array.isArray(ms.cards) && ms.cards.length > 0
                    ? [...ms.cards].sort((a, b) => classifyMilestoneCard(a).rank - classifyMilestoneCard(b).rank)
                    : []
                  const activeMsCards = sortedCards.filter(c => classifyMilestoneCard(c).bucket !== 'done')
                  const doneMsCards = sortedCards.filter(c => classifyMilestoneCard(c).bucket === 'done')
                  const canStackMsDoneCards = activeMsCards.length > 0 && doneMsCards.length >= 2
                  const isMsDoneCardsUnstacked = Boolean(unstackedMilestoneDoneCards?.[msKey])
                  const isMsDoneCardsStacked = canStackMsDoneCards && !isMsDoneCardsUnstacked

                  return jsxs('div', {
                    'data-slot': 'lane-deck-milestone-item',
                    'data-milestone': ms.id,
                    style: { display: 'flex', flexDirection: 'column', gap: 2 },
                    children: [
                      jsxs('button', {
                        type: 'button',
                        'data-slot': 'lane-deck-milestone-row',
                        'data-milestone': ms.id,
                        'aria-expanded': isExpanded ? 'true' : 'false',
                        title: tip,
                        onClick: () => store.toggleLaneMilestone?.(msKey),
                        onMouseEnter: e => { e.currentTarget.style.background = 'color-mix(in srgb, var(--foreground) 6%, transparent)' },
                        onMouseLeave: e => { e.currentTarget.style.background = isExpanded ? 'color-mix(in srgb, var(--foreground) 4%, transparent)' : 'transparent' },
                        style: { display: 'flex', alignItems: 'center', gap: 6, padding: '2px 4px', borderRadius: 4, border: 'none', background: isExpanded ? 'color-mix(in srgb, var(--foreground) 4%, transparent)' : 'transparent', color: 'inherit', cursor: 'pointer', textAlign: 'left', minWidth: 0, width: '100%', fontSize: '0.64rem', lineHeight: 1.3, fontVariantNumeric: 'tabular-nums' },
                        children: [
                          jsxs('span', {
                            style: { flex: '0 1 34%', minWidth: 28, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', display: 'inline-flex', alignItems: 'center', gap: 3 },
                            children: [
                              jsx('span', { 'aria-hidden': 'true', style: { fontSize: '0.56rem', color: C.muted, flexShrink: 0 }, children: isExpanded ? '▾' : '▸' }),
                              jsx('span', { style: { fontWeight: 650, overflow: 'hidden', textOverflow: 'ellipsis' }, children: ms.label }),
                              sub ? jsx('span', { style: { color: C.muted, marginLeft: 3, overflow: 'hidden', textOverflow: 'ellipsis' }, children: sub }) : null
                            ]
                          }),
                          jsxs('span', {
                            style: { flex: '1 1 auto', minWidth: 30, height: 4, borderRadius: 999, background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', overflow: 'hidden', display: 'flex' },
                            children: [
                              ms.donePct > 0 ? jsx('span', { style: { width: `${ms.donePct}%`, height: '100%', background: '#22c55e' } }, 'done') : null,
                              ms.runningPct > 0 ? jsx('span', { style: { width: `${ms.runningPct}%`, height: '100%', background: '#3b82f6' } }, 'run') : null,
                              ms.ciQueuePct > 0 ? jsx('span', { style: { width: `${ms.ciQueuePct}%`, height: '100%', background: '#f59e0b' } }, 'ciq') : null,
                              ms.depGatedPct > 0 ? jsx('span', { style: { width: `${ms.depGatedPct}%`, height: '100%', background: '#6b7280' } }, 'dep') : null
                            ]
                          }),
                          jsxs('span', {
                            style: { display: 'inline-flex', alignItems: 'center', gap: 4, flexShrink: 0, whiteSpace: 'nowrap' },
                            children: [
                              jsx('span', { style: { color: C.muted, minWidth: '4.2em', textAlign: 'right' }, children: `${ms.done}/${ms.total}` }),
                              ms.running > 0 ? jsx('span', { 'data-chip': 'running', style: { color: '#3b82f6', fontWeight: 650 }, children: `▶${ms.running}` }) : null,
                              ms.ciQueue > 0 ? jsx('span', { 'data-chip': 'ciq', style: { color: '#f59e0b', fontWeight: 650 }, children: `◆${ms.ciQueue}` }) : null,
                              jsx('span', { style: { color: C.muted, minWidth: '2.6em', textAlign: 'right' }, children: `${ms.pct}%` })
                            ]
                          })
                        ]
                      }),
                      isExpanded
                        ? jsx('div', {
                            'data-slot': 'lane-deck-milestone-cards',
                            'data-milestone': ms.id,
                            style: { display: 'flex', flexDirection: 'column', gap: 2, marginLeft: 8, paddingLeft: 8, paddingTop: 2, paddingBottom: 4, borderLeft: `1px solid ${C.border}`, maxHeight: 260, overflowY: 'auto' },
                            children: sortedCards.length === 0
                              ? jsx('div', { style: { fontSize: '0.62rem', color: C.muted, padding: '2px 4px' }, children: 'No individual cards loaded for this milestone.' })
                              : canStackMsDoneCards
                                ? [
                                    ...activeMsCards.map(renderMilestoneCardRow),
                                    jsxs('button', {
                                      type: 'button',
                                      'data-slot': 'lane-deck-milestone-cards-done-stack',
                                      'data-action': 'toggle-milestone-done-cards',
                                      'data-milestone': ms.id,
                                      'data-done-count': doneMsCards.length,
                                      'aria-expanded': isMsDoneCardsStacked ? 'false' : 'true',
                                      title: isMsDoneCardsStacked
                                        ? `${doneMsCards.length} completed tasks — click to unstack`
                                        : 'Click to stack completed tasks',
                                      onClick: () => store.toggleMilestoneDoneCards?.(msKey),
                                      style: {
                                        display: 'flex',
                                        alignItems: 'center',
                                        gap: 5,
                                        padding: '2px 5px',
                                        marginTop: 1,
                                        borderRadius: 4,
                                        border: '1px solid color-mix(in srgb, #22c55e 34%, var(--border))',
                                        background: 'color-mix(in srgb, #22c55e 7%, transparent)',
                                        boxShadow: isMsDoneCardsStacked ? '1.5px 1.5px 0 0 color-mix(in srgb, #22c55e 22%, transparent)' : 'none',
                                        color: DONE_STACK_TEXT_COLOR,
                                        cursor: 'pointer',
                                        textAlign: 'left',
                                        fontSize: '0.6rem',
                                        fontWeight: 600,
                                        width: '100%'
                                      },
                                      children: [
                                        jsx('span', { 'aria-hidden': 'true', style: { fontSize: '0.54rem' }, children: isMsDoneCardsStacked ? '▸' : '▾' }),
                                        jsx('span', {
                                          children: isMsDoneCardsStacked
                                            ? `✓ ${doneMsCards.length} completed tasks`
                                            : `Stack ${doneMsCards.length} completed tasks`
                                        })
                                      ]
                                    }, '__done_cards_stack__'),
                                    ...(isMsDoneCardsStacked ? [] : doneMsCards.map(renderMilestoneCardRow))
                                  ]
                                : sortedCards.map(renderMilestoneCardRow)
                          })
                        : null
                    ]
                  }, ms.id)
                })
              ]
      ]
    })
  })
}

export function renderLaneInFlight({ inflightSummary, deckSections, toggleSection, view, inFlightRows, store }) {
  return jsx(LaneDeckSection, {
    id: 'inflight',
    title: 'In Flight Right Now',
    summary: inflightSummary,
    open: deckSections.inflight,
    onToggle: toggleSection('inflight'),
    children: jsxs('div', {
      'data-slot': 'lane-deck-inflight',
      style: { display: 'flex', flexDirection: 'column', gap: 4 },
      children: !view && inFlightRows.length === 0
        ? [jsx('div', { style: { fontSize: '0.72rem', color: C.muted }, children: 'Loading in-flight tasks…' }, 'loading')]
        : inFlightRows.length === 0
          ? [jsx('div', { style: { fontSize: '0.72rem', color: C.muted }, children: 'No cards actively running right now.' }, 'empty')]
          : [
              jsxs('div', {
                'data-slot': 'lane-deck-inflight-header',
                style: { display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) 68px 38px 38px 28px', gap: 6, padding: '2px 6px', fontSize: '0.58rem', fontWeight: 700, letterSpacing: '0.04em', color: C.muted, textTransform: 'uppercase' },
                children: [
                  jsx('span', { children: 'Task' }),
                  jsx('span', { children: 'Resource' }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Now' }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Total' }),
                  jsx('span', { style: { textAlign: 'right' }, children: 'Run' })
                ]
              }, 'hdr'),
              jsx('div', {
                style: { display: 'flex', flexDirection: 'column', gap: 3, maxHeight: 340, overflowY: 'auto' },
                children: inFlightRows.map(item => jsxs('button', {
                  type: 'button',
                  'data-slot': 'lane-deck-inflight-row',
                  'data-card-id': item.cardId,
                  title: `${item.title}${item.worker ? ` · ${item.worker}` : ''}${item.runs ? ` · Run #${item.runs}` : ''}`,
                  onClick: () => void store.openCardWorkingSession?.({ cardId: item.cardId, workerSessionId: item.workingSessionId }),
                  style: { display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) 68px 38px 38px 28px', alignItems: 'center', gap: 6, padding: '5px 6px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)', color: 'inherit', cursor: 'pointer', textAlign: 'left', fontSize: '0.67rem', minWidth: 0 },
                  children: [
                    jsxs('span', {
                      style: { display: 'flex', alignItems: 'center', gap: 5, minWidth: 0 },
                      children: [
                        item.track ? jsx('span', { style: { padding: '0 4px', borderRadius: 4, border: `1px solid ${C.border}`, fontSize: '0.56rem', fontWeight: 700, color: C.muted, flexShrink: 0, maxWidth: 68, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: item.track }) : null,
                        jsx('span', { style: { fontWeight: 550, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', minWidth: 0, flex: 1 }, children: item.title }),
                        item.prNum ? jsx('span', { style: { fontSize: '0.6rem', color: C.accent, flexShrink: 0 }, children: `#${item.prNum}` }) : null
                      ]
                    }),
                    jsx('span', { style: { fontSize: '0.62rem', color: '#3b82f6', fontFamily: 'monospace', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: item.worker || '—' }),
                    jsx('span', { style: { fontSize: '0.62rem', color: 'var(--foreground)', fontVariantNumeric: 'tabular-nums', textAlign: 'right', whiteSpace: 'nowrap' }, children: item.nowLabel }),
                    jsx('span', { style: { fontSize: '0.62rem', color: C.muted, fontVariantNumeric: 'tabular-nums', textAlign: 'right', whiteSpace: 'nowrap' }, children: item.totalLabel }),
                    jsx('span', { style: { fontSize: '0.62rem', color: C.muted, fontVariantNumeric: 'tabular-nums', textAlign: 'right', whiteSpace: 'nowrap' }, children: item.runs > 0 ? `#${item.runs}` : '—' })
                  ]
                }, item.cardId))
              }, 'rows')
            ]
    })
  })
}

export function renderLaneDag({ dagSummary, deckSections, toggleSection, view, store, laneKey }) {
  return jsx(LaneDeckSection, {
    id: 'dag',
    title: 'Blocker DAG',
    summary: dagSummary,
    open: deckSections.dag,
    onToggle: toggleSection('dag'),
    children: view
      ? jsx(LoopsDagView, { store, view, lane: laneKey })
      : jsx('div', { style: { fontSize: '0.74rem', color: C.muted }, children: 'Loading blocker DAG…' })
  })
}
