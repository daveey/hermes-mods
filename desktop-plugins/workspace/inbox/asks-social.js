// Focused Inbox social implementation.
import { shortHandle, SC, initial } from "./asks-styles.js"
import { jsxs, jsx } from "react/jsx-runtime"
import { C, parseThread, foldTurns, socialOptions, selectedOption, parseSources, kindLabel, ago, counterText, hasSelectionWithin, onScopedSelectAllKeyDown, str, routedGateway, gatewayIds } from "./aurora-client.js"
import { useState, useEffect } from "react"

export function Turn({ turn, draft, count }) {
  const me = turn.self || draft
  const who = draft ? 'You · draft, not posted' : me ? 'You' : shortHandle(turn.author)
  return jsxs('div', {
    'data-slot': draft ? 'social-draft' : 'social-turn',
    'data-target': turn.target ? 'true' : undefined,
    style: SC.row(me),
    children: [
      me ? null : jsx('span', { style: SC.av(false), 'aria-hidden': true, children: initial(turn.author) }),
      jsxs('div', {
        style: SC.bubble(me, turn.target, draft),
        children: [
          jsxs('div', {
            style: SC.bh,
            children: [
              jsx('span', { children: who }),
              turn.target ? jsx('span', { style: { color: C.target }, children: 'replying to this' }) : null,
              turn.url ? jsx('a', { href: turn.url, target: '_blank', rel: 'noopener noreferrer', style: SC.link, title: 'Open post', children: '↗' }) : null,
              count ? jsx('span', { 'data-slot': 'social-count', style: { ...SC.link, fontVariantNumeric: 'tabular-nums' }, children: count }) : null
            ]
          }),
          jsx('div', { 'data-slot': 'social-text', children: turn.text })
        ]
      })
    ]
  })
}

export function SocialCardView({ item, selected, onSelect, maxChars }) {
  const [unfold, setUnfold] = useState(false)
  const turns = parseThread(item) || []
  const f = item.fields || {}
  const { folded, shown } = foldTurns(turns)
  const opts = socialOptions(item)
  const sel = selectedOption(item, selected)
  const specs = item.field_specs || {}
  const maxFor = n => maxChars || (specs[`option_${n}`] && specs[`option_${n}`].max) || (specs.text && specs.text.max) || 0
  const sources = parseSources(f.sources)
  const target = turns.find(t => t.target) || turns[turns.length - 1]
  const children = [
    jsxs('div', {
      style: SC.head,
      children: [
        jsx('span', { style: SC.kind, children: kindLabel(item) }),
        target && !target.self ? jsx('span', { children: `· ${shortHandle(target.author)}` }) : null,
        jsx('span', { style: { marginLeft: 'auto' }, children: ago(item.created_at) })
      ]
    }),
    f.summary ? jsxs('p', { 'data-slot': 'social-summary', style: SC.summary, children: [jsx('span', { style: SC.label, children: 'Thread' }), f.summary] }) : null,
    jsxs('div', {
      style: SC.chat,
      children: [
        folded.length
          ? jsx('button', { type: 'button', 'data-slot': 'social-fold', style: SC.fold, onClick: () => setUnfold(!unfold), children: unfold ? 'Hide earlier posts' : `Show ${folded.length} earlier post${folded.length === 1 ? '' : 's'}` })
          : null,
        ...(unfold ? folded : []).map((t, i) => jsx(Turn, { turn: t }, `f${i}`)),
        ...shown.map((t, i) => jsx(Turn, { turn: t }, `s${i}`)),
        sel ? jsx(Turn, { turn: { self: true, text: sel.text }, draft: true, count: opts.length === 1 ? counterText(sel.text, maxFor(sel.n)) : '' }, 'draft') : null
      ]
    }),
    opts.length > 1
      ? jsxs('div', {
          'data-slot': 'social-options',
          children: [
            jsx('div', { style: SC.sec, children: 'Pick a reply' }),
            ...opts.map(o => {
              const on = sel && sel.n === o.n
              return jsxs('button', {
                type: 'button',
                'data-slot': 'social-option',
                'data-option': String(o.n),
                'aria-pressed': on ? 'true' : 'false',
                style: SC.opt(on),
                onClick: e => {
                  if (hasSelectionWithin(e)) return
                  onSelect && onSelect(o.n)
                },
                children: [
                  jsx('span', { style: SC.num(on), children: String(o.n) }),
                  jsxs('span', { style: { flex: 1 }, children: [o.angle ? jsx('span', { style: SC.angle(on), children: o.angle }) : null, jsx('span', { children: o.text })] }),
                  jsx('span', { style: SC.count, children: counterText(o.text, maxFor(o.n)) })
                ]
              }, o.n)
            })
          ]
        })
      : null,
    f.grounding || sources.length
      ? jsxs('details', {
          'data-slot': 'social-why',
          style: SC.why,
          children: [
            jsx('summary', { style: { cursor: 'pointer', color: 'var(--foreground)' }, children: 'Why this reply' }),
            f.grounding ? jsx('p', { style: { margin: '6px 0 0', whiteSpace: 'pre-wrap' }, children: f.grounding }) : null,
            sources.length
              ? jsx('p', {
                  style: { margin: '6px 0 0' },
                  children: sources.map((x, i) =>
                    x.url
                      ? jsx('a', { href: x.url, target: '_blank', rel: 'noopener noreferrer', style: { color: C.accent, marginRight: 12 }, children: x.label }, i)
                      : jsx('span', { style: { marginRight: 12 }, children: x.label }, i)
                  )
                })
              : null
          ]
        })
      : null
  ]
  return jsx('div', {
    'data-slot': 'social-card',
    'data-selectable-text': 'true',
    tabIndex: -1,
    onKeyDown: onScopedSelectAllKeyDown,
    style: { ...SC.card, outline: 'none' },
    children
  })
}

export function LegacySocialCard({ ctx, attrs, sessionId }) {
  const sid = str(sessionId || attrs?.session).trim()
  const [item, setItem] = useState(null)
  useEffect(() => {
    if (!sid) return
    let cancelled = false
    ;(async () => {
      const routed = routedGateway()
      for (const gw of gatewayIds()) {
        try {
          const r = await ctx.rest(`/items/${encodeURIComponent(sid)}`, gw === routed ? { timeoutMs: 8000 } : { connectionId: gw, timeoutMs: 8000 })
          if (r && r.session_id) {
            if (!cancelled) setItem(r)
            return
          }
        } catch {}
      }
      if (!cancelled) setItem({ missing: true })
    })()
    return () => { cancelled = true }
  }, [sid])
  if (!item || item.missing || !parseThread(item)) {
    return jsx('div', {
      'data-slot': 'social-card-missing',
      style: { fontSize: '0.75rem', color: C.muted },
      children: item?.missing ? 'Card details unavailable.' : sid ? 'Loading card…' : 'Card details unavailable.'
    })
  }
  return jsx(SocialCardView, { item, selected: {} })
}
