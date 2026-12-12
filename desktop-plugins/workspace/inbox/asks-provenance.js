// Focused Inbox provenance implementation.
import { VET_TONE_COLOR } from "./asks-styles.js"
import { useValue } from "@hermes/plugin-sdk"
import { extractCardVettingInfo, C, BTN, FALLBACK_BOOL_ATOM, str } from "./aurora-client.js"
import { useEffect } from "react"
import { jsxs, jsx } from "react/jsx-runtime"

export function vetBadgeStyle(tone) {
  const color = VET_TONE_COLOR[tone] || VET_TONE_COLOR.muted
  return {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 4,
    padding: '1px 7px',
    borderRadius: 999,
    border: `1px solid color-mix(in srgb, ${color} 45%, transparent)`,
    background: `color-mix(in srgb, ${color} 10%, transparent)`,
    color,
    fontSize: '0.6875rem',
    fontWeight: 600,
    lineHeight: 1.3,
    whiteSpace: 'nowrap'
  }
}

export function CardVettingBadge({ store, entry }) {
  const cacheMap = useValue(store.$cardVettingCache)
  const expandedMap = useValue(store.$cardVettingExpanded)
  const cardId = entry?.card_id || null
  const cached = cardId ? cacheMap[cardId] : null
  const inlineInfo = extractCardVettingInfo(entry, null)

  useEffect(() => {
    if (!cardId || cached || (inlineInfo && inlineInfo.whyNotDecided)) return
    void store.fetchCardVetting(cardId)
  }, [cardId])

  const info = extractCardVettingInfo(entry, cached?.runs)
  if (!info) return null

  const expanded = Boolean(expandedMap[entry.uid])
  const passLabel = info.passes >= 1 ? `Auto-vetted ${info.passes}×` : 'Auto-vetted'
  const passTone = info.passes >= 2 ? 'amber' : 'blue'

  return jsxs('div', {
    'data-slot': 'card-vetting-badge',
    'data-card-id': cardId || undefined,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 6,
      padding: expanded ? '8px 10px' : 0,
      borderRadius: 8,
      border: expanded ? `1px solid ${C.border}` : 0,
      background: expanded ? 'color-mix(in srgb, var(--foreground) 3%, transparent)' : 'transparent',
      fontSize: '0.75rem'
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
        children: [
          jsx('span', {
            'data-slot': 'card-vetting-passes',
            style: vetBadgeStyle(passTone),
            children: passLabel
          }),
          info.escalationCategory
            ? jsx('span', {
                'data-slot': 'card-vetting-category',
                style: vetBadgeStyle('amber'),
                children: info.escalationCategory.replace(/_/g, ' ')
              })
            : null,
          info.vettedBy
            ? jsx('span', {
                style: { fontSize: '0.6875rem', color: C.muted },
                children: `by ${info.vettedBy}`
              })
            : null,
          info.whyNotDecided
            ? jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'toggle-card-vetting-rationale',
                'aria-expanded': expanded ? 'true' : 'false',
                style: { marginLeft: 'auto', fontSize: '0.6875rem', padding: '1px 7px' },
                onClick: () => store.toggleCardVettingExpanded(entry.uid),
                children: expanded ? 'Hide Vetter rationale' : 'Vetter rationale ▾'
              })
            : null
        ]
      }),
      expanded && info.whyNotDecided
        ? jsx('div', {
            'data-slot': 'card-vetting-rationale',
            style: {
              paddingTop: 4,
              borderTop: `1px dashed ${C.border}`,
              color: C.muted,
              whiteSpace: 'pre-wrap',
              lineHeight: 1.4
            },
            children: info.whyNotDecided
          })
        : null
    ]
  })
}

export function AttentionLoopProvenance({ store, entry }) {
  useValue(store.$loopsData || FALLBACK_BOOL_ATOM)
  useValue(store.$loopViewByLane || FALLBACK_BOOL_ATOM)
  const match = store.matchLoopForEntry?.(entry)
  if (!match || !match.lane) return null

  const specSections = Array.isArray(match.specSections)
    ? match.specSections
    : (match.specSections && typeof match.specSections === 'object'
        ? Object.entries(match.specSections).map(([k, v]) => ({ heading: k, text: str(v) }))
        : [])

  return jsxs('div', {
    'data-slot': 'attention-loop-provenance',
    'data-lane': match.lane,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 6,
      padding: '8px 10px',
      borderRadius: 9,
      border: `1px solid color-mix(in srgb, var(--accent) 32%, ${C.border})`,
      background: 'color-mix(in srgb, var(--accent) 6%, transparent)',
      fontSize: '0.75rem'
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
        children: [
          jsx('span', {
            'data-slot': 'provenance-lane-pill',
            style: {
              display: 'inline-flex',
              alignItems: 'center',
              gap: 4,
              padding: '1px 7px',
              borderRadius: 999,
              border: `1px solid color-mix(in srgb, var(--accent) 45%, transparent)`,
              color: C.accent,
              fontWeight: 650,
              fontSize: '0.6875rem'
            },
            children: `↻ ${match.lane} loop`
          }),
          match.tier
            ? jsx('span', {
                'data-slot': 'provenance-tier',
                style: { padding: '1px 6px', borderRadius: 999, border: `1px solid ${C.border}`, color: C.muted, fontSize: '0.6875rem' },
                children: `Waterfall ${str(match.tier)}`
              })
            : null,
          match.fanout != null && Number(match.fanout) > 0
            ? jsx('span', {
                'data-slot': 'provenance-fanout',
                style: {
                  padding: '1px 7px',
                  borderRadius: 999,
                  border: '1px solid color-mix(in srgb, #f59e0b 45%, transparent)',
                  background: 'color-mix(in srgb, #f59e0b 12%, transparent)',
                  color: '#f59e0b',
                  fontWeight: 650,
                  fontSize: '0.6875rem'
                },
                children: `Fan-Out Gate · unblocks ${match.fanout}`
              })
            : null,
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'inspect-in-loop',
            style: { marginLeft: 'auto', height: 22, padding: '0 8px', fontSize: '0.6875rem' },
            onClick: () => store.openLoopDetail?.(match.lane, match.cardMatch ? 'dag' : 'progress', { dagKey: match.cardMatch?.key || entry.card_id || null }),
            children: 'Inspect in Loop / DAG ↻'
          })
        ]
      }),
      specSections.length > 0
        ? jsxs('div', {
            'data-slot': 'provenance-spec-guide',
            style: {
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))',
              gap: 6,
              paddingTop: 6,
              borderTop: `1px dashed ${C.border}`
            },
            children: specSections.slice(0, 5).map((sec, idx) =>
              jsxs('div', {
                style: { display: 'flex', flexDirection: 'column', gap: 2, minWidth: 0 },
                children: [
                  jsx('span', { style: { fontSize: '0.65rem', fontWeight: 700, textTransform: 'uppercase', color: C.muted }, children: str(sec.heading || sec.title || `Section ${idx + 1}`) }),
                  jsx('span', { style: { fontSize: '0.72rem', color: 'var(--foreground)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: str(sec.text || sec.summary || '') })
                ]
              }, idx)
            )
          })
        : null
    ]
  })
}
