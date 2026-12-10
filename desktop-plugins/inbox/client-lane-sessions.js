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

  const isSyntheticOrAutomatedSession = s => {
    if (!s || typeof s !== 'object') return true
    const id = str(s.id || s.session_id).trim()
    if (!id || id === 'needs_you_inbox' || id.endsWith(':needs_you_inbox')) return true
    if (id.startsWith('project_inbox_') || id.includes(':project_inbox_')) return true
    if (id.startsWith('card_sess_') || id.includes(':card_sess_')) return true
    if (Boolean(s.archived) || Boolean(s.automated)) return true
    const rawSrc = str(s.source || '').trim().toLowerCase()
    const createdSrc = str(s.created_source ?? s?.metadata?.created_source ?? '').trim().toLowerCase()
    // Gateway peer-refresh rewrites `sessions.source` on `local-*` chats to `'local'` while
    // preserving `created_source` (`'desktop'`, `'gui'`, `'cli'`, `'acp'`, etc.). Unwrap
    // `'local'` through `created_source` and accept only interactive Desktop/GUI human chats.
    const src = rawSrc === 'local' ? (createdSrc || 'local') : (rawSrc || createdSrc)
    if (src && src !== 'desktop' && src !== 'gui' && src !== 'local') return true
    const title = str(s.title || '').trim()
    if (/^repo-manager-/i.test(title) || /background tasks$/i.test(title)) return true
    return false
  }

  const knownLaneSpecs = () => {
    const ld = $loopsData.get() || {}
    const out = new Map()
    const add = obj => {
      const lane = str(obj?.lane || obj?.name).trim()
      if (!lane || out.has(lane)) return
      out.set(lane, {
        lane,
        repoPath: str(obj?.repo_path || '').trim().replace(/\/+$/, ''),
        title: str(obj?.title || obj?.repo_name || lane).trim()
      })
    }
    for (const l of (Array.isArray(ld.loops) ? ld.loops : [])) add(l)
    for (const p of (Array.isArray(ld.project_role_mixes) ? ld.project_role_mixes : [])) add(p)
    for (const x of (Array.isArray(ld.lanes_without_loop) ? ld.lanes_without_loop : [])) add(x)
    return [...out.values()]
  }

  const laneTitleKey = value => str(value).trim()
    .replace(/^repopt:\s*/i, '')
    .toLowerCase().replace(/[^a-z0-9_-]/g, '')

  const laneSessionActivity = row => {
    for (const value of [row.last_active, row.last_activity_at, row.started_at]) {
      if (value === null || value === undefined || value === '') continue
      const numeric = Number(value)
      if (Number.isFinite(numeric)) return numeric
      const parsed = Date.parse(value)
      if (Number.isFinite(parsed)) return parsed / 1000
    }
    return 0
  }

  const sortLaneThreads = threads => threads.sort((x, y) => {
    if (x.isRepoptPrimary !== y.isRepoptPrimary) return x.isRepoptPrimary ? -1 : 1
    return y.lastActive - x.lastActive
  })

  const matchLaneSpec = ({ repoptTarget = '', cwd = '', specs = null } = {}) => {
    const cleanCwd = str(cwd || '').trim().replace(/\/+$/, '')
    const list = Array.isArray(specs) ? specs : knownLaneSpecs()
    if (repoptTarget) {
      const matched = list.find(sp => [sp.lane, sp.title].some(t => laneTitleKey(t) === repoptTarget))
      return matched?.lane || ''
    }
    for (const sp of list) {
      if (sp.repoPath && cleanCwd && (cleanCwd === sp.repoPath || cleanCwd.startsWith(`${sp.repoPath}/`))) return sp.lane
      if (cleanCwd && (cleanCwd.endsWith(`/code/${sp.lane}`) || cleanCwd.endsWith(`/${sp.lane}`))) return sp.lane
    }
    return ''
  }

  const classifyLaneSessionRow = (s, specs = null) => {
    const sid = str(s?.id || s?.session_id).trim()
    if (!sid || isSyntheticOrAutomatedSession(s)) return null
    const title = str(s.title || '').trim()
    const cwd = str(s.cwd || '').trim().replace(/\/+$/, '')
    const repoptMatch = title.match(/^repopt:\s*(.+)$/i)
    const repoptTarget = repoptMatch ? laneTitleKey(repoptMatch[1]) : ''
    const matchedLane = matchLaneSpec({ repoptTarget, cwd, specs })
    if (!matchedLane) return { sid, matchedLane: '' }
    const outcomeKind = str(s.outcome?.kind || s.outcome?.status?.kind || '').toLowerCase()
    return {
      sid,
      matchedLane,
      isRepoptPrimary: Boolean(repoptMatch),
      threadRow: {
        id: sid,
        title: title || `Chat · ${matchedLane}`,
        isRepoptPrimary: Boolean(repoptMatch),
        lastActive: laneSessionActivity(s),
        unread: Boolean(s.unread),
        running: outcomeKind === 'running' || Boolean(s.is_active)
      }
    }
  }

  let laneSessionsInflight = null

  const probedUnknownSessions = new Map()

  const probedLaneThreads = new Map()

  const probedNonLaneIds = new Set()

  const fetchLaneSessions = async ({ silent = true } = {}) => {
    if (laneSessionsInflight) return laneSessionsInflight
    const run = (async () => {
      try {
        // Use source-filtered /api/profiles/sessions (limit <= 100, including peer-refreshed
        // `source='local'` rows) so high-frequency cron/oneshot runs never starve interactive
        // desktop/gui lane chats (`repopt: <Repo>`). Fall back to /api/sessions?limit=100.
        let res = null
        try {
          res = await callDesktopCoreApi(
            '/api/profiles/sessions?limit=100&offset=0&min_messages=0&archived=exclude&order=recent&profile=all&sources=desktop,gui,local',
            { timeoutMs: 8_000 }
          )
        } catch {
          res = null
        }
        if (!Array.isArray(res?.sessions) && !Array.isArray(res)) {
          try {
            res = await callDesktopCoreApi(
              '/api/sessions?limit=100&offset=0&archived=exclude&order=recent&sources=desktop,gui,local',
              { timeoutMs: 8_000 }
            )
          } catch {
            res = null
          }
        }
        if (!Array.isArray(res?.sessions) && !Array.isArray(res)) {
          res = await callDesktopCoreApi(
            '/api/sessions?limit=100&offset=0&archived=exclude&order=recent',
            { timeoutMs: 8_000 }
          )
        }
        const hasSessionsArray = Array.isArray(res?.sessions) || Array.isArray(res)
        const list = Array.isArray(res?.sessions) ? res.sessions : (Array.isArray(res) ? res : [])
        if (!list.length && !silent) return $laneSessionsByLane.get()
        const specs = knownLaneSpecs()
        const byLane = {}
        const nonLane = {}
        for (const sp of specs) {
          byLane[sp.lane] = { primarySessionId: '', primaryTitle: '', threads: [] }
        }
        for (const s of list) {
          const classified = classifyLaneSessionRow(s, specs)
          if (!classified) continue
          if (!classified.matchedLane) {
            nonLane[classified.sid] = true
            continue
          }
          const bucket = byLane[classified.matchedLane] || (byLane[classified.matchedLane] = { primarySessionId: '', primaryTitle: '', threads: [] })
          bucket.threads.push(classified.threadRow)
          if (classified.isRepoptPrimary && !bucket.primarySessionId) {
            bucket.primarySessionId = classified.sid
            bucket.primaryTitle = classified.threadRow.title
          }
        }
        for (const [probedId, entry] of probedLaneThreads.entries()) {
          const b = byLane[entry.lane]
          if (b && !b.threads.some(t => t.id === probedId)) {
            b.threads.push(entry.threadRow)
          }
        }
        for (const id of probedNonLaneIds) {
          const matchedAny = Object.values(byLane).some(b => b.threads.some(t => t.id === id))
          if (!matchedAny) nonLane[id] = true
        }
        for (const lane of Object.keys(byLane)) {
          const b = byLane[lane]
          sortLaneThreads(b.threads)
          if (b.threads.length > 0) {
            b.primarySessionId = b.threads[0].id
            b.primaryTitle = b.threads[0].title
          }
        }
        if (Object.keys(byLane).length > 0) $laneSessionsByLane.set(byLane)
        if (hasSessionsArray && list.length > 0) $laneSessionsHydrated.set(true)
        $nonLaneSessionIds.set(nonLane)
        emitLaneDeckChanged()
        return byLane
      } catch {
        return $laneSessionsByLane.get()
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
    return ''
  }

  const resolveUnknownSessionLane = async sid => {
    const clean = str(sid).trim()
    if (!clean) return ''
    const plain = clean.includes(':') ? clean.split(':').pop() : clean
    if (!plain) return ''
    const existing = matchLaneForSessionId(clean)
    if (existing) return existing
    const curNonLane = $nonLaneSessionIds.get() || {}
    if (curNonLane[plain] || curNonLane[clean]) return ''
    if (probedUnknownSessions.has(plain)) return probedUnknownSessions.get(plain)
    const job = (async () => {
      try {
        const res = await callDesktopCoreApi(`/api/sessions/${encodeURIComponent(plain)}`, { timeoutMs: 6_000 })
        const row = res?.session && typeof res.session === 'object' ? res.session : res
        const rowId = str(row?.id || row?.session_id || '').trim()
        if (!rowId) return ''
        const classified = classifyLaneSessionRow(row)
        if (classified && classified.matchedLane) {
          const { matchedLane, threadRow } = classified
          const prevByLane = $laneSessionsByLane.get() || {}
          const prevBucket = prevByLane[matchedLane] || { primarySessionId: '', primaryTitle: '', threads: [] }
          probedLaneThreads.set(rowId, { lane: matchedLane, threadRow })
          probedNonLaneIds.delete(plain)
          probedNonLaneIds.delete(clean)
          const nextThreads = sortLaneThreads([
            threadRow,
            ...(Array.isArray(prevBucket.threads) ? prevBucket.threads.filter(t => t.id !== rowId) : [])
          ])
          $laneSessionsByLane.set({
            ...prevByLane,
            [matchedLane]: {
              primarySessionId: nextThreads[0].id,
              primaryTitle: nextThreads[0].title,
              threads: nextThreads
            }
          })
          const nowFocused = str(host.state?.focusedStoredSessionId?.get?.() || '').trim()
          const nowPlain = nowFocused.includes(':') ? nowFocused.split(':').pop() : nowFocused
          if ((nowPlain === plain || nowFocused === clean) && focusedSessionMatchesLoopsGateway()) {
            $laneDeckAutoHidden.set(false)
            if ($selectedLoopLane.get() !== matchedLane) {
              $selectedLoopLane.set(matchedLane)
              void fetchLoopView(matchedLane, { silent: true })
            }
          }
          emitLaneDeckChanged()
          return matchedLane
        }
        probedNonLaneIds.add(plain)
        probedNonLaneIds.add(clean)
        $nonLaneSessionIds.set({ ...($nonLaneSessionIds.get() || {}), [plain]: true, [clean]: true })
        const nowFocused = str(host.state?.focusedStoredSessionId?.get?.() || '').trim()
        const nowPlain = nowFocused.includes(':') ? nowFocused.split(':').pop() : nowFocused
        if ((nowPlain === plain || nowFocused === clean) && $laneDeckMode.get() !== 'portfolio') {
          $laneDeckAutoHidden.set(true)
        }
        emitLaneDeckChanged()
        return ''
      } catch {
        return ''
      } finally {
        probedUnknownSessions.delete(plain)
      }
    })()
    probedUnknownSessions.set(plain, job)
    return job
  }

  const openLaneHumanSession = async (sessionId, { fallbackExitRoute = true } = {}) => {
    const sid = str(sessionId).trim()
    const gw = str($loopsGateway.get() || routedGateway()).trim() || LOCAL
    if (sid && typeof host.openSession === 'function') {
      const route = routeFor({ gateway: gw, profile: 'default' }, routedGateway(), host.state.gateways?.get?.() ?? [])
      try {
        await host.openSession(sid, route ? { route } : {})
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

  const ensureLaneSessionInflight = new Map()

  const ensureLaneHumanSession = async laneKey => {
    const key = str(laneKey).trim()
    if (!key) return ''
    if (ensureLaneSessionInflight.has(key)) return ensureLaneSessionInflight.get(key)
    const job = (async () => {
      try {
        const spec = knownLaneSpecs().find(sp => sp.lane === key) || null
        const res = await ctx.rest(`/lanes/${encodeURIComponent(key)}/ensure-session`, loopsRestOpts({
          method: 'POST',
          timeoutMs: 15_000,
          body: {
            ...(spec?.repoPath ? { repo_path: spec.repoPath } : {}),
            ...(spec?.title ? { title: spec.title } : {})
          }
        }))
        const sid = str(res?.session_id || '').trim()
        if (!sid) return ''
        const title = str(res?.title || '').trim() || `repopt: ${key}`
        const prev = $laneSessionsByLane.get() || {}
        const prevBucket = prev[key] || { primarySessionId: '', primaryTitle: '', threads: [] }
        const threadRow = {
          id: sid,
          title,
          isRepoptPrimary: /^repopt:/i.test(title),
          lastActive: Date.now() / 1000,
          unread: false,
          running: false
        }
        const nextThreads = [
          threadRow,
          ...(Array.isArray(prevBucket.threads) ? prevBucket.threads.filter(t => t.id !== sid) : [])
        ]
        $laneSessionsByLane.set({
          ...prev,
          [key]: {
            primarySessionId: sid,
            primaryTitle: title,
            threads: nextThreads
          }
        })
        probedLaneThreads.set(sid, { lane: key, threadRow })
        emitLaneDeckChanged()
        return sid
      } catch (e) {
        log('ensureLaneHumanSession error', key, str(e?.message || e))
        return ''
      } finally {
        ensureLaneSessionInflight.delete(key)
      }
    })()
    ensureLaneSessionInflight.set(key, job)
    return job
  }

  const resolvePrimaryLaneSessionId = async (laneKey, { autoCreate = false } = {}) => {
    let map = $laneSessionsByLane.get() || {}
    if (str(map[laneKey]?.primarySessionId).trim()) return str(map[laneKey].primarySessionId).trim()
    map = await fetchLaneSessions({ silent: true })
    const fetched = str(map?.[laneKey]?.primarySessionId || '').trim()
    if (fetched) return fetched
    if (autoCreate) return ensureLaneHumanSession(laneKey)
    return ''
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
      const isStandingLaneChat = row => {
        if (isSyntheticOrAutomatedSession(row)) return false
        const source = str(row.source).trim().toLowerCase()
        const created = str(row.created_source || row.metadata?.created_source).trim().toLowerCase()
        if ((source === 'local' || !source ? created : source) !== 'desktop') return false
        const target = str(row.title).match(/^repopt:\s*(.+)$/i)?.[1]
        if (!target) return false

        const classified = classifyLaneSessionRow(row)
        const expectedLane = lane || classified?.matchedLane
        const spec = knownLaneSpecs().find(sp => sp.lane === expectedLane)
        return Boolean(expectedLane && [expectedLane, spec?.title].filter(Boolean).some(t => laneTitleKey(t) === laneTitleKey(target)))
      }
      let sid = ''
      if (owner && !isSyntheticOrAutomatedSession({ id: owner })) {
        let res
        try {
          res = await callDesktopCoreApi(`/api/sessions/${encodeURIComponent(owner)}`)
        } catch (e) {
          if (!/404|not found/i.test(str(e?.message || e))) throw e
        }
        const row = res?.session || res
        if (isStandingLaneChat(row)) {
          const classified = classifyLaneSessionRow(row)
          if (classified?.matchedLane && (!lane || classified.matchedLane === lane)) {
            lane = classified.matchedLane
            sid = owner
          }
        }
      }
      if (!lane) throw new Error('Cannot determine this card’s lane')
      if (!sid) {
        sid = await ensureLaneHumanSession(lane)
        if (sid) {
          // Older gateways can still return a cwd-only secondary thread.
          // Verify the actual session before opening it or replacing its draft.
          const res = await callDesktopCoreApi(`/api/sessions/${encodeURIComponent(sid)}`)
          if (!isStandingLaneChat(res?.session || res)) throw new Error('The lane chat is not a standing Desktop repopt session')
        }
      }
      if (!sid) throw new Error('Could not find or create the lane chat')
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
