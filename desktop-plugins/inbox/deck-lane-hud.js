import { jsx, jsxs } from 'react/jsx-runtime'
import {
  ACCENT,
  BTN,
  C,
  fmtLaneTokensPerMin,
  str
} from './aurora-client.js'

export function renderLaneHud({
  store,
  row,
  statusBadge,
  throttleOpen,
  isCiRed,
  effectiveCap,
  setQuickIdeaOpen,
  laneKey,
  loopViewLoading,
  quickIdeaOpen,
  quickIdeaText,
  setQuickIdeaText,
  loop,
  actionBusy,
  noTasksActive,
  waitingTotal,
  rawPendingIdeas,
  liveTpm,
  settledPct,
  inCiMq,
  healthAlerts,
  hasThrottleAlert,
  totalCards,
  settled
}) {
  return jsxs('div', {
    'data-slot': 'lane-deck-hud',
    style: {
      position: 'sticky',
      top: 0,
      zIndex: 6,
      display: 'flex',
      flexDirection: 'column',
      gap: 8,
      padding: '10px 12px',
      borderBottom: `1px solid ${C.border}`,
      background: 'var(--background)'
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6, flexWrap: 'wrap' },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 },
            children: [
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'lane-deck-all-lanes',
                title: 'Switch Right Column to All Lanes Fleet Matrix',
                onClick: () => store.openLaneDeckPortfolio?.(),
                style: { height: 21, padding: '0 6px', fontSize: '0.65rem', color: C.muted },
                children: '← All'
              }),
              jsx('strong', { 'data-slot': 'lane-deck-title', style: { fontSize: '0.86rem', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: row.title }),
              jsx('span', {
                'data-slot': 'lane-deck-status-badge',
                style: {
                  padding: '1px 6px',
                  borderRadius: 999,
                  border: `1px solid color-mix(in srgb, ${statusBadge.color} 50%, transparent)`,
                  background: `color-mix(in srgb, ${statusBadge.color} 14%, transparent)`,
                  color: statusBadge.color,
                  fontSize: '0.6rem',
                  fontWeight: 700,
                  letterSpacing: '0.04em'
                },
                children: statusBadge.label
              })
            ]
          }),
          jsxs('div', {
            style: { display: 'inline-flex', alignItems: 'center', gap: 4 },
            children: [
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-slot': 'lane-deck-throttle-btn',
                'data-action': 'toggle-throttle-drawer',
                'aria-expanded': throttleOpen ? 'true' : 'false',
                onClick: () => store.$throttleDrawerOpen.set(!throttleOpen),
                style: {
                  height: 22,
                  padding: '0 7px',
                  fontSize: '0.67rem',
                  fontWeight: 650,
                  borderColor: throttleOpen || row.isThrottled || isCiRed ? '#f59e0b' : undefined,
                  color: throttleOpen || row.isThrottled || isCiRed ? '#f59e0b' : undefined
                },
                children: `⚡ ${effectiveCap != null ? `${row.running}/${effectiveCap}` : 'Cap'}`
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'toggle-quick-idea',
                onClick: () => setQuickIdeaOpen(v => !v),
                style: { height: 22, padding: '0 7px', fontSize: '0.67rem' },
                children: '+ Idea'
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'lane-deck-refresh',
                title: 'Refresh lane view',
                onClick: () => {
                  void store.fetchLoopView?.(laneKey)
                  void store.fetchLoops?.({ silent: true })
                },
                style: { height: 22, padding: '0 6px', fontSize: '0.67rem' },
                children: loopViewLoading ? '…' : '↻'
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                title: 'Open full-width Loops detail page',
                onClick: () => store.openLoopDetail?.(laneKey, 'progress'),
                style: { height: 22, padding: '0 6px', fontSize: '0.67rem' },
                children: '⤢'
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'close-lane-deck',
                title: 'Collapse Right Column',
                onClick: () => store.setLaneDeckOpen?.(false),
                style: { height: 22, padding: '0 6px', fontSize: '0.67rem' },
                children: '✕'
              })
            ]
          })
        ]
      }),

      // Quick +Idea inline input
      quickIdeaOpen
        ? jsxs('div', {
            'data-slot': 'lane-deck-idea-form',
            style: { display: 'flex', alignItems: 'center', gap: 5 },
            children: [
              jsx('input', {
                type: 'text',
                value: quickIdeaText,
                placeholder: `Add optimization idea for ${row.title}…`,
                onChange: e => setQuickIdeaText(e.target.value),
                onKeyDown: e => {
                  if (e.key === 'Escape') setQuickIdeaOpen(false)
                  if (e.key === 'Enter' && quickIdeaText.trim()) {
                    const val = quickIdeaText.trim()
                    setQuickIdeaText('')
                    setQuickIdeaOpen(false)
                    void store.submitLoopIdea?.({ lane: laneKey, repo_path: loop?.repo_path || '', title: val })
                  }
                },
                style: { flex: 1, height: 24, padding: '0 8px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'transparent', color: 'var(--foreground)', fontSize: '0.73rem' }
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                disabled: !quickIdeaText.trim() || actionBusy === 'idea',
                onClick: () => {
                  const val = quickIdeaText.trim()
                  if (!val) return
                  setQuickIdeaText('')
                  setQuickIdeaOpen(false)
                  void store.submitLoopIdea?.({ lane: laneKey, repo_path: loop?.repo_path || '', title: val })
                },
                style: { ...ACCENT, height: 24, padding: '0 8px', fontSize: '0.68rem' },
                children: 'Add'
              })
            ]
          })
        : null,

      // 4 At-a-Glance Vitals KPI Cells
      jsxs('div', {
        'data-slot': 'lane-deck-kpis',
        style: { display: 'grid', gridTemplateColumns: 'repeat(4, minmax(0, 1fr))', gap: 6 },
        children: [
          jsxs('div', {
            'data-slot': 'lane-kpi-running',
            onClick: () => store.$throttleDrawerOpen.set(!throttleOpen),
            style: { padding: '6px 7px', borderRadius: 7, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2.5%, transparent)', cursor: 'pointer' },
            children: [
              jsx('div', { style: { fontSize: '0.57rem', color: C.muted, textTransform: 'uppercase', letterSpacing: '0.05em' }, children: 'Running' }),
              jsx('div', { style: { fontSize: '0.82rem', fontWeight: 700, color: row.running > 0 ? '#22c55e' : 'var(--foreground)', fontVariantNumeric: 'tabular-nums' }, children: `${row.running}/${effectiveCap ?? '∞'}` }),
              jsx('div', { style: { fontSize: '0.6rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: noTasksActive ? '0 scheduled' : ((row.scheduled || 0) > 0 ? `${row.ready} ready · ${row.scheduled} sched` : `${row.ready} ready`) })
            ]
          }),
          jsxs('div', {
            'data-slot': 'lane-kpi-waiting',
            style: {
              padding: '6px 7px',
              borderRadius: 7,
              border: `1px solid ${waitingTotal > 0 ? 'color-mix(in srgb, #ef4444 45%, var(--border))' : C.border}`,
              background: waitingTotal > 0 ? 'color-mix(in srgb, #ef4444 8%, transparent)' : 'color-mix(in srgb, var(--foreground) 2.5%, transparent)'
            },
            children: [
              jsx('div', { style: { fontSize: '0.57rem', color: C.muted, textTransform: 'uppercase', letterSpacing: '0.05em' }, children: 'Needs You' }),
              jsx('div', { style: { fontSize: '0.82rem', fontWeight: 700, color: waitingTotal > 0 ? '#ef4444' : '#22c55e', fontVariantNumeric: 'tabular-nums' }, children: String(waitingTotal) }),
              jsx('div', { style: { fontSize: '0.6rem', color: C.muted, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }, children: waitingTotal > 0 ? (rawPendingIdeas.length > 0 ? `blocked · ${rawPendingIdeas.length} ideas` : 'blocked') : (rawPendingIdeas.length > 0 ? `${rawPendingIdeas.length} ideas` : 'all clear') })
            ]
          }),
          jsxs('div', {
            'data-slot': 'lane-kpi-burn',
            style: { padding: '6px 7px', borderRadius: 7, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 2.5%, transparent)' },
            children: [
              jsx('div', { style: { fontSize: '0.57rem', color: C.muted, textTransform: 'uppercase', letterSpacing: '0.05em' }, children: 'Tok / Min' }),
              jsx('div', { style: { fontSize: '0.82rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: fmtLaneTokensPerMin(liveTpm) }),
              jsx('div', { style: { fontSize: '0.6rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: settledPct > 0 ? `${settledPct}% done` : 'live rate' })
            ]
          }),
          jsxs('div', {
            'data-slot': 'lane-kpi-ci',
            style: {
              padding: '6px 7px',
              borderRadius: 7,
              border: `1px solid ${isCiRed ? 'color-mix(in srgb, #ef4444 45%, var(--border))' : C.border}`,
              background: isCiRed ? 'color-mix(in srgb, #ef4444 8%, transparent)' : 'color-mix(in srgb, var(--foreground) 2.5%, transparent)'
            },
            children: [
              jsx('div', { style: { fontSize: '0.57rem', color: C.muted, textTransform: 'uppercase', letterSpacing: '0.05em' }, children: 'Git CI' }),
              jsx('div', { style: { fontSize: '0.78rem', fontWeight: 700, color: isCiRed ? '#ef4444' : '#22c55e' }, children: isCiRed ? 'MAIN RED' : 'GREEN' }),
              jsx('div', { style: { fontSize: '0.6rem', color: C.muted, fontVariantNumeric: 'tabular-nums' }, children: `${inCiMq} CI/MQ` })
            ]
          })
        ]
      }),

      // Health / Error / Throttle Strip
      healthAlerts.length > 0
        ? jsxs('div', {
            'data-slot': 'lane-deck-health-strip',
            style: {
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 6,
              padding: '5px 8px',
              borderRadius: 6,
              border: `1px solid color-mix(in srgb, ${healthAlerts[0].tone} 45%, transparent)`,
              background: `color-mix(in srgb, ${healthAlerts[0].tone} 11%, transparent)`,
              fontSize: '0.68rem'
            },
            children: [
              jsx('span', {
                style: { color: healthAlerts[0].tone, fontWeight: 600, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
                children: `⚠ ${healthAlerts.map(a => a.text).join(' · ')}`
              }),
              hasThrottleAlert
                ? jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'lane-health-adjust',
                    onClick: () => store.$throttleDrawerOpen.set(!throttleOpen),
                    style: { height: 19, padding: '0 6px', fontSize: '0.62rem', flexShrink: 0 },
                    children: throttleOpen ? 'Hide' : 'Adjust'
                  })
                : null
            ]
          })
        : jsx('div', {
            'data-slot': 'lane-deck-health-strip',
            style: { fontSize: '0.65rem', color: C.muted, display: 'flex', alignItems: 'center', justifyContent: 'space-between' },
            children: [
              jsx('span', { children: noTasksActive ? 'No tasks currently running or scheduled' : '✓ Healthy · No errors or throttles active' }, 'ok'),
              totalCards > 0 ? jsx('span', { style: { fontVariantNumeric: 'tabular-nums' }, children: `${settled}/${totalCards} cards settled` }, 'settled') : null
            ]
          })
    ]
  })
}

export function renderThrottleDrawer({
  effectiveCap,
  concAttr,
  effectivePaused,
  isUnlimited,
  actionBusy,
  setCapDraft,
  store,
  laneKey,
  limitEditorOpen,
  isCiRed,
  applyCapDraft,
  capDraft,
  setPinTtl,
  pinTtl,
  parsedCapDraft
}) {
  return jsxs('div', {
    'data-slot': 'lane-deck-throttle-drawer',
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 8,
      margin: '10px 12px 0',
      padding: 10,
      borderRadius: 9,
      border: '1px solid color-mix(in srgb, #f59e0b 45%, var(--border))',
      background: 'color-mix(in srgb, #f59e0b 6%, transparent)'
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
        children: [
          jsx('strong', { style: { fontSize: '0.76rem' }, children: '⚡ Concurrency' }),
          jsx('span', { style: { fontSize: '0.64rem', color: C.muted }, children: effectiveCap != null ? (concAttr.badgeLabel || `Limit ${effectiveCap}`) : 'Unlimited' })
        ]
      }),
      concAttr.tooltip
        ? jsx('div', { style: { fontSize: '0.66rem', color: C.muted, lineHeight: 1.35 }, children: concAttr.tooltip })
        : null,
      jsxs('div', {
        'data-slot': 'lane-throttle-state',
        style: { display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap', fontSize: '0.67rem' },
        children: [
          jsx('span', {
            style: { fontWeight: 600, marginRight: 'auto', fontVariantNumeric: 'tabular-nums' },
            children: effectivePaused ? 'Paused · no new runs' : (isUnlimited ? 'Unlimited concurrency' : `Limited to ${effectiveCap} concurrent`)
          }),
          !isUnlimited && !effectivePaused
            ? jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'throttle-mode-auto',
                disabled: Boolean(actionBusy),
                onClick: () => {
                  setCapDraft(null)
                  void store.setLaneThrottle?.(laneKey, { mode: 'auto' })
                },
                style: { height: 22, padding: '0 8px', fontSize: '0.67rem' },
                children: 'Remove limit'
              })
            : null,
          !limitEditorOpen && !effectivePaused
            ? jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'throttle-limit-open',
                disabled: Boolean(actionBusy),
                onClick: () => setCapDraft(effectiveCap != null ? String(effectiveCap) : ''),
                style: { height: 22, padding: '0 8px', fontSize: '0.67rem', color: C.muted },
                children: isUnlimited ? 'Limit lane…' : 'Change limit…'
              })
            : null,
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'throttle-mode-pause',
            disabled: Boolean(actionBusy),
            onClick: () => void store.setLaneThrottle?.(
              laneKey,
              effectivePaused ? { mode: 'resume', paused: false } : { mode: 'pause', paused: true }
            ),
            style: { height: 22, padding: '0 8px', fontSize: '0.67rem', color: '#f59e0b' },
            children: effectivePaused ? '▶ Resume' : '⏸ Pause'
          }),
          isCiRed && !isUnlimited
            ? jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'throttle-override-ci',
                disabled: Boolean(actionBusy),
                onClick: () => void store.setLaneThrottle?.(laneKey, { mode: 'override_ci', restoreCap: concAttr.restoreCap || 12, ttlSeconds: 7200 }),
                style: { height: 22, padding: '0 8px', fontSize: '0.67rem', color: '#ef4444', borderColor: '#ef4444' },
                children: `Override CI Guard → Restore ${concAttr.restoreCap || 12}`
              })
            : null
        ]
      }),
      limitEditorOpen
        ? jsxs('form', {
            'data-slot': 'lane-throttle-limit-editor',
            onSubmit: e => { e?.preventDefault?.(); applyCapDraft() },
            style: { display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap', fontSize: '0.67rem' },
            children: [
              jsx('label', { htmlFor: `lane-cap-${laneKey}`, children: 'Max concurrent runs' }),
              jsx('input', {
                id: `lane-cap-${laneKey}`,
                type: 'number',
                inputMode: 'numeric',
                'data-slot': 'lane-throttle-cap-input',
                min: 1,
                step: 1,
                autoFocus: true,
                placeholder: 'e.g. 8',
                value: capDraft,
                onChange: e => setCapDraft(str(e?.target?.value)),
                onKeyDown: e => { if (e?.key === 'Escape') setCapDraft(null) },
                style: { width: 64, height: 22, padding: '0 6px', borderRadius: 5, border: `1px solid ${C.border}`, background: 'transparent', color: 'var(--foreground)', fontSize: '0.7rem', fontVariantNumeric: 'tabular-nums' }
              }),
              jsx('span', { style: { color: C.muted, fontSize: '0.62rem' }, children: 'for' }),
              ...[['7200', '2h'], ['21600', '6h'], ['86400', '24h'], ['', 'Always']].map(([sec, lbl]) =>
                jsx('button', {
                  type: 'button',
                  onClick: () => setPinTtl(sec),
                  style: {
                    padding: '1px 5px',
                    borderRadius: 4,
                    border: `1px solid ${pinTtl === sec ? 'var(--accent)' : C.border}`,
                    background: pinTtl === sec ? 'color-mix(in srgb, var(--accent) 16%, transparent)' : 'transparent',
                    color: pinTtl === sec ? 'var(--foreground)' : C.muted,
                    fontSize: '0.61rem',
                    cursor: 'pointer'
                  },
                  children: lbl
                }, sec || 'always')
              ),
              jsx('button', {
                type: 'submit',
                className: BTN,
                'data-action': 'throttle-mode-pin',
                disabled: Boolean(actionBusy) || parsedCapDraft == null,
                style: { height: 22, padding: '0 8px', fontSize: '0.67rem', ...ACCENT },
                children: 'Apply limit'
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'throttle-limit-cancel',
                onClick: () => setCapDraft(null),
                style: { height: 22, padding: '0 8px', fontSize: '0.67rem' },
                children: 'Cancel'
              })
            ]
          })
        : null
    ]
  })
}
