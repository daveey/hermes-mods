// Focused Inbox page implementation.
import { fmtStaleAge, BTN, C, ago, ACCENT, FALLBACK_BOOL_ATOM, NEEDS_YOU_DRAWER_PANE_ID, categoryCounts, CATEGORIES, discussScopeKey, discussTargetKey, str, LOCAL, isEditable, selectAttentionStageText, actionKeyDigit, keyCharAllowed, isInteractiveTarget, optionKeyDigit, socialOptions, isWeeklyDraftsItem, recommendedInboxAction, SESSIONS_PANE_ID } from "./aurora-client.js"
import { jsxs, jsx } from "react/jsx-runtime"
import { CAT_ACCENT, AI_STYLES } from "./asks-styles.js"
import { useValue, host } from "@hermes/plugin-sdk"
import { useEffect } from "react"
import { AttentionCardDetail } from "./asks-detail.js"

export function AsksStaleBanner({ asksMeta, onRetry, compact = false }) {
  if (!asksMeta || !asksMeta.stale) return null
  const age = fmtStaleAge(asksMeta.lastSyncedAt)
  const msg = age
    ? `Cached asks (last synced ${age}) · not live`
    : 'Cached asks · not live'
  return jsxs('div', {
    'data-slot': 'inbox-asks-stale-banner',
    role: 'status',
    style: {
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'space-between',
      gap: 8,
      padding: compact ? '4px 8px' : '6px 10px',
      borderRadius: 6,
      border: '1px solid color-mix(in srgb, #f59e0b 40%, var(--border))',
      background: 'color-mix(in srgb, #f59e0b 10%, transparent)',
      color: '#f59e0b',
      fontSize: compact ? '0.66rem' : '0.72rem',
      lineHeight: 1.3
    },
    children: [
      jsx('span', { children: msg }),
      onRetry
        ? jsx('button', {
            type: 'button',
            'data-action': 'retry-stale-asks',
            className: BTN,
            onClick: () => void onRetry(),
            style: {
              height: compact ? 18 : 22,
              padding: '0 7px',
              fontSize: compact ? '0.62rem' : '0.68rem',
              color: '#f59e0b',
              borderColor: 'color-mix(in srgb, #f59e0b 45%, var(--border))'
            },
            children: 'Retry'
          })
        : null
    ]
  })
}

export function AttentionQueueRow({ entry, active, discussStatus = null, onSelect }) {
  const color = CAT_ACCENT[entry.category] || C.accent
  return jsxs('button', {
    type: 'button',
    'data-slot': 'attention-queue-row',
    'data-uid': entry.uid,
    'aria-selected': active ? 'true' : 'false',
    onClick: onSelect,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 4,
      width: '100%',
      textAlign: 'left',
      padding: '11px 14px',
      border: 0,
      borderBottom: `1px solid ${C.border}`,
      borderLeft: `3px solid ${active ? color : 'transparent'}`,
      background: active ? 'color-mix(in srgb, var(--accent) 10%, transparent)' : 'transparent',
      color: 'inherit',
      cursor: 'pointer'
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.6875rem', color: C.muted },
        children: [
          jsx('span', {
            style: { color: entry.resolvedByAgent ? '#22c55e' : color, fontWeight: 700, textTransform: 'uppercase', letterSpacing: '0.04em' },
            children: entry.resolvedByAgent ? `${entry.archetypeLabel} · Resolved` : entry.archetypeLabel
          }),
          discussStatus
            ? jsx('span', {
                'data-slot': 'attention-queue-discuss-pill',
                style: {
                  color: discussStatus === 'running' ? C.accent : C.muted,
                  fontWeight: discussStatus === 'running' ? 600 : 500,
                  fontSize: '0.65rem'
                },
                children: discussStatus === 'running' ? '· Thinking…' : '· Discussed'
              })
            : null,
          jsx('span', { style: { marginLeft: 'auto', fontVariantNumeric: 'tabular-nums' }, children: ago(entry.updated_at || entry.created_at) })
        ]
      }),
      jsx('div', {
        style: { fontWeight: entry.unread || entry.kind === 'ask' ? 600 : 500, fontSize: '0.8125rem', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
        children: entry.title
      }),
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.6875rem', color: C.muted },
        children: [
          jsx('span', { style: { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: 1 }, children: entry.origin }),
          jsx('span', {
            style: {
              padding: '1px 6px',
              borderRadius: 999,
              border: `1px solid ${C.border}`,
              fontSize: '0.65rem',
              whiteSpace: 'nowrap'
            },
            children: entry.impact
          })
        ]
      })
    ]
  })
}

export function AttentionUndoToast({ store }) {
  const queue = useValue(store.$undoQueue)
  if (!queue.length) return null
  return jsx('div', {
    'data-slot': 'attention-undo-toast',
    style: {
      position: 'fixed',
      right: 20,
      bottom: 20,
      zIndex: 50,
      display: 'flex',
      flexDirection: 'column',
      gap: 8
    },
    children: queue.map(item =>
      jsxs('div', {
        'data-slot': 'attention-undo-item',
        style: {
          display: 'flex',
          alignItems: 'center',
          gap: 10,
          padding: '10px 14px',
          borderRadius: 10,
          border: `1px solid ${C.accent}`,
          background: 'var(--background, #18181b)',
          color: 'var(--foreground)',
          boxShadow: '0 8px 24px rgba(0,0,0,0.28)',
          fontSize: '0.8125rem'
        },
        children: [
          jsx('span', { children: item.label }),
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'undo-publish',
            onClick: () => store.undoPublish(item.id),
            children: 'Undo'
          }),
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'send-now-publish',
            style: ACCENT,
            onClick: () => void store.flushPublishNow(item.id),
            children: 'Send Now'
          })
        ]
      }, item.id)
    )
  })
}

export function AttentionInboxPage({ store }) {
  const attention = useValue(store.$attention)
  const selectedUid = useValue(store.$selectedUid)
  const category = useValue(store.$category)
  const selected = useValue(store.$selected)
  const asksMeta = useValue(store.$asksMeta || FALLBACK_BOOL_ATOM)
  const discussionsByGw = useValue(store.$discussionsByGw)
  const discussThreadsMap = useValue(store.$discussThreads)
  const drawerVisAtom = (typeof host.paneVisibility === 'function' ? host.paneVisibility(NEEDS_YOU_DRAWER_PANE_ID) : null) || FALLBACK_BOOL_ATOM
  const drawerVisible = Boolean(useValue(drawerVisAtom))
  const drawerCollapsed = Boolean(useValue(store.$drawerCollapsed || FALLBACK_BOOL_ATOM))
  const singleStage = drawerVisible && !drawerCollapsed

  useEffect(() => {
    store.setOnAttentionRoute?.(true)
    return () => store.setOnAttentionRoute?.(false)
  }, [store])

  const counts = categoryCounts(attention)
  const nonEmptyCats = CATEGORIES.filter(
    cat => cat.id !== 'all' && ((counts[cat.id] || 0) > 0 || category === cat.id)
  )
  const showFilterBar = nonEmptyCats.length >= 2 || category !== 'all'
  const visibleCats = [CATEGORIES[0], ...nonEmptyCats]
  const filtered = category === 'all' ? attention : attention.filter(e => e.category === category)
  const activeEntry = filtered.find(e => e.uid === selectedUid) || filtered[0] || null

  const queueDiscussStatus = entry => {
    const sk = discussScopeKey(entry)
    const thread = sk ? discussThreadsMap?.[sk] : null
    if (thread?.running) return 'running'
    const tkey = discussTargetKey(entry)
    const gw = str(entry.gateway || LOCAL)
    if ((thread?.messages && thread.messages.length > 0) || discussionsByGw?.[gw]?.[tkey]) return 'discussed'
    return null
  }

  const onPageKeyDown = e => {
    if (!e || e.defaultPrevented) return
    if ((e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && str(e.key).toLowerCase() === 'a' && !isEditable(e.target)) {
      if (selectAttentionStageText(e.currentTarget)) e.preventDefault()
      return
    }
    const altChoiceDigit = actionKeyDigit(e)
    if (altChoiceDigit && !isEditable(e.target) && keyCharAllowed(e, altChoiceDigit)) {
      if (activeEntry && !activeEntry.resolvedByAgent && activeEntry.kind === 'ask' && Array.isArray(activeEntry.choices)) {
        const picked = activeEntry.choices[altChoiceDigit - 1]
        if (picked) {
          e.preventDefault()
          const curBusy = store.$busy.get()
          if (curBusy !== activeEntry.uid && curBusy !== activeEntry.session_id) {
            void store.decideAsk(activeEntry, picked)
          }
          return
        }
      }
    }
    if (e.metaKey || e.ctrlKey || e.altKey) return
    if (isInteractiveTarget(e.target)) return
    if (!filtered.length) return
    const optDigit = optionKeyDigit(e)
    if (optDigit && activeEntry && !activeEntry.resolvedByAgent && activeEntry.category === 'tweets' && activeEntry.kind === 'inbox' && activeEntry.raw) {
      if (socialOptions(activeEntry.raw).some(o => o.n === optDigit)) {
        e.preventDefault()
        store.select(activeEntry.session_id, optDigit)
        return
      }
    }
    const idx = activeEntry ? filtered.findIndex(x => x.uid === activeEntry.uid) : 0
    if (e.key === 'j' || e.key === 'ArrowDown') {
      e.preventDefault()
      const next = filtered[Math.min(filtered.length - 1, idx + 1)]
      if (next) store.$selectedUid.set(next.uid)
    } else if (e.key === 'k' || e.key === 'ArrowUp') {
      e.preventDefault()
      const prev = filtered[Math.max(0, idx - 1)]
      if (prev) store.$selectedUid.set(prev.uid)
    } else if ((e.key === 'd' || e.key === 'r') && activeEntry) {
      e.preventDefault()
      store.openDiscuss(activeEntry, e.currentTarget)
    } else if (e.key === 'e' && activeEntry && !activeEntry.resolvedByAgent && activeEntry.category === 'tweets' && activeEntry.kind === 'inbox' && !isWeeklyDraftsItem(activeEntry.raw)) {
      e.preventDefault()
      store.openInlineInput(activeEntry, 'edit')
    } else if (e.key === 'Enter' && activeEntry) {
      e.preventDefault()
      if (activeEntry.resolvedByAgent) {
        store.dismissResolvedEntry(activeEntry)
        return
      }
      if (activeEntry.kind === 'ask') {
        if (activeEntry.category === 'handson') void store.startVerifyAsk(activeEntry)
        else if (Array.isArray(activeEntry.choices) && activeEntry.choices.length > 0) void store.decideAsk(activeEntry, activeEntry.recommended)
        else store.openDiscuss(activeEntry, e.currentTarget)
      } else if (activeEntry.category === 'tweets' && activeEntry.kind === 'inbox') {
        const primary = recommendedInboxAction(activeEntry, selected)
        if (primary) store.runAttentionAction(activeEntry, primary)
      } else if (activeEntry.category === 'tweets' && activeEntry.kind === 'social_session') {
        store.openDiscuss(activeEntry, e.currentTarget)
      } else if (activeEntry.raw) {
        const primary = recommendedInboxAction(activeEntry, selected)
        if (primary) store.runAttentionAction(activeEntry, primary)
      }
    }
  }

  return jsxs('div', {
    'data-slot': 'attention-inbox-page',
    tabIndex: -1,
    style: AI_STYLES.page,
    onKeyDown: onPageKeyDown,
    children: [
      // Single-row Top Header + inline non-zero Category Filter Pills
      jsxs('div', {
        'data-slot': 'attention-header',
        style: AI_STYLES.topBar,
        children: [
          jsx('span', { className: 'codicon codicon-inbox', style: { color: C.accent, fontSize: '0.95rem' }, 'aria-hidden': true }),
          jsx('h1', { style: { margin: 0, fontSize: '0.9375rem', fontWeight: 700, whiteSpace: 'nowrap' }, children: 'Attention Inbox' }),
          jsx('span', {
            'data-slot': 'attention-total-count',
            style: { fontSize: '0.75rem', color: C.muted, whiteSpace: 'nowrap' },
            children: counts.all ? `${counts.all} needing you` : 'All clear'
          }),
          showFilterBar
            ? jsx('div', {
                'data-slot': 'attention-filter-bar',
                style: { ...AI_STYLES.filterBar, marginLeft: 6 },
                children: visibleCats.map(cat => {
                  const active = category === cat.id
                  return jsxs('button', {
                    type: 'button',
                    'data-category': cat.id,
                    'aria-pressed': active ? 'true' : 'false',
                    style: AI_STYLES.pillBtn(active),
                    onClick: () => store.setCategory(cat.id),
                    children: [
                      jsx('span', { children: cat.id === 'all' ? 'All' : cat.label }),
                      jsx('span', {
                        'data-slot': `attention-count-${cat.id}`,
                        style: { fontVariantNumeric: 'tabular-nums', opacity: 0.8 },
                        children: String(counts[cat.id] ?? 0)
                      })
                    ]
                  }, cat.id)
                })
              })
            : null,
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'refresh-attention',
            'aria-label': 'Refresh',
            title: 'Refresh',
            style: { marginLeft: 'auto', padding: '0 7px' },
            onClick: () => void store.refresh(),
            children: '↻'
          })
        ]
      }),
      asksMeta?.stale
        ? jsx('div', {
            style: { padding: '6px 14px 0' },
            children: jsx(AsksStaleBanner, { asksMeta, onRetry: () => store.refresh() })
          })
        : null,

      // Main Body: Empty / Split Triage
      !filtered.length
        ? jsxs('div', {
            'data-slot': 'attention-empty',
            style: { flex: 1, display: 'grid', placeItems: 'center', padding: 32, textAlign: 'center', color: C.muted },
            children: [
              jsxs('div', {
                style: { display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 8 },
                children: [
                  jsx('div', { style: { fontSize: '0.95rem', fontWeight: 600, color: 'var(--foreground)' }, children: 'Nothing waiting on you right now' }),
                  jsx('div', { style: { fontSize: '0.8125rem' }, children: category === 'all' ? 'Workers, PRs, and social drafts are all clear.' : 'No items in this category.' }),
                  jsxs('div', {
                    style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'center', gap: 8, marginTop: 4 },
                    children: [
                      category !== 'all'
                        ? jsx('button', {
                            type: 'button',
                            className: BTN,
                            onClick: () => store.setCategory('all'),
                            children: 'Show All Needs You'
                          })
                        : null,
                      jsx('button', {
                        type: 'button',
                        className: BTN,
                        'data-action': 'browse-sessions',
                        onClick: () => {
                          host.revealPane?.(SESSIONS_PANE_ID)
                          host.navigate?.(store.$lastSessionRoute?.get?.() || '/')
                        },
                        children: 'Browse Sessions'
                      })
                    ]
                  })
                ]
              })
            ]
          })
        : singleStage
          ? jsx('div', {
              'data-slot': 'attention-single-stage',
              style: { flex: 1, minHeight: 0, overflow: 'auto', padding: '16px 22px 32px', maxWidth: 960, width: '100%', margin: '0 auto' },
              children: activeEntry ? jsx(AttentionCardDetail, { store, entry: activeEntry, isActive: true }) : null
            })
          : jsxs('div', {
              'data-slot': 'attention-split-view',
              style: AI_STYLES.splitWrap,
              children: [
                jsx('div', {
                  'data-slot': 'attention-queue',
                  style: AI_STYLES.queueCol,
                  children: filtered.map(entry =>
                    jsx(
                      AttentionQueueRow,
                      {
                        entry,
                        active: Boolean(activeEntry && activeEntry.uid === entry.uid),
                        discussStatus: queueDiscussStatus(entry),
                        onSelect: () => store.$selectedUid.set(entry.uid)
                      },
                      entry.uid
                    )
                  )
                }),
                jsx('div', {
                  'data-slot': 'attention-stage',
                  style: AI_STYLES.stageCol,
                  children: activeEntry ? jsx(AttentionCardDetail, { store, entry: activeEntry, isActive: true }) : null
                })
              ]
            }),

      // Bottom-Right Undo Toast
      jsx(AttentionUndoToast, { store })
    ]
  })
}
