import { host } from '@hermes/plugin-sdk'
import { str } from './client-shared.js'

export function createLoopGuardian({
  $loopsData,
  $loopViewByLane,
  $selectedLoopLane,
  $selectedLoopCampaign,
  fetchLoops,
  fetchLoopView,
  ctx,
  $loopActionBusy,
  loopsRestOpts
}) {
  const patchLaneGuardianCache = (laneKey, patch) => {
    if (!laneKey || !patch || typeof patch !== 'object' || Object.keys(patch).length === 0) return
    const curData = $loopsData.get() || {}
    const patchList = arr => Array.isArray(arr)
      ? arr.map(item => (item && str(item.lane || item.name) === laneKey ? { ...item, ...patch } : item))
      : []
    const curAurora = (curData.aurora_lanes && typeof curData.aurora_lanes === 'object') ? curData.aurora_lanes : {}
    const nextAurora = laneKey in curAurora && curAurora[laneKey] && typeof curAurora[laneKey] === 'object'
      ? { ...curAurora, [laneKey]: { ...curAurora[laneKey], ...patch } }
      : curAurora
    $loopsData.set({
      ...curData,
      loops: patchList(curData.loops),
      project_role_mixes: patchList(curData.project_role_mixes),
      lanes_without_loop: patchList(curData.lanes_without_loop),
      aurora_lanes: nextAurora
    })
    const curViews = $loopViewByLane.get() || {}
    if (curViews[laneKey] && typeof curViews[laneKey] === 'object') {
      const prevView = curViews[laneKey]
      const prevGuardian = (prevView.guardian && typeof prevView.guardian === 'object') ? prevView.guardian : {}
      const prevSummary = (prevView.lane_summary && typeof prevView.lane_summary === 'object') ? prevView.lane_summary : {}
      $loopViewByLane.set({
        ...curViews,
        [laneKey]: {
          ...prevView,
          guardian: { ...prevGuardian, ...patch },
          lane_summary: { ...prevSummary, ...patch }
        }
      })
    }
  }

  const extractGuardianPatch = res => {
    const laneObj = (res && typeof res.lane === 'object' && res.lane) ? res.lane : (res && typeof res === 'object' ? res : {})
    const patch = {}
    for (const k of ['guardian_mode', 'guardian_mode_set_by', 'guardian_mode_set_at', 'guardian_state', 'guardian_updated_at']) {
      if (k in laneObj) patch[k] = laneObj[k]
      else if (res && typeof res === 'object' && k in res) patch[k] = res[k]
    }
    return patch
  }

  const refreshGuardianLane = laneKey => {
    const refreshes = [fetchLoops({ silent: true })]
    if ($selectedLoopLane.get() === laneKey) {
      refreshes.push(fetchLoopView(laneKey, { campaign: $selectedLoopCampaign.get(), silent: true }))
    }
    void Promise.allSettled(refreshes)
  }

  const updateLaneGuardian = async (lane, payload = {}) => {
    const laneKey = str(lane).trim()
    if (!laneKey) return null
    const prevLoopsData = $loopsData.get()
    const prevViews = $loopViewByLane.get()
    const optimisticPatch = {}
    if (payload && typeof payload === 'object') {
      if (payload.guardian_mode !== undefined) optimisticPatch.guardian_mode = str(payload.guardian_mode).trim().toLowerCase()
      if (payload.guardian_state && typeof payload.guardian_state === 'object') optimisticPatch.guardian_state = payload.guardian_state
    }
    if (Object.keys(optimisticPatch).length > 0) patchLaneGuardianCache(laneKey, optimisticPatch)
    $loopActionBusy.set(`guardian:${laneKey}`)
    try {
      const res = await ctx.rest(`/loops/lanes/${encodeURIComponent(laneKey)}/guardian`, loopsRestOpts({
        method: 'PUT',
        timeoutMs: 12_000,
        body: payload
      }))
      const serverPatch = extractGuardianPatch(res)
      if (Object.keys(serverPatch).length > 0) patchLaneGuardianCache(laneKey, serverPatch)
      refreshGuardianLane(laneKey)
      return res
    } catch (e) {
      $loopsData.set(prevLoopsData)
      $loopViewByLane.set(prevViews)
      host.notifyError?.(e, 'Could not update lane guardian')
      throw e
    } finally {
      $loopActionBusy.set('')
    }
  }

  const triggerLaneGuardian = async (lane, kind) => {
    const laneKey = str(lane).trim()
    const k = str(kind).trim().toLowerCase()
    if (!laneKey || !k) return null
    $loopActionBusy.set(`guardian-trigger:${laneKey}:${k}`)
    try {
      const res = await ctx.rest(`/loops/lanes/${encodeURIComponent(laneKey)}/guardian/trigger`, loopsRestOpts({
        method: 'POST',
        timeoutMs: 12_000,
        body: { kind: k }
      }))
      const serverPatch = extractGuardianPatch(res)
      if (Object.keys(serverPatch).length > 0) patchLaneGuardianCache(laneKey, serverPatch)
      refreshGuardianLane(laneKey)
      return res
    } catch (e) {
      host.notifyError?.(e, `Could not trigger guardian ${k}`)
      throw e
    } finally {
      $loopActionBusy.set('')
    }
  }

  const applyGuardianSuggestion = async (lane, suggestionId) => {
    const laneKey = str(lane).trim()
    const sid = str(suggestionId).trim()
    if (!laneKey || !sid) return null
    $loopActionBusy.set(`guardian-suggestion:${laneKey}:${sid}`)
    try {
      const res = await ctx.rest(
        `/loops/lanes/${encodeURIComponent(laneKey)}/guardian/suggestions/${encodeURIComponent(sid)}/apply`,
        loopsRestOpts({ method: 'POST', timeoutMs: 12_000, body: {} })
      )
      const serverPatch = extractGuardianPatch(res)
      if (Object.keys(serverPatch).length > 0) patchLaneGuardianCache(laneKey, serverPatch)
      refreshGuardianLane(laneKey)
      return res
    } catch (e) {
      host.notifyError?.(e, 'Could not apply guardian suggestion')
      throw e
    } finally {
      $loopActionBusy.set('')
    }
  }

  const dismissGuardianSuggestion = async (lane, suggestionId) => {
    const laneKey = str(lane).trim()
    const sid = str(suggestionId).trim()
    if (!laneKey || !sid) return null
    $loopActionBusy.set(`guardian-suggestion:${laneKey}:${sid}`)
    try {
      const res = await ctx.rest(
        `/loops/lanes/${encodeURIComponent(laneKey)}/guardian/suggestions/${encodeURIComponent(sid)}/dismiss`,
        loopsRestOpts({ method: 'POST', timeoutMs: 12_000, body: {} })
      )
      const serverPatch = extractGuardianPatch(res)
      if (Object.keys(serverPatch).length > 0) patchLaneGuardianCache(laneKey, serverPatch)
      refreshGuardianLane(laneKey)
      return res
    } catch (e) {
      host.notifyError?.(e, 'Could not dismiss guardian suggestion')
      throw e
    } finally {
      $loopActionBusy.set('')
    }
  }

  return {
    applyGuardianSuggestion,
    dismissGuardianSuggestion,
    triggerLaneGuardian,
    updateLaneGuardian
  }
}
