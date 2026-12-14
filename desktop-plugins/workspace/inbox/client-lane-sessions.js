import { host } from '@hermes/plugin-sdk'
import { currentHashPath } from './client-desktop-layout.js'
import { routeFor, routedGateway } from './client-feeds.js'
import {
  ATTENTION_PATH,
  LANE_DECK_CHANGED_EVENT,
  LOCAL,
  LOOPS_PATH,
  ROLE_LOG_PATH,
  log,
  str
} from './client-shared.js'

export function createLaneSessions({
  ctx,
  $loopsGateway,
  $loopsData,
  $laneSessionsByLane,
  $laneSessionsHydrated,
  $nonLaneSessionIds,
  $laneDeckAutoHidden,
  $laneDeckMode,
  $selectedLoopLane,
  fetchLoopView,
  $lastSessionRoute,
  loopsRestOpts,
  matchLoopForEntry
}) {
  const emitLaneDeckChanged = () => {
    if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof Event === 'function') {
      try { window.dispatchEvent(new Event(LANE_DECK_CHANGED_EVENT)) } catch {}
    }
  }

  const callDesktopCoreApi = async (path, extra = {}) => {
    const gw = str($loopsGateway.get() || routedGateway()).trim() || LOCAL
    const api = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
    const opts = { path, connectionId: gw, method: extra.method || 'GET', timeoutMs: extra.timeoutMs || 10_000, ...(extra.body ? { body: extra.body } : {}) }
    if (typeof api === 'function') return api(opts)
    if (typeof ctx.api === 'function') return ctx.api(opts)
    return null
  }

  const knownLaneSpecs = () => {
    const ld = $loopsData.get() || {}
    const out = new Map()
    const add = obj => {
      const lane = str(obj?.lane || obj?.name).trim()
      if (!lane || out.has(lane)) return
      out.set(lane, {
        lane,
        sessionId: typeof obj?.session_id === 'string' ? obj.session_id : '',
        title: str(obj?.title || obj?.repo_name || lane).trim()
      })
    }
    for (const l of (Array.isArray(ld.loops) ? ld.loops : [])) add(l)
    for (const p of (Array.isArray(ld.project_role_mixes) ? ld.project_role_mixes : [])) add(p)
    for (const x of (Array.isArray(ld.lanes_without_loop) ? ld.lanes_without_loop : [])) add(x)
    return [...out.values()]
  }

  let laneSessionsInflight = null

  const fetchLaneSessions = async () => {
    if (laneSessionsInflight) return laneSessionsInflight
    const run = (async () => {
      try {
        // This bounded list supplies display metadata only. A quiet, renamed,
        // archived or absent-from-page canonical chat retains its exact binding.
        let res = null
        try {
          res = await callDesktopCoreApi('/api/profiles/sessions?limit=100&offset=0&min_messages=0&archived=exclude&order=recent&profile=all&sources=desktop,gui,local', { timeoutMs: 8_000 })
        } catch {}
        const list = Array.isArray(res?.sessions) ? res.sessions : (Array.isArray(res) ? res : [])
        const byLane = {}
        const boundIds = new Set()
        for (const sp of knownLaneSpecs()) {
          const sid = sp.sessionId
          const row = list.find(s => (s.id || s.session_id) === sid)
          const title = str(row?.title || sp.title)
          byLane[sp.lane] = {
            primarySessionId: sid,
            primaryTitle: sid ? title : '',
            threads: sid ? [{
              id: sid, title, isRepoptPrimary: true,
              unread: Boolean(row?.unread),
              running: row?.outcome?.kind === 'running' || Boolean(row?.is_active)
            }] : []
          }
          if (sid) boundIds.add(sid)
        }
        $laneSessionsByLane.set(byLane)
        $laneSessionsHydrated.set(true)
        $nonLaneSessionIds.set(Object.fromEntries(list
          .map(s => str(s.id || s.session_id)).filter(id => id && !boundIds.has(id)).map(id => [id, true])))
        emitLaneDeckChanged()
        return byLane
      } finally {
        laneSessionsInflight = null
      }
    })()
    laneSessionsInflight = run
    return run
  }

  const focusedSessionMatchesLoopsGateway = (explicitConnectionId = '') => {
    const loopsGw = str($loopsGateway.get() || routedGateway()).trim()
    const conn = str(
      explicitConnectionId
      || host.state?.focusedSessionOwner?.get?.()?.connectionId
      || host.state?.connectionId?.get?.()
      || ''
    ).trim()
    if (!conn || !loopsGw) return true
    return conn === loopsGw
  }

  const matchLaneForSessionId = sid => {
    const clean = str(sid).trim()
    if (!clean) return ''
    const plain = clean.includes(':') ? clean.split(':').pop() : clean
    const byLane = $laneSessionsByLane.get() || {}
    for (const [lane, info] of Object.entries(byLane)) {
      if (info?.primarySessionId === plain || info?.primarySessionId === clean) return lane
      if (Array.isArray(info?.threads) && info.threads.some(t => t.id === plain || t.id === clean)) return lane
    }
    const spec = knownLaneSpecs().find(
      sp => !Object.prototype.hasOwnProperty.call(byLane, sp.lane)
        && sp.sessionId
        && (sp.sessionId === plain || sp.sessionId === clean)
    )
    return spec ? spec.lane : ''
  }

  const cachedCanonicalLaneSessionId = laneKey => {
    const key = str(laneKey).trim()
    if (!key) return ''
    const ld = $loopsData.get() || {}
    const lists = [ld.loops, ld.project_role_mixes, ld.lanes_without_loop]
    for (const list of lists) {
      if (!Array.isArray(list)) continue
      const entry = list.find(obj => str(obj?.lane || obj?.name).trim() === key)
      if (entry && Object.prototype.hasOwnProperty.call(entry, 'session_id')) {
        return typeof entry.session_id === 'string' ? entry.session_id.trim() : ''
      }
    }
    return str($laneSessionsByLane.get()?.[key]?.primarySessionId || '').trim()
  }

  const resolveUnknownSessionLane = async sid => {
    await fetchLaneSessions()
    return matchLaneForSessionId(sid)
  }

  const openLaneHumanSession = async (sessionId, { fallbackExitRoute = true } = {}) => {
    const sid = str(sessionId).trim()
    const gw = str($loopsGateway.get() || routedGateway()).trim() || LOCAL
    if (sid && typeof host.openSession === 'function') {
      const route = routeFor({ gateway: gw, profile: 'default' }, routedGateway(), host.state.gateways?.get?.() ?? [])
      try {
        // Always pass an explicit owner profile when on the routed gateway so
        // Desktop records the session owner hint and paints cached transcripts
        // synchronously before resolveStoredSession() completes.
        await host.openSession(sid, route ? { route } : { profile: 'default' })
        const curPath = currentHashPath()
        if (curPath === LOOPS_PATH || curPath === ATTENTION_PATH || curPath === ROLE_LOG_PATH) {
          host.navigate?.(`/${sid}`)
        }
        return true
      } catch (e) {
        log('openLaneHumanSession fallback', sid, str(e?.message || e))
      }
    }
    if (fallbackExitRoute) {
      const curPath = currentHashPath()
      if (curPath === LOOPS_PATH || curPath === ATTENTION_PATH || curPath === ROLE_LOG_PATH) {
        const back = str($lastSessionRoute.get() || '/').trim() || '/'
        host.navigate?.(back)
      }
    }
    return false
  }

  const patchLoopsDataSessionId = (key, sessionId) => {
    const ld = $loopsData.get()
    if (!ld || typeof ld !== 'object') return
    const nextSid = sessionId || null
    let changed = false
    const patchList = list => {
      if (!Array.isArray(list)) return list
      let listChanged = false
      const next = list.map(obj => {
        if (!obj || typeof obj !== 'object' || str(obj.lane || obj.name).trim() !== key) return obj
        if ((obj.session_id || null) === nextSid) return obj
        listChanged = true
        return { ...obj, session_id: nextSid }
      })
      if (listChanged) changed = true
      return listChanged ? next : list
    }
    const loops = patchList(ld.loops)
    const project_role_mixes = patchList(ld.project_role_mixes)
    const lanes_without_loop = patchList(ld.lanes_without_loop)
    if (changed) {
      $loopsData.set({ ...ld, loops, project_role_mixes, lanes_without_loop })
    }
  }

  const clearCachedLaneSession = key => {
    patchLoopsDataSessionId(key, null)
    $laneSessionsByLane.set({ ...($laneSessionsByLane.get() || {}), [key]: {
      primarySessionId: '', primaryTitle: '', threads: []
    } })
    emitLaneDeckChanged()
  }

  const resolveSeqByLane = new Map()

  const resolvePrimaryLaneSessionId = async (laneKey, { preserveCachedWhilePending = false } = {}) => {
    const key = str(laneKey).trim()
    if (!key) return ''
    const seq = (resolveSeqByLane.get(key) || 0) + 1
    resolveSeqByLane.set(key, seq)
    // A failed lookup (including CP's null-binding error) cannot leave an
    // actionable stale identity behind. Offline is unknown, never authority.
    if (!preserveCachedWhilePending) clearCachedLaneSession(key)
    let res
    try {
      res = await ctx.rest(`/lanes/${encodeURIComponent(key)}/ensure-session`, loopsRestOpts({
        method: 'POST', timeoutMs: 15_000, body: {}
      }))
    } catch (e) {
      if (preserveCachedWhilePending && resolveSeqByLane.get(key) === seq) clearCachedLaneSession(key)
      throw e
    }
    const sid = typeof res?.session_id === 'string' ? res.session_id.trim() : ''
    if (resolveSeqByLane.get(key) !== seq) return sid
    patchLoopsDataSessionId(key, sid)
    const prev = ($laneSessionsByLane.get() || {})[key]
    if (sid && prev?.primarySessionId === sid && Array.isArray(prev.threads) && prev.threads.length > 0) {
      return sid
    }
    const title = knownLaneSpecs().find(sp => sp.lane === key)?.title || key
    $laneSessionsByLane.set({ ...($laneSessionsByLane.get() || {}), [key]: {
      primarySessionId: sid, primaryTitle: sid ? title : '',
      threads: sid ? [{ id: sid, title, isRepoptPrimary: true, unread: false, running: false }] : []
    } })
    emitLaneDeckChanged()
    return sid
  }

  // Discussion only prepares a draft in the standing human chat. It must not
  // answer the ask, release a hold, or submit a worker turn as a side effect.
  const discussInLaneChat = async entry => {
    if (!entry) return false
    try {
      if (typeof host.composer?.setDraft !== 'function') throw new Error('Chat drafts are not available in this Desktop version')
      const raw = entry.raw || entry
      const card = raw.card || {}
      const cardId = str(entry.card_id || card.id || raw.id).trim()
      const owner = str(entry.owning_session_id || raw.owning_session_id || card.owning_session_id || entry.session_id).trim()
      let lane = str(entry.lane || raw.lane || raw.context?.lane || card.lane || matchLoopForEntry(entry)?.lane).trim() || matchLaneForSessionId(owner)
      if (!lane) lane = await resolveUnknownSessionLane(owner)
      if (!lane) throw new Error('Cannot determine this card’s lane')
      const sid = await resolvePrimaryLaneSessionId(lane)
      if (!sid) throw new Error('The lane has no canonical chat session')
      if (!await openLaneHumanSession(sid, { fallbackExitRoute: false })) throw new Error('Could not open lane chat')
      const askId = str(entry.ask_id || raw.ask_id || raw.ask?.id).trim()
      const question = str(entry.question || raw.ask?.question || raw.question || entry.summary || '').trim().slice(0, 1200)
      const prompt = [
        `Discuss card ${cardId || '(unlinked ask)'} in lane ${lane}: ${str(entry.title || card.title || raw.title).slice(0, 240)}`,
        askId ? `Ask: ${askId}` : '',
        question ? `Question/context: ${question}` : '',
        'Help me discuss the options before deciding. Do not release or dispatch this card until I explicitly ask.'
      ].filter(Boolean).join('\n')
      if (!await host.composer.setDraft(sid, prompt)) throw new Error('Lane chat opened but its composer is not ready; please try Discuss in Lane Chat again')
      host.composer.focus?.(sid)
      return true
    } catch (e) {
      host.notifyError?.(e, 'Could not discuss in lane chat')
      return false
    }
  }

  return {
    cachedCanonicalLaneSessionId,
    callDesktopCoreApi,
    discussInLaneChat,
    emitLaneDeckChanged,
    fetchLaneSessions,
    focusedSessionMatchesLoopsGateway,
    knownLaneSpecs,
    matchLaneForSessionId,
    openLaneHumanSession,
    resolvePrimaryLaneSessionId,
    resolveUnknownSessionLane
  }
}
