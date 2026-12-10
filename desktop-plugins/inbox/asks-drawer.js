// Focused Inbox drawer implementation.
import { useValue } from "@hermes/plugin-sdk"
import { FALLBACK_BOOL_ATOM, EMPTY_LOOPS_ATOM, categoryCounts, recommendedInboxAction, isInteractiveTarget, C, BTN, ago } from "./aurora-client.js"
import { jsxs, jsx } from "react/jsx-runtime"
import { DRAWER_CAT_LABELS, CAT_ACCENT } from "./asks-styles.js"

export function HorizontalMailDrawer({ store }) {
  const attention = useValue(store.$attention)
  const selectedUid = useValue(store.$selectedUid)
  const category = useValue(store.$category)
  const selected = useValue(store.$selected)
  const collapsed = Boolean(useValue(store.$drawerCollapsed || FALLBACK_BOOL_ATOM))
  useValue(store.$loopsData || EMPTY_LOOPS_ATOM)

  const counts = categoryCounts(attention)
  const filtered = category === 'all' ? attention : attention.filter(e => e.category === category)
  const activeEntry = filtered.find(e => e.uid === selectedUid) || filtered[0] || null

  const quickAct = (e, entry) => {
    e?.stopPropagation?.()
    if (!entry) return
    if (entry.resolvedByAgent) {
      store.dismissResolvedEntry?.(entry)
      return
    }
    if (entry.kind === 'ask') {
      if (entry.category === 'handson') void store.startVerifyAsk?.(entry)
      else if (Array.isArray(entry.choices) && entry.choices.length > 0 && entry.recommended) void store.decideAsk?.(entry, entry.recommended)
      else store.selectFromDrawer?.(entry.uid)
      return
    }
    if (entry.raw) {
      const primary = recommendedInboxAction(entry, selected)
      if (primary) {
        store.runAttentionAction?.(entry, primary)
        return
      }
    }
    store.selectFromDrawer?.(entry.uid)
  }

  const onDrawerKeyDown = e => {
    if (!e || e.defaultPrevented) return
    if (e.metaKey || e.ctrlKey || e.altKey || isInteractiveTarget(e.target)) return
    if (!filtered.length) return
    const idx = activeEntry ? filtered.findIndex(x => x.uid === activeEntry.uid) : 0
    if (e.key === 'j' || e.key === 'ArrowDown') {
      e.preventDefault()
      const next = filtered[Math.min(filtered.length - 1, idx + 1)]
      if (next) store.$selectedUid.set(next.uid)
    } else if (e.key === 'k' || e.key === 'ArrowUp') {
      e.preventDefault()
      const prev = filtered[Math.max(0, idx - 1)]
      if (prev) store.$selectedUid.set(prev.uid)
    } else if (e.key === 'Enter' && activeEntry) {
      e.preventDefault()
      store.selectFromDrawer?.(activeEntry.uid)
    }
  }

  if (collapsed) {
    return jsxs('div', {
      'data-slot': 'horizontal-mail-drawer',
      'data-collapsed': 'true',
      style: {
        display: 'flex',
        alignItems: 'center',
        gap: 8,
        height: 30,
        padding: '0 12px',
        borderBottom: `1px solid ${C.border}`,
        background: 'var(--background, transparent)',
        fontSize: '0.75rem'
      },
      children: [
        jsxs('button', {
          type: 'button',
          'data-action': 'drawer-expand',
          onClick: () => store.setDrawerCollapsed?.(false),
          style: {
            display: 'inline-flex',
            alignItems: 'center',
            gap: 6,
            border: 0,
            background: 'transparent',
            color: 'var(--foreground)',
            fontWeight: 600,
            fontSize: '0.75rem',
            cursor: 'pointer',
            padding: 0
          },
          children: [
            jsx('span', { children: '▸ Needs You' }),
            jsx('span', {
              'data-slot': 'drawer-count-badge',
              style: {
                padding: '0 6px',
                borderRadius: 999,
                background: counts.all > 0 ? C.accent : 'color-mix(in srgb, var(--foreground) 10%, transparent)',
                color: counts.all > 0 ? 'var(--accent-foreground, white)' : C.muted,
                fontSize: '0.65rem',
                fontWeight: 700,
                fontVariantNumeric: 'tabular-nums'
              },
              children: String(counts.all || 0)
            })
          ]
        }),
        jsx('span', { style: { color: C.muted, fontSize: '0.7rem' }, children: counts.all ? 'Click to expand mail queue' : 'All clear' })
      ]
    })
  }

  const drawerCategories = ['all', 'decisions', 'proposals', 'handson', 'tweets'].filter(
    catId => catId === 'all' || (counts[catId] ?? 0) > 0 || category === catId
  )

  return jsxs('div', {
    'data-slot': 'horizontal-mail-drawer',
    'data-collapsed': 'false',
    tabIndex: -1,
    onKeyDown: onDrawerKeyDown,
    style: {
      display: 'flex',
      flexDirection: 'column',
      height: '100%',
      minHeight: 0,
      background: 'var(--background, transparent)',
      borderBottom: `1px solid ${C.border}`,
      overflow: 'hidden'
    },
    children: [
      // Drawer Header + Inline Category Filter Pills + Hide Control
      jsxs('div', {
        'data-slot': 'horizontal-mail-header',
        style: {
          display: 'flex',
          alignItems: 'center',
          gap: 6,
          padding: '5px 10px',
          borderBottom: `1px solid ${C.border}`,
          flexShrink: 0,
          overflowX: 'auto'
        },
        children: [
          jsx('button', {
            type: 'button',
            'data-action': 'drawer-collapse-title',
            onClick: () => store.setDrawerCollapsed?.(true),
            style: {
              display: 'inline-flex',
              alignItems: 'center',
              gap: 4,
              border: 0,
              background: 'transparent',
              color: 'var(--foreground)',
              fontWeight: 650,
              fontSize: '0.75rem',
              cursor: 'pointer',
              padding: 0,
              whiteSpace: 'nowrap',
              flexShrink: 0
            },
            children: '▾ Needs You'
          }),
          jsx('span', {
            'data-slot': 'drawer-count-badge',
            style: {
              padding: '0 6px',
              borderRadius: 999,
              background: counts.all > 0 ? C.accent : 'color-mix(in srgb, var(--foreground) 10%, transparent)',
              color: counts.all > 0 ? 'var(--accent-foreground, white)' : C.muted,
              fontSize: '0.65rem',
              fontWeight: 700,
              fontVariantNumeric: 'tabular-nums'
            },
            children: String(counts.all || 0)
          }),
          jsx('div', {
            'data-slot': 'drawer-filter-pills',
            style: { display: 'inline-flex', alignItems: 'center', gap: 4 },
            children: drawerCategories.map(catId => {
              const c = counts[catId] ?? 0
              const active = category === catId
              return jsxs('button', {
                type: 'button',
                'data-drawer-category': catId,
                'aria-pressed': active ? 'true' : 'false',
                onClick: () => store.setCategory?.(catId),
                style: {
                  display: 'inline-flex',
                  alignItems: 'center',
                  gap: 4,
                  height: 20,
                  padding: '0 7px',
                  borderRadius: 999,
                  border: `1px solid ${active ? C.accent : C.border}`,
                  background: active ? 'color-mix(in srgb, var(--accent) 14%, transparent)' : 'transparent',
                  color: active ? 'var(--foreground)' : C.muted,
                  fontSize: '0.6875rem',
                  fontWeight: active ? 650 : 500,
                  cursor: 'pointer',
                  whiteSpace: 'nowrap'
                },
                children: [
                  jsx('span', { children: DRAWER_CAT_LABELS[catId] || catId }),
                  c > 0 ? jsx('span', { style: { opacity: 0.78, fontVariantNumeric: 'tabular-nums' }, children: String(c) }) : null
                ]
              }, catId)
            })
          }),
          jsx('div', {
            style: { marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 4, flexShrink: 0 },
            children: jsx('button', {
              type: 'button',
              className: BTN,
              'data-action': 'drawer-collapse',
              title: 'Hide drawer',
              style: { height: 20, padding: '0 6px', fontSize: '0.65rem', color: C.muted },
              onClick: () => store.setDrawerCollapsed?.(true),
              children: 'Hide'
            })
          })
        ]
      }),

      // Horizontal Mail Rows
      !filtered.length
        ? jsxs('div', {
            'data-slot': 'horizontal-mail-empty',
            style: {
              flex: 1,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              gap: 10,
              padding: 12,
              fontSize: '0.78rem',
              color: C.muted
            },
            children: [
              jsx('span', { children: 'All clear — nothing waiting on you right now.' }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'drawer-open-loops',
                style: { height: 22, padding: '0 8px', fontSize: '0.7rem' },
                onClick: () => store.openLoopsPortfolio?.(),
                children: 'View Loops ↻'
              })
            ]
          })
        : jsx('div', {
            'data-slot': 'horizontal-mail-list',
            role: 'listbox',
            'aria-label': 'Needs You mail list',
            style: { flex: 1, minHeight: 0, overflowY: 'auto' },
            children: filtered.map(entry => {
              const active = Boolean(activeEntry && activeEntry.uid === entry.uid)
              const color = CAT_ACCENT[entry.category] || C.accent
              const loopMatch = store.matchLoopForEntry?.(entry)
              const fanoutTag = loopMatch?.fanout ? `Unblocks ${loopMatch.fanout}` : entry.impact
              const unread = Boolean(entry.unread || entry.kind === 'ask')
              return jsxs('div', {
                role: 'option',
                'data-slot': 'horizontal-mail-row',
                'data-uid': entry.uid,
                'aria-selected': active ? 'true' : 'false',
                onClick: () => store.selectFromDrawer?.(entry.uid),
                style: {
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                  padding: '6px 12px',
                  borderBottom: `1px solid color-mix(in srgb, ${C.border} 65%, transparent)`,
                  borderLeft: `3px solid ${active ? color : 'transparent'}`,
                  cursor: 'pointer',
                  fontSize: '0.78125rem'
                },
                children: [
                  jsx('span', {
                    'data-slot': 'mail-unread-dot',
                    style: {
                      width: 7,
                      height: 7,
                      borderRadius: '50%',
                      flexShrink: 0,
                      background: entry.resolvedByAgent ? '#22c55e' : unread ? color : 'transparent',
                      border: unread ? 'none' : `1px solid ${C.border}`
                    }
                  }),
                  jsx('span', {
                    'data-slot': 'mail-origin',
                    style: {
                      flexShrink: 0,
                      maxWidth: 185,
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap',
                      fontSize: '0.6875rem',
                      color: C.muted
                    },
                    children: `${entry.origin || 'Hermes'} · ${entry.archetypeLabel}`
                  }),
                  jsx('span', {
                    'data-slot': 'mail-title',
                    style: {
                      flex: 1,
                      minWidth: 0,
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap',
                      fontWeight: unread ? 600 : 450,
                      color: 'var(--foreground)'
                    },
                    children: entry.title
                  }),
                  fanoutTag
                    ? jsx('span', {
                        'data-slot': 'mail-impact',
                        style: {
                          flexShrink: 0,
                          padding: '1px 6px',
                          borderRadius: 999,
                          border: `1px solid ${loopMatch?.fanout ? 'color-mix(in srgb, #f59e0b 45%, transparent)' : C.border}`,
                          color: loopMatch?.fanout ? '#f59e0b' : C.muted,
                          fontSize: '0.65rem',
                          whiteSpace: 'nowrap'
                        },
                        children: fanoutTag
                      })
                    : null,
                  jsx('span', {
                    'data-slot': 'mail-age',
                    style: { flexShrink: 0, fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums', minWidth: 28, textAlign: 'right' },
                    children: ago(entry.updated_at || entry.created_at)
                  }),
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'mail-quick-action',
                    title: 'Quick action (⏎)',
                    style: { flexShrink: 0, height: 20, padding: '0 6px', fontSize: '0.6875rem' },
                    onClick: e => quickAct(e, entry),
                    children: '⏎'
                  })
                ]
              }, entry.uid)
            })
          })
    ]
  })
}
