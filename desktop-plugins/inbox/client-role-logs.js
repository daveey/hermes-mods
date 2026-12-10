import { host } from '@hermes/plugin-sdk'
import { currentHashPath } from './client-desktop-layout.js'
import { uuid } from './client-feeds.js'
import {
  ROLE_LOG_PATH,
  firstLine,
  log,
  str
} from './client-shared.js'

export function createRoleLogs({
  ctx,
  $selectedLoopCampaign,
  $loopActionBusy,
  loopsRestOpts,
  fetchLoops,
  fetchLoopView,
  triggerLaneGuardian,
  runLoopDoctor,
  saturateLoops,
  callDesktopCoreApi,
  setLaneDeckSection,
  $roleLogInspector,
  $selectedLoopLane,
  $loopViewByLane,
  $lastSessionRoute,
  $laneSessionsByLane,
  openLaneHumanSession
}) {
  const toApiLogRole = roleKey => {
    const r = str(roleKey).trim().toLowerCase()
    if (r === 'retro_probes' || r === 'retro_hygiene') return 'retro'
    if (r === 'critic_promoter') return 'promoter'
    if (['accelerate', 'scout', 'retro', 'probes', 'critic', 'promoter', 'builder', 'judge', 'vetter', 'all'].includes(r)) return r
    return 'all'
  }

  const normalizeLogEntries = entries => {
    const arr = Array.isArray(entries) ? entries : []
    return arr.filter(e => e && typeof e === 'object' && str(e.text).trim()).map((e, idx) => ({
      id: `entry-${idx}`,
      role: e.kind === 'tool' || e.kind === 'mutation' ? 'tool_call' : 'assistant',
      timestamp: e.at || null,
      text: str(e.text).length > 1600 ? `${str(e.text).slice(0, 1600)}…` : str(e.text)
    }))
  }

  const triggerLaneRole = async (lane, role) => {
    const laneKey = str(lane).trim()
    const roleKey = str(role).trim().toLowerCase()
    if (!laneKey || !roleKey) return null
    $loopActionBusy.set(`trigger-role:${laneKey}:${roleKey}`)
    try {
      const apiTriggerRole = (roleKey === 'retro_probes' || roleKey === 'retro_hygiene') ? 'retro' : roleKey
      if (['accelerate', 'scout', 'retro', 'probes'].includes(apiTriggerRole)) {
        try {
          const res = await ctx.rest(`/lanes/${encodeURIComponent(laneKey)}/trigger-role`, loopsRestOpts({
            method: 'POST',
            timeoutMs: 25_000,
            body: { role: apiTriggerRole, idempotency_key: uuid() }
          }))
          await Promise.allSettled([
            fetchLoopView(laneKey, { campaign: $selectedLoopCampaign.get(), silent: true }),
            fetchLoops({ silent: true, force: true })
          ])
          host.notify?.({ kind: 'success', message: `Triggered ${apiTriggerRole} on ${laneKey}` })
          return res
        } catch (err) {
          if (!/404|405|not found/i.test(str(err?.message || err))) throw err
        }
      }
      if (roleKey === 'accelerate') return await triggerLaneGuardian(laneKey, 'accelerate')
      if (roleKey === 'retro' || roleKey === 'retro_probes' || roleKey === 'retro_hygiene') return await triggerLaneGuardian(laneKey, 'retro')
      if (roleKey === 'judge' || roleKey === 'vetter') return await runLoopDoctor({ lane: laneKey, run_probes: true })
      return await saturateLoops({ lane: laneKey })
    } catch (e) {
      host.notifyError?.(e, `Could not trigger ${roleKey}`)
      return null
    } finally {
      $loopActionBusy.set('')
    }
  }

  const normalizeTranscriptMessages = rawMsgs => {
    const arr = Array.isArray(rawMsgs) ? rawMsgs : []
    const out = []
    for (const m of arr) {
      if (!m || typeof m !== 'object') continue
      const role = str(m.role || 'assistant').toLowerCase()
      if (role === 'system') continue
      const content = str(m.content || m.text || '').trim()
      const tcs = Array.isArray(m.tool_calls) ? m.tool_calls : []
      if (tcs.length > 0) {
        const callSummary = tcs.map(tc => {
          const fn = str(tc?.function?.name || tc?.name || 'tool')
          let argPreview = str(tc?.function?.arguments || '')
          try {
            const parsed = JSON.parse(argPreview)
            argPreview = str(parsed.command || parsed.query || parsed.path || argPreview)
          } catch {}
          return `${fn}: ${firstLine(argPreview).slice(0, 140)}`
        }).join('\n')
        out.push({
          id: str(m.id || m.message_uid || out.length),
          role: 'tool_call',
          timestamp: m.timestamp || null,
          text: content ? `${content}\n${callSummary}` : callSummary
        })
        continue
      }
      if (!content) continue
      out.push({
        id: str(m.id || m.message_uid || out.length),
        role,
        timestamp: m.timestamp || null,
        text: content.length > 1600 ? `${content.slice(0, 1600)}…` : content
      })
    }
    return out
  }

  const fetchRunTranscript = async (laneKey, runObj, roleKey = 'all') => {
    if (!runObj) return []
    if (Array.isArray(runObj.entries) && runObj.entries.length > 0) {
      return normalizeLogEntries(runObj.entries)
    }
    if (Array.isArray(runObj.messages) && runObj.messages.length > 0) {
      return normalizeTranscriptMessages(runObj.messages)
    }
    const sid = str(runObj.session_id || runObj.working_session_id || '').trim()
    const apiLogRole = toApiLogRole(roleKey || runObj.role || 'all')
    if (sid) {
      try {
        const qs = new URLSearchParams({ role: apiLogRole, session_id: sid, limit: '80' })
        const res = await ctx.rest(`/lanes/${encodeURIComponent(laneKey)}/role-logs?${qs.toString()}`, loopsRestOpts({ timeoutMs: 10_000 }))
        if (Array.isArray(res?.entries) && res.entries.length > 0) return normalizeLogEntries(res.entries)
        if (Array.isArray(res?.messages) && res.messages.length > 0) return normalizeTranscriptMessages(res.messages)
        if (Array.isArray(res?.transcript) && res.transcript.length > 0) return normalizeTranscriptMessages(res.transcript)
      } catch {}
    }
    if (sid) {
      try {
        const res = await callDesktopCoreApi(`/api/sessions/${encodeURIComponent(sid)}/messages?limit=40`, { timeoutMs: 10_000 })
        if (Array.isArray(res?.messages) && res.messages.length > 0) return normalizeTranscriptMessages(res.messages)
      } catch {}
    }
    const fallbackLines = [
      runObj.title ? `Task: ${runObj.title}` : '',
      runObj.status ? `Status: ${runObj.status}${runObj.worker_id ? ` · worker: ${runObj.worker_id}` : ''}` : '',
      runObj.summary ? `Summary: ${runObj.summary}` : '',
      runObj.numerical_summary ? `Metrics: ${JSON.stringify(runObj.numerical_summary)}` : ''
    ].filter(Boolean)
    return fallbackLines.length > 0
      ? [{ id: 'summary', role: 'assistant', timestamp: runObj.started_at || runObj.at || null, text: fallbackLines.join('\n') }]
      : [{ id: 'empty', role: 'assistant', timestamp: null, text: 'No transcript turns recorded yet for this run.' }]
  }

  const openRoleSessionLogs = async (lane, role, { runId = null, wide = false, label = '' } = {}) => {
    const laneKey = str(lane || $selectedLoopLane.get() || '').trim()
    const roleKey = str(role || 'builder').trim()
    if (!laneKey) return null
    const roleTitle = str(label || roleKey).trim()
    $roleLogInspector.set({
      lane: laneKey,
      role: roleKey,
      label: roleTitle,
      loading: true,
      error: '',
      runs: [],
      selectedRunId: runId,
      transcriptByRun: {}
    })
    if (wide) host.navigate?.(ROLE_LOG_PATH)
    else setLaneDeckSection('ops', true)
    try {
      let runs = []
      let initialEntriesBySession = {}
      const apiLogRole = toApiLogRole(roleKey)
      try {
        const res = await ctx.rest(`/lanes/${encodeURIComponent(laneKey)}/role-logs?role=${encodeURIComponent(apiLogRole)}&limit=80`, loopsRestOpts({ timeoutMs: 10_000 }))
        if (Array.isArray(res?.runs)) runs = res.runs
        else if (Array.isArray(res?.items)) runs = res.items
        if (res?.session_id && Array.isArray(res?.entries) && res.entries.length > 0) {
          initialEntriesBySession[str(res.session_id)] = normalizeLogEntries(res.entries)
        }
      } catch (err) {
        if (!/404|405|not found/i.test(str(err?.message || err))) {
          log('role-logs endpoint fallback', str(err?.message || err))
        }
      }
      if (!runs.length) {
        const vw = $loopViewByLane.get()?.[laneKey] || {}
        const tl = Array.isArray(vw.role_timeline) ? vw.role_timeline : []
        const roleRow = tl.find(r => str(r?.role) === roleKey) || null
        const ticks = Array.isArray(roleRow?.ticks_12h) ? roleRow.ticks_12h : []
        const activeCards = Array.isArray(vw.active) ? vw.active : []
        for (const t of [...ticks].reverse()) {
          const rid = str(t.run_id || t.session_id || t.card_id || `tick-${t.at}`).trim()
          const cardMatch = activeCards.find(c => str(c.card_id) === str(t.card_id) || str(c.lease?.run_id || '') === rid) || null
          runs.push({
            id: rid,
            run_id: str(t.run_id || ''),
            session_id: str(t.session_id || cardMatch?.working_session_id || (t.card_id ? `card_sess_${t.card_id}` : '')),
            card_id: str(t.card_id || cardMatch?.card_id || ''),
            title: str(t.title || cardMatch?.title || `${roleTitle} run`),
            status: str(t.status || 'done'),
            started_at: t.at || null,
            numerical_summary: t.numerical_summary || null
          })
        }
        // Also discover recent cron/automated sessions for this lane from /api/sessions
        try {
          const sessRes = await callDesktopCoreApi('/api/sessions?limit=35', { timeoutMs: 8_000 })
          const allSess = Array.isArray(sessRes?.sessions) ? sessRes.sessions : []
          for (const s of allSess) {
            const stitle = str(s?.title || '').trim()
            const scwd = str(s?.cwd || '').trim().replace(/\/+$/, '')
            const sid = str(s?.id || '').trim()
            if (!sid) continue
            const matchesLane = stitle.toLowerCase().includes(`repo-manager-${laneKey.toLowerCase()}`)
              || scwd.endsWith(`/${laneKey}`)
            const isAutoOrCron = Boolean(s?.automated) || str(s?.source || '') === 'cron' || /^repo-manager-/i.test(stitle)
            if (matchesLane && isAutoOrCron && !runs.some(r => r.session_id === sid || r.id === sid)) {
              runs.push({
                id: sid,
                run_id: sid,
                session_id: sid,
                title: stitle || `repo-manager-${laneKey}`,
                status: str(s?.outcome?.kind || 'done'),
                started_at: s?.started_at || s?.last_active || null,
                summary: str(s?.preview || '').slice(0, 220)
              })
            }
          }
        } catch {}
      }
      const chosenId = (runId && runs.some(r => str(r.id || r.run_id || r.session_id) === str(runId)))
        ? str(runId)
        : str(runs[0]?.id || runs[0]?.run_id || runs[0]?.session_id || '')
      const chosenRun = runs.find(r => str(r.id || r.run_id || r.session_id) === chosenId) || runs[0] || null
      const chosenSid = str(chosenRun?.session_id || '')
      const transcript = (chosenSid && initialEntriesBySession[chosenSid])
        ? initialEntriesBySession[chosenSid]
        : (chosenRun ? await fetchRunTranscript(laneKey, chosenRun, roleKey) : [])
      const nextState = {
        lane: laneKey,
        role: roleKey,
        label: roleTitle,
        loading: false,
        error: '',
        runs,
        selectedRunId: chosenId || null,
        transcriptByRun: chosenId ? { [chosenId]: transcript } : {}
      }
      $roleLogInspector.set(nextState)
      return nextState
    } catch (e) {
      $roleLogInspector.set({
        lane: laneKey,
        role: roleKey,
        label: roleTitle,
        loading: false,
        error: str(e?.message || e),
        runs: [],
        selectedRunId: null,
        transcriptByRun: {}
      })
      return null
    }
  }

  const selectRoleSessionRun = async runId => {
    const cur = $roleLogInspector.get()
    const rid = str(runId).trim()
    if (!cur || !rid) return
    if (cur.transcriptByRun?.[rid]) {
      $roleLogInspector.set({ ...cur, selectedRunId: rid })
      return
    }
    $roleLogInspector.set({ ...cur, selectedRunId: rid, loading: true })
    const runObj = (cur.runs || []).find(r => str(r.id || r.run_id || r.session_id) === rid) || null
    const transcript = await fetchRunTranscript(cur.lane, runObj, cur.role)
    const latest = $roleLogInspector.get()
    if (!latest || latest.lane !== cur.lane || latest.role !== cur.role) return
    $roleLogInspector.set({
      ...latest,
      loading: false,
      selectedRunId: rid,
      transcriptByRun: { ...(latest.transcriptByRun || {}), [rid]: transcript }
    })
  }

  const closeRoleSessionLogs = () => {
    $roleLogInspector.set(null)
    if (currentHashPath() === ROLE_LOG_PATH) {
      host.navigate?.(str($lastSessionRoute.get() || '/').trim() || '/')
    }
  }

  const openRoleLogWide = () => {
    if (!$roleLogInspector.get()) return
    host.navigate?.(ROLE_LOG_PATH)
  }

  const returnFromRoleLogToChat = () => {
    const cur = $roleLogInspector.get()
    const laneKey = str(cur?.lane || $selectedLoopLane.get() || '').trim()
    const cachedSid = laneKey ? str($laneSessionsByLane.get()?.[laneKey]?.primarySessionId || '').trim() : ''
    if (cachedSid) {
      void openLaneHumanSession(cachedSid)
      return
    }
    host.navigate?.(str($lastSessionRoute.get() || '/').trim() || '/')
  }

  return {
    closeRoleSessionLogs,
    openRoleLogWide,
    openRoleSessionLogs,
    returnFromRoleLogToChat,
    selectRoleSessionRun,
    triggerLaneRole
  }
}
