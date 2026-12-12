import { jsx, jsxs } from 'react/jsx-runtime'
import {
  ACCENT,
  BTN,
  C,
  str
} from './aurora-client.js'

const GUARDIAN_MODE_LABELS = { auto: 'Auto', advise: 'Advise', off: 'Off' }

export function summarizeLaneGuardian(laneObj) {
  const src = (laneObj && typeof laneObj === 'object')
    ? ((laneObj.guardian && typeof laneObj.guardian === 'object' && ('guardian_mode' in laneObj.guardian || 'guardian_state' in laneObj.guardian))
        ? laneObj.guardian
        : ((laneObj.lane_summary && typeof laneObj.lane_summary === 'object' && ('guardian_mode' in laneObj.lane_summary || 'guardian_state' in laneObj.lane_summary))
            ? laneObj.lane_summary
            : laneObj))
    : {}
  const rawMode = str(src?.guardian_mode || 'advise').trim().toLowerCase()
  const mode = (rawMode === 'off' || rawMode === 'advise' || rawMode === 'auto') ? rawMode : 'advise'
  const state = (src?.guardian_state && typeof src.guardian_state === 'object') ? src.guardian_state : {}

  const rawAnomalies = Array.isArray(state.anomalies) ? state.anomalies : []
  const anomalies = rawAnomalies.filter(a => a && typeof a === 'object')

  const rawSuggestions = Array.isArray(state.pending_suggestions)
    ? state.pending_suggestions
    : (Array.isArray(state.suggestions) ? state.suggestions : [])
  const suggestions = rawSuggestions.filter(s => {
    if (!s || typeof s !== 'object') return false
    const st = str(s.status).trim().toLowerCase()
    return st !== 'applied' && st !== 'dismissed'
  })

  const rawActions = Array.isArray(state.recent_actions)
    ? state.recent_actions
    : (Array.isArray(state.actions) ? state.actions : [])
  const recentActions = rawActions.filter(a => a && typeof a === 'object')

  const retroObj = (state.retro_meter && typeof state.retro_meter === 'object')
    ? state.retro_meter
    : ((state.retro && typeof state.retro === 'object') ? state.retro : {})

  const activeAccelerateCardId = str(
    state.active_accelerate_card_id ?? state.activeAccelerateCardId ?? retroObj.active_accelerate_card_id ?? ''
  ).trim() || null
  const activeRetroCardId = str(
    state.active_retro_card_id ?? state.activeRetroCardId ?? retroObj.active_retro_card_id ?? ''
  ).trim() || null

  const retroCommits = Number(
    state.retro_commits ?? state.commits_since_retro ?? state.settled_since_retro ?? retroObj.commits_since_retro ?? retroObj.commits ?? retroObj.settled ?? 0
  ) || 0
  const retroCommitThreshold = Number(
    state.retro_commit_threshold ?? state.commit_threshold ?? retroObj.commit_threshold ?? retroObj.settled_threshold ?? 15
  ) || 15
  const retroFriction = Number(
    state.retro_friction ?? state.friction_events ?? state.friction_since_retro ?? retroObj.friction_runs_24h ?? retroObj.friction ?? 0
  ) || 0
  const retroFrictionThreshold = Number(
    state.retro_friction_threshold ?? state.friction_threshold ?? retroObj.friction_threshold ?? 4
  ) || 4

  const rawStatus = str(state.status || '').trim().toLowerCase()
  const status = rawStatus === 'accelerating' || rawStatus === 'retro_running'
    ? rawStatus
    : (activeAccelerateCardId ? 'accelerating' : (activeRetroCardId ? 'retro_running' : (rawStatus || 'healthy')))

  const anomalyCount = anomalies.length
  const suggestionCount = suggestions.length

  let label = 'Healthy'
  let tone = 'ok'
  if (mode === 'off') {
    label = 'Guardian off'
    tone = 'muted'
  } else if (status === 'accelerating') {
    label = 'Accelerating'
    tone = 'info'
  } else if (status === 'retro_running') {
    label = 'Retro running'
    tone = 'info'
  } else if (anomalyCount > 0 || suggestionCount > 0) {
    const n = Math.max(anomalyCount, suggestionCount)
    label = `${n} drag signal${n === 1 ? '' : 's'}`
    tone = 'warn'
  }

  return {
    mode,
    status,
    label,
    tone,
    anomalyCount,
    suggestionCount,
    retroCommits,
    retroCommitThreshold,
    retroFriction,
    retroFrictionThreshold,
    anomalies,
    suggestions,
    recentActions,
    activeAccelerateCardId,
    activeRetroCardId
  }
}

function guardianToneColor(tone) {
  if (tone === 'warn') return '#f59e0b'
  if (tone === 'info') return '#3b82f6'
  if (tone === 'muted') return C.muted
  return '#22c55e'
}

export function LaneGuardianPill({ lane = '', guardian = null, summary = null, compact = false }) {
  const s = summary || summarizeLaneGuardian(guardian)
  const color = guardianToneColor(s.tone)
  const modeTag = GUARDIAN_MODE_LABELS[s.mode] || 'Advise'
  const laneKey = str(lane).trim()
  const isAlert = s.tone === 'warn' || s.tone === 'info'
  if (compact) {
    const compactLabel = s.tone === 'ok'
      ? 'guardian ok'
      : (s.tone === 'muted'
          ? 'guardian off'
          : s.label.replace(/ drag signals?$/, ' drag'))
    return jsxs('span', {
      'data-testid': 'lane-guardian-pill',
      'data-slot': 'lane-guardian-pill',
      'data-lane': laneKey || undefined,
      'data-guardian-mode': s.mode,
      'data-guardian-tone': s.tone,
      title: `Lane Guardian: ${s.label} (${modeTag})`,
      style: {
        display: 'inline-flex',
        alignItems: 'center',
        gap: 4,
        color: isAlert ? color : C.muted,
        opacity: s.tone === 'muted' ? 0.65 : 1,
        fontSize: '0.63rem',
        fontWeight: isAlert ? 600 : 500,
        fontVariantNumeric: 'tabular-nums',
        whiteSpace: 'nowrap',
        lineHeight: 1.35
      },
      children: [
        jsx('span', { style: { width: 4.5, height: 4.5, borderRadius: '50%', background: color, opacity: isAlert ? 1 : 0.65, flexShrink: 0 } }),
        jsx('span', { children: compactLabel })
      ]
    })
  }
  return jsxs('span', {
    'data-testid': 'lane-guardian-pill',
    'data-slot': 'lane-guardian-pill',
    'data-lane': laneKey || undefined,
    'data-guardian-mode': s.mode,
    'data-guardian-tone': s.tone,
    title: `Lane Guardian: ${s.label} (${modeTag})`,
    style: {
      display: 'inline-flex',
      alignItems: 'center',
      gap: 4,
      padding: '1px 7px',
      borderRadius: 999,
      border: `1px solid color-mix(in srgb, ${color} ${isAlert ? 38 : 24}%, transparent)`,
      background: `color-mix(in srgb, ${color} ${isAlert ? 9 : 5}%, transparent)`,
      color: isAlert ? color : C.muted,
      fontSize: '0.63rem',
      fontWeight: isAlert ? 650 : 550,
      fontVariantNumeric: 'tabular-nums',
      whiteSpace: 'nowrap'
    },
    children: [
      jsx('span', { style: { width: 5, height: 5, borderRadius: '50%', background: color, flexShrink: 0 } }),
      jsx('span', { children: s.label }),
      jsx('span', {
        style: {
          opacity: 0.72,
          paddingLeft: 3,
          borderLeft: `1px solid color-mix(in srgb, ${color} 28%, transparent)`,
          fontSize: '0.6rem',
          fontWeight: 550
        },
        children: modeTag
      })
    ]
  })
}

export function LaneGuardianPanel({
  lane,
  guardian = null,
  busy = '',
  onUpdateMode,
  onTrigger,
  onApplySuggestion,
  onDismissSuggestion
}) {
  const laneKey = str(lane).trim()
  const s = summarizeLaneGuardian(guardian)
  const isBusy = Boolean(busy) && str(busy).startsWith('guardian')
  const accelDisabled = isBusy || s.status === 'accelerating' || Boolean(s.activeAccelerateCardId)
  const retroDisabled = isBusy || s.status === 'retro_running' || Boolean(s.activeRetroCardId)
  const commitPct = Math.min(100, Math.round((s.retroCommits / Math.max(1, s.retroCommitThreshold)) * 100))
  const frictionPct = Math.min(100, Math.round((s.retroFriction / Math.max(1, s.retroFrictionThreshold)) * 100))
  const recentList = s.recentActions.slice(0, 5)
  const modes = [
    { id: 'auto', label: 'Auto' },
    { id: 'advise', label: 'Advise' },
    { id: 'off', label: 'Off' }
  ]

  return jsxs('div', {
    'data-testid': 'lane-guardian-panel',
    'data-slot': 'lane-guardian-panel',
    'data-lane': laneKey,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 7,
      padding: '8px 10px',
      borderRadius: 8,
      border: `1px solid ${C.border}`,
      background: 'color-mix(in srgb, var(--foreground) 2%, transparent)',
      fontSize: '0.73rem'
    },
    children: [
      // Header: Title + Status Pill + Mode Segmented Control + Trigger Buttons
      jsxs('div', {
        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
        children: [
          jsx('span', {
            style: { fontSize: '0.7rem', fontWeight: 700, color: C.muted, textTransform: 'uppercase', letterSpacing: '0.03em' },
            children: 'Lane Guardian'
          }),
          jsx(LaneGuardianPill, { lane: laneKey, summary: s }),
          jsxs('div', {
            'data-slot': 'guardian-mode-control',
            role: 'group',
            'aria-label': `Guardian mode for ${laneKey}`,
            style: {
              display: 'inline-flex',
              alignItems: 'center',
              gap: 2,
              padding: 2,
              borderRadius: 6,
              border: `1px solid ${C.border}`,
              background: 'color-mix(in srgb, var(--foreground) 3%, transparent)'
            },
            children: modes.map(m => {
              const selected = s.mode === m.id
              return jsx('button', {
                type: 'button',
                className: BTN,
                disabled: isBusy,
                'data-action': 'guardian-mode',
                'data-mode': m.id,
                'data-lane': laneKey,
                'aria-pressed': selected ? 'true' : 'false',
                style: {
                  height: 20,
                  padding: '0 7px',
                  fontSize: '0.66rem',
                  border: 'none',
                  borderRadius: 4,
                  ...(selected ? ACCENT : { background: 'transparent', color: C.muted })
                },
                onClick: () => { if (!selected) void onUpdateMode?.(laneKey, { guardian_mode: m.id }) },
                children: m.label
              }, m.id)
            })
          }),
          jsxs('div', {
            style: { marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 5 },
            children: [
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-testid': 'guardian-trigger-accelerate',
                'data-action': 'guardian-trigger-accelerate',
                'data-lane': laneKey,
                disabled: accelDisabled,
                onClick: () => void onTrigger?.(laneKey, 'accelerate'),
                style: { height: 22, padding: '0 8px', fontSize: '0.68rem', opacity: accelDisabled ? 0.55 : 1 },
                children: s.status === 'accelerating' ? 'Accelerating…' : 'Accelerate now'
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-testid': 'guardian-trigger-retro',
                'data-action': 'guardian-trigger-retro',
                'data-lane': laneKey,
                disabled: retroDisabled,
                onClick: () => void onTrigger?.(laneKey, 'retro'),
                style: { height: 22, padding: '0 8px', fontSize: '0.68rem', opacity: retroDisabled ? 0.55 : 1 },
                children: s.status === 'retro_running' ? 'Retro running…' : 'Retro now'
              })
            ]
          })
        ]
      }),

      // Retro Trigger Meter
      jsxs('div', {
        'data-slot': 'guardian-retro-meter',
        style: { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 8, fontSize: '0.68rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
        children: [
          jsx('span', {
            children: `Retro: ${s.retroCommits} / ${s.retroCommitThreshold} settled · ${s.retroFriction} / ${s.retroFrictionThreshold} friction`
          }),
          jsxs('div', {
            style: { display: 'inline-flex', alignItems: 'center', gap: 4, flex: '1 1 120px', maxWidth: 200 },
            children: [
              jsx('div', {
                title: `Settled: ${s.retroCommits}/${s.retroCommitThreshold}`,
                style: { flex: 1, height: 4, borderRadius: 999, background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', overflow: 'hidden' },
                children: jsx('div', { style: { width: `${commitPct}%`, height: '100%', background: commitPct >= 100 ? '#f59e0b' : '#10b981' } })
              }),
              jsx('div', {
                title: `Friction: ${s.retroFriction}/${s.retroFrictionThreshold}`,
                style: { flex: 1, height: 4, borderRadius: 999, background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', overflow: 'hidden' },
                children: jsx('div', { style: { width: `${frictionPct}%`, height: '100%', background: frictionPct >= 100 ? '#ef4444' : '#f59e0b' } })
              })
            ]
          })
        ]
      }),
      // Active Anomalies (Bottlenecks)
      s.anomalies.length > 0
        ? jsxs('div', {
            'data-slot': 'guardian-anomalies',
            style: { display: 'flex', flexDirection: 'column', gap: 4 },
            children: [
              jsx('span', { style: { fontSize: '0.65rem', fontWeight: 650, color: '#f59e0b', textTransform: 'uppercase' }, children: `Bottlenecks (${s.anomalies.length})` }),
              ...s.anomalies.map((a, idx) => {
                const fanout = Number(a.fanout ?? a.downstream_count ?? 0) || 0
                const blocker = str(a.root_blocker ?? a.card_id ?? a.blocker ?? '').trim()
                const textLabel = str(a.summary || a.title || a.message || a.kind || 'Drag signal')
                return jsxs('div', {
                  'data-slot': 'guardian-anomaly-item',
                  style: {
                    display: 'flex',
                    alignItems: 'center',
                    gap: 6,
                    flexWrap: 'wrap',
                    padding: '4px 7px',
                    borderRadius: 6,
                    border: '1px solid color-mix(in srgb, #f59e0b 40%, transparent)',
                    background: 'color-mix(in srgb, #f59e0b 8%, transparent)',
                    fontSize: '0.7rem'
                  },
                  children: [
                    jsx('span', { style: { flex: 1, minWidth: 0 }, children: textLabel }),
                    blocker ? jsx('code', { style: { fontSize: '0.64rem', color: C.muted }, children: blocker }) : null,
                    fanout > 0
                      ? jsx('span', {
                          style: { padding: '0 5px', borderRadius: 999, border: '1px solid color-mix(in srgb, #f59e0b 55%, transparent)', color: '#f59e0b', fontSize: '0.62rem', fontWeight: 700 },
                          children: `fanout ${fanout}`
                        })
                      : null
                  ]
                }, str(a.id || idx))
              })
            ]
          })
        : null,
      // Pending Suggestions
      s.suggestions.length > 0
        ? jsxs('div', {
            'data-slot': 'guardian-suggestions',
            style: { display: 'flex', flexDirection: 'column', gap: 4 },
            children: [
              jsx('span', { style: { fontSize: '0.65rem', fontWeight: 650, color: C.muted, textTransform: 'uppercase' }, children: `Pending Suggestions (${s.suggestions.length})` }),
              ...s.suggestions.map((sg, idx) => {
                const sid = str(sg.id || sg.suggestion_id || `s-${idx}`)
                const isManual = str(sg.action || sg.kind || '').toLowerCase() === 'manual' || sg.manual === true || sg.auto_applicable === false
                const titleTxt = str(sg.summary || sg.title || sg.description || sid)
                return jsxs('div', {
                  'data-slot': 'guardian-suggestion-item',
                  'data-suggestion-id': sid,
                  style: {
                    display: 'flex',
                    alignItems: 'center',
                    gap: 6,
                    flexWrap: 'wrap',
                    padding: '4px 7px',
                    borderRadius: 6,
                    border: `1px solid ${C.border}`,
                    background: 'color-mix(in srgb, var(--foreground) 3%, transparent)',
                    fontSize: '0.7rem'
                  },
                  children: [
                    jsx('span', { style: { flex: 1, minWidth: 0 }, children: titleTxt }),
                    !isManual
                      ? jsx('button', {
                          type: 'button',
                          className: BTN,
                          'data-action': 'guardian-apply-suggestion',
                          'data-suggestion-id': sid,
                          'data-lane': laneKey,
                          disabled: isBusy,
                          onClick: () => void onApplySuggestion?.(laneKey, sid),
                          style: { ...ACCENT, height: 20, padding: '0 7px', fontSize: '0.65rem' },
                          children: 'Apply'
                        })
                      : null,
                    jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'guardian-dismiss-suggestion',
                      'data-suggestion-id': sid,
                      'data-lane': laneKey,
                      disabled: isBusy,
                      onClick: () => void onDismissSuggestion?.(laneKey, sid),
                      style: { height: 20, padding: '0 7px', fontSize: '0.65rem', color: C.muted },
                      children: 'Dismiss'
                    })
                  ]
                }, sid)
              })
            ]
          })
        : null,
      // Recent Guardian Actions (last 5)
      recentList.length > 0
        ? jsxs('div', {
            'data-slot': 'guardian-recent-actions',
            style: { display: 'flex', flexDirection: 'column', gap: 3, paddingTop: 2, borderTop: `1px solid color-mix(in srgb, ${C.border} 50%, transparent)` },
            children: [
              jsx('span', { style: { fontSize: '0.63rem', fontWeight: 650, color: C.muted, textTransform: 'uppercase' }, children: 'Recent Actions' }),
              ...recentList.map((act, idx) => {
                const outcome = str(act.outcome || act.status || 'ok').trim().toLowerCase()
                const outColor = outcome === 'failed' || outcome === 'error' ? '#ef4444' : (outcome === 'skipped' || outcome === 'dismissed' ? C.muted : '#22c55e')
                const ts = str(act.at || act.timestamp || act.created_at || '').trim()
                return jsxs('div', {
                  'data-slot': 'guardian-recent-action-item',
                  style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.67rem', color: C.muted },
                  children: [
                    jsx('span', { style: { flex: 1, color: 'var(--foreground)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: str(act.summary || act.title || act.action || 'Action') }),
                    ts ? jsx('span', { style: { fontSize: '0.62rem', fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap' }, children: ts }) : null,
                    jsx('span', {
                      style: {
                        padding: '0 5px',
                        borderRadius: 999,
                        border: `1px solid color-mix(in srgb, ${outColor} 50%, transparent)`,
                        color: outColor,
                        fontSize: '0.6rem',
                        fontWeight: 650,
                        whiteSpace: 'nowrap'
                      },
                      children: outcome
                    })
                  ]
                }, str(act.id || idx))
              })
            ]
          })
        : null
    ]
  })
}
