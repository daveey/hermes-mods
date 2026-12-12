import { host } from '@hermes/plugin-sdk'
import { VALID_CHOICE_ACTIONS } from './client-card-actions.js'
import {
  askDedupeKey,
  restOpts,
  routedGateway,
  uuid
} from './client-feeds.js'
import { str } from './client-shared.js'
import { reconcileCanonicalInbox } from './client-canonical-store.js'

const VERIFY_POLL_MS = 2_500
const VERIFY_MAX_TICKS = 24

export function createAskDecisions({
  $verifying,
  $asks,
  $nuanceDraft,
  $laneDeckOpen,
  $selectedLoopLane,
  $busy,
  advanceSelectionFrom,
  getReadGeneration,
  pendingAskDismissals,
  refresh,
  fetchLoopView,
  ctx,
  openDiscuss,
  $asksHealthy,
  openWorkingSession
}) {
  const verifyTimers = new Map()

  const stopVerifyAsk = uid => {
    const t = verifyTimers.get(uid)
    if (t) {
      clearInterval(t)
      verifyTimers.delete(uid)
    }
    const cur = $verifying.get()
    if (cur[uid]) {
      const next = { ...cur }
      delete next[uid]
      $verifying.set(next)
    }
  }

  /** Optimistically remove an ask while executing an action; roll back and notify if it fails or stays red. */
  const runOptimisticAskAction = async (entry, fn, errorTitle) => {
    const profileQ = entry.profile && entry.profile !== 'default' ? `?profile=${encodeURIComponent(entry.profile)}` : ''
    const dedupe = askDedupeKey(entry.raw || entry)
    const entryGw = entry.gateway || entry.raw?.gateway || null
    stopVerifyAsk(entry.uid)
    advanceSelectionFrom(entry.uid)
    const prevAsks = $asks.get()
    pendingAskDismissals.set(dedupe, { minPass: Infinity, gateway: entryGw })
    $asks.set(prevAsks.filter(a => askDedupeKey(a) !== dedupe && a !== entry.raw))
    if ($nuanceDraft.get()?.uid === entry.uid) $nuanceDraft.set(null)
    $busy.set(entry.uid)
    let models = false
    try {
      const ok = await fn({ profileQ, prevAsks })
      models = !!ok
      if (ok) {
        pendingAskDismissals.set(dedupe, { minPass: getReadGeneration() + 1, gateway: entryGw })
        const selLane = str($selectedLoopLane.get() || '').trim()
        if ($laneDeckOpen.get() && selLane) void fetchLoopView(selLane, { silent: true })
      } else {
        pendingAskDismissals.delete(dedupe)
      }
      return ok
    } catch (e) {
      pendingAskDismissals.delete(dedupe)
      $asks.set(prevAsks)
      host.notifyError?.(e, errorTitle)
      return false
    } finally {
      $busy.set('')
      void Promise.resolve(reconcileCanonicalInbox(refresh, { models })).catch(() => {})
    }
  }

  /** Return true when the server response indicates this ask/hold is still open/active on the card. */
  const askRemainsActiveInResponse = (entry, res) => {
    const payload = res?.result && typeof res.result === 'object' ? res.result : res
    const returnedSession = payload?.session
    const returnedCard = payload?.card
    if (Array.isArray(returnedSession?.asks)) {
      if (entry.ask_id) {
        return returnedSession.asks.some(a => a && a.id === entry.ask_id && (a.state == null || a.state === 'open'))
      }
      if (entry.card_id) {
        return returnedSession.asks.some(a => a && a.card_id === entry.card_id && (a.state == null || a.state === 'open'))
      }
    }
    if (Array.isArray(returnedCard?.holds)) {
      return entry.ask_id
        ? returnedCard.holds.some(h => h && h.state !== 'cleared' && h.ask_id === entry.ask_id)
        : returnedCard.holds.some(h => h && h.state !== 'cleared' && h.clear_authority === 'human')
    }
    return !entry.ask_id && Boolean(returnedCard && returnedCard.red === true && returnedCard.status === 'blocked')
  }

  /** Submit `/decide` without optimistic-state wrapping (shared by `decideAsk` and `unblockAskNow` 404 fallback). */
  const submitDecide = async (entry, choice, { profileQ, prevAsks }) => {
    const c = choice || entry.recommended || {}
    const explicitNuance = Boolean(c.isNuance)
    const choiceId = explicitNuance
      ? 'answer'
      : str(c.choice_id || (c.id === 'open_nuance' || c.id === 'open_discuss' ? 'answer' : c.id) || entry.recommended?.choice_id || 'answer').trim() || 'approve'
    const rawAction = explicitNuance
      ? 'answer'
      : str(c.choice_action ?? c.action ?? entry.recommended?.choice_action ?? entry.recommended?.action ?? '').trim().toLowerCase()
    const mappedAction = rawAction === 'open_nuance' || rawAction === 'open_discuss' ? 'answer' : rawAction
    const choiceAction = VALID_CHOICE_ACTIONS.has(mappedAction) ? mappedAction : undefined
    const answerText = str(c.answerText ?? c.answer_text ?? c.label ?? entry.recommended?.label ?? '')
    const session = str(entry.session_id || (entry.card_id ? `card:${entry.card_id}` : 'inbox'))

    const body = {
      session,
      ...(entry.ask_id ? { askId: entry.ask_id, ask_id: entry.ask_id } : {}),
      ...(entry.card_id ? { cardId: entry.card_id, card_id: entry.card_id } : {}),
      choiceId,
      choice_id: choiceId,
      ...(choiceAction ? { choiceAction, choice_action: choiceAction } : {}),
      answerText,
      answer_text: answerText,
      idempotencyKey: uuid()
    }
    const res = await ctx.rest(`/decide${profileQ}`, restOpts(entry, routedGateway(), { method: 'POST', body }))
    if (askRemainsActiveInResponse(entry, res)) {
      $asks.set(prevAsks)
      host.notifyError?.(new Error('Card remains blocked waiting on human input after submitting decision.'), 'Decision did not clear ask')
      return false
    }
    return true
  }

  /** Decide an Aurora ask inline via `POST /decide` on the owning gateway. */
  const decideAsk = async (entry, choice = null) => {
    if (!entry) return false
    const c = choice || entry.recommended || {}
    if ((c.action === 'open_nuance' || c.action === 'open_discuss') && c.answerText == null && c.answer_text == null) {
      openDiscuss(entry)
      return true
    }
    return runOptimisticAskAction(entry, opts => submitDecide(entry, choice, opts), 'Could not submit decision')
  }

  /** Explicit "Done → Unblock Now": calls `POST /decide` when bound to an ask, or `POST /card-action { action: 'release' }` for a card hold. */
  const unblockAskNow = async entry => {
    if (!entry) return false
    if (entry.ask_id || !entry.card_id) {
      const ok = await decideAsk(entry, entry.recommended || { id: 'approve', action: 'release', label: 'Verified & done' })
      if (ok) host.notify?.({ kind: 'success', message: '✓ Verified & unblocked' })
      return ok
    }
    return runOptimisticAskAction(entry, async opts => {
      try {
        const body = {
          cardId: entry.card_id,
          card_id: entry.card_id,
          action: 'release',
          ...(entry.session_id ? { session: entry.session_id } : {})
        }
        await ctx.rest(`/card-action${opts.profileQ}`, restOpts(entry, routedGateway(), { method: 'POST', body }))
        host.notify?.({ kind: 'success', message: '✓ Verified & unblocked' })
        return true
      } catch (e) {
        if (/404/.test(str(e && e.message ? e.message : e))) {
          const ok = await submitDecide(entry, { id: 'release', action: 'release', label: 'Release hold' }, opts)
          if (ok) host.notify?.({ kind: 'success', message: '✓ Verified & unblocked' })
          return ok
        }
        throw e
      }
    }, 'Could not release card hold')
  }

  /** Hands-On verification loop: copies command if present, optionally opens session, and polls refresh up to 24 ticks. */
  const startVerifyAsk = async (entry, { openSession = false } = {}) => {
    if (!entry) return false
    if (entry.command) {
      try {
        await ctx.os?.writeClipboard?.(entry.command)
      } catch {}
    }
    if (openSession) openWorkingSession(entry)
    stopVerifyAsk(entry.uid)
    const dedupe = askDedupeKey(entry.raw || entry)
    $verifying.set({ ...$verifying.get(), [entry.uid]: { active: true, ticks: 0, copied: !!entry.command } })

    const step = async () => {
      const st = $verifying.get()[entry.uid]
      if (!st || !st.active) return false
      const ticks = st.ticks + 1
      await refresh()
      const gw = entry.gateway || routedGateway()
      const healthy = $asksHealthy.get()[gw] === true
      const stillPresent = $asks.get().some(a => askDedupeKey(a) === dedupe)
      if (healthy && !stillPresent) {
        stopVerifyAsk(entry.uid)
        advanceSelectionFrom(entry.uid)
        host.notify?.({ kind: 'success', message: '✓ Verified & unblocked' })
        return true
      }
      if (ticks >= VERIFY_MAX_TICKS) {
        stopVerifyAsk(entry.uid)
        $verifying.set({ ...$verifying.get(), [entry.uid]: { active: false, ticks, timedOut: true } })
        return false
      }
      $verifying.set({ ...$verifying.get(), [entry.uid]: { ...st, ticks } })
      return false
    }

    const ms = Number(ctx.verifyIntervalMs) > 0 ? Number(ctx.verifyIntervalMs) : VERIFY_POLL_MS
    const timer = setInterval(() => { void step() }, ms)
    timer.unref?.()
    verifyTimers.set(entry.uid, timer)
    return true
  }

  const clearVerifyTimers = () => {
    for (const timer of verifyTimers.values()) clearInterval(timer)
    verifyTimers.clear()
  }

  return {
    clearVerifyTimers,
    decideAsk,
    startVerifyAsk,
    stopVerifyAsk,
    unblockAskNow
  }
}
