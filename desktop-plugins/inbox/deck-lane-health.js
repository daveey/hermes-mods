import { jsx, jsxs } from 'react/jsx-runtime'
import { BTN, C, str } from './aurora-client.js'
import { fmtDurationCompact } from './deck-lane-progress-model.js'

export function renderMainIncident({ mainIncident, store }) {
  const brokenDur = fmtDurationCompact(mainIncident.broken_since)
  const fixer = mainIncident.primary_fixer || null
  const fixState = str(mainIncident.fix_state || (fixer ? 'fixing' : 'unassigned')).toLowerCase()
  const fixStateMeta = fixState === 'fixing'
    ? { label: 'FIXING', color: '#3b82f6' }
    : fixState === 'waiting'
      ? { label: 'WAITING CI', color: '#06b6d4' }
      : fixState === 'queued'
        ? { label: 'QUEUED', color: '#f59e0b' }
        : fixState === 'blocked'
          ? { label: 'BLOCKED', color: '#ef4444' }
          : { label: 'NO FIXER', color: '#ef4444' }
  const runDur = fixer?.started_at ? fmtDurationCompact(fixer.started_at) : null
  const capSummary = mainIncident.cap != null && mainIncident.restore_cap != null
    ? `Cap ${mainIncident.cap}→${mainIncident.restore_cap}`
    : (mainIncident.cap != null ? `Cap ${mainIncident.cap}` : null)
  const causeParts = [
    mainIncident.trigger_reason ? str(mainIncident.trigger_reason) : '',
    mainIncident.sha ? `HEAD ${str(mainIncident.sha).slice(0, 8)}` : ''
  ].filter(Boolean)
  const extraFixers = Array.isArray(mainIncident.fixers) ? mainIncident.fixers.slice(1) : []
  return jsxs('div', {
    'data-slot': 'lane-deck-ci-incident',
    'data-fix-state': fixState,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 7,
      padding: 10,
      borderRadius: 9,
      border: '1px solid color-mix(in srgb, #ef4444 55%, var(--border))',
      background: 'color-mix(in srgb, #ef4444 8%, transparent)'
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, flexWrap: 'wrap' },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 },
            children: [
              jsx('span', { style: { width: 7, height: 7, borderRadius: 999, background: '#ef4444', flexShrink: 0 } }),
              jsx('strong', { style: { fontSize: '0.76rem', color: '#ef4444' }, children: 'Main CI Broken' }),
              brokenDur
                ? jsx('span', {
                    'data-slot': 'lane-ci-incident-duration',
                    title: mainIncident.broken_since ? `Broken since ${str(mainIncident.broken_since)}` : undefined,
                    style: {
                      padding: '1px 6px',
                      borderRadius: 999,
                      background: 'color-mix(in srgb, #ef4444 18%, transparent)',
                      color: '#ef4444',
                      fontSize: '0.61rem',
                      fontWeight: 700,
                      fontVariantNumeric: 'tabular-nums'
                    },
                    children: `for ${brokenDur}`
                  })
                : null
            ]
          }),
          capSummary
            ? jsx('span', {
                style: { fontSize: '0.62rem', color: C.muted, fontWeight: 600, fontVariantNumeric: 'tabular-nums' },
                children: capSummary
              })
            : null
        ]
      }),
      causeParts.length > 0
        ? jsx('div', {
            'data-slot': 'lane-ci-incident-cause',
            style: { fontSize: '0.66rem', color: C.muted, lineHeight: 1.35, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
            title: causeParts.join(' · '),
            children: causeParts.join(' · ')
          })
        : null,
      fixer
        ? jsxs('div', {
            'data-slot': 'lane-ci-incident-fixer',
            'data-card-id': str(fixer.card_id),
            style: {
              display: 'flex',
              flexDirection: 'column',
              gap: 5,
              padding: '7px 8px',
              borderRadius: 7,
              border: `1px solid color-mix(in srgb, ${fixStateMeta.color} 40%, var(--border))`,
              background: 'var(--background)'
            },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                children: [
                  jsxs('div', {
                    style: { display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap', minWidth: 0 },
                    children: [
                      jsx('span', {
                        'data-slot': 'lane-ci-incident-fix-state',
                        style: {
                          padding: '0 5px',
                          borderRadius: 4,
                          background: `color-mix(in srgb, ${fixStateMeta.color} 16%, transparent)`,
                          color: fixStateMeta.color,
                          fontSize: '0.58rem',
                          fontWeight: 700,
                          letterSpacing: '0.03em'
                        },
                        children: fixStateMeta.label
                      }),
                      fixer.worker
                        ? jsx('strong', {
                            'data-slot': 'lane-ci-incident-worker',
                            style: { fontSize: '0.7rem', color: 'var(--foreground)' },
                            children: str(fixer.worker)
                          })
                        : jsx('span', {
                            style: { fontSize: '0.67rem', color: C.muted },
                            children: fixState === 'waiting' ? 'Waiting on CI' : (fixState === 'queued' ? 'Waiting for worker' : 'Unassigned')
                          }),
                      fixer.runs > 0
                        ? jsx('span', {
                            style: { fontSize: '0.63rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                            children: `Run #${fixer.runs}`
                          })
                        : null,
                      runDur && fixState === 'fixing'
                        ? jsx('span', {
                            style: { fontSize: '0.63rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                            children: `· ${runDur}`
                          })
                        : null,
                      fixer.consecutive_failures > 0
                        ? jsx('span', {
                            style: { fontSize: '0.61rem', color: '#ef4444', fontWeight: 650, fontVariantNumeric: 'tabular-nums' },
                            children: `${fixer.consecutive_failures} fail${fixer.consecutive_failures === 1 ? '' : 's'}`
                          })
                        : null,
                      fixer.lease_health && fixer.lease_health !== 'ok'
                        ? jsx('span', {
                            style: { fontSize: '0.61rem', color: '#f59e0b', fontWeight: 650 },
                            children: `lease ${str(fixer.lease_health)}`
                          })
                        : null
                    ]
                  }),
                  fixer.card_id
                    ? jsx('button', {
                        type: 'button',
                        className: BTN,
                        'data-action': 'open-ci-fixer-session',
                        onClick: () => void store.openCardWorkingSession?.({ cardId: str(fixer.card_id), workerSessionId: str(fixer.working_session_id || '') }),
                        style: { height: 20, padding: '0 6px', fontSize: '0.62rem', flexShrink: 0 },
                        children: 'Session ↗'
                      })
                    : null
                ]
              }),
              jsx('div', {
                'data-slot': 'lane-ci-incident-title',
                style: { fontSize: '0.71rem', fontWeight: 600, color: 'var(--foreground)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
                title: str(fixer.title || fixer.card_id),
                children: str(fixer.title || fixer.card_id)
              }),
              (fixer.progress || fixer.wip_branch || fixer.pr?.number != null)
                ? jsxs('div', {
                    'data-slot': 'lane-ci-incident-progress',
                    style: { display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', fontSize: '0.65rem', color: C.muted, lineHeight: 1.35 },
                    children: [
                      fixer.pr?.number != null
                        ? jsx('span', {
                            style: { padding: '0 5px', borderRadius: 4, border: `1px solid ${C.border}`, color: 'var(--foreground)', fontSize: '0.6rem', fontWeight: 600 },
                            children: `PR #${fixer.pr.number}`
                          })
                        : (fixer.wip_branch
                            ? jsx('span', {
                                style: { padding: '0 5px', borderRadius: 4, border: `1px solid ${C.border}`, fontFamily: 'ui-monospace, SFMono-Regular, monospace', fontSize: '0.59rem' },
                                children: str(fixer.wip_branch)
                              })
                            : null),
                      fixer.progress
                        ? jsx('span', {
                            style: { minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: 1 },
                            title: str(fixer.progress),
                            children: str(fixer.progress)
                          })
                        : null
                    ]
                  })
                : null
            ]
          })
        : jsxs('div', {
            'data-slot': 'lane-ci-incident-fixer',
            style: {
              display: 'flex',
              alignItems: 'center',
              gap: 6,
              padding: '6px 8px',
              borderRadius: 7,
              border: '1px solid color-mix(in srgb, #ef4444 40%, var(--border))',
              background: 'var(--background)',
              fontSize: '0.68rem'
            },
            children: [
              jsx('span', {
                'data-slot': 'lane-ci-incident-fix-state',
                style: { padding: '0 5px', borderRadius: 4, background: 'color-mix(in srgb, #ef4444 16%, transparent)', color: '#ef4444', fontSize: '0.58rem', fontWeight: 700 },
                children: 'NO FIXER'
              }),
              jsx('span', { style: { color: C.muted }, children: 'No active fix-main card assigned in this lane.' })
            ]
          }),
      extraFixers.length > 0
        ? jsx('div', {
            'data-slot': 'lane-ci-incident-extra',
            style: { fontSize: '0.63rem', color: C.muted },
            title: extraFixers.map(f => `${f.status}: ${f.title}`).join('\n'),
            children: `+${extraFixers.length} more fix card${extraFixers.length === 1 ? '' : 's'} (${extraFixers.map(f => f.status).join(', ')})`
          })
        : null
    ]
  })
}

export function renderCircuitBreakers({
  cbSectionIsAmber,
  cbSectionColor,
  cbTrippedCards,
  classifyCbCard,
  store,
  laneKey
}) {
  return jsxs('div', {
    'data-slot': 'lane-deck-cb-tripped',
    'data-severity': cbSectionIsAmber ? 'amber' : 'red',
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 7,
      padding: 10,
      borderRadius: 9,
      border: `1px solid color-mix(in srgb, ${cbSectionColor} 45%, var(--border))`,
      background: `color-mix(in srgb, ${cbSectionColor} 6%, transparent)`
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
        children: [
          jsx('strong', {
            style: { fontSize: '0.76rem', color: cbSectionColor },
            children: cbSectionIsAmber
              ? `Auto-Vetter Triaging (${cbTrippedCards.length})`
              : `Circuit-Breaker Tripped (${cbTrippedCards.length})`
          }),
          cbTrippedCards.length > 6
            ? jsx('span', { style: { fontSize: '0.62rem', color: C.muted }, children: `showing 6 of ${cbTrippedCards.length}` })
            : null
        ]
      }),
      ...cbTrippedCards.slice(0, 6).map(card => {
        const cid = str(card.id || card.card_id)
        const blockKind = str(card.blockKind ?? card.block_kind).trim()
        const st = str(card.st ?? card.status).trim()
        const sev = classifyCbCard(card)
        const ownerLabel = blockKind === 'human'
          ? 'Waiting on You'
          : blockKind === 'owning_session'
            ? (sev.isTriaging
                ? (sev.ageMinutes >= 1 ? `Auto-Vetter Triaging · ${sev.ageMinutes}m` : 'Auto-Vetter Triaging')
                : (sev.ageMinutes != null ? `Vetter / Owning Session (stalled ${sev.ageMinutes}m)` : 'Vetter / Owning Session'))
            : (blockKind || st || 'blocked')
        const cbReason = str(card.circuit_breaker?.reason ?? card.blockReason ?? card.block_reason).trim()
        const waitKind = str(card.wait?.kind || '').trim()
        const waitTarget = str(card.wait?.target || '').trim()
        const waitLabel = waitKind ? `wait: ${waitTarget ? `${waitKind} ${waitTarget}` : waitKind}` : ''
        const rc = card.rc ?? card.run_count
        const mr = card.mr ?? card.max_runs
        const cc = card.cc ?? card.comment_count
        const mc = card.mc ?? card.max_comments
        const metaParts = [
          cbReason,
          waitLabel,
          rc != null && mr != null ? `${rc}/${mr} runs` : '',
          cc != null && mc != null ? `${cc}/${mc} comments` : ''
        ].filter(Boolean)
        return jsxs('div', {
          'data-slot': 'lane-cb-tripped-card',
          'data-card-id': cid,
          'data-severity': sev.isTriaging ? 'amber' : 'red',
          style: {
            display: 'flex',
            flexDirection: 'column',
            gap: 5,
            padding: '8px 9px',
            borderRadius: 7,
            border: `1px solid ${C.border}`,
            background: 'var(--background)'
          },
          children: [
            jsxs('div', {
              style: { display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 6 },
              children: [
                jsx('strong', { style: { fontSize: '0.74rem', lineHeight: 1.3 }, children: str(card.title || cid) }),
                jsx('span', {
                  style: {
                    padding: '1px 5px',
                    borderRadius: 4,
                    background: `color-mix(in srgb, ${sev.tone} 14%, transparent)`,
                    color: sev.tone,
                    fontSize: '0.6rem',
                    fontWeight: 700,
                    flexShrink: 0
                  },
                  children: ownerLabel
                })
              ]
            }),
            metaParts.length > 0
              ? jsx('div', {
                  style: { fontSize: '0.67rem', color: C.muted, lineHeight: 1.35, fontVariantNumeric: 'tabular-nums' },
                  children: metaParts.join(' · ')
                })
              : null,
            jsxs('div', {
              style: { display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap', marginTop: 2 },
              children: [
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': 'lane-cb-open-session',
                  onClick: () => void store.openCardWorkingSession?.({
                    cardId: cid,
                    workerSessionId: str(card.worker_session_id || card.working_session_id || '')
                  }),
                  style: { height: 22, padding: '0 7px', fontSize: '0.65rem' },
                  children: '← Open in Chat'
                }),
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': 'lane-cb-discuss',
                  onClick: () => void store.discussInLaneChat?.({
                    card_id: cid,
                    title: str(card.title || cid),
                    lane: laneKey,
                    block_kind: blockKind
                  }),
                  style: { height: 22, padding: '0 7px', fontSize: '0.65rem' },
                  children: 'Discuss in Lane Chat'
                })
              ]
            })
          ]
        }, cid)
      })
    ]
  })
}

export function resolveLaneMainIncident({ view, loop, wm, concAttr, isCiRed, effectiveCap }) {
  if (!isCiRed) return null
  const srv = view?.main_incident
  if (srv && typeof srv === 'object' && srv.broken) return srv

  const reason = str(view?.throttle_attribution?.reason || concAttr?.reason || loop?.max_concurrent_runs_reason || '').trim()
  const setBy = str(view?.throttle_attribution?.set_by || concAttr?.setBy || loop?.max_concurrent_runs_set_by || '').trim()
  const triggerReason = reason
    .replace(/^red_main_cap\s*[:=]?\s*/i, '')
    .replace(/\s*\[restore_cap=\d+\]\s*/gi, ' ')
    .replace(/^[\s:-]+|[\s:-]+$/g, '') || null
  const rawSha = str(wm?.sha || view?.header?.main?.sha || '').trim()
  const brokenSince = wm?.red_since
    || ((/red_main_cap/i.test(reason) || setBy === 'repopt:watch-main')
      ? (view?.throttle_attribution?.set_at || loop?.max_concurrent_runs_set_at || null)
      : null)
  return {
    broken: true,
    main_state: 'red',
    broken_since: brokenSince,
    trigger_reason: triggerReason,
    sha: rawSha ? rawSha.slice(0, 8) : null,
    cap: effectiveCap ?? null,
    restore_cap: concAttr?.restoreCap ?? view?.saturation?.restore_cap ?? null,
    fix_state: 'unassigned',
    primary_fixer: null,
    fixers: [],
    queued_count: 0
  }
}
