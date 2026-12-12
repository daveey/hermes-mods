import { host } from '@hermes/plugin-sdk'
import { barActions } from './client-card-actions.js'
import { discussScopeKey, discussTargetKey } from './client-discussion-keys.js'
import { restOpts, routeFor, routedGateway } from './client-feeds.js'
import { LOCAL, str } from './client-shared.js'
import { extractCardVettingInfo } from './client-vetting-store.js'

export function createDiscussionStore({
  $discussionsByGw,
  $discussThreads,
  $peekCache,
  $cardVettingCache,
  peekKeyFor,
  ctx,
  $attention,
  accept,
  act,
  riffItem,
  refresh,
  submitSessionPrompt,
  $discussDrafts,
  $discussOpen,
  withGatewayRetry
}) {
  const discussPollTimers = new Map()

  const sessionToDiscussScope = new Map() // sessionId or runtimeId -> { scopeKey, entry }

  const discussTurnControl = new Map() // scopeKey -> { seq: number, phase: 'idle' | 'preparing' | 'submitted', cancelled: boolean }

  const consumedActionNonces = new Set()

  const bumpDiscussSeq = (scopeKey, phase = 'idle') => {
    const prev = discussTurnControl.get(scopeKey)?.seq || 0
    const next = prev + 1
    discussTurnControl.set(scopeKey, { seq: next, phase, cancelled: false })
    return next
  }

  const isDiscussSeqCurrent = (scopeKey, expectedSeq) => {
    const cur = discussTurnControl.get(scopeKey)
    if (!cur) return expectedSeq === 0
    return cur.seq === expectedSeq && !cur.cancelled
  }

  const knownDiscussSessionId = entry => {
    if (!entry) return ''
    const sk = discussScopeKey(entry)
    const inThread = sk ? str($discussThreads.get()?.[sk]?.sessionId).trim() : ''
    if (inThread) return inThread
    const tkey = discussTargetKey(entry)
    const gw = str(entry.gateway || LOCAL)
    return tkey ? str($discussionsByGw.get()?.[gw]?.[tkey]).trim() : ''
  }

  const patchDiscussThread = (scopeKey, patch) => {
    if (!scopeKey) return null
    const all = $discussThreads.get() || {}
    const prev = all[scopeKey] || {
      sessionId: '',
      runtimeId: '',
      loaded: false,
      loading: false,
      running: false,
      interrupting: false,
      streamingText: '',
      activeTool: null,
      error: null,
      totalAssistantCount: 0,
      lastAssistantId: null,
      messages: []
    }
    const next = { ...prev, ...(typeof patch === 'function' ? patch(prev) : patch) }
    $discussThreads.set({ ...all, [scopeKey]: next })
    return next
  }

  const stopDiscussPoll = scopeKey => {
    const t = discussPollTimers.get(scopeKey)
    if (t) {
      clearInterval(t)
      discussPollTimers.delete(scopeKey)
    }
  }

  const buildDiscussContext = entry => {
    const pKey = peekKeyFor(entry)
    const peekMsgs = $peekCache.get()?.[pKey] || entry.peekMessages || []
    const cachedVet = entry.card_id ? $cardVettingCache.get()?.[entry.card_id] : null
    const vetInfo = extractCardVettingInfo(entry, cachedVet?.runs)
    return {
      kind: entry.kind,
      category: entry.category,
      archetype: entry.archetypeLabel,
      origin: entry.origin,
      impact: entry.impact,
      title: entry.title,
      ask_id: entry.ask_id || null,
      card_id: entry.card_id || null,
      inbox_session_id: entry.kind === 'inbox' ? entry.session_id : null,
      session_id: entry.session_id || null,
      worker_session_id: entry.workerSessionId || null,
      peek_session_id: entry.peekSessionId || null,
      cwd: entry.raw?.cwd || entry.raw?.session_cwd || null,
      recommended: entry.recommended || null,
      choices: Array.isArray(entry.choices) ? entry.choices : [],
      actions: Array.isArray(entry.raw?.actions) ? entry.raw.actions : [],
      step_instructions: entry.stepInstructions || '',
      step_list: Array.isArray(entry.stepList) ? entry.stepList : [],
      action_question: entry.actionQuestion || '',
      command: entry.command || '',
      situation: entry.situation || '',
      tried: entry.tried || '',
      if_skipped: entry.ifSkipped || '',
      vetter: vetInfo
        ? {
            passes: vetInfo.passes,
            vettedBy: vetInfo.vettedBy,
            escalationCategory: vetInfo.escalationCategory,
            whyNotDecided: vetInfo.whyNotDecided
          }
        : null,
      peek_messages: Array.isArray(peekMsgs) ? peekMsgs.slice(-6) : []
    }
  }

  const computeAssistantWatermark = (r, msgs) => {
    const asstMsgs = (Array.isArray(msgs) ? msgs : []).filter(m => m && str(m.role).toLowerCase() === 'assistant')
    const count = r && Number.isFinite(Number(r.assistant_count)) ? Number(r.assistant_count) : asstMsgs.length
    const lastId = r && r.last_assistant_id != null
      ? str(r.last_assistant_id)
      : (asstMsgs.length && asstMsgs[asstMsgs.length - 1].id != null ? str(asstMsgs[asstMsgs.length - 1].id) : null)
    return { count, lastId }
  }

  const consumePendingDiscussAction = async (entry, tkey, pendingAction) => {
    if (!pendingAction || typeof pendingAction !== 'object') return
    const nonce = str(pendingAction.nonce).trim()
    const actId = str(pendingAction.action).trim()
    if (!nonce || !actId || consumedActionNonces.has(nonce)) return
    consumedActionNonces.add(nonce)
    const p = entry.profile && entry.profile !== 'default' ? `?profile=${encodeURIComponent(entry.profile)}` : ''
    let ack
    try {
      ack = await ctx.rest(`/discuss/ack-action${p}`, restOpts(entry, routedGateway(), {
        method: 'POST',
        timeoutMs: 8000,
        body: { target_key: tkey, nonce }
      }))
    } catch {
      consumedActionNonces.delete(nonce)
      return
    }
    if (!ack || ack.cleared !== true) return
    const liveEntry = ($attention.get() || []).find(e => e.uid === entry.uid) || entry
    const inputVal = pendingAction.input != null ? str(pendingAction.input) : undefined
    if (actId === '__riff__') {
      if (str(inputVal || '').trim()) void riffItem(liveEntry, str(inputVal))
      return
    }
    if (!liveEntry.raw) return
    if (actId === 'do_it' && (!Array.isArray(liveEntry.raw.actions) || !liveEntry.raw.actions.some(a => a && a.id === 'do_it'))) {
      void accept(liveEntry.raw)
      return
    }
    const matched = barActions(liveEntry.raw).find(a => a && a.id === actId) || { id: actId, label: actId, kind: 'prompt' }
    void act(liveEntry.raw, matched, inputVal)
  }

  const attachHydratedRunningDiscussion = (entry, scopeKey, sessionId, baselineAsstCount, baselineLastAsstId) => {
    const seq = bumpDiscussSeq(scopeKey, 'submitted')
    startDiscussPoll(entry, scopeKey, seq, baselineAsstCount, baselineLastAsstId)
    const routed = routedGateway()
    const route = routeFor(entry, routed, host.state.gateways?.get?.() ?? [])
    const profile = entry.profile || 'default'
    const primaryProfile = host.state.profile?.get?.() || 'default'
    const matchesPrimary = !route || (route.connectionId === routed && profile === primaryProfile)
    if (matchesPrimary && typeof host.request === 'function') {
      void host.request('session.resume', { session_id: sessionId, profile, lazy: true, omit_messages: true }, 15000)
        .then(attached => {
          if (!isDiscussSeqCurrent(scopeKey, seq)) return
          if (routedGateway() !== routed || (host.state.profile?.get?.() || 'default') !== primaryProfile) return
          const runtimeSid = str(attached?.session_id || sessionId).trim() || sessionId
          sessionToDiscussScope.set(runtimeSid, { scopeKey, entry })
          patchDiscussThread(scopeKey, { runtimeId: runtimeSid })
        })
        .catch(() => {})
    } else if (route && typeof host.requestProfile === 'function') {
      const rpcProfile = route.targetProfile || route.profile || profile
      void host.requestProfile(route, 'session.resume', { session_id: sessionId, profile: rpcProfile, lazy: true, omit_messages: true }, 15000)
        .then(attached => {
          if (!isDiscussSeqCurrent(scopeKey, seq)) return
          const runtimeSid = str(attached?.session_id || sessionId).trim() || sessionId
          sessionToDiscussScope.set(runtimeSid, { scopeKey, entry })
          patchDiscussThread(scopeKey, { runtimeId: runtimeSid })
        })
        .catch(() => {})
    }
  }

  const fetchDiscuss = async (entry, { silent = false, expectedSeq = null } = {}) => {
    if (!entry) return null
    const tkey = discussTargetKey(entry)
    const sk = discussScopeKey(entry)
    if (!tkey || !sk) return null
    const reqSeq = expectedSeq != null ? expectedSeq : (discussTurnControl.get(sk)?.seq || 0)
    if (!silent) patchDiscussThread(sk, { loading: true, error: null })
    try {
      const p = entry.profile && entry.profile !== 'default' ? `&profile=${encodeURIComponent(entry.profile)}` : ''
      const r = await ctx.rest(`/discuss?target_key=${encodeURIComponent(tkey)}${p}`, restOpts(entry, routedGateway(), { timeoutMs: 8000 }))
      if (r && r.pending_action) {
        void consumePendingDiscussAction(entry, tkey, r.pending_action)
      }
      if (!isDiscussSeqCurrent(sk, reqSeq)) return null
      if (r && r.found && r.session_id) {
        const sid = str(r.session_id).trim()
        sessionToDiscussScope.set(sid, { scopeKey: sk, entry })
        const gw = str(entry.gateway || LOCAL)
        const gwMap = $discussionsByGw.get()?.[gw] || {}
        if (gwMap[tkey] !== sid) {
          $discussionsByGw.set({ ...($discussionsByGw.get() || {}), [gw]: { ...gwMap, [tkey]: sid } })
        }
        const serverMsgs = Array.isArray(r.messages) ? r.messages : []
        const wm = computeAssistantWatermark(r, serverMsgs)
        let shouldAttachRunning = false
        patchDiscussThread(sk, prev => {
          const wasIdle = !prev.running
          if (wasIdle && r.running && !discussPollTimers.has(sk)) {
            shouldAttachRunning = true
          }
          // Guard against a stale post-message.complete refresh clobbering a freshly-streamed reply
          // when the server hasn't persisted the new assistant turn yet.
          const prevAsstCount = Number(prev.totalAssistantCount) || 0
          const isStaleBehindStream =
            !prev.running &&
            Array.isArray(prev.messages) &&
            prev.messages.length > 0 &&
            wm.count < prevAsstCount
          return {
            sessionId: sid,
            loaded: true,
            loading: false,
            totalAssistantCount: isStaleBehindStream ? prevAsstCount : wm.count,
            lastAssistantId: isStaleBehindStream ? prev.lastAssistantId : wm.lastId,
            messages: (prev.running || isStaleBehindStream) ? prev.messages : serverMsgs,
            running: prev.running ? true : Boolean(r.running)
          }
        })
        if (shouldAttachRunning) {
          attachHydratedRunningDiscussion(entry, sk, sid, wm.count, wm.lastId)
        }
        return r
      }
      patchDiscussThread(sk, { loaded: true, loading: false })
      return r
    } catch (e) {
      if (isDiscussSeqCurrent(sk, reqSeq) && !silent) {
        patchDiscussThread(sk, { loading: false, error: str(e && e.message ? e.message : e) })
      }
      return null
    }
  }

  const startDiscussPoll = (entry, scopeKey, expectedSeq, baselineAssistantCount, baselineLastAssistantId = null) => {
    stopDiscussPoll(scopeKey)
    let ticks = 0
    const pollMs = Number(ctx.discussPollMs) > 0 ? Number(ctx.discussPollMs) : 2_000
    const maxTicks = Number(ctx.discussMaxPolls) > 0 ? Number(ctx.discussMaxPolls) : 90
    const step = async () => {
      if (!isDiscussSeqCurrent(scopeKey, expectedSeq)) {
        stopDiscussPoll(scopeKey)
        return
      }
      const cur = $discussThreads.get()?.[scopeKey]
      if (!cur || !cur.running) {
        stopDiscussPoll(scopeKey)
        return
      }
      ticks++
      const r = await fetchDiscuss(entry, { silent: true, expectedSeq })
      if (!isDiscussSeqCurrent(scopeKey, expectedSeq)) return
      if (r && r.found && Array.isArray(r.messages)) {
        const wm = computeAssistantWatermark(r, r.messages)
        const hasNewReply =
          wm.count > baselineAssistantCount ||
          (wm.lastId != null && wm.lastId !== baselineLastAssistantId)
        if (!r.running && hasNewReply) {
          stopDiscussPoll(scopeKey)
          discussTurnControl.set(scopeKey, { seq: expectedSeq, phase: 'idle', cancelled: false })
          patchDiscussThread(scopeKey, {
            messages: r.messages,
            totalAssistantCount: wm.count,
            lastAssistantId: wm.lastId,
            running: false,
            interrupting: false,
            streamingText: '',
            activeTool: null,
            error: null
          })
          void refresh()
          return
        }
      }
      if (ticks >= maxTicks && (!r || !r.running)) {
        stopDiscussPoll(scopeKey)
        discussTurnControl.set(scopeKey, { seq: expectedSeq, phase: 'idle', cancelled: false })
        patchDiscussThread(scopeKey, { running: false, interrupting: false, activeTool: null })
      }
    }
    const timer = setInterval(() => { void step() }, pollMs)
    timer.unref?.()
    discussPollTimers.set(scopeKey, timer)
  }

  const submitDiscussPrompt = async (entry, scopeKey, sessionId, promptText, expectedSeq) => {
    const isCancelled = () => !isDiscussSeqCurrent(scopeKey, expectedSeq)
    const res = await submitSessionPrompt({
      target: entry,
      sessionId,
      promptText,
      changeErrorMessage: 'Active gateway or profile changed before discussion prompt submission',
      isCancelled,
      onRetry: () => {
        if (isCancelled()) return
        discussTurnControl.set(scopeKey, { seq: expectedSeq, phase: 'preparing', cancelled: false })
        patchDiscussThread(scopeKey, { reconnecting: true })
      },
      onRuntimeId: runtimeSid => {
        sessionToDiscussScope.set(runtimeSid, { scopeKey, entry })
        patchDiscussThread(scopeKey, { runtimeId: runtimeSid })
      },
      onBeforeSubmit: () => {
        discussTurnControl.set(scopeKey, { seq: expectedSeq, phase: 'submitted', cancelled: false })
      },
      onSubmitted: () => {
        patchDiscussThread(scopeKey, { reconnecting: false })
      }
    })
    if (res.handled) return res.cancelled ? null : res.runtimeSid
    if (isCancelled()) return null
    const sent = host.composer?.submit?.(sessionId, promptText)
    if (sent) {
      discussTurnControl.set(scopeKey, { seq: expectedSeq, phase: 'submitted', cancelled: false })
      patchDiscussThread(scopeKey, { reconnecting: false })
      return sessionId
    }
    throw new Error('Gateway prompt submission unavailable on this connection')
  }

  const setDiscussDraft = (uid, value) => {
    if (!uid) return
    $discussDrafts.set({ ...($discussDrafts.get() || {}), [uid]: str(value) })
  }

  const focusDiscussInput = (rootEl, uid) => {
    const scope = rootEl && typeof rootEl.querySelector === 'function'
      ? rootEl
      : (typeof document !== 'undefined' && typeof document.querySelector === 'function' ? document : null)
    if (!scope) return
    const sel = uid
      ? `[data-slot="attention-discuss-input"][data-uid="${String(uid).replace(/"/g, '\\"')}"]`
      : '[data-slot="attention-discuss-input"]'
    const input = scope.querySelector(sel) || (!uid && rootEl ? scope.querySelector('[data-slot="attention-discuss-input"]') : null)
    input?.focus?.()
  }

  const openDiscuss = (entry, rootEl = null) => {
    if (!entry) return
    const curMap = $discussOpen.get() || {}
    if (curMap[entry.uid] !== true) {
      $discussOpen.set({ ...curMap, [entry.uid]: true })
    }
    if (knownDiscussSessionId(entry)) {
      const sk = discussScopeKey(entry)
      const curThread = sk ? $discussThreads.get()?.[sk] : null
      if (!curThread || (!curThread.loaded && !curThread.loading)) {
        void fetchDiscuss(entry)
      }
    }
    focusDiscussInput(rootEl, entry.uid)
    if (typeof setTimeout === 'function') {
      const t = setTimeout(() => focusDiscussInput(rootEl, entry.uid), 0)
      t?.unref?.()
    }
  }

  const toggleDiscuss = entry => {
    if (!entry) return
    const curMap = $discussOpen.get() || {}
    const hasExisting = Boolean(knownDiscussSessionId(entry))
    const currentlyOpen = curMap[entry.uid] !== undefined ? Boolean(curMap[entry.uid]) : true
    const next = !currentlyOpen
    $discussOpen.set({ ...curMap, [entry.uid]: next })
    if (next && hasExisting) {
      const sk = discussScopeKey(entry)
      const curThread = sk ? $discussThreads.get()?.[sk] : null
      if (!curThread || (!curThread.loaded && !curThread.loading)) {
        void fetchDiscuss(entry)
      }
    }
  }

  const sendDiscussMessage = async (entry, explicitText = null) => {
    if (!entry) return false
    const raw = explicitText != null ? str(explicitText) : str($discussDrafts.get()?.[entry.uid] || '')
    const trimmed = raw.trim()
    if (!trimmed) return false
    const tkey = discussTargetKey(entry)
    const sk = discussScopeKey(entry)
    if (!tkey || !sk) return false

    const turnSeq = bumpDiscussSeq(sk, 'preparing')
    $discussOpen.set({ ...($discussOpen.get() || {}), [entry.uid]: true })
    setDiscussDraft(entry.uid, '')

    const curThread = $discussThreads.get()?.[sk]
    const prevMsgs = Array.isArray(curThread?.messages) ? curThread.messages : []
    const baselineAsstCount = curThread && Number.isFinite(Number(curThread.totalAssistantCount))
      ? Number(curThread.totalAssistantCount)
      : prevMsgs.filter(m => m && str(m.role).toLowerCase() === 'assistant').length
    const baselineLastAsstId = curThread?.lastAssistantId ?? null
    const userMsg = { role: 'user', content: trimmed, created_at: Math.floor(Date.now() / 1000), optimistic: true }
    patchDiscussThread(sk, {
      loaded: true,
      running: true,
      reconnecting: false,
      interrupting: false,
      streamingText: '',
      activeTool: null,
      error: null,
      messages: [...prevMsgs, userMsg]
    })

    try {
      let sid = knownDiscussSessionId(entry)
      let startAsstCount = baselineAsstCount
      let startLastAsstId = baselineLastAsstId
      if (!sid) {
        const p = entry.profile && entry.profile !== 'default' ? `?profile=${encodeURIComponent(entry.profile)}` : ''
        const routed = routedGateway()
        const restRes = await withGatewayRetry(
          () => ctx.rest(`/discuss${p}`, restOpts(entry, routed, {
            method: 'POST',
            timeoutMs: 12000,
            body: {
              target_key: tkey,
              title: entry.title,
              context: buildDiscussContext(entry)
            }
          })),
          {
            isCancelled: () => !isDiscussSeqCurrent(sk, turnSeq),
            usePrimaryState: !entry.gateway || entry.gateway === routed,
            onRetry: () => {
              if (isDiscussSeqCurrent(sk, turnSeq)) {
                patchDiscussThread(sk, { reconnecting: true })
              }
            }
          }
        )
        if (restRes.cancelled || !isDiscussSeqCurrent(sk, turnSeq)) return false
        const ensured = restRes.value
        sid = str(ensured?.session_id).trim()
        if (!sid) throw new Error('Could not create discussion session')
        const gw = str(entry.gateway || LOCAL)
        const gwMap = $discussionsByGw.get()?.[gw] || {}
        $discussionsByGw.set({ ...($discussionsByGw.get() || {}), [gw]: { ...gwMap, [tkey]: sid } })
        const ensuredMsgs = Array.isArray(ensured?.messages) ? ensured.messages : []
        const wm = computeAssistantWatermark(ensured, ensuredMsgs)
        startAsstCount = wm.count
        startLastAsstId = wm.lastId
        const initMsgs = ensuredMsgs.length ? [...ensuredMsgs, userMsg] : [...prevMsgs, userMsg]
        patchDiscussThread(sk, {
          sessionId: sid,
          reconnecting: false,
          totalAssistantCount: wm.count,
          lastAssistantId: wm.lastId,
          messages: initMsgs
        })
      }
      if (!isDiscussSeqCurrent(sk, turnSeq)) return false
      sessionToDiscussScope.set(sid, { scopeKey: sk, entry })
      const runtimeSid = await submitDiscussPrompt(entry, sk, sid, trimmed, turnSeq)
      if (!runtimeSid || !isDiscussSeqCurrent(sk, turnSeq)) return false
      startDiscussPoll(entry, sk, turnSeq, startAsstCount, startLastAsstId)
      return true
    } catch (e) {
      if (!isDiscussSeqCurrent(sk, turnSeq)) return false
      stopDiscussPoll(sk)
      discussTurnControl.set(sk, { seq: turnSeq, phase: 'idle', cancelled: false })
      setDiscussDraft(entry.uid, trimmed)
      patchDiscussThread(sk, {
        running: false,
        reconnecting: false,
        interrupting: false,
        streamingText: '',
        activeTool: null,
        error: str(e && e.message ? e.message : e),
        messages: prevMsgs
      })
      host.notifyError?.(e, 'Could not send discussion message')
      return false
    }
  }

  const stopDiscussTurn = async entry => {
    if (!entry) return false
    const sk = discussScopeKey(entry)
    if (!sk) return false
    const cur = $discussThreads.get()?.[sk] || null
    const ctrl = discussTurnControl.get(sk)

    // If still awaiting session creation or session.resume before prompt.submit, cancel locally before submit fires!
    if (ctrl && ctrl.phase === 'preparing') {
      discussTurnControl.set(sk, { seq: ctrl.seq + 1, phase: 'idle', cancelled: true })
      stopDiscussPoll(sk)
      const pendingOpt = (cur?.messages || []).findLast?.(m => m && m.optimistic && m.role === 'user')
        || [...(cur?.messages || [])].reverse().find(m => m && m.optimistic && m.role === 'user')
      if (pendingOpt && !str($discussDrafts.get()?.[entry.uid] || '').trim()) {
        setDiscussDraft(entry.uid, pendingOpt.content)
      }
      patchDiscussThread(sk, prev => ({
        running: false,
        reconnecting: false,
        interrupting: false,
        streamingText: '',
        activeTool: null,
        error: null,
        messages: (prev.messages || []).filter(m => !m.optimistic)
      }))
      return true
    }

    const targetSid = str(cur?.runtimeId || cur?.sessionId || knownDiscussSessionId(entry)).trim()
    if (!targetSid) {
      const err = new Error('No active discussion session to interrupt')
      patchDiscussThread(sk, { error: err.message })
      host.notifyError?.(err, 'Could not stop discussion turn')
      return false
    }

    const routed = routedGateway()
    const route = routeFor(entry, routed, host.state.gateways?.get?.() ?? [])
    const profile = entry.profile || 'default'
    const primaryProfile = host.state.profile?.get?.() || 'default'
    const matchesPrimary = !route || (route.connectionId === routed && profile === primaryProfile)

    patchDiscussThread(sk, { interrupting: true, error: null })
    try {
      if (matchesPrimary && typeof host.request === 'function') {
        await host.request('session.interrupt', { session_id: targetSid, profile }, 10000)
      } else if (route && typeof host.requestProfile === 'function') {
        await host.requestProfile(route, 'session.interrupt', { session_id: targetSid, profile: route.targetProfile || route.profile || profile }, 10000)
      } else {
        throw new Error('Session interrupt unavailable on this connection')
      }
      discussTurnControl.set(sk, { seq: (ctrl?.seq || 0) + 1, phase: 'idle', cancelled: true })
      stopDiscussPoll(sk)
      patchDiscussThread(sk, prev => {
        const partial = str(prev.streamingText).trim()
        const cleanMsgs = (prev.messages || []).map(m => (m.optimistic ? { role: m.role, content: m.content, created_at: m.created_at } : m))
        const msgs = partial
          ? [...cleanMsgs, { role: 'assistant', content: `${partial} *(stopped)*`, created_at: Math.floor(Date.now() / 1000) }]
          : cleanMsgs
        return { running: false, interrupting: false, streamingText: '', activeTool: null, error: null, messages: msgs }
      })
      return true
    } catch (e) {
      // Keep running=true and poll alive so monitoring continues and Stop remains retryable!
      patchDiscussThread(sk, {
        interrupting: false,
        error: str(e && e.message ? e.message : e)
      })
      host.notifyError?.(e, 'Could not stop discussion turn')
      return false
    }
  }

  const openDiscussSession = entry => {
    const sid = knownDiscussSessionId(entry)
    if (!sid) return
    const route = routeFor(entry, routedGateway(), host.state.gateways?.get?.() ?? [])
    void host.openSession?.(sid, route ? { route } : {})?.catch?.(e => host.notifyError?.(e, 'Could not open discussion chat'))
  }

  const onGatewayEvent = ev => {
    if (!ev || typeof ev !== 'object') return
    const evSid = str(ev.session_id || ev.payload?.session_id).trim()
    if (!evSid) return
    const hit = sessionToDiscussScope.get(evSid)
    if (!hit) return
    const { scopeKey, entry } = hit
    const type = str(ev.type).trim()
    const p = ev.payload && typeof ev.payload === 'object' ? ev.payload : {}

    if (type === 'message.start') {
      patchDiscussThread(scopeKey, { running: true, error: null })
    } else if (type === 'message.delta') {
      const chunk = str(p.text || p.delta || '')
      if (!chunk) return
      patchDiscussThread(scopeKey, prev => ({
        running: true,
        activeTool: null,
        error: null,
        streamingText: `${str(prev.streamingText || '')}${chunk}`
      }))
    } else if (type === 'message.interim') {
      const interim = str(p.text || '')
      patchDiscussThread(scopeKey, prev => {
        const curTxt = str(prev.streamingText || '')
        const base = !p.already_streamed && interim ? `${curTxt}${interim}` : curTxt
        const sep = base && !base.endsWith('\n\n') ? `${base}\n\n` : base
        return { running: true, streamingText: sep }
      })
    } else if (type === 'tool.start' || type === 'tool.generating') {
      const toolName = str(p.name || p.tool || 'tool').trim()
      patchDiscussThread(scopeKey, { running: true, activeTool: toolName })
    } else if (type === 'tool.complete') {
      patchDiscussThread(scopeKey, { activeTool: null })
    } else if (type === 'message.complete') {
      stopDiscussPoll(scopeKey)
      const doneSeq = bumpDiscussSeq(scopeKey, 'idle')
      const finalTxt = str(p.text || '').trim()
      patchDiscussThread(scopeKey, prev => {
        const reply = finalTxt || str(prev.streamingText || '').trim()
        const cleanMsgs = (prev.messages || []).map(m => (m.optimistic ? { role: m.role, content: m.content, created_at: m.created_at } : m))
        const nextMsgs = reply
          ? [...cleanMsgs, { role: 'assistant', content: reply, created_at: Math.floor(Date.now() / 1000) }]
          : cleanMsgs
        return {
          running: false,
          interrupting: false,
          streamingText: '',
          activeTool: null,
          totalAssistantCount: (Number(prev.totalAssistantCount) || 0) + (reply ? 1 : 0),
          messages: nextMsgs
        }
      })
      void fetchDiscuss(entry, { silent: true, expectedSeq: doneSeq })
      void refresh()
    } else if (type === 'turn.error' || type === 'session.error' || type === 'error') {
      stopDiscussPoll(scopeKey)
      bumpDiscussSeq(scopeKey, 'idle')
      patchDiscussThread(scopeKey, {
        running: false,
        interrupting: false,
        activeTool: null,
        error: str(p.message || p.error || 'Agent turn failed')
      })
    }
  }

  const clearDiscussionTracking = () => {
    for (const timer of discussPollTimers.values()) clearInterval(timer)
    discussPollTimers.clear()
    discussTurnControl.clear()
    consumedActionNonces.clear()
    sessionToDiscussScope.clear()
  }

  return {
    clearDiscussionTracking,
    fetchDiscuss,
    knownDiscussSessionId,
    onGatewayEvent,
    openDiscuss,
    openDiscussSession,
    sendDiscussMessage,
    setDiscussDraft,
    stopDiscussTurn,
    toggleDiscuss
  }
}
