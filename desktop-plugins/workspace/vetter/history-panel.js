// Split from vetter/view.js: history-panel
import { jsx, jsxs } from 'react/jsx-runtime'
import { useValue } from '@hermes/plugin-sdk'
import { VETTING_FILTERS, VETTING_RANGES, ago, extractVettingMetrics, finiteNum, formatVetCost, formatVetLatency, formatVetPct, formatVetRate, formatVetTokens, hasSelectionWithin, onScopedSelectAllKeyDown, str, vettingDownstreamMeta, vettingHealthStatus, vettingOutcomeMeta } from './core.js'

// ── Auto-Vetter UI (Titlebar Chip & History Panel) ──────────────────────────

const C = {
  muted: 'var(--ui-text-tertiary, var(--muted-foreground))',
  border: 'var(--border)',
  accent: 'var(--accent)'
}

const BTN =
  'inline-flex h-6 shrink-0 items-center gap-1 whitespace-nowrap rounded-md border border-(--border) px-2 text-[0.75rem] transition-colors hover:bg-(--chrome-action-hover) disabled:opacity-50'

const ACCENT = { background: 'var(--accent)', color: 'var(--accent-foreground, white)', borderColor: 'var(--accent)' }

const VET_TONE_COLOR = {
  green: '#22c55e',
  blue: '#3b82f6',
  purple: '#a855f7',
  amber: '#f59e0b',
  red: '#ef4444',
  muted: 'var(--ui-text-secondary, #71717a)'
}

function vetBadgeStyle(tone) {
  const color = VET_TONE_COLOR[tone] || VET_TONE_COLOR.muted
  return {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 4,
    padding: '1px 7px',
    borderRadius: 999,
    border: `1px solid color-mix(in srgb, ${color} 45%, transparent)`,
    background: `color-mix(in srgb, ${color} 10%, transparent)`,
    color,
    fontSize: '0.6875rem',
    fontWeight: 600,
    lineHeight: 1.3,
    whiteSpace: 'nowrap'
  }
}

export function VetterSpark({ values = [], w = 28, h = 14 }) {
  const list = Array.isArray(values) && values.length ? values.map(x => Number(x) || 0) : [0, 0]
  const ptsArr = list.length === 1 ? [list[0], list[0]] : list
  const mn = Math.min(...ptsArr, 0)
  const mx = Math.max(...ptsArr, 1e-9)
  const span = Math.max(mx - mn, 1e-9)
  const pts = ptsArr
    .map((x, i) => `${((i / Math.max(ptsArr.length - 1, 1)) * w).toFixed(1)},${(h - 1 - ((x - mn) / span) * (h - 2)).toFixed(1)}`)
    .join(' ')
  return jsx('svg', {
    width: w,
    height: h,
    viewBox: `0 0 ${w} ${h}`,
    'aria-hidden': 'true',
    'data-slot': 'vetter-spark',
    className: 'hermes-vet-spark',
    children: jsx('polyline', {
      points: pts,
      fill: 'none',
      stroke: 'currentColor',
      strokeWidth: 1.4
    })
  })
}

export function VetterHistoryPanel({ store }) {
  const range = useValue(store.$vettingRange)
  const filter = useValue(store.$vettingFilter)
  const summary = useValue(store.$vettingSummary)
  const summaryLoading = useValue(store.$vettingSummaryLoading)
  const summaryError = useValue(store.$vettingSummaryError)
  const history = useValue(store.$vettingHistory)
  const historyLoading = useValue(store.$vettingHistoryLoading)
  const historyError = useValue(store.$vettingHistoryError)
  const expandedMap = useValue(store.$vettingExpanded)
  const disagreeDraft = useValue(store.$vettingDisagreeDraft)
  const feedbackBusy = useValue(store.$vettingFeedbackBusy)
  const feedbackError = useValue(store.$vettingFeedbackError)

  const m = extractVettingMetrics(summary)
  const health = vettingHealthStatus(summary, { error: summaryError })

  const metricBoxStyle = {
    display: 'flex',
    flexDirection: 'column',
    gap: 2,
    padding: '7px 9px',
    borderRadius: 8,
    border: `1px solid ${C.border}`,
    background: 'color-mix(in srgb, var(--foreground) 3%, transparent)',
    minWidth: 0
  }

  return jsxs('div', {
    'data-slot': 'vetter-history-panel',
    'data-selectable-text': 'true',
    tabIndex: -1,
    onKeyDown: onScopedSelectAllKeyDown,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 10,
      padding: 12,
      fontSize: '0.8125rem',
      color: 'var(--foreground)',
      userSelect: 'text',
      WebkitUserSelect: 'text',
      outline: 'none'
    },
    children: [
      // Header + Range Selector
      jsxs('div', {
        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', gap: 6, fontWeight: 650, fontSize: '0.875rem' },
            children: [
              jsx('span', { className: 'hermes-vet-dot', 'data-health': health, 'aria-hidden': 'true' }),
              jsx('span', { children: 'Auto-Vetter' }),
              jsx('span', {
                style: { fontSize: '0.75rem', fontWeight: 500, color: C.muted, fontVariantNumeric: 'tabular-nums' },
                children: formatVetRate(summary, { loading: summaryLoading, error: summaryError })
              })
            ]
          }),
          jsxs('div', {
            'data-slot': 'vetter-range-selector',
            role: 'group',
            'aria-label': 'Vetter time range',
            style: { marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 4 },
            children: [
              ...VETTING_RANGES.map(r =>
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': `vetter-range-${r}`,
                  'aria-pressed': range === r ? 'true' : 'false',
                  style: range === r ? { ...ACCENT, padding: '2px 7px', fontSize: '0.6875rem' } : { padding: '2px 7px', fontSize: '0.6875rem' },
                  onClick: () => store.setVettingRange(r),
                  children: r
                }, r)
              ),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'vetter-refresh',
                style: { padding: '2px 7px', fontSize: '0.6875rem' },
                onClick: () => {
                  void store.fetchVettingSummary()
                  void store.fetchVettingHistory()
                },
                children: '↻'
              })
            ]
          })
        ]
      }),

      summaryError
        ? jsx('div', {
            'data-slot': 'vetter-summary-error',
            style: { padding: '6px 9px', borderRadius: 6, border: '1px solid #ef4444', color: '#ef4444', fontSize: '0.75rem' },
            children: `Summary unavailable: ${summaryError}`
          })
        : null,

      // Health Strip (5 compact metrics)
      jsxs('div', {
        'data-slot': 'vetter-health-strip',
        style: {
          display: 'grid',
          gridTemplateColumns: 'repeat(5, minmax(0, 1fr))',
          gap: 6
        },
        children: [
          jsxs('div', {
            'data-slot': 'vetter-metric-autoresolved',
            style: metricBoxStyle,
            children: [
              jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Auto-resolved' }),
              jsx('div', { style: { fontSize: '0.95rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: formatVetPct(m.deflectionPct) }),
              jsx('div', { style: { fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${m.autoResolved}/${m.total} · ${m.escalated} esc · ${m.failed} fail` })
            ]
          }),
          jsxs('div', {
            'data-slot': 'vetter-metric-queue',
            style: metricBoxStyle,
            children: [
              jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Queue & p50' }),
              jsx('div', { style: { fontSize: '0.95rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: formatVetLatency(m.p50Ms, m.p50Sec) }),
              jsx('div', { style: { fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${m.queued}q · ${m.inFlight} active` })
            ]
          }),
          jsxs('div', {
            'data-slot': 'vetter-metric-cost',
            style: metricBoxStyle,
            children: [
              jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Spend' }),
              jsx('div', { style: { fontSize: '0.95rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: `${formatVetCost(m.costUsd)}` }),
              jsx('div', { style: { fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${formatVetTokens(m.totalTokens)} · ${formatVetTokens(m.avgTokens)} / ${formatVetCost(m.avgCostUsd)}` })
            ]
          }),
          jsxs('div', {
            'data-slot': 'vetter-metric-stick',
            style: metricBoxStyle,
            children: [
              jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Stick Rate' }),
              jsx('div', { style: { fontSize: '0.95rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: formatVetPct(m.stickRatePct) }),
              jsx('div', { style: { fontSize: '0.6875rem', color: m.reapprovedCount > 0 ? '#f59e0b' : C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${m.reapprovedCount} re-approved 2×+` })
            ]
          }),
          jsxs('div', {
            'data-slot': 'vetter-metric-agreement',
            style: metricBoxStyle,
            children: [
              jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Agreement' }),
              jsx('div', { style: { fontSize: '0.95rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: formatVetPct(m.agreementPct) }),
              jsx('div', { style: { fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `👍 ${m.agreedCount} · 👎 ${m.disagreedCount}` })
            ]
          })
        ]
      }),

      // Filter Pills
      jsx('div', {
        'data-slot': 'vetter-filters',
        style: { display: 'flex', flexWrap: 'wrap', gap: 5 },
        children: VETTING_FILTERS.map(f =>
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': `vetter-filter-${f.id}`,
            'aria-pressed': filter === f.id ? 'true' : 'false',
            style: filter === f.id ? { ...ACCENT, padding: '2px 8px', fontSize: '0.6875rem' } : { padding: '2px 8px', fontSize: '0.6875rem' },
            onClick: () => store.setVettingFilter(f.id),
            children: f.label
          }, f.id)
        )
      }),

      // History List
      jsxs('div', {
        'data-slot': 'vetter-history-list',
        style: { display: 'flex', flexDirection: 'column', gap: 6, maxHeight: 380, overflowY: 'auto' },
        children: [
          historyError
            ? jsx('div', {
                'data-slot': 'vetter-history-error',
                style: { padding: '6px 9px', borderRadius: 6, border: '1px solid #ef4444', color: '#ef4444', fontSize: '0.75rem' },
                children: `History unavailable: ${historyError}`
              })
            : null,
          historyLoading && !history.length
            ? jsx('div', { style: { padding: 12, textAlign: 'center', color: C.muted, fontSize: '0.75rem' }, children: 'Loading vetter history…' })
            : !history.length
              ? jsx('div', { 'data-slot': 'vetter-history-empty', style: { padding: 12, textAlign: 'center', color: C.muted, fontSize: '0.75rem' }, children: 'No vetting runs match this filter.' })
              : history.map((run, idx) => {
                  const runId = str(run.run_id || run.id || `run-${idx}`).trim()
                  const cardTitle = str(run.card_title || run.title || run.card_id || runId)
                  const cardId = str(run.card_id || '').trim()
                  const lane = str(run.lane || run.repo || '').trim()
                  const session = str(run.owning_session_id || run.session_id || '').trim()
                  const outcome = vettingOutcomeMeta(run)
                  const downstream = vettingDownstreamMeta(run)
                  const reapprovalCount = finiteNum(run.reapproval_count) ?? 0
                  const passNum = finiteNum(run.pass_number ?? run.vetting_passes ?? run.pass_count) ?? 1
                  const passes = Math.max(reapprovalCount, passNum, 1)
                  const isReapproved = passes >= 2
                  const latText = formatVetLatency(run.latency_ms, run.latency_s)
                  const runTotalTokens = finiteNum(run.total_tokens ?? run.tokens)
                    ?? ((finiteNum(run.input_tokens) != null || finiteNum(run.output_tokens) != null)
                      ? (finiteNum(run.input_tokens) || 0) + (finiteNum(run.output_tokens) || 0)
                      : null)
                  const tokText = formatVetTokens(runTotalTokens)
                  const costText = formatVetCost(run.cost_usd)
                  const expanded = Boolean(expandedMap[runId])
                  const fbVerdict = str(run.human_verdict ?? run.feedback_verdict ?? run.human_feedback?.verdict ?? '').trim().toLowerCase()
                  const fbNote = str(run.human_note ?? run.feedback_note ?? run.human_feedback?.note ?? '').trim()
                  const recalled = Boolean(run.recalled_to_inbox ?? run.human_feedback?.recall_to_inbox)
                  const isDisagreeOpen = disagreeDraft && disagreeDraft.run_id === runId
                  const busy = Boolean(feedbackBusy[runId])
                  const rowErr = feedbackError[runId]
                  const sources = Array.isArray(run.context_sources)
                    ? run.context_sources
                    : Array.isArray(run.sources)
                      ? run.sources
                      : []
                  const question = str(run.worker_question || run.question || run.original_question || '').trim()
                  const rationale = str(run.rationale || run.vetter_rationale || run.why_agent_could_not_decide || run.summary || '').trim()

                  return jsxs('div', {
                    'data-slot': 'vetter-history-row',
                    'data-run-id': runId,
                    style: {
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 6,
                      padding: '8px 10px',
                      borderRadius: 8,
                      border: `1px solid ${C.border}`,
                      background: 'color-mix(in srgb, var(--foreground) 2%, transparent)'
                    },
                    children: [
                      jsxs('div', {
                        style: { display: 'flex', alignItems: 'flex-start', gap: 8 },
                        children: [
                          jsxs('button', {
                            type: 'button',
                            'data-action': 'vetter-toggle-row',
                            'aria-expanded': expanded ? 'true' : 'false',
                            onClick: e => {
                              if (hasSelectionWithin(e)) return
                              store.toggleVettingRow(runId)
                            },
                            style: {
                              flex: 1,
                              minWidth: 0,
                              textAlign: 'left',
                              background: 'transparent',
                              border: 0,
                              padding: 0,
                              cursor: 'pointer',
                              color: 'inherit',
                              display: 'flex',
                              flexDirection: 'column',
                              gap: 3,
                              userSelect: 'text',
                              WebkitUserSelect: 'text'
                            },
                            children: [
                              jsxs('div', {
                                style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 5 },
                                children: [
                                  jsx('span', { style: { fontWeight: 600, fontSize: '0.8125rem' }, children: cardTitle }),
                                  jsx('span', { 'data-slot': 'vetter-outcome-badge', style: vetBadgeStyle(outcome.tone), children: outcome.label }),
                                  jsx('span', {
                                    'data-slot': 'vetter-pass-badge',
                                    style: vetBadgeStyle(isReapproved ? 'amber' : 'muted'),
                                    children: isReapproved ? `${passes}× re-approved` : '1st pass'
                                  }),
                                  downstream
                                    ? jsx('span', {
                                        'data-slot': 'vetter-downstream-badge',
                                        style: vetBadgeStyle(downstream.tone),
                                        children: downstream.label
                                      })
                                    : null
                                ]
                              }),
                              jsxs('div', {
                                style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                                children: [
                                  cardId ? jsx('span', { children: cardId }) : null,
                                  lane ? jsx('span', { children: `· ${lane}` }) : null,
                                  session ? jsx('span', { children: `· ${session}` }) : null,
                                  jsx('span', { 'data-slot': 'vetter-row-cost', children: `· ${latText} · ${tokText} tok · ${costText}` }),
                                  ago(run.ended_at || run.started_at || run.created_at || run.completed_at) ? jsx('span', { children: `· ${ago(run.ended_at || run.started_at || run.created_at || run.completed_at)}` }) : null
                                ]
                              })
                            ]
                          }),

                          jsxs('div', {
                            'data-slot': 'vetter-feedback-controls',
                            style: { display: 'flex', alignItems: 'center', gap: 4, flexShrink: 0 },
                            children: [
                              jsx('button', {
                                type: 'button',
                                className: BTN,
                                'data-action': 'vetter-agree',
                                'aria-pressed': fbVerdict === 'agree' ? 'true' : 'false',
                                disabled: busy,
                                style: fbVerdict === 'agree'
                                  ? { ...vetBadgeStyle('green'), padding: '2px 7px' }
                                  : { padding: '2px 7px', fontSize: '0.6875rem' },
                                onClick: () => void store.submitVettingFeedback(runId, { verdict: 'agree' }),
                                children: fbVerdict === 'agree' ? '👍 Agreed' : '👍 Agree'
                              }),
                              jsx('button', {
                                type: 'button',
                                className: BTN,
                                'data-action': 'vetter-disagree',
                                'aria-pressed': fbVerdict === 'disagree' || isDisagreeOpen ? 'true' : 'false',
                                disabled: busy,
                                style: fbVerdict === 'disagree'
                                  ? { ...vetBadgeStyle('red'), padding: '2px 7px' }
                                  : { padding: '2px 7px', fontSize: '0.6875rem' },
                                onClick: () => isDisagreeOpen ? store.closeVettingDisagree() : store.openVettingDisagree(runId),
                                children: fbVerdict === 'disagree' ? '👎 Disagreed' : '👎 Disagree'
                              })
                            ]
                          })
                        ]
                      }),

                      fbVerdict === 'disagree' && (fbNote || recalled)
                        ? jsx('div', {
                            'data-slot': 'vetter-feedback-summary',
                            style: { fontSize: '0.6875rem', color: '#ef4444' },
                            children: [fbNote ? `Note: ${fbNote}` : '', recalled ? 'Recalled to Inbox' : ''].filter(Boolean).join(' · ')
                          })
                        : null,

                      rowErr
                        ? jsx('div', {
                            'data-slot': 'vetter-feedback-error',
                            style: { fontSize: '0.6875rem', color: '#ef4444' },
                            children: `Feedback error: ${rowErr}`
                          })
                        : null,

                      isDisagreeOpen
                        ? jsxs('div', {
                            'data-slot': 'vetter-disagree-form',
                            style: {
                              display: 'flex',
                              flexWrap: 'wrap',
                              alignItems: 'center',
                              gap: 6,
                              padding: '6px 8px',
                              borderRadius: 6,
                              border: `1px solid ${C.border}`,
                              background: 'color-mix(in srgb, var(--foreground) 4%, transparent)'
                            },
                            children: [
                              jsx('input', {
                                type: 'text',
                                'data-slot': 'vetter-disagree-note',
                                value: disagreeDraft.note,
                                placeholder: 'Why do you disagree? (optional 1-line note)…',
                                className: 'h-7 min-w-0 flex-1 rounded-md border border-(--border) bg-transparent px-2 text-[0.75rem] outline-none focus:border-(--accent)',
                                onChange: e => store.updateVettingDisagree({ note: e.target.value })
                              }),
                              jsxs('label', {
                                style: { display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: '0.6875rem', cursor: 'pointer', whiteSpace: 'nowrap' },
                                children: [
                                  jsx('input', {
                                    type: 'checkbox',
                                    'data-slot': 'vetter-disagree-recall',
                                    checked: Boolean(disagreeDraft.recall_to_inbox),
                                    onChange: e => store.updateVettingDisagree({ recall_to_inbox: Boolean(e.target.checked) })
                                  }),
                                  jsx('span', { children: 'Recall card to Inbox' })
                                ]
                              }),
                              jsx('button', {
                                type: 'button',
                                className: BTN,
                                'data-action': 'vetter-disagree-submit',
                                style: ACCENT,
                                disabled: busy,
                                onClick: () =>
                                  void store.submitVettingFeedback(runId, {
                                    verdict: 'disagree',
                                    note: disagreeDraft.note,
                                    recall_to_inbox: disagreeDraft.recall_to_inbox
                                  }),
                                children: 'Submit'
                              }),
                              jsx('button', {
                                type: 'button',
                                className: BTN,
                                'data-action': 'vetter-disagree-cancel',
                                onClick: () => store.closeVettingDisagree(),
                                children: 'Cancel'
                              })
                            ]
                          })
                        : null,

                      expanded
                        ? jsxs('div', {
                            'data-slot': 'vetter-row-details',
                            style: {
                              display: 'flex',
                              flexDirection: 'column',
                              gap: 6,
                              paddingTop: 6,
                              borderTop: `1px dashed ${C.border}`,
                              fontSize: '0.75rem'
                            },
                            children: [
                              question
                                ? jsxs('div', {
                                    'data-slot': 'vetter-detail-question',
                                    children: [
                                      jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Worker Question' }),
                                      jsx('div', { style: { whiteSpace: 'pre-wrap' }, children: question })
                                    ]
                                  })
                                : null,
                              rationale
                                ? jsxs('div', {
                                    'data-slot': 'vetter-detail-rationale',
                                    children: [
                                      jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Vetter Rationale' }),
                                      jsx('div', { style: { whiteSpace: 'pre-wrap' }, children: rationale })
                                    ]
                                  })
                                : null,
                              sources.length
                                ? jsxs('div', {
                                    'data-slot': 'vetter-detail-sources',
                                    children: [
                                      jsx('div', { style: { fontSize: '0.625rem', textTransform: 'uppercase', color: C.muted, fontWeight: 600 }, children: 'Context Sources Consulted' }),
                                      jsx('div', {
                                        style: { display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 2 },
                                        children: sources.map((src, sIdx) =>
                                          jsx('span', {
                                            style: { padding: '1px 6px', borderRadius: 4, border: `1px solid ${C.border}`, fontSize: '0.6875rem', color: C.muted },
                                            children: typeof src === 'string' ? src : str(src?.label || src?.name || src?.path || src?.kind || JSON.stringify(src))
                                          }, sIdx)
                                        )
                                      })
                                    ]
                                  })
                                : null
                            ]
                          })
                        : null
                    ]
                  }, runId)
                })
        ]
      })
    ]
  })
}
