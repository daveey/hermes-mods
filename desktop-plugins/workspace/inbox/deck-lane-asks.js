import { jsx, jsxs } from 'react/jsx-runtime'
import {
  ACCENT,
  BTN,
  C,
  str
} from './aurora-client.js'
import { AsksStaleBanner } from './asks-list.js'
import { LaneDeckSection } from './deck-lane-section.js'

export function renderWaitingAsks({
  waitingTotal,
  row,
  allLanesAskCount,
  store,
  waitingScope,
  asksStale,
  laneAttentionAsks,
  asksMeta
}) {
  return waitingTotal === 0
    ? jsxs('div', {
        'data-slot': 'lane-deck-waiting',
        'data-empty': 'true',
        'data-stale': asksStale ? 'true' : undefined,
        style: {
          display: 'flex',
          flexDirection: 'column',
          gap: 6,
          padding: '7px 10px',
          borderRadius: 8,
          border: `1px solid ${asksStale ? 'color-mix(in srgb, #f59e0b 45%, var(--border))' : C.border}`,
          background: asksStale ? 'color-mix(in srgb, #f59e0b 6%, transparent)' : 'color-mix(in srgb, #22c55e 6%, transparent)',
          fontSize: '0.72rem'
        },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
            children: [
              jsx('span', {
                style: { color: asksStale ? '#f59e0b' : '#22c55e', fontWeight: 600 },
                children: asksStale
                  ? `0 cached blocked cards in ${row.title} · Asks stale`
                  : `✓ 0 blocked cards waiting on you in ${row.title}`
              }),
              allLanesAskCount > 0
                ? jsx('button', { type: 'button', className: BTN, onClick: () => store.$laneDeckWaitingScope.set(waitingScope === 'all' ? 'lane' : 'all'), style: { height: 20, padding: '0 7px', fontSize: '0.63rem', color: '#ef4444' }, children: `All Lanes (${allLanesAskCount})` })
                : null
            ]
          }),
          asksStale ? jsx(AsksStaleBanner, { asksMeta, onRetry: () => store.refresh(), compact: true }) : null
        ]
      })
    : jsxs('div', {
        'data-slot': 'lane-deck-waiting',
        'data-stale': asksStale ? 'true' : undefined,
        style: {
          display: 'flex',
          flexDirection: 'column',
          gap: 7,
          padding: 10,
          borderRadius: 9,
          border: `1px solid color-mix(in srgb, ${asksStale ? '#f59e0b' : '#ef4444'} 45%, var(--border))`,
          background: `color-mix(in srgb, ${asksStale ? '#f59e0b' : '#ef4444'} 5%, transparent)`
        },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', gap: 6 },
                children: [
                  jsx('strong', {
                    style: { fontSize: '0.76rem', color: asksStale ? '#f59e0b' : '#ef4444' },
                    children: asksStale ? `Waiting on You (${waitingTotal}) · Stale` : `Waiting on You (${waitingTotal})`
                  }),
                  (waitingScope === 'all' || allLanesAskCount > laneAttentionAsks.length)
                    ? jsx('button', {
                        type: 'button',
                        'data-action': 'lane-waiting-scope-toggle',
                        onClick: () => store.$laneDeckWaitingScope.set(waitingScope === 'all' ? 'lane' : 'all'),
                        style: {
                          padding: '1px 6px',
                          borderRadius: 999,
                          border: `1px solid ${C.border}`,
                          background: 'transparent',
                          color: C.muted,
                          fontSize: '0.61rem',
                          cursor: 'pointer'
                        },
                        children: waitingScope === 'all' ? `This Lane` : `All Lanes (${allLanesAskCount})`
                      })
                    : null
                ]
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                onClick: () => store.openInboxTab?.(),
                style: { height: 20, padding: '0 7px', fontSize: '0.63rem' },
                children: 'Inbox View ↗'
              })
            ]
          }),
          asksStale ? jsx(AsksStaleBanner, { asksMeta, onRetry: () => store.refresh(), compact: true }) : null,
          ...laneAttentionAsks.slice(0, 6).map(entry => {
            const choices = Array.isArray(entry.choices) && entry.choices.length > 0
              ? entry.choices.slice(0, 3)
              : (entry.recommended ? [entry.recommended] : [])
            return jsxs('div', {
              'data-slot': 'lane-waiting-ask-card',
              'data-uid': entry.uid,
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
                  style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 },
                  children: [
                    jsx('strong', { style: { fontSize: '0.74rem', lineHeight: 1.3 }, children: entry.title || 'Blocked Card' }),
                    entry.impact
                      ? jsx('span', { style: { padding: '1px 5px', borderRadius: 4, background: 'color-mix(in srgb, #f59e0b 16%, transparent)', color: '#f59e0b', fontSize: '0.6rem', fontWeight: 700, flexShrink: 0 }, children: entry.impact })
                      : null
                  ]
                }),
                entry.question || entry.summary
                  ? jsx('div', {
                      style: { fontSize: '0.69rem', color: C.muted, lineHeight: 1.35, display: '-webkit-box', WebkitLineClamp: 3, WebkitBoxOrient: 'vertical', overflow: 'hidden' },
                      children: str(entry.question || entry.summary)
                    })
                  : null,
                jsxs('div', {
                  style: { display: 'flex', alignItems: 'center', gap: 5, flexWrap: 'wrap', marginTop: 2 },
                  children: [
                    ...choices.map((ch, cIdx) =>
                      jsx('button', {
                        type: 'button',
                        className: BTN,
                        'data-action': 'lane-waiting-decide',
                        onClick: () => {
                          if (ch?.action === 'open_discuss' || ch?.action === 'open_nuance') {
                            store.openInAttention?.(entry.uid)
                            return
                          }
                          if (entry.kind === 'ask') {
                            void store.decideAsk?.(entry, ch)
                            return
                          }
                          if (typeof store.runAttentionAction === 'function') {
                            void store.runAttentionAction(entry, ch)
                            return
                          }
                          void store.accept?.(entry)
                        },
                        style: { height: 22, padding: '0 8px', fontSize: '0.66rem', ...(cIdx === 0 ? ACCENT : {}) },
                        children: str(ch.label || ch.id || 'Approve').slice(0, 34)
                      }, str(ch.id || cIdx))
                    ),
                    choices.length === 0 && entry.card_id
                      ? jsx('button', {
                          type: 'button',
                          className: BTN,
                          onClick: () => void store.unblockAskNow?.(entry),
                          style: { ...ACCENT, height: 22, padding: '0 8px', fontSize: '0.66rem' },
                          children: 'Unblock Now'
                        })
                      : null,
                    jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'lane-waiting-open-session',
                      onClick: () => void store.openWorkingSession?.(entry),
                      style: { height: 22, padding: '0 7px', fontSize: '0.65rem' },
                      children: '← Open in Chat'
                    }),
                    jsx('button', {
                      type: 'button', className: BTN,
                      'data-action': 'lane-waiting-discuss',
                      onClick: () => void store.discussInLaneChat?.(entry),
                      style: { height: 22, padding: '0 7px', fontSize: '0.65rem' },
                      children: 'Discuss in Lane Chat'
                    })
                  ]
                })
              ]
            }, entry.uid)
          })
        ]
      })
}

export function renderPendingIdeas({
  ideasSummary,
  deckSections,
  toggleSection,
  rawPendingIdeas,
  laneKey,
  expandedIdeas,
  store,
  loop
}) {
  return jsx(LaneDeckSection, {
    id: 'ideas',
    title: 'Ideas to Approve',
    summary: ideasSummary,
    borderColor: 'color-mix(in srgb, #a855f7 35%, var(--border))',
    open: deckSections.ideas,
    onToggle: toggleSection('ideas'),
    children: jsx('div', {
      'data-slot': 'lane-deck-ideas',
      style: { display: 'flex', flexDirection: 'column', gap: 7 },
      children: rawPendingIdeas.slice(0, 12).map((sp, idx) => {
          const specFile = str(sp.file || sp.path || sp.spec_file || sp.basename || sp.id || '')
          const specTitle = str(sp.title || sp.basename || specFile || `Idea #${idx + 1}`)
          const ideaKey = `${laneKey}:${specFile || idx}`
          const isExpanded = Boolean(expandedIdeas[ideaKey])
          const sections = Array.isArray(sp.sections) ? sp.sections.filter(s => s && str(s.body).trim()) : []
          const summaryText = str(sp.summary || '').trim()
          const bodyMarkdown = str(sp.body_markdown || sp.description || sp.body || '').trim()
          const issueTag = sp.issue ? `#${str(sp.issue).replace(/^#/, '')}` : ''
          const metaTags = [issueTag, sp.priority ? `priority: ${str(sp.priority)}` : '', sp.source ? `source: ${str(sp.source)}` : '', sp.created ? str(sp.created) : '', sp.estimate?.cost_usd != null ? `~$${Number(sp.estimate.cost_usd).toFixed(0)}` : '', sp.estimate?.slices != null ? `${sp.estimate.slices} slices` : ''].filter(Boolean)
          return jsxs('div', {
            'data-slot': 'lane-waiting-idea-card',
            'data-expanded': isExpanded ? 'true' : 'false',
            style: { display: 'flex', flexDirection: 'column', gap: 6, padding: '8px 9px', borderRadius: 7, border: `1px solid ${isExpanded ? 'color-mix(in srgb, var(--accent) 45%, var(--border))' : C.border}`, background: 'var(--background)' },
            children: [
              jsxs('button', {
                type: 'button',
                'data-action': 'toggle-idea-details',
                'aria-expanded': isExpanded ? 'true' : 'false',
                onClick: () => store.toggleIdeaDetails?.(ideaKey),
                style: { display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 6, width: '100%', padding: 0, border: 'none', background: 'transparent', color: 'var(--foreground)', textAlign: 'left', cursor: 'pointer' },
                children: [
                  jsxs('span', {
                    style: { display: 'flex', alignItems: 'flex-start', gap: 6, minWidth: 0, flex: 1 },
                    children: [
                      jsx('span', { 'aria-hidden': 'true', style: { fontSize: '0.68rem', color: C.muted, lineHeight: 1.4, flexShrink: 0, width: 10 }, children: isExpanded ? '▾' : '▸' }),
                      jsx('strong', { style: { fontSize: '0.73rem', lineHeight: 1.35, fontWeight: 650 }, children: specTitle })
                    ]
                  }),
                  issueTag ? jsx('span', { style: { fontSize: '0.6rem', color: C.muted, fontVariantNumeric: 'tabular-nums', flexShrink: 0, paddingTop: 1 }, children: issueTag }) : null
                ]
              }),
              !isExpanded && summaryText
                ? jsx('div', { 'data-slot': 'lane-idea-summary-teaser', onClick: () => store.toggleIdeaDetails?.(ideaKey), style: { fontSize: '0.68rem', color: C.muted, lineHeight: 1.38, paddingLeft: 16, cursor: 'pointer' }, children: summaryText.length > 180 ? `${summaryText.slice(0, 180)}…` : summaryText })
                : null,
              isExpanded
                ? jsxs('div', {
                    'data-slot': 'lane-idea-details',
                    style: { display: 'flex', flexDirection: 'column', gap: 8, padding: '8px 9px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'color-mix(in srgb, var(--foreground) 3%, transparent)', maxHeight: 300, overflowY: 'auto' },
                    children: [
                      (metaTags.length > 0 || specFile)
                        ? jsxs('div', {
                            style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 5, fontSize: '0.61rem', color: C.muted },
                            children: [
                              ...metaTags.map(tag => jsx('span', { style: { padding: '1px 5px', borderRadius: 4, background: 'color-mix(in srgb, var(--foreground) 6%, transparent)' }, children: tag }, tag)),
                              specFile ? jsx('code', { style: { fontSize: '0.6rem', color: C.muted, wordBreak: 'break-all' }, children: specFile }) : null
                            ]
                          })
                        : null,
                      sections.length > 0
                        ? sections.map((sec, sIdx) => jsxs('div', {
                            'data-slot': 'lane-idea-section',
                            style: { display: 'flex', flexDirection: 'column', gap: 3 },
                            children: [
                              jsx('div', { style: { fontSize: '0.64rem', fontWeight: 700, color: 'var(--foreground)', letterSpacing: '0.02em' }, children: str(sec.heading) }),
                              jsx('div', { style: { fontSize: '0.69rem', lineHeight: 1.45, color: 'color-mix(in srgb, var(--foreground) 86%, transparent)', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }, children: str(sec.body) })
                            ]
                          }, `${sec.heading}-${sIdx}`))
                        : jsx('div', { style: { fontSize: '0.69rem', lineHeight: 1.45, color: (bodyMarkdown || summaryText) ? 'color-mix(in srgb, var(--foreground) 86%, transparent)' : C.muted, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }, children: bodyMarkdown || summaryText || 'No additional markdown details available for this idea.' })
                    ]
                  })
                : null,
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 5, paddingLeft: 16 },
                children: [
                  jsxs('div', {
                    style: { display: 'flex', alignItems: 'center', gap: 5 },
                    children: [
                      jsx('button', { type: 'button', className: BTN, 'data-action': 'approve-spec-idea', onClick: () => void store.submitSpecDecision?.({ lane: laneKey, repo_path: loop?.repo_path || '', spec_file: specFile, decision: 'approve' }), style: { ...ACCENT, height: 21, padding: '0 8px', fontSize: '0.65rem' }, children: 'Approve Build' }),
                      jsx('button', { type: 'button', className: BTN, onClick: () => void store.submitSpecDecision?.({ lane: laneKey, repo_path: loop?.repo_path || '', spec_file: specFile, decision: 'defer' }), style: { height: 21, padding: '0 7px', fontSize: '0.65rem' }, children: 'Backlog' }),
                      jsx('button', { type: 'button', className: BTN, onClick: () => void store.submitSpecDecision?.({ lane: laneKey, repo_path: loop?.repo_path || '', spec_file: specFile, decision: 'reject' }), style: { height: 21, padding: '0 7px', fontSize: '0.65rem', color: '#ef4444' }, children: 'Reject' })
                    ]
                  }),
                  jsx('button', { type: 'button', className: BTN, 'data-action': 'toggle-idea-details-btn', onClick: () => store.toggleIdeaDetails?.(ideaKey), style: { height: 21, padding: '0 7px', fontSize: '0.63rem', color: C.muted }, children: isExpanded ? 'Hide ▴' : 'Details ▾' })
                ]
              })
            ]
          }, specFile || `idea-${idx}`)
        })
    })
  })
}
