// Focused-session value summary and composer calibration pill.
import { useQueryClient, useQuery, Popover, PopoverTrigger, PopoverContent } from '@hermes/plugin-sdk'
import { useState, useRef, useEffect, createElement as h } from 'react'
import { fmt, fmtSigned } from './series.js'
import { valueItemQueryKey } from './snapshots.js'
import { REQUEST_TIMEOUT_MS } from './constants.js'
import * as sdk from '@hermes/plugin-sdk'


// ── per-session value pill (composer.underside) ───────────────────────────────

const QUICK_SCORES = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]

export function cardValueBadge(c) {
  if (!c || typeof c !== 'object') return { text: '\u2013', tone: 'muted' }
  if (c.status === 'settled' || c.settled_value != null) {
    const net = typeof c.net_delta === 'number' ? c.net_delta : Number(c.settled_value || 0)
    return {
      text: net === 0 ? '0' : fmtSigned(net),
      tone: net > 0 ? 'pos' : net < 0 ? 'neg' : 'muted'
    }
  }
  if (typeof c.net_delta === 'number' && c.net_delta < 0) {
    return {
      text: c.est_value != null ? `${fmtSigned(c.net_delta)} \u00b7 est ${fmt(c.est_value)}` : fmtSigned(c.net_delta),
      tone: 'neg'
    }
  }
  if (c.est_value != null) {
    return { text: `est ${fmt(c.est_value)}`, tone: 'est' }
  }
  return { text: '\u2013', tone: 'muted' }
}

function isOverheadLinkedCard(c) {
  return Boolean(
    c?.is_overhead
    || (c?.scorer_model === 'deterministic' && (c?.settled_value ?? 0) === 0 && (c?.net_delta ?? 0) === 0 && (c?.status === 'settled' || c?.status === 'skipped'))
  )
}

export function sessionValueSummary(detail) {
  if (!detail || typeof detail !== 'object') return { text: 'val \u2013', tone: 'muted', title: 'Session value (click to set 0\u201310)' }
  const item = detail.item
  const cards = Array.isArray(detail.linked_cards) ? detail.linked_cards : []
  if (cards.length > 0 && (!item || item.status === 'delegated' || (item.settled_value === 0 && item.scorer_model === 'deterministic'))) {
    const n = cards.length
    const noun = n === 1 ? 'card' : 'cards'
    if (typeof detail.linked_net_delta === 'number' && detail.linked_net_delta !== 0) {
      const estSuffix = typeof detail.linked_est_total === 'number' && detail.linked_est_total > 0
        ? ` (+${fmt(detail.linked_est_total)} est in flight)`
        : ''
      return {
        text: `val ${fmtSigned(detail.linked_net_delta)} \u00b7 ${n} ${noun}`,
        tone: detail.linked_net_delta > 0 ? 'pos' : 'neg',
        title: `Value captured by ${n} spawned ${noun}${estSuffix} (click to inspect or edit)`
      }
    }
    if (typeof detail.linked_est_total === 'number' && detail.linked_est_total > 0) {
      return {
        text: `est ${fmt(detail.linked_est_total)} \u00b7 ${n} ${noun}`,
        tone: 'est',
        title: `Estimated value across ${n} open ${noun} (click to edit)`
      }
    }
    const pendingCards = typeof detail.linked_pending_count === 'number'
      ? detail.linked_pending_count
      : cards.filter((c) => c?.status === 'pending').length
    if (pendingCards === 0 && cards.length > 0) {
      return {
        text: `val 0 \u00b7 ${n} ${noun}`,
        tone: 'muted',
        title: `${n} spawned ${noun} scored 0 (overhead/meta; click to inspect or override)`
      }
    }
    return { text: `val \u2013 \u00b7 ${n} ${noun}`, tone: 'muted', title: `${pendingCards || n} spawned ${noun} pending scoring (click to set)` }
  }
  if (item?.status === 'settled' && item.settled_value != null) {
    const net = typeof detail.net_delta === 'number' ? detail.net_delta : item.settled_value
    const tone = net < 0 ? 'neg' : item.settled_value > 0 ? 'pos' : 'muted'
    const text = net < 0 ? `val ${fmtSigned(net)}` : `val ${fmt(item.settled_value)}/10`
    return { text, tone, title: item.rationale ? `${text} \u2014 ${item.rationale} (click to edit)` : `${text} (click to edit)` }
  }
  if (item?.status === 'estimated' && item.est_value != null) {
    const text = `est ${fmt(item.est_value)}/10`
    return { text, tone: 'est', title: item.rationale ? `${text} \u2014 ${item.rationale} (click to edit)` : `${text} (click to edit)` }
  }
  return { text: 'val \u2013', tone: 'muted', title: 'Not scored yet (auto-scored within ~1 min, or click to set 0\u201310)' }
}

const _nullAtom = { get: () => null, subscribe: () => () => {} }

function useFocusedSessionId(explicit) {
  const st = sdk.host?.state
  const useV = typeof sdk.useValue === 'function' ? sdk.useValue : (a) => a?.get?.() ?? null
  const stored = useV(st?.focusedStoredSessionId || _nullAtom)
  const focused = useV(st?.focusedSessionId || _nullAtom)
  const active = useV(st?.activeSessionId || _nullAtom)
  if (explicit !== undefined) return explicit || null
  return stored || focused || active || null
}

export function SessionValuePill({ ctx, sessionId }) {
  const sid = useFocusedSessionId(sessionId)
  const client = useQueryClient()
  const [open, setOpen] = useState(false)
  const [targetId, setTargetId] = useState(null)
  const [showMeta, setShowMeta] = useState(false)
  const [scoreDraft, setScoreDraft] = useState('')
  const [reasonDraft, setReasonDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const pendingPolls = useRef(0)

  useEffect(() => {
    setOpen(false)
    setTargetId(null)
    setShowMeta(false)
    setError(null)
    pendingPolls.current = 0
  }, [sid])

  const query = useQuery({
    queryKey: valueItemQueryKey(sid || '_none'),
    queryFn: async () => {
      const body = await ctx.rest(`/v1/value/item?id=${encodeURIComponent(sid)}`, { timeoutMs: REQUEST_TIMEOUT_MS })
      if (!body || typeof body.item_id !== 'string') throw Error('Invalid value item response')
      const stillPending = (
        !body.found
        || body.item?.status === 'pending'
        || (body.linked_pending_count > 0)
      )
      if (stillPending) pendingPolls.current += 1
      else pendingPolls.current = 0
      return body
    },
    enabled: !!sid,
    refetchInterval: (q) => {
      const d = q?.state?.data
      if (!d || pendingPolls.current >= 4) return false
      const stillPending = (
        !d.found
        || d.item?.status === 'pending'
        || (d.linked_pending_count > 0)
      )
      if (!stillPending) return false
      return 3500
    },
    refetchOnWindowFocus: false,
    retry: false,
    staleTime: 15000
  })

  if (!sid) return null
  if (query.isError && !query.data) return null // older backend without /v1/value/item

  const detail = query.data || null
  const summary = sessionValueSummary(detail)
  const cards = Array.isArray(detail?.linked_cards) ? detail.linked_cards : []
  const sessionItemId = detail?.item_id || `session:${sid}`
  const activeTargetId = targetId || sessionItemId
  const activeCard = cards.find((c) => c.item_id === activeTargetId) || null
  const activeItem = activeCard || detail?.item || null
  const isDelegatedSessionTarget = !activeCard && (
    detail?.item?.status === 'delegated'
    || (cards.length > 0 && detail?.item?.settled_value === 0 && detail?.item?.scorer_model === 'deterministic')
  )

  const draftForObject = (tObj, isDelegatedRoot) => {
    if (!tObj || isDelegatedRoot) return ''
    const cur = tObj.settled_value ?? tObj.est_value
    return cur != null ? String(cur) : ''
  }

  const openEditor = (nextOpen) => {
    setOpen(nextOpen)
    setError(null)
    if (nextOpen) {
      const productOnly = cards.filter((c) => !isOverheadLinkedCard(c))
      const initTarget = (detail?.item?.status === 'delegated' && cards.length === 1)
        ? cards[0].item_id
        : (detail?.item?.status === 'delegated' && productOnly.length === 1 && cards.length <= 4)
          ? productOnly[0].item_id
          : sessionItemId
      setTargetId(initTarget)
      const pickedCard = cards.find((c) => c.item_id === initTarget) || null
      const tObj = pickedCard || detail?.item || null
      setScoreDraft(draftForObject(tObj, !pickedCard && detail?.item?.status === 'delegated'))
      setReasonDraft('')
    }
  }

  const pickTarget = (id) => {
    setTargetId(id)
    setError(null)
    const pickedCard = cards.find((c) => c.item_id === id) || null
    const tObj = pickedCard || detail?.item || null
    setScoreDraft(draftForObject(tObj, !pickedCard && detail?.item?.status === 'delegated'))
    setReasonDraft('')
  }

  const saveScore = async (rawScore) => {
    const num = Number(rawScore)
    if (!Number.isFinite(num) || num < 0 || num > 10) {
      setError('Score must be between 0 and 10')
      return
    }
    setBusy(true)
    setError(null)
    try {
      await ctx.rest('/v1/value/override', {
        method: 'POST',
        body: {
          item_id: activeTargetId,
          score: num,
          reason: reasonDraft.trim(),
          title: activeItem?.title || undefined
        },
        timeoutMs: REQUEST_TIMEOUT_MS
      })
      client.invalidateQueries({ queryKey: valueItemQueryKey(sid) })
      client.invalidateQueries({ queryKey: ['throughput', 'value'] })
      client.invalidateQueries({ queryKey: ['throughput', 'series'] })
      setOpen(false)
    } catch (e) {
      setError(String(e?.message || e).slice(0, 200))
    } finally {
      setBusy(false)
    }
  }

  const onSubmit = (e) => {
    e.preventDefault()
    void saveScore(scoreDraft)
  }

  const productCards = cards.filter((c) => !isOverheadLinkedCard(c))
  const overheadCards = cards.length > productCards.length ? cards.filter((c) => isOverheadLinkedCard(c)) : []
  const collapseMeta = cards.length > 6 && productCards.length > 0 && overheadCards.length > 0
  const visibleCards = collapseMeta && !showMeta
    ? cards.filter((c) => !isOverheadLinkedCard(c) || c.item_id === activeTargetId)
    : cards
  const useListTargets = cards.length > 3
  const whyText = isDelegatedSessionTarget
    ? `Rolled up from ${cards.length} spawned ${cards.length === 1 ? 'card' : 'cards'} (${fmtSigned(detail?.linked_net_delta ?? 0)} net`
      + (detail?.linked_est_total > 0 ? `, est ${fmt(detail.linked_est_total)} open` : '')
      + (detail?.linked_pending_count > 0 ? `, ${detail.linked_pending_count} pending` : '')
      + '). Select a card below to calibrate it, or override the whole session.'
    : (activeItem?.rationale || '')

  return h('div', { className: 'hermes-tp-svwrap', 'data-slot': 'session-value' },
    h(Popover, { open, onOpenChange: openEditor },
      h(PopoverTrigger, { asChild: true },
        h('button', {
          type: 'button',
          className: `hermes-tp-svpill is-${summary.tone}`,
          'data-session-value-pill': summary.tone,
          title: summary.title,
          'aria-label': `Session value: ${summary.text}`
        }, summary.text)),
      h(PopoverContent, {
        side: 'top', align: 'start', sticky: 'always', collisionPadding: 12,
        className: 'hermes-tp-svpop', 'data-slot': 'session-value-popover',
        'data-selectable-text': 'true',
        onFocusOutside: (e) => e.preventDefault(),
        style: { width: 'min(380px, calc(100vw - 24px))', maxHeight: 'min(440px, calc(100vh - 96px))', overflowY: 'auto', userSelect: 'text', WebkitUserSelect: 'text' }
      },
        h('div', { className: 'hermes-tp-svhead' },
          h('strong', null, activeCard ? activeCard.title : 'Session value'),
          activeItem?.scorer_model ? h('span', { className: 'hermes-tp-svtag' }, activeItem.scorer_model === 'human' ? 'manual' : activeItem.status) : null),
        whyText ? h('div', { className: 'hermes-tp-svwhy' }, whyText) : null,
        cards.length > 0 ? h('div', {
          className: `hermes-tp-svtargets${useListTargets ? ' is-list' : ''}`,
          role: 'group',
          'aria-label': 'Value target',
          'data-card-targets': String(visibleCards.length)
        },
          h('div', { className: 'hermes-tp-svtarget-bar' },
            h('button', {
              type: 'button',
              className: activeTargetId === sessionItemId ? 'is-on' : '',
              onClick: () => pickTarget(sessionItemId)
            }, `Session (${fmtSigned(detail?.linked_net_delta ?? 0)})`),
            collapseMeta ? h('button', {
              type: 'button',
              className: `hermes-tp-svmeta-toggle${showMeta ? ' is-on' : ''}`,
              'data-toggle-meta-cards': '',
              onClick: () => setShowMeta((v) => !v)
            }, showMeta ? `Hide ${overheadCards.length} meta` : `+${overheadCards.length} meta (0)`) : null),
          visibleCards.map((c) => {
            const badge = cardValueBadge(c)
            return h('button', {
              key: c.item_id, type: 'button',
              className: `hermes-tp-svcard${activeTargetId === c.item_id ? ' is-on' : ''}`,
              'data-card-target': c.item_id,
              title: `${c.task_id}: ${c.title || c.task_id}${c.rationale ? ` — ${c.rationale}` : ''}`,
              onClick: () => pickTarget(c.item_id)
            },
              useListTargets
                ? [
                    h('span', { key: 'id', className: 'hermes-tp-svcid' }, c.task_id.slice(0, 8)),
                    h('span', { key: 't', className: 'hermes-tp-svctitle' }, c.title || c.task_id),
                    h('span', { key: 'b', className: `hermes-tp-svcbadge is-${badge.tone}` }, badge.text)
                  ]
                : `${c.task_id.slice(0, 8)} (${badge.text})`)
          })) : null,
        h('div', { className: 'hermes-tp-svquick', role: 'group', 'aria-label': 'Quick score 0 to 10' },
          QUICK_SCORES.map((n) => h('button', {
            key: n, type: 'button', disabled: busy,
            className: Number(scoreDraft) === n && scoreDraft !== '' ? 'is-on' : '',
            onClick: () => setScoreDraft(String(n))
          }, String(n)))),
        h('form', { className: 'hermes-tp-vover-row', onSubmit },
          h('input', {
            type: 'number', min: 0, max: 10, step: 0.5, value: scoreDraft, disabled: busy,
            placeholder: '0–10', 'aria-label': 'Session score (0 to 10)', className: 'hermes-tp-vscore',
            onChange: (e) => setScoreDraft(e.target.value)
          }),
          h('input', {
            type: 'text', value: reasonDraft, disabled: busy,
            placeholder: 'Why? (calibrates auto-scorer)', 'aria-label': 'Score reason', className: 'hermes-tp-vreason',
            onChange: (e) => setReasonDraft(e.target.value)
          }),
          h('button', { type: 'submit', className: 'hermes-tp-btn', disabled: busy || scoreDraft === '' }, busy ? 'Saving\u2026' : 'Save')),
        error ? h('div', { className: 'hermes-tp-note hermes-tp-warn', role: 'alert' }, error) : null,
        !activeCard && Array.isArray(detail?.events) && detail.events.length > 0 ? h('div', { className: 'hermes-tp-svevs' },
          detail.events.slice(0, 4).map((ev) => h('div', { key: ev.id, className: 'hermes-tp-svev' },
            h('span', { className: ev.delta >= 0 ? 'is-pos' : 'is-neg' }, fmtSigned(ev.delta)),
            h('span', null, ev.rationale || ev.kind)))) : null)))
}