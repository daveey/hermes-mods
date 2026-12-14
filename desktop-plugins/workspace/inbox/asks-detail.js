// Focused Inbox detail implementation.
import { useValue } from "@hermes/plugin-sdk"
import { useEffect } from "react"
import { str, C, isBoilerplateIfSkipped, counterText, BTN, ACCENT, hasSelectionWithin, ago } from "./aurora-client.js"
import { CAT_ACCENT, AI_STYLES } from "./asks-styles.js"
import { jsxs, jsx } from "react/jsx-runtime"
import { buildAttentionInteractiveBody } from "./asks-interactive.js"
import { CardVettingBadge, AttentionLoopProvenance } from "./asks-provenance.js"
import { AttentionDiscussSection } from "./asks-discussion.js"

export function AttentionCardDetail({ store, entry, isActive = true }) {
  const busy = useValue(store.$busy)
  const selected = useValue(store.$selected)
  const peekCacheMap = useValue(store.$peekCache)
  const peekLoadingMap = useValue(store.$peekLoading)
  const nuanceDraft = useValue(store.$nuanceDraft)
  const verifyingMap = useValue(store.$verifying)

  const peekKey = entry ? store.peekKeyFor(entry) : ''
  useEffect(() => {
    if (!entry || !isActive) return
    const sid = str(entry.peekSessionId || entry.workerSessionId || entry.session_id).trim()
    if (!sid) return
    if (Array.isArray(peekCacheMap[peekKey]) || (entry.peekMessages || []).length) return
    if (peekLoadingMap[peekKey]) return
    void store.fetchPeek(entry)
  }, [entry?.uid, isActive, peekKey])

  if (!entry) return null
  const disabled = Boolean(entry.resolvedByAgent) || busy === entry.uid || busy === entry.session_id
  const workingSid = str(entry.workerSessionId || entry.session_id).trim()
  const peekMessages = peekCacheMap[peekKey] || entry.peekMessages || []
  const isPeekLoading = !!peekLoadingMap[peekKey]
  const draft = nuanceDraft && nuanceDraft.uid === entry.uid ? nuanceDraft : null
  const verifyState = verifyingMap[entry.uid] || null
  const badgeColor = CAT_ACCENT[entry.category] || C.accent
  const hasChoices = entry.kind === 'ask' && Array.isArray(entry.choices) && entry.choices.length > 0
  const showTopRecommended = entry.kind === 'inbox'
  const showIfSkipped = Boolean(entry.ifSkipped && !isBoilerplateIfSkipped(entry.ifSkipped))

  // Plain render helper: share editor chrome without introducing a remounting component.
  const renderEditDraft = ({ slot, rows, max, over, empty, action, label, submit }) => jsxs('div', {
    'data-slot': slot,
    style: { display: 'flex', flexDirection: 'column', gap: 6, padding: '10px 12px', borderRadius: 10, border: `1px solid ${C.accent}` },
    children: [
      jsx('textarea', {
        rows,
        autoFocus: true,
        'data-slot': 'attention-edit-textarea',
        value: str(draft.value),
        className: 'w-full resize-y rounded-md border border-(--border) bg-transparent px-2 py-1 text-[0.8125rem] outline-none focus:border-(--accent)',
        onChange: e => store.$nuanceDraft.set({ ...draft, value: e.target.value }),
        onKeyDown: e => {
          if (e.key === 'Escape') {
            e.preventDefault()
            store.$nuanceDraft.set(null)
          } else if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !over && !empty) {
            e.preventDefault()
            submit()
          }
        }
      }),
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 8 },
        children: [
          jsx('span', {
            'data-slot': 'attention-edit-count',
            style: { flex: 1, fontSize: '0.75rem', fontVariantNumeric: 'tabular-nums', color: over ? 'var(--destructive, #e5484d)' : C.muted },
            children: counterText(draft.value, max)
          }),
          jsx('button', {
            type: 'button', className: BTN,
            onClick: () => store.$nuanceDraft.set(null), children: 'Cancel'
          }),
          jsx('button', {
            type: 'button', className: BTN, 'data-action': action, style: ACCENT,
            disabled: disabled || !!over || empty,
            onClick: submit, children: label
          })
        ]
      })
    ]
  })

  // Build category-specific interactive body
  const interactiveBody = buildAttentionInteractiveBody({ entry, isActive, hasChoices, disabled, store, verifyState, selected, draft, peekMessages, isPeekLoading, renderEditDraft })

  return jsxs('article', {
    'data-slot': 'attention-card-detail',
    'data-selectable-text': 'true',
    'data-uid': entry.uid,
    'data-category': entry.category,
    style: AI_STYLES.card,
    children: [
      // 1. Header
      jsxs('header', {
        'data-slot': 'attention-card-header',
        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8, fontSize: '0.75rem', color: C.muted },
        children: [
          jsx('span', {
            'data-slot': 'attention-archetype',
            style: {
              padding: '2px 8px',
              borderRadius: 999,
              border: `1px solid ${badgeColor}`,
              color: badgeColor,
              fontWeight: 700,
              fontSize: '0.6875rem',
              textTransform: 'uppercase',
              letterSpacing: '0.04em'
            },
            children: entry.archetypeLabel
          }),
          entry.askSource
            ? jsx('span', {
                'data-slot': 'attention-source',
                'data-source': entry.askSource,
                title: entry.askSource === 'vetter'
                  ? 'Reviewed and escalated by Auto-Vetter'
                  : entry.askSource === 'system'
                    ? 'Generated by a deterministic Control Plane rule (not evaluated by an LLM)'
                    : 'Submitted by a Hermes worker agent',
                style: {
                  padding: '2px 7px',
                  borderRadius: 999,
                  border: `1px solid ${entry.askSource === 'vetter' ? '#a855f7' : entry.askSource === 'system' ? '#f59e0b' : C.border}`,
                  color: entry.askSource === 'vetter' ? '#c084fc' : entry.askSource === 'system' ? '#fbbf24' : C.muted,
                  fontWeight: 600,
                  fontSize: '0.65rem',
                  textTransform: 'uppercase',
                  letterSpacing: '0.04em'
                },
                children: entry.askSource === 'vetter' ? 'Vetter' : entry.askSource === 'system' ? 'System' : 'Worker'
              })
            : null,
          workingSid
            ? jsxs('a', {
                href: '#',
                'data-slot': 'attention-origin',
                'data-action': 'open-working-session',
                title: `Open working session (${workingSid})`,
                onClick: e => {
                  e?.preventDefault?.()
                  if (hasSelectionWithin(e)) return
                  store.openWorkingSession(entry)
                },
                style: { color: 'inherit', textDecoration: 'none', cursor: 'pointer' },
                children: [
                  entry.origin,
                  jsx('span', {
                    'data-ui-chrome': 'true',
                    'aria-hidden': 'true',
                    style: { marginLeft: 3, fontSize: '0.6875rem', opacity: 0.75 },
                    children: '↗'
                  })
                ]
              })
            : jsx('span', { 'data-slot': 'attention-origin', children: entry.origin }),
          ago(entry.updated_at || entry.created_at) ? jsx('span', { children: `· ${ago(entry.updated_at || entry.created_at)}` }) : null,
          jsxs('div', {
            style: { marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 6 },
            children: [
              workingSid
                ? jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'open-in-session',
                    title: `Open in Session (${workingSid})`,
                    style: { height: 22, padding: '0 8px', fontSize: '0.6875rem', color: C.muted },
                    onClick: () => store.openWorkingSession(entry),
                    children: 'Open in Session ↗'
                  })
                : null,
              entry.card_id
                ? jsx('button', {
                    type: 'button', className: BTN,
                    'data-action': 'discuss-in-lane-chat',
                    onClick: () => void store.discussInLaneChat?.(entry),
                    children: 'Discuss in Lane Chat'
                  })
                : null,
              jsx('span', {
                'data-slot': 'attention-impact',
                style: { padding: '1px 7px', borderRadius: 999, border: `1px solid ${C.border}`, fontSize: '0.6875rem' },
                children: entry.impact
              })
            ]
          })
        ]
      }),

      // Title
      jsx('h2', {
        style: { margin: 0, fontSize: '1.05rem', fontWeight: 650, lineHeight: 1.3 },
        children: entry.title
      }),

      // Per-card Auto-Vetter badge (if card was previously auto-vetted or escalated by Vetter)
      jsx(CardVettingBadge, { store, entry }),

      // Campaign & Loop Provenance Banner (when card/item belongs to a Repo or Campaign Loop)
      jsx(AttentionLoopProvenance, { store, entry }),

      // Resolved-in-discussion banner (keeps thread readable until stepping to next item)
      entry.resolvedByAgent
        ? jsxs('div', {
            'data-slot': 'attention-resolved-banner',
            style: {
              display: 'flex',
              alignItems: 'center',
              gap: 10,
              padding: '9px 12px',
              borderRadius: 10,
              border: '1px solid #22c55e',
              background: 'color-mix(in srgb, #22c55e 10%, transparent)',
              fontSize: '0.8125rem'
            },
            children: [
              jsx('span', {
                style: { fontWeight: 650, color: '#22c55e', flex: 1 },
                children: '✓ Resolved in discussion — review Hermes’s confirmation below or continue to the next item.'
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'dismiss-resolved-entry',
                style: ACCENT,
                onClick: () => store.dismissResolvedEntry(entry),
                children: 'Next item (⏎)'
              })
            ]
          })
        : null,

      // 2. ★ Recommended Callout (rendered only for Inbox proposal/social items; asks use option cards or inline Discuss)
      showTopRecommended
        ? jsxs('div', {
            'data-slot': 'attention-recommended',
            style: AI_STYLES.recommended,
            children: [
              jsxs('div', {
                style: { display: 'flex', alignItems: 'flex-start', gap: 8, fontWeight: 650, fontSize: '0.8125rem' },
                children: [
                  jsx('span', {
                    style: { flex: 1, minWidth: 0, lineHeight: 1.4, overflowWrap: 'anywhere', color: C.accent },
                    children: `★ Recommended: ${entry.recommended.label}`
                  }),
                  jsx('kbd', {
                    style: { flexShrink: 0, marginLeft: 'auto', padding: '1px 6px', borderRadius: 4, border: `1px solid ${C.border}`, fontSize: '0.6875rem', color: C.muted },
                    children: '⏎'
                  })
                ]
              }),
              jsx('div', {
                'data-slot': 'attention-recommended-why',
                style: { fontSize: '0.78125rem', lineHeight: 1.45, color: C.muted, overflowWrap: 'anywhere' },
                children:
                  entry.isExtensionRecommended || entry.whyExtendOverAlternatives
                    ? `Why extend vs alternatives: ${entry.whyExtendOverAlternatives || entry.recommended.why}`
                    : `Why: ${entry.recommended.why}`
              }),
              entry.whatChanges || entry.isExtensionRecommended
                ? jsxs('div', {
                    'data-slot': 'attention-what-changes',
                    style: {
                      marginTop: 4,
                      paddingTop: 6,
                      borderTop: `1px dashed color-mix(in srgb, ${entry.whatChanges ? 'var(--accent)' : '#f59e0b'} 35%, ${C.border})`,
                      fontSize: '0.78125rem',
                      lineHeight: 1.45,
                      overflowWrap: 'anywhere',
                      color: entry.whatChanges ? 'var(--foreground)' : '#f59e0b'
                    },
                    children: [
                      jsx('strong', {
                        style: { fontWeight: 650 },
                        children: 'What’s different this time: '
                      }),
                      jsx('span', {
                        children:
                          entry.whatChanges ||
                          'Not specified — restarting without new guidance may repeat the previous run.'
                      })
                    ]
                  })
                : null
            ]
          })
        : null,

      // 2b. What You Need To Do (explicit steps, hands-on instructions, or actionable question)
      (Array.isArray(entry.stepList) && entry.stepList.length > 0) || entry.stepInstructions || entry.actionQuestion
        ? jsxs('section', {
            'data-slot': 'attention-user-steps',
            style: {
              padding: '10px 12px',
              borderRadius: 10,
              border: `1px solid color-mix(in srgb, ${entry.category === 'handson' ? '#f59e0b' : 'var(--accent)'} 38%, ${C.border})`,
              background: `color-mix(in srgb, ${entry.category === 'handson' ? '#f59e0b' : 'var(--accent)'} 7%, transparent)`,
              display: 'flex',
              flexDirection: 'column',
              gap: 6,
              fontSize: '0.8125rem',
              lineHeight: 1.45,
              overflowWrap: 'anywhere'
            },
            children: [
              jsx('div', {
                style: {
                  ...AI_STYLES.briefLabel,
                  color: entry.category === 'handson' ? '#f59e0b' : C.accent,
                  marginBottom: 0
                },
                children: entry.category === 'handson' || entry.stepInstructions ? 'What You Need To Do' : 'What’s Needed'
              }),
              Array.isArray(entry.stepList) && entry.stepList.length > 0
                ? jsx('ol', {
                    'data-slot': 'attention-user-steps-list',
                    style: {
                      margin: 0,
                      paddingLeft: 18,
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 4,
                      listStyleType: 'decimal'
                    },
                    children: entry.stepList.map((stepText, idx) =>
                      jsx('li', { style: { whiteSpace: 'pre-wrap' }, children: stepText }, idx)
                    )
                  })
                : jsx('div', {
                    'data-slot': 'attention-user-steps-text',
                    style: { whiteSpace: 'pre-wrap' },
                    children: entry.stepInstructions || entry.actionQuestion
                  })
            ]
          })
        : null,

      // 3. Context Brief
      jsxs('section', {
        'data-slot': 'attention-brief',
        style: {
          ...AI_STYLES.brief,
          gridTemplateColumns: entry.tried ? 'minmax(0, 1.2fr) minmax(0, 1fr)' : 'minmax(0, 1fr)',
          gap: 12,
          fontSize: '0.8125rem',
          lineHeight: 1.48
        },
        children: [
          jsxs('div', {
            style: AI_STYLES.briefCol,
            children: [
              jsx('div', { style: AI_STYLES.briefLabel, children: 'Situation' }),
              jsx('div', {
                style: { display: 'flex', flexDirection: 'column', gap: 4, whiteSpace: 'pre-wrap' },
                children: str(entry.situation).includes('\n')
                  ? str(entry.situation)
                      .split('\n')
                      .map(l => l.trim())
                      .filter(Boolean)
                      .map((line, i) => jsx('div', { children: line.startsWith('•') || line.startsWith('-') ? line : `• ${line}` }, i))
                  : entry.situation
              })
            ]
          }),
          entry.tried
            ? jsxs('div', {
                style: AI_STYLES.briefCol,
                children: [
                  jsx('div', { style: AI_STYLES.briefLabel, children: 'What Hermes Already Tried' }),
                  jsx('div', {
                    style: { display: 'flex', flexDirection: 'column', gap: 4, whiteSpace: 'pre-wrap' },
                    children: str(entry.tried).includes('\n')
                      ? str(entry.tried)
                          .split('\n')
                          .map(l => l.trim())
                          .filter(Boolean)
                          .map((line, i) => jsx('div', { children: line.startsWith('•') || line.startsWith('-') ? line : `• ${line}` }, i))
                      : entry.tried
                  })
                ]
              })
            : null,
          showIfSkipped
            ? jsxs('div', {
                'data-slot': 'attention-if-skipped',
                style: {
                  ...AI_STYLES.briefCol,
                  gridColumn: '1 / -1',
                  paddingTop: 6,
                  display: 'flex',
                  flexWrap: 'wrap',
                  alignItems: 'baseline',
                  gap: 6,
                  fontSize: '0.75rem',
                  color: C.muted
                },
                children: [
                  jsx('span', { style: { ...AI_STYLES.briefLabel, marginBottom: 0 }, children: 'If skipped:' }),
                  jsx('span', { style: { whiteSpace: 'pre-wrap' }, children: entry.ifSkipped })
                ]
              })
            : null
        ]
      }),

      // 4. Inline Interactive Body & Actions
      interactiveBody,

      // 4b. Inline Discussion Session (per-card hidden chat with Hermes)
      jsx(AttentionDiscussSection, { store, entry })
    ]
  })
}
