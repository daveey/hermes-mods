import { host } from '@hermes/plugin-sdk'
import { summarizeSaturateResult } from './client-lane-model.js'
import { str } from './client-shared.js'

export function createLoopWork({
  ctx,
  $setupPreview,
  $setupPreviewLoading,
  $setupPreviewError,
  loopsRestOpts,
  $loopActionBusy,
  fetchLoops,
  $selectedLoopCampaign,
  fetchLoopView,
  $decidedSpecFiles,
  $selectedLoopLane,
  $expandedIdeaDetails,
  $expandedLaneMilestones
}, deferred) {
  const previewLoopBootstrap = async repoPath => {
    const rp = str(repoPath).trim()
    if (!rp) return null
    $setupPreviewLoading.set(true)
    $setupPreviewError.set('')
    try {
      const res = await ctx.rest('/loops/bootstrap/preview', loopsRestOpts({
        method: 'POST',
        timeoutMs: 15_000,
        body: { repo_path: rp }
      }))
      $setupPreview.set(res || null)
      return res
    } catch (e) {
      $setupPreviewError.set(str(e?.message || e))
      return null
    } finally {
      $setupPreviewLoading.set(false)
    }
  }

  const runLoopBootstrap = async ({ repo_path, lane = '', merge_mode = '' } = {}) => {
    const rp = str(repo_path).trim()
    if (!rp) return null
    $loopActionBusy.set('bootstrap')
    $setupPreviewError.set('')
    try {
      const body = { repo_path: rp }
      if (str(lane).trim()) body.lane = str(lane).trim()
      if (str(merge_mode).trim()) body.merge_mode = str(merge_mode).trim()
      const res = await ctx.rest('/loops/bootstrap', loopsRestOpts({
        method: 'POST',
        timeoutMs: 25_000,
        body
      }))
      await fetchLoops({ silent: true })
      const createdLane = str(res?.lane || lane || '').trim()
      if (createdLane) deferred.openLoopDetail(createdLane, 'progress')
      else deferred.openLoopsPortfolio()
      return res
    } catch (e) {
      $setupPreviewError.set(str(e?.message || e))
      host.notifyError?.(e, 'Could not bootstrap repo loop')
      return null
    } finally {
      $loopActionBusy.set('')
    }
  }

  const submitLoopIdea = async ({ lane = '', repo_path = '', title = '', priority = 'P2', create_github_issue = false } = {}) => {
    const cleanTitle = str(title).trim()
    if (!cleanTitle) return null
    $loopActionBusy.set('idea')
    try {
      const body = { title: cleanTitle, priority: str(priority || 'P2'), create_github_issue: Boolean(create_github_issue) }
      if (str(lane).trim()) body.lane = str(lane).trim()
      if (str(repo_path).trim()) body.repo_path = str(repo_path).trim()
      const res = await ctx.rest('/loops/idea', loopsRestOpts({
        method: 'POST',
        timeoutMs: 15_000,
        body
      }))
      if (str(lane).trim()) void fetchLoopView(lane, { campaign: $selectedLoopCampaign.get(), silent: true })
      return res
    } catch (e) {
      host.notifyError?.(e, 'Could not record idea')
      return null
    } finally {
      $loopActionBusy.set('')
    }
  }

  const runLoopDoctor = async ({ lane = '', repo_path = '', run_probes = true } = {}) => {
    $loopActionBusy.set('doctor')
    try {
      const body = { run_probes: Boolean(run_probes) }
      if (str(lane).trim()) body.lane = str(lane).trim()
      if (str(repo_path).trim()) body.repo_path = str(repo_path).trim()
      const res = await ctx.rest('/loops/doctor', loopsRestOpts({
        method: 'POST',
        timeoutMs: 30_000,
        body
      }))
      if (str(lane).trim()) void fetchLoopView(lane, { campaign: $selectedLoopCampaign.get(), silent: true })
      return res
    } catch (e) {
      host.notifyError?.(e, 'Could not run probes')
      return null
    } finally {
      $loopActionBusy.set('')
    }
  }

  const inFlightSpecKeys = new Set()

  const inFlightSpecByLane = new Map()

  const specRefreshTimers = new Map()

  const specRefreshPendingLanes = new Set()

  let storeDisposed = false

  const scheduleSpecDecisionRefresh = (laneKey) => {
    if (storeDisposed) return
    const lk = str(laneKey).trim()
    if (!lk) {
      void fetchLoops({ silent: true })
      return
    }
    if (!specRefreshPendingLanes.has(lk)) return
    const pendingInLane = inFlightSpecByLane.get(lk)
    if (pendingInLane && pendingInLane.size > 0) return
    const existingTimer = specRefreshTimers.get(lk)
    if (existingTimer) clearTimeout(existingTimer)
    const timer = setTimeout(() => {
      specRefreshTimers.delete(lk)
      if (storeDisposed) return
      specRefreshPendingLanes.delete(lk)
      void (async () => {
        const refreshed = await fetchLoopView(lk, { campaign: $selectedLoopCampaign.get(), silent: true })
        if (storeDisposed) return
        if (refreshed) {
          const stillPendingRefs = new Set()
          const pendingList = Array.isArray(refreshed?.pending_idea_approvals)
            ? refreshed.pending_idea_approvals
            : []
          for (const sp of pendingList) {
            const ref = str(sp?.file || sp?.path || sp?.spec_file || sp?.basename || sp?.id || '').trim().replace(/^\/+/, '')
            if (!ref) continue
            stillPendingRefs.add(`${lk}:${ref}`)
            stillPendingRefs.add(`${lk}:${ref.split('/').pop()}`)
          }
          const cur = { ...($decidedSpecFiles.get() || {}) }
          let changed = false
          const prefix = `${lk}:`
          for (const key of Object.keys(cur)) {
            if (!key.startsWith(prefix)) continue
            if (inFlightSpecKeys.has(key) || stillPendingRefs.has(key)) continue
            delete cur[key]
            changed = true
          }
          if (changed) $decidedSpecFiles.set(cur)
        }
        void fetchLoops({ silent: true })
      })()
    }, 250)
    specRefreshTimers.set(lk, timer)
  }

  const submitSpecDecision = async ({ lane = '', repo_path = '', spec_file = '', decision = 'approve', reason = '' } = {}) => {
    const rawRef = str(spec_file).trim().replace(/^\/+/, '')
    const sf = rawRef.split('/').pop()
    if (!rawRef || !sf) return null
    const laneKey = str(lane).trim()
    const optKey = `${laneKey}:${rawRef}`
    const optBaseKey = `${laneKey}:${sf}`
    if (inFlightSpecKeys.has(optKey) || inFlightSpecKeys.has(optBaseKey)) return null
    inFlightSpecKeys.add(optKey)
    inFlightSpecKeys.add(optBaseKey)
    if (laneKey) {
      let laneSet = inFlightSpecByLane.get(laneKey)
      if (!laneSet) {
        laneSet = new Set()
        inFlightSpecByLane.set(laneKey, laneSet)
      }
      laneSet.add(optKey)
      const existingTimer = specRefreshTimers.get(laneKey)
      if (existingTimer) {
        clearTimeout(existingTimer)
        specRefreshTimers.delete(laneKey)
      }
    }
    $decidedSpecFiles.set({ ...($decidedSpecFiles.get() || {}), [optKey]: decision, [optBaseKey]: decision })
    try {
      const body = { spec_file: rawRef, decision }
      if (laneKey) body.lane = laneKey
      if (str(repo_path).trim()) body.repo_path = str(repo_path).trim()
      if (str(reason).trim()) body.reason = str(reason).trim()
      const res = await ctx.rest('/loops/spec-decision', loopsRestOpts({
        method: 'POST',
        timeoutMs: 15_000,
        body
      }))
      if (laneKey) specRefreshPendingLanes.add(laneKey)
      const verb = decision === 'approve' ? 'Approved' : (decision === 'defer' || decision === 'backlog' ? 'Moved to backlog' : 'Rejected')
      host.notify?.(`${verb}: ${sf.replace(/\.md$/i, '')}`)
      return res
    } catch (e) {
      const cur = { ...($decidedSpecFiles.get() || {}) }
      delete cur[optKey]
      delete cur[optBaseKey]
      $decidedSpecFiles.set(cur)
      host.notifyError?.(e, `Could not ${decision} idea/spec`)
      return null
    } finally {
      inFlightSpecKeys.delete(optKey)
      inFlightSpecKeys.delete(optBaseKey)
      if (laneKey) {
        const laneSet = inFlightSpecByLane.get(laneKey)
        if (laneSet) {
          laneSet.delete(optKey)
          if (laneSet.size === 0) inFlightSpecByLane.delete(laneKey)
        }
      }
      scheduleSpecDecisionRefresh(laneKey)
    }
  }

  let saturateInflight = null

  const saturateLoops = async ({ lane = '' } = {}) => {
    if (saturateInflight) return saturateInflight
    const laneKey = str(lane).trim()
    const busyKey = laneKey ? `saturate:${laneKey}` : 'saturate:all'
    $loopActionBusy.set(busyKey)
    const run = (async () => {
      try {
        const body = laneKey ? { lane: laneKey } : {}
        const res = await ctx.rest('/loops/saturate', loopsRestOpts({
          method: 'POST',
          timeoutMs: 50_000,
          body
        }))
        const refreshes = [fetchLoops({ silent: true, force: true })]
        const selLane = str($selectedLoopLane.get()).trim()
        if (selLane && (!laneKey || selLane === laneKey)) {
          refreshes.push(fetchLoopView(selLane, { campaign: $selectedLoopCampaign.get(), silent: true }))
        }
        await Promise.allSettled(refreshes)
        const summary = summarizeSaturateResult(res, laneKey)
        if (summary) host.notify?.(summary)
        return res
      } catch (e) {
        host.notifyError?.(e, laneKey ? `Could not refill ${laneKey}` : 'Could not saturate starved lanes')
        return null
      } finally {
        saturateInflight = null
        $loopActionBusy.set('')
      }
    })()
    saturateInflight = run
    return run
  }

  const toggleIdeaDetails = ideaKey => {
    const key = str(ideaKey).trim()
    if (!key) return
    const cur = $expandedIdeaDetails.get() || {}
    $expandedIdeaDetails.set({ ...cur, [key]: !cur[key] })
  }

  const toggleLaneMilestone = milestoneKey => {
    const key = str(milestoneKey).trim()
    if (!key) return
    const cur = $expandedLaneMilestones.get() || {}
    $expandedLaneMilestones.set({ ...cur, [key]: !cur[key] })
  }

  const disableSpecRefresh = () => {
    storeDisposed = true
  }

  const clearSpecRefreshes = () => {
    for (const timer of specRefreshTimers.values()) clearTimeout(timer)
    specRefreshTimers.clear()
    specRefreshPendingLanes.clear()
    inFlightSpecKeys.clear()
    inFlightSpecByLane.clear()
  }

  return {
    clearSpecRefreshes,
    disableSpecRefresh,
    previewLoopBootstrap,
    runLoopBootstrap,
    runLoopDoctor,
    saturateLoops,
    submitLoopIdea,
    submitSpecDecision,
    toggleIdeaDetails,
    toggleLaneMilestone
  }
}
