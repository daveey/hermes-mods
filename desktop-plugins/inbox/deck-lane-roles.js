import { jsx, jsxs } from 'react/jsx-runtime'
import { BTN, C, str } from './aurora-client.js'
import { fmtRelShort } from './deck-lane-progress-model.js'
import { LaneDeckSection } from './deck-lane-section.js'
import { CANONICAL_DECK_ROLES, RoleTranscriptView } from './deck-role-log.js'
import { ROLE_POLICY_TTLS } from './deck-role-policy.js'

export function renderMetaOperations({
  metaSummary,
  deckSections,
  toggleSection,
  isAccelRunning,
  accelTl,
  actionBusy,
  store,
  laneKey,
  accelLastNum,
  guardianSummary,
  inCiMq,
  loop,
  isRetroRunning,
  retroLastNum
}) {
  return jsx(LaneDeckSection, {
    id: 'meta',
    title: 'Meta-Ops',
    summary: metaSummary,
    open: deckSections.meta,
    onToggle: toggleSection('meta'),
    children: [
      // Accelerate Graph Numerical Summary + Session Log card
      jsxs('div', {
        'data-slot': 'meta-op-card-accelerate',
        'data-running': isAccelRunning ? 'true' : 'false',
        style: {
          display: 'flex',
          flexDirection: 'column',
          gap: 6,
          padding: '8px 9px',
          borderRadius: 7,
          border: `1px solid ${isAccelRunning ? 'color-mix(in srgb, #3b82f6 50%, var(--border))' : C.border}`,
          background: isAccelRunning ? 'color-mix(in srgb, #3b82f6 8%, transparent)' : 'transparent'
        },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', gap: 6 },
                children: [
                  jsx('span', { style: { width: 6, height: 6, borderRadius: 999, background: isAccelRunning ? '#3b82f6' : '#64748b' } }),
                  jsx('strong', { style: { fontSize: '0.73rem' }, children: 'Accelerate Graph' }),
                  jsx('span', {
                    style: { padding: '0 5px', borderRadius: 4, fontSize: '0.58rem', fontWeight: 700, color: isAccelRunning ? '#3b82f6' : C.muted, background: isAccelRunning ? 'color-mix(in srgb, #3b82f6 16%, transparent)' : 'color-mix(in srgb, var(--foreground) 6%, transparent)' },
                    children: isAccelRunning ? 'RUNNING' : (accelTl?.last_run_at ? fmtRelShort(accelTl.last_run_at) : 'IDLE')
                  })
                ]
              }),
              jsxs('div', {
                style: { display: 'inline-flex', alignItems: 'center', gap: 4 },
                children: [
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'trigger-meta-accelerate',
                    disabled: Boolean(actionBusy),
                    onClick: () => void store.triggerLaneRole?.(laneKey, 'accelerate'),
                    style: { height: 20, padding: '0 6px', fontSize: '0.63rem' },
                    children: '▶ Run'
                  }),
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'open-meta-accelerate-logs',
                    onClick: () => void store.openRoleSessionLogs?.(laneKey, 'accelerate', { label: 'Accelerate Graph' }),
                    style: { height: 20, padding: '0 6px', fontSize: '0.63rem', color: 'var(--accent)' },
                    children: '📜 Session Log'
                  })
                ]
              })
            ]
          }),
          jsxs('div', {
            'data-slot': 'meta-op-accelerate-metrics',
            style: { display: 'grid', gridTemplateColumns: 'repeat(4, minmax(0, 1fr))', gap: 5 },
            children: [
              jsxs('div', {
                style: { padding: '4px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)' },
                children: [
                  jsx('div', { style: { fontSize: '0.55rem', color: C.muted }, children: 'Gates Boosted' }),
                  jsx('div', { style: { fontSize: '0.73rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: String(accelLastNum?.gates_boosted ?? accelLastNum?.priority_boosts ?? guardianSummary.suggestions.filter(s => s.kind === 'root_blocker').length) })
                ]
              }),
              jsxs('div', {
                style: { padding: '4px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)' },
                children: [
                  jsx('div', { style: { fontSize: '0.55rem', color: C.muted }, children: 'Drag Signals' }),
                  jsx('div', { style: { fontSize: '0.73rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: String(accelLastNum?.edges_cut ?? guardianSummary.anomalyCount) })
                ]
              }),
              jsxs('div', {
                style: { padding: '4px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)' },
                children: [
                  jsx('div', { style: { fontSize: '0.55rem', color: C.muted }, children: 'CI / MQ' }),
                  jsx('div', { style: { fontSize: '0.73rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: str(accelLastNum?.ci_pr_drag ?? `${inCiMq} open`) })
                ]
              }),
              jsxs('div', {
                style: { padding: '4px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)' },
                children: [
                  jsx('div', { style: { fontSize: '0.55rem', color: C.muted }, children: 'ETA / Gain' }),
                  jsx('div', { style: { fontSize: '0.73rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: str(accelLastNum?.eta_impact ?? (loop?.rolling_eta_days != null ? `${Number(loop.rolling_eta_days).toFixed(1)}d` : '—')) })
                ]
              })
            ]
          })
        ]
      }),
      // Retro & Simplification Numerical Summary + Session Log card
      jsxs('div', {
        'data-slot': 'meta-op-card-retro',
        'data-running': isRetroRunning ? 'true' : 'false',
        style: {
          display: 'flex',
          flexDirection: 'column',
          gap: 6,
          padding: '8px 9px',
          borderRadius: 7,
          border: `1px solid ${isRetroRunning ? 'color-mix(in srgb, #ec4899 50%, var(--border))' : C.border}`,
          background: isRetroRunning ? 'color-mix(in srgb, #ec4899 8%, transparent)' : 'transparent'
        },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', gap: 6 },
                children: [
                  jsx('span', { style: { width: 6, height: 6, borderRadius: 999, background: isRetroRunning ? '#ec4899' : '#64748b' } }),
                  jsx('strong', { style: { fontSize: '0.73rem' }, children: 'Retro & Simplify' }),
                  jsx('span', {
                    style: { padding: '0 5px', borderRadius: 4, fontSize: '0.58rem', fontWeight: 700, color: isRetroRunning ? '#ec4899' : C.muted, background: isRetroRunning ? 'color-mix(in srgb, #ec4899 16%, transparent)' : 'color-mix(in srgb, var(--foreground) 6%, transparent)' },
                    children: isRetroRunning ? 'RUNNING' : `${guardianSummary.retroCommits}/${guardianSummary.retroCommitThreshold} commits`
                  })
                ]
              }),
              jsxs('div', {
                style: { display: 'inline-flex', alignItems: 'center', gap: 4 },
                children: [
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'trigger-meta-retro',
                    disabled: Boolean(actionBusy),
                    onClick: () => void store.triggerLaneRole?.(laneKey, 'retro_probes'),
                    style: { height: 20, padding: '0 6px', fontSize: '0.63rem' },
                    children: '▶ Run'
                  }),
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'open-meta-retro-logs',
                    onClick: () => void store.openRoleSessionLogs?.(laneKey, 'retro_probes', { label: 'Retro & Probes' }),
                    style: { height: 20, padding: '0 6px', fontSize: '0.63rem', color: 'var(--accent)' },
                    children: '📜 Session Log'
                  })
                ]
              })
            ]
          }),
          jsxs('div', {
            'data-slot': 'meta-op-retro-metrics',
            style: { display: 'grid', gridTemplateColumns: 'repeat(4, minmax(0, 1fr))', gap: 5 },
            children: [
              jsxs('div', {
                style: { padding: '4px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)' },
                children: [
                  jsx('div', { style: { fontSize: '0.55rem', color: C.muted }, children: 'Net LOC' }),
                  jsx('div', {
                    style: { fontSize: '0.73rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums', color: Number(retroLastNum?.net_loc_delta) < 0 ? '#22c55e' : 'var(--foreground)' },
                    children: retroLastNum?.net_loc_delta != null
                      ? `${Number(retroLastNum.net_loc_delta) > 0 ? '+' : ''}${retroLastNum.net_loc_delta}`
                      : '—'
                  })
                ]
              }),
              jsxs('div', {
                style: { padding: '4px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)' },
                children: [
                  jsx('div', { style: { fontSize: '0.55rem', color: C.muted }, children: 'Files Audited' }),
                  jsx('div', { style: { fontSize: '0.73rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: str(retroLastNum?.files_audited ?? '—') })
                ]
              }),
              jsxs('div', {
                style: { padding: '4px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)' },
                children: [
                  jsx('div', { style: { fontSize: '0.55rem', color: C.muted }, children: 'Notes Budget' }),
                  jsx('div', { style: { fontSize: '0.73rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: retroLastNum?.notes_tokens_after != null ? `${retroLastNum.notes_tokens_after}/${retroLastNum.notes_token_budget || 4000}` : '≤4k tok' })
                ]
              }),
              jsxs('div', {
                style: { padding: '4px 6px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)' },
                children: [
                  jsx('div', { style: { fontSize: '0.55rem', color: C.muted }, children: 'Friction 24h' }),
                  jsx('div', { style: { fontSize: '0.73rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: retroLastNum?.traps_graduated != null ? `${retroLastNum.traps_graduated} traps` : `${guardianSummary.retroFriction}/${guardianSummary.retroFrictionThreshold}` })
                ]
              })
            ]
          })
        ]
      })
    ]
  })
}

export function renderLaneOperations({
  opsSummary,
  deckSections,
  toggleSection,
  presets,
  policyState,
  actionBusy,
  store,
  laneKey,
  policyTtl,
  setPolicyTtl,
  view,
  loop,
  roleRowByKey,
  localRoleOv,
  roleInspector,
  workingSoonCards,
  row
}) {
  return jsx(LaneDeckSection, {
    id: 'ops',
    title: 'Ops & Roles',
    summary: opsSummary,
    open: deckSections.ops,
    onToggle: toggleSection('ops'),
    children: jsxs('div', {
        'data-slot': 'lane-deck-ops',
        style: { display: 'flex', flexDirection: 'column', gap: 10 },
        children: [
          // 6. Roles, Concrete Frequencies & Session Logs
          jsxs('div', {
            'data-slot': 'lane-deck-roles',
            style: {
              display: 'flex',
              flexDirection: 'column',
              gap: 8,
              padding: 10,
              borderRadius: 9,
              border: `1px solid ${C.border}`,
              background: 'color-mix(in srgb, var(--foreground) 1.8%, transparent)'
            },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, flexWrap: 'wrap' },
                children: [
                  jsx('strong', { style: { fontSize: '0.76rem' }, children: 'Roles, Frequencies & Session Logs' }),
                  jsxs('div', {
                    style: { display: 'inline-flex', alignItems: 'center', gap: 4, flexWrap: 'wrap' },
                    children: [
                      ...presets.map(p => {
                        const isAct = policyState.activePreset === p.id
                        return jsx('button', {
                          type: 'button',
                          'data-slot': 'lane-role-preset-pill',
                          'data-preset': p.id,
                          disabled: Boolean(actionBusy),
                          onClick: () => void store.updateLaneRolePolicy?.(laneKey, {
                            preset: p.id,
                            ...(policyTtl ? { ttl_seconds: Number(policyTtl) } : {})
                          }),
                          style: {
                            padding: '1px 6px',
                            borderRadius: 5,
                            fontSize: '0.62rem',
                            fontWeight: isAct ? 700 : 500,
                            cursor: 'pointer',
                            border: isAct ? '1px solid var(--accent)' : `1px solid ${C.border}`,
                            background: isAct ? 'color-mix(in srgb, var(--accent) 15%, transparent)' : 'transparent',
                            color: isAct ? 'var(--foreground)' : C.muted
                          },
                          children: p.label
                        }, p.id)
                      }),
                      jsx('select', {
                        'aria-label': 'Role policy TTL',
                        value: policyTtl,
                        onChange: e => setPolicyTtl(e.target.value),
                        style: { height: 20, fontSize: '0.61rem', borderRadius: 4, border: `1px solid ${C.border}`, background: 'transparent', color: C.muted, padding: '0 3px' },
                        children: ROLE_POLICY_TTLS.map(t => jsx('option', { value: t.id, children: t.label }, t.id || 'always'))
                      })
                    ]
                  })
                ]
              }),

              // All 7 Canonical Loop Roles
              ...(() => {
                const approvalOverrides = (view?.approval_overrides && typeof view.approval_overrides === 'object' ? view.approval_overrides : null)
                  || (loop?.approval_overrides && typeof loop.approval_overrides === 'object' ? loop.approval_overrides : null)
                  || (view?.lane_summary?.approval_overrides && typeof view.lane_summary.approval_overrides === 'object' ? view.lane_summary.approval_overrides : {})
                const optionFromApprovalOverride = roleName => {
                  const entry = approvalOverrides?.[roleName]
                  if (!entry || typeof entry !== 'object' || entry.limit_usd === undefined || entry.limit_usd === null) return null
                  const lim = entry.limit_usd
                  if (roleName === 'critic_promoter') {
                    if (lim === 'ask_all') return 'Ask All'
                    if (Number(lim) >= 30) return 'Auto <=$30'
                    if (Number(lim) >= 15) return 'Auto <=$15'
                    return 'Auto <=$5'
                  }
                  if (roleName === 'vetter') {
                    if (lim === 'ask_all') return 'Conservative'
                    if (Number(lim) >= 30) return 'Autonomous'
                    return 'Standard'
                  }
                  return null
                }
                return CANONICAL_DECK_ROLES.map(spec => {
                  const tlRow = roleRowByKey[spec.role] || null
                  const opts = Array.isArray(tlRow?.frequency_options) && tlRow.frequency_options.length > 0
                    ? tlRow.frequency_options
                    : spec.options
                  const dialLevel = spec.dialKey ? str(policyState.dials?.[spec.dialKey] || 'med').toLowerCase() : str(tlRow?.level || 'med').toLowerCase()
                  const ovVal = localRoleOv[`${laneKey}:${spec.role}`]
                  const approvalOpt = optionFromApprovalOverride(spec.role)
                  const currentOpt = ovVal
                    || approvalOpt
                    || (spec.dialKey ? spec.levelToOption[dialLevel] : null)
                    || (tlRow?.next_trigger_label && opts.includes(tlRow.next_trigger_label) ? tlRow.next_trigger_label : null)
                    || spec.levelToOption[dialLevel]
                    || opts[Math.min(2, opts.length - 1)]
                const activeCnt = Number(tlRow?.active_count || 0) || 0
                const ticks = Array.isArray(tlRow?.ticks_12h) ? tlRow.ticks_12h : []
                const logsActive = roleInspector && roleInspector.lane === laneKey && roleInspector.role === spec.role

                return jsxs('div', {
                  'data-slot': 'lane-role-row',
                  'data-role': spec.role,
                  style: {
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 5,
                    padding: '7px 8px',
                    borderRadius: 7,
                    border: `1px solid ${logsActive ? 'var(--accent)' : C.border}`,
                    background: 'var(--background)'
                  },
                  children: [
                    jsxs('div', {
                      style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                      children: [
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 },
                          children: [
                            jsx('span', { style: { width: 7, height: 7, borderRadius: 999, background: spec.color, flexShrink: 0 } }),
                            jsx('strong', { style: { fontSize: '0.73rem' }, children: spec.title }),
                            activeCnt > 0
                              ? jsx('span', {
                                  style: { padding: '0 5px', borderRadius: 999, background: 'color-mix(in srgb, #22c55e 16%, transparent)', color: '#22c55e', fontSize: '0.59rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' },
                                  children: `${activeCnt} active`
                                })
                              : null
                          ]
                        }),
                        jsxs('div', {
                          style: { display: 'inline-flex', alignItems: 'center', gap: 4 },
                          children: [
                            jsx('button', {
                              type: 'button',
                              className: BTN,
                              'data-slot': 'lane-role-trigger-btn',
                              'data-role': spec.role,
                              title: `Trigger ${spec.title} pass immediately`,
                              disabled: Boolean(actionBusy),
                              onClick: () => void store.triggerLaneRole?.(laneKey, spec.role),
                              style: { height: 20, padding: '0 6px', fontSize: '0.62rem' },
                              children: '▶'
                            }),
                            jsx('button', {
                              type: 'button',
                              className: BTN,
                              'data-slot': 'lane-role-logs-btn',
                              'data-role': spec.role,
                              title: `Inspect ${spec.title} session logs`,
                              onClick: () => (logsActive
                                ? store.closeRoleSessionLogs?.()
                                : void store.openRoleSessionLogs?.(laneKey, spec.role, { label: spec.title })),
                              style: {
                                height: 20,
                                padding: '0 6px',
                                fontSize: '0.62rem',
                                color: logsActive ? 'var(--accent)' : undefined,
                                borderColor: logsActive ? 'var(--accent)' : undefined
                              },
                              children: ticks.length > 0 ? `📜 Logs (${ticks.length})` : '📜 Logs'
                            })
                          ]
                        })
                      ]
                    }),
                    // Concrete Clickable Frequency / Threshold Pills
                    jsxs('div', {
                      style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, flexWrap: 'wrap' },
                      children: [
                        jsx('div', {
                          'data-slot': 'lane-role-freq-pills',
                          'data-role': spec.role,
                          style: { display: 'inline-flex', alignItems: 'center', gap: 3, flexWrap: 'wrap' },
                          children: opts.map(opt => {
                            const activeOpt = str(currentOpt).toLowerCase() === str(opt).toLowerCase()
                            const disp = spec.optionDisplay?.[opt] || opt
                            return jsx('button', {
                              type: 'button',
                              'data-slot': 'lane-role-freq-pill',
                              'data-role': spec.role,
                              'data-option': opt,
                              'aria-pressed': activeOpt ? 'true' : 'false',
                              onClick: () => void store.setLaneRoleFrequency?.(laneKey, spec.role, opt, { ttlSeconds: policyTtl ? Number(policyTtl) : null }),
                              style: {
                                padding: '1px 6px',
                                borderRadius: 5,
                                fontSize: '0.62rem',
                                fontWeight: activeOpt ? 700 : 500,
                                cursor: 'pointer',
                                border: activeOpt ? `1px solid ${spec.color}` : `1px solid ${C.border}`,
                                background: activeOpt ? `color-mix(in srgb, ${spec.color} 16%, transparent)` : 'transparent',
                                color: activeOpt ? 'var(--foreground)' : C.muted
                              },
                              children: disp
                            }, opt)
                          })
                        }),
                        // 12h Pulse Timeline Dots + Last/Next Readout
                        jsxs('div', {
                          'data-slot': 'lane-role-timeline',
                          style: { display: 'inline-flex', alignItems: 'center', gap: 4 },
                          children: [
                            ticks.length > 0
                              ? jsx('div', {
                                  style: { display: 'inline-flex', alignItems: 'center', gap: 2 },
                                  children: ticks.slice(-10).map((t, tIdx) => {
                                    const st = str(t?.status || '').toLowerCase()
                                    const dotC = st === 'running' ? '#3b82f6' : (st === 'failed' || st === 'error' ? '#ef4444' : '#22c55e')
                                    return jsx('button', {
                                      type: 'button',
                                      title: `${spec.title} · ${st || 'run'} (${fmtRelShort(t.at)}) — click for log`,
                                      onClick: () => void store.openRoleSessionLogs?.(laneKey, spec.role, { runId: t.run_id || null, label: spec.title }),
                                      style: { width: 7, height: 7, padding: 0, borderRadius: 999, border: 0, background: dotC, cursor: 'pointer' }
                                    }, str(t.run_id || tIdx))
                                  })
                                })
                              : null,
                            jsx('span', {
                              style: { fontSize: '0.59rem', color: C.muted, fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap' },
                              children: tlRow?.last_run_at
                                ? `last ${fmtRelShort(tlRow.last_run_at)}`
                                : `next: ${spec.optionDisplay?.[currentOpt] || currentOpt}`
                            })
                          ]
                        })
                      ]
                    })
                  ]
                }, spec.role)
                })
              })(),

              // Inline Role Session Log Inspector (when open for this lane)
              roleInspector && roleInspector.lane === laneKey
                ? jsx(RoleTranscriptView, { store, inspector: roleInspector, compact: true })
                : null
            ]
          }),

          // 7. Working On Soon (active tasks live in top-level "In Flight Right Now" section)
          jsxs('div', {
            'data-slot': 'lane-deck-working-soon',
            style: { display: 'flex', flexDirection: 'column', gap: 6, padding: 10, borderRadius: 9, border: `1px solid ${C.border}` },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between' },
                children: [
                  jsx('strong', { style: { fontSize: '0.75rem' }, children: `Working On Soon (${workingSoonCards.length})` }),
                  jsx('span', { style: { fontSize: '0.64rem', color: C.muted }, children: 'Ready + Unblocking' })
                ]
              }),
              workingSoonCards.length > 0
                ? workingSoonCards.slice(0, 6).map((w, idx) => {
                    const cid = str(w.card_id || w.id || idx)
                    const st = str(w.state || 'READY').toUpperCase()
                    const isUnblocking = st.includes('UNBLOCK')
                    const badgeCol = isUnblocking ? '#06b6d4' : '#22c55e'
                    return jsxs('div', {
                      'data-slot': 'lane-working-soon-row',
                      'data-card-id': cid,
                      style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, padding: '5px 8px', borderRadius: 6, border: `1px solid ${C.border}` },
                      children: [
                        jsx('span', { style: { fontSize: '0.71rem', minWidth: 0, flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: str(w.title || cid) }),
                        jsxs('div', {
                          style: { display: 'inline-flex', alignItems: 'center', gap: 4, flexShrink: 0 },
                          children: [
                            Number(w.downstream_fanout) > 0 ? jsx('span', { style: { fontSize: '0.6rem', color: '#f59e0b', fontWeight: 700 }, children: `+${w.downstream_fanout}` }) : null,
                            jsx('span', { style: { padding: '0 5px', borderRadius: 4, border: `1px solid color-mix(in srgb, ${badgeCol} 45%, transparent)`, color: badgeCol, fontSize: '0.57rem', fontWeight: 700 }, children: isUnblocking ? 'UNBLOCKING' : 'READY' })
                          ]
                        })
                      ]
                    }, cid)
                  })
                : jsx('div', { style: { fontSize: '0.7rem', color: C.muted }, children: row.ready === 0 && (row.scheduled || 0) === 0 ? 'No tasks currently scheduled.' : `${row.ready} ready cards queued.` })
            ]
          })
        ]
      })
  })
}
