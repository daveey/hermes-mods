import { host } from '@hermes/plugin-sdk'
import {
  inputDefault,
  isLiveSocialPublishAction,
  itemFor,
  nextItemAfter,
  selectedOption
} from './client-card-actions.js'
import {
  itemPath,
  restOpts,
  routedGateway,
  uuid
} from './client-feeds.js'
import { LOCAL, str, toUnixSec } from './client-shared.js'

const UNDO_PUBLISH_MS = 5_000

export function createCardStore({
  ctx,
  $items,
  $busy,
  refresh,
  submitSessionPrompt,
  open,
  localRiffs,
  $socialSessions,
  $selectedUid,
  $nuanceDraft,
  $undoQueue,
  hiddenUndoUids,
  syncAttention,
  advanceSelectionFrom,
  $peekCache,
  $peekLoading,
  $selected
}, deferred) {
  const undoTimers = new Map()

  const archive = async item => {
    $busy.set(item.session_id)
    $items.set($items.get().filter(i => i !== item))
    try {
      await ctx.rest(itemPath(item, 'archive'), restOpts(item, routedGateway(), { method: 'POST' }))
    } catch (e) {
      host.notifyError?.(e, 'Could not archive inbox message')
    } finally {
      $busy.set('')
      void refresh()
    }
  }

  const accept = async item => {
    $busy.set(item.session_id)
    try {
      const r = await ctx.rest(itemPath(item, 'accept'), restOpts(item, routedGateway(), { method: 'POST' }))
      const prompt = str((r && r.accept_prompt) || item.accept_prompt)
      $items.set($items.get().filter(i => i !== item))
      await submitPrompt(item, prompt)
    } catch (e) {
      host.notifyError?.(e, 'Could not start inbox proposal')
    } finally {
      $busy.set('')
      void refresh()
    }
  }

  const submitPrompt = async (item, prompt) => {
    if (!prompt || !item || !item.session_id) return
    if (host.composer?.submit?.(item.session_id, prompt)) return
    const res = await submitSessionPrompt({
      target: item,
      sessionId: item.session_id,
      promptText: prompt
    })
    if (res.handled) return
    await host.composer?.setDraft?.(item.session_id, prompt)
    host.notify?.({ kind: 'info', message: 'Proposal placed in the composer — press Enter to run it.' })
  }

  const leave = (item, next) => {
    if (next) return open(next)
    if (ctx.openNextSession?.(item.session_id)) return
    void ctx.runAction?.('session.new')
  }

  const confirmFn = msg => {
    const c = typeof globalThis.confirm === 'function' ? globalThis.confirm : null
    return c ? c(msg) : true
  }

  // Run one of the item's card-type actions. Returns false when cancelled.
  const act = async (item, action, input) => {
    if (action && action.kind === 'junk') {
      $busy.set(item.session_id)
      $items.set($items.get().filter(i => i !== item))
      try {
        await ctx.rest(itemPath(item, 'junk'), restOpts(item, routedGateway(), { method: 'POST' }))
        return true
      } catch (e) {
        host.notifyError?.(e, 'Could not mark inbox message as junk')
        return false
      } finally {
        $busy.set('')
        void refresh()
      }
    }
    const next = nextItemAfter($items.get(), item)
    const wasFocused = host.state.focusedStoredSessionId?.get?.() === item.session_id
    if (!action || action.kind === 'archive') {
      const done = archive(item)
      if (wasFocused) leave(item, next)
      return done.then(() => true)
    }
    if (action.confirm && !confirmFn(str(action.confirm))) return false
    $busy.set(item.session_id)
    try {
      const body = input == null ? { action: action.id } : { action: action.id, input: str(input) }
      const r = await ctx.rest(itemPath(item, 'act'), restOpts(item, routedGateway(), { method: 'POST', body }))
      if (r && r.keep_in_inbox === true) {
        const mergedCount = Number(r.riff_count) || (Number(item.riff_count) || 0) + 1
        const lastPrompt = str(r.last_riff_prompt || input || '')
        const baseUpdatedAt = toUnixSec(r.updated_at ?? item.updated_at)
        localRiffs.set(item.session_id, { drafting: true, riff_count: mergedCount, last_riff_prompt: lastPrompt, baseUpdatedAt })
        $items.set($items.get().map(i => (i === item || (i.session_id === item.session_id && i.gateway === item.gateway)
          ? { ...i, ...r, gateway: item.gateway, profile: item.profile || 'default', drafting: true, riff_count: mergedCount, last_riff_prompt: lastPrompt }
          : i)))
        if (action.kind === 'prompt' && r.prompt) await submitPrompt(item, str(r.prompt))
        return true
      }
      $items.set($items.get().filter(i => i !== item))
      const stillFocused = wasFocused && host.state.focusedStoredSessionId?.get?.() === item.session_id
      if (action.kind === 'prompt') await submitPrompt(item, str(r && r.prompt))
      else if (stillFocused) {
        const now = $items.get().filter(i => i.session_id !== item.session_id)
        leave(item, (next && now.find(i => i.session_id === next.session_id)) || now[0] || null)
      }
      if (action.kind === 'task' && r && r.outcome_task) host.notify?.({ kind: 'success', message: `Queued ${str(r.outcome_task)}` })
      return true
    } catch (e) {
      host.notifyError?.(e, `Could not ${str(action.label || action.id).toLowerCase()} inbox message`)
      return false
    } finally {
      $busy.set('')
      void refresh()
    }
  }

  /** Programmatic in-place draft revision (used by `discuss-dispatch --action __riff__`): keeps item inside Attention Inbox marked `drafting: true`. */
  const riffItem = async (entry, text) => {
    const trimmed = str(text).trim()
    if (!entry || !trimmed) return false
    const sid = entry.session_id
    if (!sid) return false

    $busy.set(sid)

    const raw = entry.raw || { session_id: sid, gateway: entry.gateway, profile: entry.profile }
    const nextCount = (Number(raw.riff_count) || 0) + 1
    const baseUpdatedAt = toUnixSec(raw.updated_at)
    localRiffs.set(sid, { drafting: true, riff_count: nextCount, last_riff_prompt: trimmed, baseUpdatedAt })

    if (entry.kind === 'inbox') {
      $items.set($items.get().map(i => (i.session_id === sid && i.gateway === entry.gateway
        ? { ...i, drafting: true, riff_count: nextCount, last_riff_prompt: trimmed }
        : i)))
    } else if (entry.kind === 'social_session') {
      $socialSessions.set($socialSessions.get().map(s => (s.session_id === sid && s.gateway === entry.gateway
        ? { ...s, drafting: true, riff_count: nextCount, last_riff_prompt: trimmed }
        : s)))
    }

    try {
      let prompt = trimmed
      try {
        const r = await ctx.rest(itemPath(raw, 'riff'), restOpts(raw, routedGateway(), { method: 'POST', body: { input: trimmed } }))
        if (r && typeof r === 'object') {
          if (r.prompt) prompt = str(r.prompt)
          const mergedCount = Number(r.riff_count) || nextCount
          const nextUpdatedAt = toUnixSec(r.updated_at ?? r.last_riff_at ?? raw.updated_at)
          localRiffs.set(sid, { drafting: r.drafting !== false, riff_count: mergedCount, last_riff_prompt: str(r.last_riff_prompt || trimmed), baseUpdatedAt: nextUpdatedAt })
          if (entry.kind === 'inbox') {
            $items.set($items.get().map(i => (i.session_id === sid && i.gateway === entry.gateway
              ? { ...i, ...r, gateway: entry.gateway, profile: i.profile || 'default', drafting: r.drafting !== false, riff_count: mergedCount, last_riff_prompt: str(r.last_riff_prompt || trimmed) }
              : i)))
          } else if (entry.kind === 'social_session') {
            $socialSessions.set($socialSessions.get().map(s => (s.session_id === sid && s.gateway === entry.gateway
              ? { ...s, ...r, gateway: entry.gateway, profile: s.profile || 'default', drafting: r.drafting !== false, riff_count: mergedCount, last_riff_prompt: str(r.last_riff_prompt || trimmed) }
              : s)))
          }
        }
      } catch (e) {
        if (entry.kind === 'inbox' || !/404/.test(str(e && e.message ? e.message : e))) throw e
      }
      await submitPrompt({ ...raw, session_id: sid, gateway: entry.gateway || raw.gateway, profile: entry.profile || raw.profile || 'default' }, prompt)
      return true
    } catch (e) {
      localRiffs.delete(sid)
      if (entry.kind === 'inbox') {
        $items.set($items.get().map(i => (i.session_id === sid && i.gateway === entry.gateway
          ? { ...i, drafting: !!raw.drafting, riff_count: raw.riff_count, last_riff_prompt: raw.last_riff_prompt }
          : i)))
      } else if (entry.kind === 'social_session') {
        $socialSessions.set($socialSessions.get().map(s => (s.session_id === sid && s.gateway === entry.gateway
          ? { ...s, drafting: !!raw.drafting, riff_count: raw.riff_count, last_riff_prompt: raw.riff_count ? raw.last_riff_prompt : undefined }
          : s)))
      }
      $selectedUid.set(entry.uid)
      host.notifyError?.(e, 'Could not send revision to Hermes')
      return false
    } finally {
      $busy.set('')
    }
  }

  /** 5-second Undo Toast on live social publish: optimistically hides card, dispatches `act(..., { confirm: false })` after 5s unless cancelled. */
  const schedulePublishWithUndo = (entry, action, input, opts = {}) => {
    if (!entry || !entry.raw || !action) return null
    const delayMs = Number(opts.delayMs ?? ctx.undoDelayMs ?? UNDO_PUBLISH_MS)
    const toastId = uuid()
    const curDraft = $nuanceDraft.get()
    const savedDraft = curDraft && curDraft.uid === entry.uid
      ? curDraft
      : (input != null ? { uid: entry.uid, mode: 'edit', value: str(input), action } : null)
    advanceSelectionFrom(entry.uid)
    hiddenUndoUids.add(entry.uid)
    if (curDraft && curDraft.uid === entry.uid) $nuanceDraft.set(null)
    syncAttention()

    const execute = async () => {
      const rec = undoTimers.get(toastId)
      if (!rec) return false
      clearTimeout(rec.timer)
      undoTimers.delete(toastId)
      $undoQueue.set($undoQueue.get().filter(u => u.id !== toastId))
      const ok = await act(entry.raw, { ...action, confirm: false }, input)
      hiddenUndoUids.delete(entry.uid)
      syncAttention()
      if (!ok) {
        $selectedUid.set(entry.uid)
        if (rec.savedDraft) $nuanceDraft.set(rec.savedDraft)
      }
      return ok
    }

    const timer = setTimeout(() => { void execute() }, delayMs)
    timer.unref?.()
    undoTimers.set(toastId, { timer, execute, entry, savedDraft })
    $undoQueue.set([
      ...$undoQueue.get(),
      {
        id: toastId,
        uid: entry.uid,
        title: entry.title,
        label: `Publishing reply in ${Math.max(1, Math.round(delayMs / 1000))}s…`,
        action,
        input
      }
    ])
    return toastId
  }

  const undoPublish = toastId => {
    const rec = undoTimers.get(toastId)
    if (!rec) return false
    clearTimeout(rec.timer)
    undoTimers.delete(toastId)
    hiddenUndoUids.delete(rec.entry.uid)
    $undoQueue.set($undoQueue.get().filter(u => u.id !== toastId))
    syncAttention()
    $selectedUid.set(rec.entry.uid)
    if (rec.savedDraft) $nuanceDraft.set(rec.savedDraft)
    return true
  }

  const flushPublishNow = async toastId => {
    const rec = undoTimers.get(toastId)
    if (!rec) return false
    return rec.execute()
  }

  /** Lazy transcript hydration (`GET /peek?session=<peekSessionId>`) for weekly-drafts fallback & discussion seed context. */
  const peekKeyFor = entry => `${entry.gateway || LOCAL}:${entry.profile || 'default'}:${entry.peekSessionId || entry.workerSessionId || entry.session_id || ''}`

  const fetchPeek = async entry => {
    if (!entry) return []
    const sid = str(entry.peekSessionId || entry.workerSessionId || entry.session_id).trim()
    if (!sid) return []
    const key = peekKeyFor(entry)
    const cached = $peekCache.get()?.[key]
    if (Array.isArray(cached)) return cached
    if ($peekLoading.get()?.[key]) return []
    $peekLoading.set({ ...$peekLoading.get(), [key]: true })
    try {
      const p = entry.profile && entry.profile !== 'default' ? `&profile=${encodeURIComponent(entry.profile)}` : ''
      const r = await ctx.rest(`/peek?session=${encodeURIComponent(sid)}${p}`, restOpts(entry, routedGateway(), { timeoutMs: 8000 }))
      const msgs = Array.isArray(r?.messages)
        ? r.messages
        : Array.isArray(r?.peek_messages)
          ? r.peek_messages
          : Array.isArray(r)
            ? r
            : []
      $peekCache.set({ ...$peekCache.get(), [key]: msgs })
      return msgs
    } catch {
      return []
    } finally {
      const next = { ...$peekLoading.get() }
      delete next[key]
      $peekLoading.set(next)
    }
  }

  const openInlineInput = (entry, mode, explicitAction = null) => {
    if (!entry) return
    if (mode === 'edit' && entry.raw) {
      const editAct =
        explicitAction ||
        (Array.isArray(entry.raw.actions) && entry.raw.actions.find(a => a && a.input && (a.id === 'edit' || a.input.field))) ||
        { id: 'edit', label: 'Edit & Post', kind: 'resolve', input: { field: 'text', multiline: true, max: 280 } }
      const initialVal = inputDefault(entry.raw, editAct, $selected.get()) || str(entry.raw.fields?.text || selectedOption(entry.raw, $selected.get())?.text || '')
      $nuanceDraft.set({ uid: entry.uid, mode: 'edit', value: initialVal, action: editAct })
      return
    }
    deferred.openDiscuss(entry)
  }

  const runAttentionAction = (entry, action) => {
    if (!entry || !entry.raw || !action) return
    if (action.input) {
      openInlineInput(entry, 'edit', action)
    } else if (isLiveSocialPublishAction(entry, action)) {
      schedulePublishWithUndo(entry, action)
    } else {
      void act(entry.raw, action)
    }
  }

  const archiveHotkey = ({ sessionId, isFocused, openNextSession }) => {
    const items = $items.get()
    const item = itemFor(items, sessionId)
    if (!item) return false
    const next = nextItemAfter(items, item)
    void archive(item)
    if (isFocused) {
      if (next) open(next)
      else openNextSession?.()
    }
    return true
  }

  const select = (sid, n) => {
    if (!sid || !n) return
    $selected.set({ ...$selected.get(), [sid]: n })
  }

  const clearUndoTimers = () => {
    for (const { timer } of undoTimers.values()) clearTimeout(timer)
    undoTimers.clear()
  }

  return {
    accept,
    act,
    archive,
    archiveHotkey,
    clearUndoTimers,
    fetchPeek,
    flushPublishNow,
    openInlineInput,
    peekKeyFor,
    riffItem,
    runAttentionAction,
    schedulePublishWithUndo,
    select,
    undoPublish
  }
}
