import { host } from '@hermes/plugin-sdk'
import { resolveRolePolicyState } from './client-role-policy.js'
import { str } from './client-shared.js'

export function createLaneControls({
  ctx,
  $localRoleOverrides,
  $loopsData,
  $selectedLoopLane,
  $selectedLoopCampaign,
  $loopViewByLane,
  $loopActionBusy,
  loopsRestOpts,
  fetchLoops,
  fetchLoopView,
  $localThrottleOverrides,
  nextThrottleOverrideToken,
  updateLoopGovernor,
  laneWriteTokens,
  beginLaneControl,
  acknowledgeLaneControl
}) {
  const updateLaneRolePolicy = async (lane, payload = {}) => {
    const laneKey = str(lane).trim()
    if (!laneKey) return null
    $loopActionBusy.set(`role-policy:${laneKey}`)
    try {
      const res = await ctx.rest(`/loops/lanes/${encodeURIComponent(laneKey)}/role-policy`, loopsRestOpts({
        method: 'PUT',
        timeoutMs: 12_000,
        body: payload
      }))
      const laneObj = (res && typeof res.lane === 'object' && res.lane) ? res.lane : (res && typeof res === 'object' ? res : {})
      const policyPatch = {}
      for (const k of ['role_policy', 'effective_role_policy', 'role_policy_set_by', 'role_policy_set_at', 'role_policy_expires_at']) {
        if (k in laneObj) policyPatch[k] = laneObj[k]
        else if (res && typeof res === 'object' && k in res) policyPatch[k] = res[k]
      }
      if (Object.keys(policyPatch).length > 0) {
        const curData = $loopsData.get() || {}
        const patchLaneList = arr => Array.isArray(arr)
          ? arr.map(item => (item && str(item.lane || item.name) === laneKey ? { ...item, ...policyPatch } : item))
          : []
        $loopsData.set({
          ...curData,
          loops: patchLaneList(curData.loops),
          project_role_mixes: patchLaneList(curData.project_role_mixes),
          lanes_without_loop: patchLaneList(curData.lanes_without_loop)
        })
        const curViews = $loopViewByLane.get() || {}
        if (curViews[laneKey] && typeof curViews[laneKey] === 'object') {
          const prevView = curViews[laneKey]
          const prevTel = (prevView.telemetry && typeof prevView.telemetry === 'object') ? prevView.telemetry : {}
          const prevRr = (prevTel.rolesAndRoi && typeof prevTel.rolesAndRoi === 'object') ? prevTel.rolesAndRoi : {}
          $loopViewByLane.set({
            ...curViews,
            [laneKey]: {
              ...prevView,
              telemetry: {
                ...prevTel,
                rolesAndRoi: { ...prevRr, ...policyPatch }
              }
            }
          })
        }
      }
      // Clear dial-backed local role overrides on preset/policy save so newly applied presets are never masked
      const curOv = $localRoleOverrides.get() || {}
      const nextOv = { ...curOv }
      let ovChanged = false
      for (const k of Object.keys(nextOv)) {
        if (k.startsWith(`${laneKey}:`)) {
          const rName = k.slice(laneKey.length + 1)
          if (rName !== 'critic_promoter' && rName !== 'vetter') {
            delete nextOv[k]
            ovChanged = true
          }
        }
      }
      if (ovChanged) $localRoleOverrides.set(nextOv)
      const refreshes = [fetchLoops({ silent: true })]
      if ($selectedLoopLane.get() === laneKey) {
        refreshes.push(fetchLoopView(laneKey, { campaign: $selectedLoopCampaign.get(), silent: true }))
      }
      void Promise.allSettled(refreshes)
      return res
    } catch (e) {
      host.notifyError?.(e, 'Could not update role policy')
      throw e
    } finally {
      $loopActionBusy.set('')
    }
  }

  const ROLE_TO_DIAL_KEY = {
    accelerate: 'accelerate',
    scout: 'discover',
    builder: 'build',
    judge: 'judge',
    retro_probes: 'retro_hygiene',
    retro: 'retro_hygiene'
  }

  const mapRoleOptionToLevel = (role, optionLabel) => {
    const opt = str(optionLabel).trim().toLowerCase()
    if (!opt || opt === 'off' || opt === 'paused') return { level: 'off', limitUsd: null }
    if (role === 'critic_promoter') {
      if (opt.includes('ask')) return { level: 'low', limitUsd: 'ask_all' }
      if (opt.includes('30')) return { level: 'high', limitUsd: 30 }
      if (opt.includes('15')) return { level: 'med', limitUsd: 15 }
      return { level: 'low', limitUsd: 5 }
    }
    if (role === 'vetter') {
      if (opt.includes('conserv')) return { level: 'low', limitUsd: 'ask_all' }
      if (opt.includes('auton')) return { level: 'high', limitUsd: 30 }
      return { level: 'med', limitUsd: 15 }
    }
    if (['2h', '6h·10%', 'floor', 'specs', '40c·4h', 'low'].includes(opt)) return { level: 'low', limitUsd: null }
    if (['1h', '2h·20%', 'steady', 'risk-tier', '25c·2h', 'med'].includes(opt)) return { level: 'med', limitUsd: null }
    if (['30m', '30m·30%', 'burst', 'every pr', '15c·1h', 'high'].includes(opt)) return { level: 'high', limitUsd: null }
    return { level: 'med', limitUsd: null }
  }

  const setLaneRoleFrequency = async (lane, role, optionLabel, { ttlSeconds = null } = {}) => {
    const laneKey = str(lane).trim()
    const roleKey = str(role).trim()
    const opt = str(optionLabel).trim()
    if (!laneKey || !roleKey || !opt) return null
    const ovKey = `${laneKey}:${roleKey}`
    const prevOv = $localRoleOverrides.get() || {}
    $localRoleOverrides.set({ ...prevOv, [ovKey]: opt })
    const { level, limitUsd } = mapRoleOptionToLevel(roleKey, opt)
    $loopActionBusy.set(`role-freq:${ovKey}`)
    try {
      try {
        const dialKeyForApi = ROLE_TO_DIAL_KEY[roleKey]
        const ttlInt = ttlSeconds != null && Number(ttlSeconds) > 0 ? Math.round(Number(ttlSeconds)) : null
        const apiBody = (roleKey === 'critic_promoter' || roleKey === 'vetter')
          ? {
              approval_overrides: {
                [roleKey]: {
                  limit_usd: limitUsd === 'ask_all' ? 'ask_all' : Number(limitUsd || 5),
                  ...(ttlInt ? { ttl_seconds: ttlInt } : {})
                }
              }
            }
          : {
              dials: { [dialKeyForApi || 'build']: level },
              ...(ttlInt ? { ttl_seconds: ttlInt } : {})
            }
        const res = await ctx.rest(`/lanes/${encodeURIComponent(laneKey)}/role-frequency`, loopsRestOpts({
          method: 'PUT',
          timeoutMs: 25_000,
          body: apiBody
        }))
        void Promise.allSettled([
          fetchLoopView(laneKey, { campaign: $selectedLoopCampaign.get(), silent: true }),
          fetchLoops({ silent: true })
        ])
        return res
      } catch (err) {
        if (!/404|405|not found/i.test(str(err?.message || err))) throw err
      }
      // Fallback to live /loops/lanes/{lane}/role-policy (and governor pause/resume symmetry when builder changes, without clobbering max_concurrent_runs to 0)
      const ld = $loopsData.get() || {}
      const lp = (Array.isArray(ld.loops) ? ld.loops : []).find(l => str(l.lane) === laneKey) || {}
      const curState = resolveRolePolicyState(lp.role_policy, lp.effective_role_policy, ld.role_policy_presets)
      if (roleKey === 'builder') {
        const curThrotMap = $localThrottleOverrides.get() || {}
        const curThrot = curThrotMap[laneKey] || null
        if (level === 'off') {
          const pauseEntry = { token: nextThrottleOverrideToken(), mode: 'pause', paused: true }
          $localThrottleOverrides.set({
            ...curThrotMap,
            [laneKey]: pauseEntry
          })
          await updateLoopGovernor(laneKey, { paused: true, reason: 'role_builder_paused' })
        } else {
          const wasPaused = Boolean(curThrot?.paused)
            || Boolean(lp.paused)
            || str(lp.status).toLowerCase() === 'paused'
            || str(curState.dials?.build).toLowerCase() === 'off'
          if (wasPaused) {
            const nextMap = { ...curThrotMap }
            delete nextMap[laneKey]
            $localThrottleOverrides.set(nextMap)
            await updateLoopGovernor(laneKey, {
              paused: false,
              ...(level === 'high' ? { max_concurrent_runs: Math.max(16, Number(lp.max_concurrent_runs) || 16), ttl_seconds: Number(ttlSeconds) || 7200 } : {}),
              reason: 'role_builder_resumed'
            })
          }
        }
      }
      const dialKey = ROLE_TO_DIAL_KEY[roleKey]
      if (dialKey) {
        const nextDials = { ...curState.dials, [dialKey]: level }
        return await updateLaneRolePolicy(laneKey, {
          dials: nextDials,
          ...(ttlSeconds ? { ttl_seconds: Number(ttlSeconds) } : {})
        })
      }
      return { ok: true, local: true }
    } catch (e) {
      $localRoleOverrides.set(prevOv)
      host.notifyError?.(e, `Could not update ${roleKey} frequency`)
      // Reconcile with server state in case CP committed the update before the response timed out.
      void Promise.allSettled([
        fetchLoopView(laneKey, { campaign: $selectedLoopCampaign.get(), silent: true }),
        fetchLoops({ silent: true })
      ])
      return null
    } finally {
      $loopActionBusy.set('')
    }
  }

  const setLaneThrottle = async (lane, { mode = 'pin', maxConcurrentRuns = null, paused = false, ttlSeconds = null, restoreCap = null } = {}) => {
    const laneKey = str(lane).trim()
    if (!laneKey) return null
    cancelThrottleSlider(laneKey)
    const prevOv = $localThrottleOverrides.get() || {}
    let nextCap = maxConcurrentRuns != null ? Number(maxConcurrentRuns) : undefined
    let nextPaused = Boolean(paused)
    let nextTtl = ttlSeconds != null && Number(ttlSeconds) > 0 ? Number(ttlSeconds) : null
    let reason = 'operator_governor'
    let actor = undefined
    if (mode === 'auto') {
      nextCap = restoreCap != null && Number(restoreCap) > 0 ? Number(restoreCap) : undefined
      nextPaused = false
      nextTtl = null
      reason = 'operator_auto_elastic'
      actor = 'repopt:saturate-restore'
    } else if (mode === 'pause') {
      nextCap = undefined
      nextPaused = true
      reason = 'operator_pause'
    } else if (mode === 'resume') {
      nextCap = undefined
      nextPaused = false
      reason = 'operator_resume'
    } else if (mode === 'burst') {
      nextCap = nextCap != null && nextCap > 0 ? nextCap : 20
      nextPaused = false
      nextTtl = nextTtl || 7200
      reason = 'operator_burst_2h'
    } else if (mode === 'override_ci') {
      nextCap = restoreCap != null && Number(restoreCap) > 0 ? Number(restoreCap) : (nextCap || 12)
      nextPaused = false
      nextTtl = nextTtl || 7200
      reason = 'operator_override_ci_guard'
    }
    const myToken = beginLaneControl(laneKey)
    $localThrottleOverrides.set({
      ...prevOv,
      [laneKey]: { token: myToken, mode, ...(nextCap !== undefined ? { cap: nextCap } : {}), paused: nextPaused, ttlSeconds: nextTtl }
    })
    const payload = {
      mode,
      ...(actor ? { actor } : {}),
      ...(nextCap !== undefined ? { max_concurrent_runs: nextCap } : {}),
      ...(mode === 'auto' ? { clear_max_concurrent_runs: true } : {}),
      paused: nextPaused,
      ...(nextTtl ? { ttl_seconds: nextTtl } : {}),
      reason
    }
    const clearInflightThrottleOverride = () => {
      const cur = $localThrottleOverrides.get() || {}
      if (cur[laneKey]?.token === myToken) {
        const cleaned = { ...cur }
        delete cleaned[laneKey]
        $localThrottleOverrides.set(cleaned)
      }
    }
    $loopActionBusy.set(`throttle:${laneKey}`)
    try {
      try {
        const apiMode = (mode === 'auto' || mode === 'resume' || mode === 'elastic')
          ? 'elastic'
          : mode === 'pause' || mode === 'paused'
            ? 'paused'
            : mode === 'burst'
              ? 'burst'
              : (mode === 'override_ci' || mode === 'override_ci_guard')
                ? 'override_ci_guard'
                : 'pinned'
        const validTtls = new Set([7200, 21600, 86400])
        const normTtl = apiMode === 'elastic'
          ? null
          : (nextTtl != null && validTtls.has(Math.round(Number(nextTtl)))
              ? Math.round(Number(nextTtl))
              : (apiMode === 'burst' ? 7200 : null))
        const normCap = apiMode === 'elastic'
          ? null
          : apiMode === 'paused'
            ? 0
            : Math.max(0, Math.round(Number(nextCap ?? 8)))
        const apiPayload = {
          mode: apiMode,
          max_concurrent_runs: normCap,
          ttl_seconds: normTtl
        }
        const res = await ctx.rest(`/lanes/${encodeURIComponent(laneKey)}/throttle`, loopsRestOpts({
          method: 'PUT',
          timeoutMs: 12_000,
          body: apiPayload
        }))
        acknowledgeLaneControl(laneKey, res, myToken)
        void Promise.allSettled([
          fetchLoopView(laneKey, { campaign: $selectedLoopCampaign.get(), silent: true }),
          fetchLoops({ silent: true })
        ])
        clearInflightThrottleOverride()
        return res
      } catch (err) {
        if (!/404|405|not found/i.test(str(err?.message || err))) throw err
      }
      const res = await updateLoopGovernor(laneKey, payload, myToken)
      clearInflightThrottleOverride()
      return res
    } catch (e) {
      clearInflightThrottleOverride()
      host.notifyError?.(e, 'Could not update lane throttle')
      return null
    } finally {
      if (laneWriteTokens.get(laneKey) === myToken && [`throttle:${laneKey}`, `governor:${laneKey}`].includes($loopActionBusy.get())) $loopActionBusy.set('')
    }
  }

  const pendingThrottleSliders = new Map()

  const cancelThrottleSlider = lane => {
    const pending = pendingThrottleSliders.get(lane)
    if (pending) clearTimeout(pending.timer)
    pendingThrottleSliders.delete(lane)
  }

  const scheduleThrottleSlider = (lane, payload) => {
    cancelThrottleSlider(lane)
    const commit = () => {
      pendingThrottleSliders.delete(lane)
      void setLaneThrottle(lane, payload)
    }
    pendingThrottleSliders.set(lane, { timer: setTimeout(commit, 250) })
  }

  const clearThrottleSliders = () => {
    for (const lane of pendingThrottleSliders.keys()) cancelThrottleSlider(lane)
  }

  return {
    cancelThrottleSlider,
    clearThrottleSliders,
    scheduleThrottleSlider,
    setLaneRoleFrequency,
    setLaneThrottle,
    updateLaneRolePolicy
  }
}
