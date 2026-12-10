// Focused Inbox interactive implementation.
import { jsxs, jsx } from "react/jsx-runtime"
import { AI_STYLES, hintAria, WRAP_BTN_STYLE } from "./asks-styles.js"
import { C, IS_MAC, str, BTN, ACCENT, isWeeklyDraftsItem, parseThread, socialBarActions, recommendedInboxAction, charCount, counterText, isLiveSocialPublishAction, JUNK, ARCHIVE, barActions } from "./aurora-client.js"
import { parseTweetPreviewPosts, WeeklyDraftsBatchView } from "./asks-weekly.js"
import { SocialCardView } from "./asks-social.js"

export function buildAttentionInteractiveBody({ entry, isActive, hasChoices, disabled, store, verifyState, selected, draft, peekMessages, isPeekLoading, renderEditDraft }) {
let interactiveBody = null
  if (entry.kind === 'ask') {
    const shortcutsActive = Boolean(isActive && !entry.resolvedByAgent)
    const choiceButtons = hasChoices
      ? jsxs('div', {
          'data-slot': 'attention-ask-choices',
          style: { display: 'flex', flexDirection: 'column', gap: 8 },
          children: [
            jsxs('div', {
              'data-slot': 'attention-ask-choices-header',
              'data-ui-chrome': 'true',
              style: {
                display: 'flex',
                flexWrap: 'wrap',
                alignItems: 'center',
                gap: 8,
                userSelect: 'none',
                WebkitUserSelect: 'none'
              },
              children: [
                jsx('span', {
                  style: { ...AI_STYLES.briefLabel, marginBottom: 0 },
                  children: entry.choices.length === 1 ? 'Option' : `Options (${entry.choices.length})`
                }),
                shortcutsActive
                  ? jsx('span', {
                      style: { marginLeft: 'auto', fontSize: '0.6875rem', color: C.muted },
                      children:
                        entry.category === 'handson'
                          ? (entry.choices.length >= 2
                              ? `${IS_MAC ? '⌥' : 'Alt+'}1–${Math.min(entry.choices.length, 9)} choose`
                              : `${IS_MAC ? '⌥' : 'Alt+'}1 choose`)
                          : entry.choices.length >= 2
                            ? `⏎ recommended · ${IS_MAC ? '⌥' : 'Alt+'}1–${Math.min(entry.choices.length, 9)} choose`
                            : '⏎ choose'
                    })
                  : null
              ]
            }),
            ...(() => {
              const recChoiceId = str(entry.recommended?.choice_id || '').trim()
              let recChoiceIdx = recChoiceId ? entry.choices.findIndex(c => c.id === recChoiceId) : -1
              if (recChoiceIdx < 0) recChoiceIdx = entry.choices.findIndex(c => Boolean(c.recommended))
              if (recChoiceIdx < 0 && entry.recommended?.id) recChoiceIdx = entry.choices.findIndex(c => c.id === entry.recommended.id)
              return entry.choices.map((choice, idx) => {
                const isRec = idx === recChoiceIdx
                const recUsesEnter = isRec && entry.category !== 'handson'
                const shortcutHint = !shortcutsActive
                  ? ''
                  : recUsesEnter
                    ? '⏎'
                    : idx < 9
                      ? (IS_MAC ? `⌥${idx + 1}` : `Alt+${idx + 1}`)
                      : ''
                const rawRecWhy = str(entry.recommended?.why || '').trim()
                const recWhyNorm = rawRecWhy.toLowerCase()
                const isDupOrGenericRecWhy =
                  !rawRecWhy ||
                  recWhyNorm === str(choice.consequence).trim().toLowerCase() ||
                  recWhyNorm === str(entry.title).trim().toLowerCase() ||
                  /^(?:recommended (?:default )?(?:action|option)|required human step|hold \([^)]+\) requires human action)\b/i.test(rawRecWhy) ||
                  (rawRecWhy.length >= 16 &&
                    (str(entry.situation).toLowerCase().includes(recWhyNorm) ||
                      str(entry.tried).toLowerCase().includes(recWhyNorm)))
                const recReasonLines = []
                if (isRec && (entry.isExtensionRecommended || entry.whyExtendOverAlternatives)) {
                  const extText = str(entry.whyExtendOverAlternatives || rawRecWhy).trim()
                  if (extText) recReasonLines.push(`Why extend vs alternatives: ${extText}`)
                  if (
                    choice.reason &&
                    choice.reason.toLowerCase() !== str(choice.consequence).toLowerCase() &&
                    choice.reason.toLowerCase() !== extText.toLowerCase()
                  ) {
                    recReasonLines.push(`Why: ${choice.reason}`)
                  }
                } else {
                  if (choice.reason && choice.reason.toLowerCase() !== str(choice.consequence).toLowerCase()) {
                    recReasonLines.push(`Why: ${choice.reason}`)
                  }
                  if (
                    isRec &&
                    !isDupOrGenericRecWhy &&
                    (!choice.reason || recWhyNorm !== choice.reason.trim().toLowerCase())
                  ) {
                    recReasonLines.push(`Why: ${rawRecWhy}`)
                  }
                }
                const recWhyCandidate = recReasonLines.join('\n')
                const showWhatChangesInChoice = isRec && Boolean(entry.whatChanges || entry.isExtensionRecommended)

                return jsxs('div', {
                'data-slot': 'attention-ask-choice',
                'data-choice-id': choice.id,
                'data-recommended': isRec ? 'true' : undefined,
                style: {
                  display: 'grid',
                  gridTemplateColumns: '22px minmax(0, 1fr) auto',
                  columnGap: 12,
                  alignItems: 'start',
                  padding: '11px 14px',
                  borderRadius: 10,
                  border: `1px solid ${isRec ? `color-mix(in srgb, var(--accent) 55%, ${C.border})` : C.border}`,
                  borderLeft: isRec ? `3px solid ${C.accent}` : `1px solid ${C.border}`,
                  background: isRec
                    ? 'color-mix(in srgb, var(--accent) 7%, transparent)'
                    : 'color-mix(in srgb, var(--foreground) 2%, transparent)'
                },
                children: [
                  jsx('span', {
                    'data-slot': 'attention-choice-index',
                    'data-ui-chrome': 'true',
                    'aria-hidden': 'true',
                    style: {
                      width: 22,
                      height: 22,
                      marginTop: 1,
                      borderRadius: 999,
                      display: 'grid',
                      placeItems: 'center',
                      fontSize: '0.6875rem',
                      fontWeight: isRec ? 700 : 600,
                      fontVariantNumeric: 'tabular-nums',
                      border: `1px solid ${isRec ? C.accent : C.border}`,
                      background: isRec ? C.accent : 'color-mix(in srgb, var(--foreground) 7%, transparent)',
                      color: isRec ? 'var(--accent-foreground, white)' : C.muted,
                      userSelect: 'none',
                      WebkitUserSelect: 'none'
                    },
                    children: String(idx + 1)
                  }),
                  jsxs('div', {
                    style: { minWidth: 0, overflowWrap: 'anywhere' },
                    children: [
                      jsxs('div', {
                        'data-slot': 'attention-choice-label',
                        style: {
                          fontWeight: 600,
                          fontSize: '0.84375rem',
                          lineHeight: 1.4,
                          color: 'var(--foreground)',
                          overflowWrap: 'anywhere'
                        },
                        children: [
                          jsx('span', { style: { marginRight: isRec || choice.cost_estimate ? 6 : 0 }, children: choice.label }),
                          isRec
                            ? jsx('span', {
                                'data-ui-chrome': 'true',
                                style: {
                                  display: 'inline-block',
                                  verticalAlign: 'baseline',
                                  marginRight: choice.cost_estimate ? 6 : 0,
                                  padding: '1px 7px',
                                  borderRadius: 999,
                                  fontSize: '0.6875rem',
                                  fontWeight: 600,
                                  lineHeight: 1.35,
                                  whiteSpace: 'nowrap',
                                  color: C.accent,
                                  border: `1px solid color-mix(in srgb, var(--accent) 45%, ${C.border})`,
                                  background: 'color-mix(in srgb, var(--accent) 12%, transparent)',
                                  userSelect: 'none',
                                  WebkitUserSelect: 'none'
                                },
                                children: 'Recommended'
                              })
                            : null,
                          choice.cost_estimate
                            ? jsx('span', {
                                'data-slot': 'attention-choice-cost',
                                style: {
                                  display: 'inline-block',
                                  verticalAlign: 'baseline',
                                  padding: '1px 6px',
                                  borderRadius: 999,
                                  fontSize: '0.6875rem',
                                  fontWeight: 500,
                                  lineHeight: 1.35,
                                  whiteSpace: 'nowrap',
                                  color: C.muted,
                                  border: `1px solid ${C.border}`
                                },
                                children: choice.cost_estimate
                              })
                            : null
                        ]
                      }),
                      choice.consequence
                        ? jsx('div', {
                            'data-slot': 'attention-choice-consequence',
                            style: {
                              marginTop: 4,
                              fontSize: '0.78125rem',
                              lineHeight: 1.45,
                              color: C.muted,
                              whiteSpace: 'pre-wrap',
                              overflowWrap: 'anywhere'
                            },
                            children: choice.consequence
                          })
                        : null,
                      recWhyCandidate
                        ? jsx('div', {
                            'data-slot': 'attention-choice-reason',
                            style: {
                              marginTop: 3,
                              fontSize: '0.75rem',
                              lineHeight: 1.4,
                              color: C.accent,
                              whiteSpace: 'pre-wrap',
                              overflowWrap: 'anywhere'
                            },
                            children: recWhyCandidate
                          })
                        : null,
                      showWhatChangesInChoice
                        ? jsxs('div', {
                            'data-slot': 'attention-what-changes',
                            style: {
                              marginTop: 5,
                              paddingTop: 5,
                              borderTop: `1px dashed color-mix(in srgb, ${entry.whatChanges ? 'var(--accent)' : '#f59e0b'} 35%, ${C.border})`,
                              fontSize: '0.75rem',
                              lineHeight: 1.45,
                              overflowWrap: 'anywhere',
                              color: entry.whatChanges ? 'var(--foreground)' : '#f59e0b'
                            },
                            children: [
                              jsx('strong', { style: { fontWeight: 650 }, children: 'What’s different this time: ' }),
                              jsx('span', {
                                children:
                                  entry.whatChanges ||
                                  'Not specified — restarting without new guidance may repeat the previous run.'
                              })
                            ]
                          })
                        : null
                    ]
                  }),
                  jsxs('button', {
                    type: 'button',
                    className: BTN,
                    'data-slot': 'attention-choice-cta',
                    'data-action': `decide-${choice.id}`,
                    'aria-label': `Choose option ${idx + 1}: ${choice.label}`,
                    'aria-keyshortcuts': shortcutHint ? hintAria(shortcutHint) : undefined,
                    title: choice.label,
                    style: isRec
                      ? { ...ACCENT, height: 26, padding: '0 10px', fontWeight: 600, alignSelf: 'start' }
                      : { height: 26, padding: '0 10px', fontWeight: 500, alignSelf: 'start' },
                    disabled,
                    onClick: () => void store.decideAsk(entry, choice),
                    children: [
                      'Choose',
                      shortcutHint
                        ? jsx('kbd', {
                            style: {
                              marginLeft: 3,
                              fontFamily: 'inherit',
                              fontSize: '0.6875rem',
                              opacity: isRec ? 0.9 : 0.65
                            },
                            children: shortcutHint
                          })
                        : null
                    ]
                  })
                ]
              }, choice.id)
              })
            })()
          ]
        })
      : null

    const handsOnBox = entry.category === 'handson'
      ? jsxs('div', {
          'data-slot': 'attention-handson-box',
          style: { display: 'flex', flexDirection: 'column', gap: 8, padding: '10px 12px', borderRadius: 10, border: `1px solid ${C.border}` },
          children: [
            entry.command
              ? jsxs('div', {
                  style: { display: 'flex', alignItems: 'center', gap: 8 },
                  children: [
                    jsx('code', {
                      'data-slot': 'attention-handson-command',
                      style: { flex: 1, padding: '6px 10px', borderRadius: 6, background: 'color-mix(in srgb, var(--foreground) 7%, transparent)', fontFamily: 'monospace', fontSize: '0.75rem', overflowX: 'auto' },
                      children: entry.command
                    }),
                    jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'copy-command',
                      onClick: () => void store.startVerifyAsk(entry),
                      children: 'Copy'
                    })
                  ]
                })
              : null,
            verifyState && verifyState.active
              ? jsxs('div', {
                  'data-slot': 'attention-verify-status',
                  style: { display: 'flex', alignItems: 'center', gap: 8, fontSize: '0.75rem', color: '#f59e0b' },
                  children: [
                    jsx('span', { children: 'Polling for verification…' }),
                    jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'stop-verify',
                      onClick: () => store.stopVerifyAsk(entry.uid),
                      children: 'Stop'
                    })
                  ]
                })
              : null,
            jsxs('div', {
              style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 },
              children: [
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': 'verify-ask',
                  style: ACCENT,
                  disabled,
                  onClick: () => void store.startVerifyAsk(entry),
                  children: 'Run / Verify & Unblock (⏎)'
                }),
                jsx('button', {
                  type: 'button',
                  className: BTN,
                  'data-action': 'unblock-now',
                  disabled,
                  onClick: () => void store.unblockAskNow(entry),
                  children: 'Done → Unblock Now'
                })
              ]
            })
          ]
        })
      : null

    interactiveBody =
      choiceButtons || handsOnBox
        ? jsxs('div', {
            'data-slot': 'attention-actions',
            style: { display: 'flex', flexDirection: 'column', gap: 10 },
            children: [choiceButtons, handsOnBox]
          })
        : null
  } else if (entry.category === 'tweets') {
    const isWeeklyBatch = entry.kind === 'inbox' && isWeeklyDraftsItem(entry.raw)
    const hasThread = !isWeeklyBatch && entry.raw && Boolean(parseThread(entry.raw))
    const previewPosts = isWeeklyBatch || hasThread ? [] : parseTweetPreviewPosts(entry)
    const tweetBar = entry.kind === 'inbox' ? socialBarActions(entry.raw, selected) : []
    const primary = entry.kind === 'inbox' ? recommendedInboxAction(entry, selected) : null
    const secondaryTweetActions = tweetBar.filter(
      a => a && (!primary || a.id !== primary.id) && a.kind !== 'archive' && a.id !== 'edit' && (!isWeeklyBatch || a.id !== 'apply_decisions')
    )
    const editMax =
      (draft?.action?.input?.max) ||
      (entry.raw?.field_specs?.text?.max) ||
      (entry.raw?.field_specs?.option_1?.max) ||
      280
    const editOver = editMax && draft?.mode === 'edit' && charCount(draft.value) > editMax

    interactiveBody = jsxs('div', {
      'data-slot': 'attention-actions',
      style: { display: 'flex', flexDirection: 'column', gap: 10 },
      children: [
        entry.drafting
          ? jsx('div', {
              'data-slot': 'attention-drafting-banner',
              style: { padding: '8px 12px', borderRadius: 8, border: '1px dashed var(--accent)', color: 'var(--accent)', fontSize: '0.75rem', fontWeight: 500 },
              children: 'Hermes is drafting updated options in-place…'
            })
          : null,
        entry.lastRiffPrompt
          ? jsx('div', {
              'data-slot': 'attention-last-riff',
              style: { fontSize: '0.75rem', color: C.muted },
              children: `Prior riff: “${entry.lastRiffPrompt}”`
            })
          : null,
        isWeeklyBatch
          ? jsx(WeeklyDraftsBatchView, {
              store,
              entry,
              peekMessages,
              isPeekLoading,
              disabled,
              primary,
              secondaryActions: secondaryTweetActions
            })
          : hasThread
            ? jsx(SocialCardView, {
                item: entry.raw,
                selected,
                onSelect: n => store.select(entry.session_id, n)
              })
            : previewPosts.length
              ? jsxs('div', {
                  'data-slot': 'attention-tweet-preview',
                  style: { display: 'flex', flexDirection: 'column', gap: 8, padding: '10px 12px', borderRadius: 10, border: `1px solid ${C.border}` },
                  children: previewPosts.map((postText, idx) =>
                    jsxs('div', {
                      style: { whiteSpace: 'pre-wrap', paddingBottom: idx < previewPosts.length - 1 ? 8 : 0, borderBottom: idx < previewPosts.length - 1 ? `1px dashed ${C.border}` : 0 },
                      children: [
                        previewPosts.length > 1 ? jsx('div', { style: { fontSize: '0.6875rem', color: C.muted, marginBottom: 2 }, children: `Post ${idx + 1}/${previewPosts.length} · ${counterText(postText, editMax)}` }) : null,
                        jsx('div', { children: postText })
                      ]
                    }, idx)
                  )
                })
              : null,
        draft && draft.mode === 'edit'
          ? renderEditDraft({
              slot: 'attention-tweet-editor', rows: 4, max: editMax, over: editOver,
              empty: !str(draft.value).trim(), action: 'submit-tweet-edit', label: 'Post (5s Undo)',
              submit: () => {
                if (isLiveSocialPublishAction(entry, draft.action)) {
                  store.schedulePublishWithUndo(entry, draft.action, str(draft.value))
                } else if (entry.raw) {
                  void store.act(entry.raw, draft.action, str(draft.value)).then(ok => {
                    if (ok) store.$nuanceDraft.set(null)
                  })
                }
              }
            })
          : null,
        !isWeeklyBatch && (primary || secondaryTweetActions.length > 0 || entry.kind === 'inbox')
          ? jsxs('div', {
              style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 },
              children: [
                primary
                  ? jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'publish-primary',
                      style: { ...WRAP_BTN_STYLE, ...ACCENT },
                      disabled,
                      onClick: () => store.runAttentionAction(entry, primary),
                      children: `${primary.label} (⏎)`
                    })
                  : null,
                ...secondaryTweetActions.map(actItem =>
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': `tweet-${actItem.id}`,
                    style: WRAP_BTN_STYLE,
                    disabled,
                    onClick: () => store.runAttentionAction(entry, actItem),
                    children: actItem.label
                  }, actItem.id)
                ),
                entry.kind === 'inbox'
                  ? jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'edit-tweet',
                      disabled,
                      onClick: () => store.openInlineInput(entry, 'edit'),
                      children: 'Edit & Post (e)'
                    })
                  : null,
                entry.kind === 'inbox'
                  ? jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'junk-item',
                      disabled,
                      onClick: () => void store.act(entry.raw, JUNK),
                      children: 'Junk (Mute Poster)'
                    })
                  : null,
                entry.kind === 'inbox'
                  ? jsx('button', {
                      type: 'button',
                      className: BTN,
                      'data-action': 'archive-item',
                      disabled,
                      onClick: () => void store.act(entry.raw, ARCHIVE),
                      children: 'Archive (⌘⇧A)'
                    })
                  : null
              ]
            })
          : null
      ]
    })
  } else {
    // Proposals
    const actions = entry.raw ? barActions(entry.raw) : [ARCHIVE]
    const primary = (entry.raw ? recommendedInboxAction(entry, selected) : null) || actions[0] || ARCHIVE
    const others = actions.filter(a => a && (!primary || a.id !== primary.id) && a.kind !== 'archive')
    const previewText = str(entry.raw?.body || entry.raw?.accept_prompt || entry.situation).trim()
    const propEditMax = draft?.action?.input?.max || 4000
    const propEditOver = propEditMax && draft?.mode === 'edit' && charCount(draft.value) > propEditMax
    const propEditEmpty = draft?.action?.input?.required !== false && !str(draft?.value).trim()

    interactiveBody = jsxs('div', {
      'data-slot': 'attention-actions',
      style: { display: 'flex', flexDirection: 'column', gap: 10 },
      children: [
        previewText
          ? jsx('div', {
              'data-slot': 'attention-proposal-preview',
              style: { whiteSpace: 'pre-wrap', padding: '10px 12px', borderRadius: 10, border: `1px solid ${C.border}`, fontSize: '0.8125rem' },
              children: previewText
            })
          : null,
        draft && draft.mode === 'edit'
          ? renderEditDraft({
              slot: 'attention-proposal-editor', rows: 3, max: propEditMax, over: propEditOver,
              empty: propEditEmpty, action: 'submit-proposal-edit', label: str(draft.action?.label || 'Submit'),
              submit: () => {
                if (entry.raw && draft.action) {
                  void store.act(entry.raw, draft.action, str(draft.value)).then(ok => {
                    if (ok) store.$nuanceDraft.set(null)
                  })
                }
              }
            })
          : null,
        jsxs('div', {
          style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8 },
          children: [
            jsx('button', {
              type: 'button',
              className: BTN,
              'data-action': 'accept-proposal',
              style: { ...WRAP_BTN_STYLE, ...ACCENT },
              disabled,
              onClick: () => store.runAttentionAction(entry, primary),
              children: `${primary.label || 'Accept Recommended'} (⏎)`
            }),
            ...others.map(actItem =>
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': `proposal-${actItem.id}`,
                style: WRAP_BTN_STYLE,
                disabled,
                onClick: () => store.runAttentionAction(entry, actItem),
                children: actItem.label
              }, actItem.id)
            ),
            jsx('button', {
              type: 'button',
              className: BTN,
              'data-action': 'junk-proposal',
              disabled,
              onClick: () => void store.act(entry.raw, JUNK),
              children: 'Junk (Mute Poster)'
            }),
            jsx('button', {
              type: 'button',
              className: BTN,
              'data-action': 'archive-proposal',
              disabled,
              onClick: () => void store.act(entry.raw, ARCHIVE),
              children: 'Archive (⌘⇧A)'
            })
          ]
        })
      ]
    })
  }
  return interactiveBody
}
