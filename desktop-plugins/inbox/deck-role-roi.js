import { jsx, jsxs } from 'react/jsx-runtime'
import {
  ACCENT,
  BTN,
  C,
  str
} from './aurora-client.js'
import {
  fmtRoleMinutes,
  fmtRoleTokens,
  roleColor,
  RoleMixSparkline
} from './deck-role-mix.js'
import { RolePolicyControlBar } from './deck-role-policy.js'

export function renderRolesTab({
  loops,
  selectedLane,
  projectRoleMixes,
  rolesRoi,
  rolePolicyPresets,
  store,
  fProposed,
  fPassed,
  fKilled,
  fAuto,
  fInbox,
  fShipped,
  discoveryWithinBudget,
  discoveryTargetPct,
  discoveryOverheadPct,
  popQuizCount,
  calMedianRaw,
  calWithinP90Raw,
  telemetry,
  roleRows,
  roleMetric,
  setRoleMetric,
  scannerRows,
  calItems
}) {
  return jsxs('div', {
    'data-slot': 'loops-tab-roles',
    style: { display: 'flex', flexDirection: 'column', gap: 14 },
    children: [
      (() => {
        const laneLoop = loops.find(l => str(l?.lane) === selectedLane)
        const laneMix = projectRoleMixes.find(p => str(p?.lane) === selectedLane)
        const lanePolicy = rolesRoi.role_policy ?? laneLoop?.role_policy ?? laneMix?.role_policy ?? null
        const laneEffPolicy = rolesRoi.effective_role_policy ?? laneLoop?.effective_role_policy ?? laneMix?.effective_role_policy ?? null
        const laneSetBy = rolesRoi.role_policy_set_by ?? laneLoop?.role_policy_set_by ?? laneMix?.role_policy_set_by ?? null
        const laneSetAt = rolesRoi.role_policy_set_at ?? laneLoop?.role_policy_set_at ?? laneMix?.role_policy_set_at ?? null
        const laneExpiresAt = rolesRoi.role_policy_expires_at ?? laneLoop?.role_policy_expires_at ?? laneMix?.role_policy_expires_at ?? null
        return jsx(RolePolicyControlBar, {
          lane: selectedLane,
          policy: lanePolicy,
          effectivePolicy: laneEffPolicy,
          setBy: laneSetBy,
          setAt: laneSetAt,
          expiresAt: laneExpiresAt,
          rolePolicyPresets,
          onSave: (laneName, payload) => store.updateLaneRolePolicy?.(laneName, payload),
          compact: false
        }, selectedLane)
      })(),
      // KPI Strip
      jsxs('div', {
        'data-slot': 'roles-kpi-strip',
        style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 10 },
        children: [
          jsxs('div', {
            'data-slot': 'kpi-selective-funnel',
            style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 6 },
            children: [
              jsx('div', { style: { fontSize: '0.7rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: 'Selective Funnel' }),
              jsx('div', {
                style: { fontSize: '0.82rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums', lineHeight: 1.35 },
                children: `${fProposed} Proposed → ${fPassed} Passed / ${fKilled} Killed → ${fAuto} Auto-Approved → ${fInbox} Inbox → ${fShipped} Shipped`
              })
            ]
          }),
          jsxs('div', {
            'data-slot': 'kpi-discovery-overhead',
            style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 6 },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, fontSize: '0.7rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 },
                children: [
                  jsx('span', { children: 'Discovery Overhead' }),
                  jsx('span', {
                    'data-slot': 'discovery-budget-badge',
                    style: {
                      padding: '1px 6px',
                      borderRadius: 999,
                      border: `1px solid ${discoveryWithinBudget ? '#22c55e' : '#f59e0b'}`,
                      color: discoveryWithinBudget ? '#22c55e' : '#f59e0b',
                      fontSize: '0.625rem',
                      fontWeight: 700
                    },
                    children: `<= ${discoveryTargetPct}%`
                  })
                ]
              }),
              jsx('div', {
                style: { fontSize: '1.1rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums', color: discoveryWithinBudget ? '#22c55e' : '#f59e0b' },
                children: `${Number(discoveryOverheadPct.toFixed(1))}%`
              })
            ]
          }),
          jsxs('div', {
            'data-slot': 'kpi-pop-quiz',
            style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 6 },
            children: [
              jsx('div', { style: { fontSize: '0.7rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: 'Pop-Quiz Guard' }),
              jsx('div', { style: { fontSize: '1.1rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: `${popQuizCount} invariants` }),
              jsx('div', { style: { fontSize: '0.7rem', color: C.muted }, children: popQuizCount > 0 ? '.repopt/pop-quiz.jsonl active' : 'No pop-quiz items yet' })
            ]
          }),
          jsxs('div', {
            'data-slot': 'kpi-calibration-ratio',
            style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 6 },
            children: [
              jsx('div', { style: { fontSize: '0.7rem', color: C.muted, textTransform: 'uppercase', fontWeight: 650 }, children: 'Median Calibration Ratio' }),
              jsx('div', {
                style: { fontSize: '1.1rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' },
                children: calMedianRaw != null ? `${Number(calMedianRaw).toFixed(2)}x` : '—'
              }),
              jsx('div', {
                style: { fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                children: calWithinP90Raw != null ? `${Number(calWithinP90Raw)}% within P90` : 'Cold-start (no settled actuals)'
              })
            ]
          })
        ]
      }),

      (() => {
        const laneLoop = loops.find(l => str(l?.lane) === selectedLane)
        const laneMix = projectRoleMixes.find(p => str(p?.lane) === selectedLane)
        const laneRoleRoi = rolesRoi.role_roi ?? telemetry?.roleMix?.role_roi ?? laneLoop?.role_mix?.role_roi ?? laneMix?.role_roi ?? null
        return jsx(RoleRoiStrip, { roleRoi: laneRoleRoi, compact: false })
      })(),

      // Roles Activity & Spend + Scanner Lenses Tables
      jsxs('div', {
        style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 12 },
        children: [
          jsxs('div', {
            'data-slot': 'roles-activity-table',
            style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 8 },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
                children: [
                  jsx('strong', { style: { fontSize: '0.82rem' }, children: `Roles Activity & Spend (${roleRows.length})` }),
                  jsxs('div', {
                    style: { display: 'inline-flex', gap: 4 },
                    children: [
                      { id: 'time', label: 'Time' },
                      { id: 'tokens', label: 'Tokens' },
                      { id: 'cost', label: 'Cost' }
                    ].map(opt =>
                      jsx('button', {
                        type: 'button',
                        className: BTN,
                        'data-role-metric': opt.id,
                        style: { height: 20, padding: '0 6px', fontSize: '0.66rem', ...(roleMetric === opt.id ? ACCENT : {}) },
                        onClick: () => setRoleMetric(opt.id),
                        children: opt.label
                      }, opt.id)
                    )
                  })
                ]
              }),
              !roleRows.length
                ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: 'No role activity recorded yet.' })
                : jsxs('table', {
                    style: { width: '100%', borderCollapse: 'collapse', fontSize: '0.76rem' },
                    children: [
                      jsx('thead', {
                        children: jsxs('tr', {
                          style: { borderBottom: `1px solid ${C.border}`, color: C.muted, textAlign: 'left', fontSize: '0.68rem', textTransform: 'uppercase' },
                          children: [
                            jsx('th', { style: { padding: '4px 6px' }, children: 'Role' }),
                            jsx('th', { style: { padding: '4px 6px', textAlign: 'right' }, children: 'Runs' }),
                            jsx('th', { style: { padding: '4px 6px', textAlign: 'right' }, children: 'Completed' }),
                            jsx('th', { style: { padding: '4px 6px', textAlign: 'right' }, children: 'Time' }),
                            jsx('th', { style: { padding: '4px 6px', textAlign: 'right' }, children: 'Tokens' }),
                            jsx('th', { style: { padding: '4px 6px', textAlign: 'right' }, children: 'Cost' }),
                            jsx('th', { style: { padding: '4px 6px', textAlign: 'right' }, children: '7d Trend' })
                          ]
                        })
                      }),
                      jsx('tbody', {
                        children: roleRows.map((row, idx) => {
                          const rName = str(row.role || `role-${idx}`)
                          const rRuns = Number(row.runs ?? 0) || 0
                          const rCompleted = row.completed ?? null
                          const rMins = row.active_minutes ?? null
                          const rTok = row.tokens ?? null
                          const rCost = Number(row.cost_usd ?? 0) || 0
                          const rSeries = Array.isArray(row.series) ? row.series : []
                          return jsxs('tr', {
                            'data-slot': 'role-activity-row',
                            style: { borderBottom: `1px solid color-mix(in srgb, ${C.border} 55%, transparent)` },
                            children: [
                              jsxs('td', {
                                style: { padding: '6px', fontWeight: 600, display: 'flex', alignItems: 'center', gap: 6 },
                                children: [
                                  jsx('span', { style: { width: 7, height: 7, borderRadius: '50%', background: roleColor(rName), flexShrink: 0 } }),
                                  jsx('span', { children: rName })
                                ]
                              }),
                              jsx('td', { style: { padding: '6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }, children: String(rRuns) }),
                              jsx('td', { style: { padding: '6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: C.muted }, children: rCompleted != null ? String(Number(rCompleted) || 0) : '—' }),
                              jsx('td', { style: { padding: '6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: roleMetric === 'time' ? 'var(--foreground)' : C.muted }, children: rMins != null ? fmtRoleMinutes(rMins) : '—' }),
                              jsx('td', { style: { padding: '6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: roleMetric === 'tokens' ? 'var(--foreground)' : C.muted }, children: rTok != null ? fmtRoleTokens(rTok) : '—' }),
                              jsx('td', { style: { padding: '6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums', color: roleMetric === 'cost' ? 'var(--foreground)' : C.muted }, children: `$${rCost.toFixed(2)}` }),
                              jsx('td', {
                                style: { padding: '4px 6px', textAlign: 'right' },
                                children: rSeries.length >= 2
                                  ? jsx('div', { style: { display: 'inline-block' }, children: jsx(RoleMixSparkline, { series: rSeries, metric: roleMetric, color: roleColor(rName), width: 68, height: 18 }) })
                                  : jsx('span', { style: { color: C.muted, fontSize: '0.68rem' }, children: '—' })
                              })
                            ]
                          }, `${rName}-${idx}`)
                        })
                      })
                    ]
                  })
            ]
          }),

          jsxs('div', {
            'data-slot': 'roles-scanners-table',
            style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 8 },
            children: [
              jsx('strong', { style: { fontSize: '0.82rem' }, children: `Scanner Lenses (${scannerRows.length})` }),
              !scannerRows.length
                ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: 'No scanner lenses configured.' })
                : jsxs('table', {
                    style: { width: '100%', borderCollapse: 'collapse', fontSize: '0.76rem' },
                    children: [
                      jsx('thead', {
                        children: jsxs('tr', {
                          style: { borderBottom: `1px solid ${C.border}`, color: C.muted, textAlign: 'left', fontSize: '0.68rem', textTransform: 'uppercase' },
                          children: [
                            jsx('th', { style: { padding: '4px 6px' }, children: 'ID' }),
                            jsx('th', { style: { padding: '4px 6px' }, children: 'Source' }),
                            jsx('th', { style: { padding: '4px 6px', textAlign: 'right' }, children: 'Cadence' }),
                            jsx('th', { style: { padding: '4px 6px' }, children: 'Lens' })
                          ]
                        })
                      }),
                      jsx('tbody', {
                        children: scannerRows.map((sc, idx) => {
                          const sId = str(sc.id || `lens-${idx}`)
                          const sSrc = str(sc.source || 'repo')
                          const sCad = Number(sc.cadence_minutes ?? 0) || 0
                          const sLens = str(sc.lens || '')
                          return jsxs('tr', {
                            'data-slot': 'scanner-lens-row',
                            style: { borderBottom: `1px solid color-mix(in srgb, ${C.border} 55%, transparent)` },
                            children: [
                              jsx('td', { style: { padding: '6px', fontWeight: 600 }, children: sId }),
                              jsx('td', { style: { padding: '6px', color: C.muted }, children: sSrc }),
                              jsx('td', { style: { padding: '6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }, children: `${sCad}m` }),
                              jsx('td', { style: { padding: '6px', color: C.muted, wordBreak: 'break-all' }, children: sLens })
                            ]
                          }, `${sId}-${idx}`)
                        })
                      })
                    ]
                  })
            ]
          })
        ]
      }),

      // Estimate vs. Actual Calibration Rows
      jsxs('div', {
        'data-slot': 'roles-calibration-list',
        style: { padding: 12, borderRadius: 10, border: `1px solid ${C.border}`, display: 'flex', flexDirection: 'column', gap: 8 },
        children: [
          jsx('strong', { style: { fontSize: '0.82rem' }, children: `Estimate vs. Actual Calibration (${calItems.length})` }),
          !calItems.length
            ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: 'No proposal calibration items recorded yet.' })
            : calItems.map((it, idx) => {
                const cId = str(it.id ?? `cal-${idx}`)
                const cTitle = str(it.title || cId)
                const cP50 = it.cost_p50 ?? null
                const cP90 = it.cost_p90 ?? null
                const aCost = it.actual_cost_usd ?? null
                const cRatio = it.cost_ratio_vs_p50 ?? (aCost != null && cP50 != null && Number(cP50) > 0 ? Number(aCost) / Number(cP50) : null)
                const ratioColor = cRatio == null
                  ? C.muted
                  : (Number(cRatio) <= 1.25 ? '#22c55e' : (Number(cRatio) <= 2.0 ? '#f59e0b' : '#ef4444'))
                const estText = cP50 != null && cP90 != null
                  ? `Est $${Number(cP50).toFixed(2)}–$${Number(cP90).toFixed(2)}`
                  : (cP50 != null ? `Est $${Number(cP50).toFixed(2)}` : 'Est —')
                const actText = aCost != null ? `Actual $${Number(aCost).toFixed(2)}` : 'Actual pending'
                return jsxs('div', {
                  'data-slot': 'calibration-row',
                  style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8, padding: '7px 10px', borderRadius: 8, border: `1px solid ${C.border}`, fontSize: '0.76rem' },
                  children: [
                    jsx('span', { style: { fontWeight: 600, flex: '1 1 180px', minWidth: 0 }, children: cTitle }),
                    jsx('span', { style: { color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: estText }),
                    jsx('span', { style: { fontVariantNumeric: 'tabular-nums' }, children: actText }),
                    jsx('span', {
                      style: { padding: '1px 6px', borderRadius: 999, border: `1px solid ${ratioColor}`, color: ratioColor, fontSize: '0.66rem', fontWeight: 650, fontVariantNumeric: 'tabular-nums' },
                      children: cRatio != null ? `${Number(cRatio).toFixed(2)}x` : '—'
                    })
                  ]
                }, cId)
              })
        ]
      })
    ]
  })
}

function fmtRoiPct(val) {
  const n = Number(val)
  if (!Number.isFinite(n)) return '0'
  const rounded = Math.round(n * 10) / 10
  return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1)
}

function buildRoleRoiItems(roleRoi) {
  if (!roleRoi || typeof roleRoi !== 'object') return []
  const items = []
  // 1. Judge catch rate (only when reviews_total > 0)
  const judge = roleRoi.judge && typeof roleRoi.judge === 'object' ? roleRoi.judge : null
  if (judge) {
    const reviews = Number(judge.reviews_total ?? judge.reviews ?? 0) || 0
    if (reviews > 0) {
      const revisions = Number(judge.revisions ?? judge.revisions_requested ?? judge.revisions_caught ?? judge.caught ?? 0) || 0
      const catchRateRaw = judge.catch_rate_pct
      const catchRate = catchRateRaw != null && Number.isFinite(Number(catchRateRaw))
        ? Number(catchRateRaw)
        : (revisions / reviews) * 100
      const tone = revisions > 0 ? '#a78bfa' : C.muted
      items.push({
        kind: 'judge',
        tone,
        title: `Judge requested revisions on ${revisions} of ${reviews} reviews (${fmtRoiPct(catchRate)}%)`,
        content: `Judge catch: ${fmtRoiPct(catchRate)}% (${revisions}/${reviews})`
      })
    }
  }
  // 2. Retro net LOC delta & cards done
  const retro = roleRoi.retro && typeof roleRoi.retro === 'object' ? roleRoi.retro : null
  if (retro) {
    const cardsDone = Number(retro.cards_done ?? retro.completed ?? retro.runs_done ?? 0) || 0
    const netLocRaw = retro.net_loc_delta
    const hasNetLoc = netLocRaw != null && Number.isFinite(Number(netLocRaw))
    const netLoc = hasNetLoc ? Math.round(Number(netLocRaw)) : null
    if (hasNetLoc || cardsDone > 0) {
      let tone = C.muted
      if (hasNetLoc && netLoc < 0) tone = '#10b981'
      else if (hasNetLoc && netLoc > 0) tone = '#f59e0b'
      const locStr = hasNetLoc ? `${netLoc > 0 ? '+' : ''}${netLoc} LOC` : null
      const content = locStr != null
        ? (cardsDone > 0 || retro.cards_done != null ? `Retro: ${locStr} · ${cardsDone} done` : `Retro: ${locStr}`)
        : `Retro: ${cardsDone} done`
      items.push({
        kind: 'retro',
        tone,
        title: locStr != null
          ? `Retro net code delta ${locStr} across ${cardsDone} completed cards`
          : `Retro completed ${cardsDone} cards`,
        content
      })
    }
  }
  // 3. Scout / Proposals and/or 24h Friction delta
  const scout = (roleRoi.scout && typeof roleRoi.scout === 'object')
    ? roleRoi.scout
    : ((roleRoi.proposals && typeof roleRoi.proposals === 'object') ? roleRoi.proposals : null)
  let proposalPart = null
  if (scout) {
    const total = Number(scout.proposals_total ?? scout.total ?? 0) || 0
    if (total > 0) {
      const shipped = Number(scout.proposals_shipped ?? scout.shipped ?? 0) || 0
      const shipRateRaw = scout.ship_rate_pct
      const shipRate = shipRateRaw != null && Number.isFinite(Number(shipRateRaw))
        ? Number(shipRateRaw)
        : (shipped / total) * 100
      const tone = shipRate >= 50 ? '#10b981' : (shipped > 0 ? '#06b6d4' : C.muted)
      proposalPart = {
        tone,
        text: `Proposals: ${shipped}/${total} (${fmtRoiPct(shipRate)}%)`,
        title: `${shipped} of ${total} proposals shipped (${fmtRoiPct(shipRate)}%)`
      }
    }
  }
  const friction = (roleRoi.friction && typeof roleRoi.friction === 'object')
    ? roleRoi.friction
    : ((roleRoi.accelerate && typeof roleRoi.accelerate === 'object')
        ? roleRoi.accelerate
        : scout)
  let frictionPart = null
  if (friction) {
    const curRaw = friction.friction_runs_24h ?? friction.current_24h ?? friction.cur_24h ?? friction.current ?? friction.friction_24h ?? friction.cur
    const prevRaw = friction.friction_runs_prev_24h ?? friction.previous_24h ?? friction.prev_24h ?? friction.previous ?? friction.prev
    const deltaRaw = friction.friction_delta_pct ?? friction.delta_pct ?? friction.change_pct ?? friction.delta
    const hasCur = curRaw != null && Number.isFinite(Number(curRaw))
    const cur = hasCur ? Number(curRaw) : null
    const hasDelta = deltaRaw != null && Number.isFinite(Number(deltaRaw))
    const delta = hasDelta
      ? Number(deltaRaw)
      : (hasCur && prevRaw != null && Number.isFinite(Number(prevRaw)) && Number(prevRaw) > 0
          ? ((cur - Number(prevRaw)) / Number(prevRaw)) * 100
          : null)
    if (hasCur && (cur > 0 || delta != null)) {
      let tone = C.muted
      if (delta != null && delta < 0) tone = '#10b981'
      else if (delta != null && delta >= 25) tone = '#ef4444'
      else if (delta != null && delta > 0) tone = '#f59e0b'
      const deltaTxt = delta != null ? ` (${delta > 0 ? '+' : ''}${fmtRoiPct(delta)}%)` : ''
      frictionPart = {
        tone,
        text: `24h friction: ${cur}${deltaTxt}`,
        title: `24h friction count ${cur}${deltaTxt}`
      }
    }
  }
  if (proposalPart && frictionPart) {
    items.push({
      kind: 'scout-friction',
      tone: frictionPart.tone !== C.muted ? frictionPart.tone : proposalPart.tone,
      title: `${proposalPart.title} · ${frictionPart.title}`,
      content: [
        jsx('span', { 'data-roi-part': 'proposals', style: { color: proposalPart.tone }, children: proposalPart.text }, 'proposals'),
        jsx('span', { style: { color: C.muted, opacity: 0.65, margin: '0 4px' }, children: '·' }, 'sep'),
        jsx('span', { 'data-roi-part': 'friction', style: { color: frictionPart.tone }, children: frictionPart.text }, 'friction')
      ]
    })
  } else if (proposalPart) {
    items.push({
      kind: 'scout',
      tone: proposalPart.tone,
      title: proposalPart.title,
      content: proposalPart.text
    })
  } else if (frictionPart) {
    items.push({
      kind: 'friction',
      tone: frictionPart.tone,
      title: frictionPart.title,
      content: frictionPart.text
    })
  }
  return items
}

export function RoleRoiStrip({ roleRoi = null, compact = false }) {
  const items = buildRoleRoiItems(roleRoi)
  if (!items.length) return null
  return jsxs('div', {
    'data-slot': 'role-roi-strip',
    style: {
      display: 'flex',
      alignItems: 'center',
      flexWrap: 'wrap',
      gap: compact ? 5 : 6,
      fontVariantNumeric: 'tabular-nums'
    },
    children: items.map(item => {
      const isMuted = item.tone === C.muted
      return jsx('span', {
        'data-slot': 'role-roi-pill',
        'data-roi-kind': item.kind,
        title: item.title,
        style: {
          display: 'inline-flex',
          alignItems: 'center',
          padding: compact ? '1px 7px' : '2px 9px',
          borderRadius: 999,
          fontSize: compact ? '0.66rem' : '0.72rem',
          fontWeight: 600,
          lineHeight: 1.4,
          whiteSpace: 'nowrap',
          color: item.tone,
          border: `1px solid ${isMuted ? C.border : `color-mix(in srgb, ${item.tone} 42%, ${C.border})`}`,
          background: isMuted
            ? 'color-mix(in srgb, var(--foreground) 3%, transparent)'
            : `color-mix(in srgb, ${item.tone} 10%, transparent)`
        },
        children: item.content
      }, item.kind)
    })
  })
}
