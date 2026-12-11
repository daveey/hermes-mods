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
  beginLaneControl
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
              max_concurrent_runs: null,
              clear_max_concurrent_runs: true,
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

  // Only pause/resume and clearing a legacy cap remain supported. Never pin a cap.
  const setLaneThrottle = async (lane, { mode = 'resume', paused: keepPaused = false } = {}) => {
    const laneKey = str(lane).trim()
    if (!laneKey || !['pause', 'resume', 'auto'].includes(mode)) return null
    const myToken = beginLaneControl(laneKey)
    const paused = mode === 'auto' ? Boolean(keepPaused) : mode === 'pause'
    $localThrottleOverrides.set({
      ...($localThrottleOverrides.get() || {}),
      [laneKey]: { token: myToken, mode, cap: null, paused }
    })
    const payload = {
      paused,
      max_concurrent_runs: null,
      clear_max_concurrent_runs: true,
      reason: paused ? 'operator_pause' : 'operator_resume'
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

  return {
    setLaneRoleFrequency,
    setLaneThrottle,
    updateLaneRolePolicy
  }
}
