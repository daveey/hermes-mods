import { useValue } from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'
import {
  ACCENT,
  BTN,
  C,
  FALLBACK_BOOL_ATOM,
  str
} from './aurora-client.js'
import { fmtRelShort } from './deck-lane-progress-model.js'

export const CANONICAL_DECK_ROLES = [
  {
    role: 'accelerate',
    title: 'Accelerate Graph',
    short: 'Accelerate',
    color: '#3b82f6',
    dialKey: 'accelerate',
    options: ['Off', '2h', '1h', '30m'],
    levelToOption: { off: 'Off', low: '2h', med: '1h', high: '30m' }
  },
  {
    role: 'scout',
    title: 'Scout',
    short: 'Scout',
    color: '#10b981',
    dialKey: 'discover',
    options: ['Off', '6h·10%', '2h·20%', '30m·30%'],
    levelToOption: { off: 'Off', low: '6h·10%', med: '2h·20%', high: '30m·30%' }
  },
  {
    role: 'critic_promoter',
    title: 'Critic → Promoter',
    short: 'Critic/Promoter',
    color: '#a855f7',
    dialKey: null,
    options: ['Ask All', 'Auto <=$5', 'Auto <=$15', 'Auto <=$30'],
    optionDisplay: { 'Ask All': 'Ask All', 'Auto <=$5': '≤$5', 'Auto <=$15': '≤$15', 'Auto <=$30': '≤$30' },
    levelToOption: { off: 'Ask All', low: 'Auto <=$5', med: 'Auto <=$15', high: 'Auto <=$30' }
  },
  {
    role: 'builder',
    title: 'Builder',
    short: 'Builder',
    color: '#22c55e',
    dialKey: 'build',
    options: ['Paused', 'Floor', 'Steady', 'Burst'],
    levelToOption: { off: 'Paused', low: 'Floor', med: 'Steady', high: 'Burst' }
  },
  {
    role: 'judge',
    title: 'Judge',
    short: 'Judge',
    color: '#f59e0b',
    dialKey: 'judge',
    options: ['Off', 'Specs', 'Risk-Tier', 'Every PR'],
    levelToOption: { off: 'Off', low: 'Specs', med: 'Risk-Tier', high: 'Every PR' }
  },
  {
    role: 'retro_probes',
    title: 'Retro & Probes',
    short: 'Retro',
    color: '#ec4899',
    dialKey: 'retro_hygiene',
    options: ['Off', '40c·4h', '25c·2h', '15c·1h'],
    levelToOption: { off: 'Off', low: '40c·4h', med: '25c·2h', high: '15c·1h' }
  },
  {
    role: 'vetter',
    title: 'Vetter',
    short: 'Vetter',
    color: '#06b6d4',
    dialKey: null,
    options: ['Conservative', 'Standard', 'Autonomous'],
    levelToOption: { off: 'Conservative', low: 'Conservative', med: 'Standard', high: 'Autonomous' }
  }
]

export function RoleTranscriptView({ store, inspector, compact = true }) {
  if (!inspector) return null
  const runs = Array.isArray(inspector.runs) ? inspector.runs : []
  const selId = str(inspector.selectedRunId || runs[0]?.id || runs[0]?.run_id || runs[0]?.session_id || '')
  const transcript = (selId && inspector.transcriptByRun?.[selId]) || []
  return jsxs('div', {
    'data-slot': 'lane-deck-role-logs',
    'data-role': inspector.role,
    'data-lane': inspector.lane,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 8,
      padding: compact ? 10 : 14,
      borderRadius: 9,
      border: `1px solid color-mix(in srgb, var(--accent) 40%, ${C.border})`,
      background: 'color-mix(in srgb, var(--foreground) 3%, transparent)'
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, flexWrap: 'wrap' },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 },
            children: [
              jsx('span', {
                style: { padding: '1px 6px', borderRadius: 4, background: 'color-mix(in srgb, var(--accent) 16%, transparent)', color: 'var(--accent)', fontSize: '0.62rem', fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.05em' },
                children: 'Role Session Log'
              }),
              jsx('strong', { style: { fontSize: '0.77rem' }, children: `${inspector.label} · ${inspector.lane}` })
            ]
          }),
          jsxs('div', {
            style: { display: 'inline-flex', alignItems: 'center', gap: 5 },
            children: [
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'refresh-role-logs',
                onClick: () => void store.openRoleSessionLogs?.(inspector.lane, inspector.role, { runId: selId || null, wide: !compact, label: inspector.label }),
                style: { height: 21, padding: '0 7px', fontSize: '0.66rem' },
                children: '↻ Refresh'
              }),
              compact
                ? jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'open-role-log-wide',
                    onClick: () => store.openRoleLogWide?.(),
                    style: { height: 21, padding: '0 7px', fontSize: '0.66rem', color: 'var(--accent)' },
                    children: 'Open Wide in Middle ↗'
                  })
                : null,
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'close-role-logs',
                onClick: () => store.closeRoleSessionLogs?.(),
                style: { height: 21, padding: '0 6px', fontSize: '0.66rem' },
                children: '✕'
              })
            ]
          })
        ]
      }),
      runs.length > 0
        ? jsx('div', {
            'data-slot': 'role-log-run-pills',
            style: { display: 'flex', alignItems: 'center', gap: 5, overflowX: 'auto', paddingBottom: 2 },
            children: runs.slice(0, 12).map((r, idx) => {
              const rid = str(r.id || r.run_id || r.session_id || idx)
              const active = rid === selId
              const st = str(r.status || 'done').toLowerCase()
              const dotCol = st === 'running' ? '#3b82f6' : (st === 'failed' || st === 'error' ? '#ef4444' : '#22c55e')
              return jsxs('button', {
                type: 'button',
                'data-slot': 'role-log-run-pill',
                'data-run-id': rid,
                onClick: () => void store.selectRoleSessionRun?.(rid),
                style: {
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 4,
                  height: 21,
                  padding: '0 7px',
                  borderRadius: 999,
                  fontSize: '0.65rem',
                  fontWeight: active ? 700 : 500,
                  cursor: 'pointer',
                  whiteSpace: 'nowrap',
                  border: active ? '1px solid var(--accent)' : `1px solid ${C.border}`,
                  background: active ? 'color-mix(in srgb, var(--accent) 15%, transparent)' : 'transparent',
                  color: active ? 'var(--foreground)' : C.muted
                },
                children: [
                  jsx('span', { style: { width: 5, height: 5, borderRadius: 999, background: dotCol } }),
                  jsx('span', { children: r.started_at ? fmtRelShort(r.started_at) : `Run #${idx + 1}` })
                ]
              }, rid)
            })
          })
        : null,
      inspector.loading
        ? jsx('div', { style: { fontSize: '0.73rem', color: C.muted, padding: '8px 2px' }, children: 'Loading session transcript…' })
        : inspector.error
          ? jsx('div', { style: { fontSize: '0.73rem', color: '#ef4444', padding: '6px 2px' }, children: inspector.error })
          : jsx('div', {
              'data-slot': 'role-log-transcript',
              style: {
                display: 'flex',
                flexDirection: 'column',
                gap: 6,
                maxHeight: compact ? 260 : '68vh',
                overflowY: 'auto',
                paddingRight: 2
              },
              children: transcript.length > 0
                ? transcript.map((m, idx) => {
                    const roleTag = str(m.role || 'assistant').toUpperCase()
                    const tagColor = m.role === 'user' ? '#38bdf8' : (m.role === 'tool' || m.role === 'tool_call' ? '#a855f7' : '#22c55e')
                    return jsxs('div', {
                      'data-slot': 'role-log-turn',
                      style: {
                        padding: '6px 8px',
                        borderRadius: 6,
                        border: `1px solid ${C.border}`,
                        background: 'color-mix(in srgb, var(--background, #0b0d12) 65%, transparent)',
                        fontSize: '0.71rem',
                        lineHeight: 1.4
                      },
                      children: [
                        jsxs('div', {
                          style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 3 },
                          children: [
                            jsx('span', { style: { fontSize: '0.6rem', fontWeight: 700, color: tagColor, letterSpacing: '0.05em' }, children: roleTag }),
                            m.timestamp ? jsx('span', { style: { fontSize: '0.6rem', color: C.muted }, children: fmtRelShort(m.timestamp) }) : null
                          ]
                        }),
                        jsx('pre', {
                          style: { margin: 0, whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: '0.68rem', color: 'var(--foreground)' },
                          children: str(m.text)
                        })
                      ]
                    }, `${m.id || idx}`)
                  })
                : jsx('div', { style: { fontSize: '0.72rem', color: C.muted, padding: '6px 2px' }, children: 'No recent role runs recorded yet. Click ▶ on any role to run an immediate pass.' })
            })
    ]
  })
}

export function RoleLogWidePage({ store }) {
  const inspector = useValue(store.$roleLogInspector || FALLBACK_BOOL_ATOM)
  const selectedLane = useValue(store.$selectedLoopLane || FALLBACK_BOOL_ATOM)
  return jsxs('div', {
    'data-slot': 'role-log-page',
    style: { display: 'flex', flexDirection: 'column', gap: 12, padding: '16px 20px', height: '100%', overflowY: 'auto' },
    children: [
      jsxs('div', {
        style: {
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: 10,
          padding: '8px 12px',
          borderRadius: 8,
          border: '1px solid color-mix(in srgb, #f59e0b 45%, var(--border))',
          background: 'color-mix(in srgb, #f59e0b 10%, transparent)'
        },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', gap: 8 },
            children: [
              jsx('span', {
                style: { padding: '2px 7px', borderRadius: 4, background: 'color-mix(in srgb, #f59e0b 20%, transparent)', color: '#f59e0b', fontSize: '0.65rem', fontWeight: 700, letterSpacing: '0.06em' },
                children: 'READ-ONLY ROLE LOG'
              }),
              jsx('span', {
                style: { fontSize: '0.76rem', color: 'var(--foreground)' },
                children: inspector ? `Inspecting automated ${inspector.label} runs for ${inspector.lane}` : `Role log viewer (${selectedLane || 'lane'})`
              })
            ]
          }),
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'back-to-human-chat',
            onClick: () => store.returnFromRoleLogToChat?.(),
            style: { ...ACCENT, height: 26, padding: '0 11px', fontSize: '0.74rem', fontWeight: 650 },
            children: '← Back to Human Chat'
          })
        ]
      }),
      inspector
        ? jsx(RoleTranscriptView, { store, inspector, compact: false })
        : jsx('div', { style: { fontSize: '0.8rem', color: C.muted, padding: 12 }, children: 'Select a role log from the Right-Column Lane Deck to inspect its transcript.' })
    ]
  })
}
