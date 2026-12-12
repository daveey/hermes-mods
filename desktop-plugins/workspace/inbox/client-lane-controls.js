import { host } from '@hermes/plugin-sdk'
import { str } from './client-shared.js'
import { LANE_MUTATION_TIMEOUT_MS, reportLaneRefresh } from './client-loop-reads.js'

export function createLaneControls({
  ctx,
  $lanePolicies,
  $loopsGateway,
  selectedLoopsGateway,
  $localRoleOverrides,
  $loopsData,
  $selectedLoopLane,
  $selectedLoopCampaign,
  $loopViewByLane,
  $loopActionBusy,
  fetchLoops,
  fetchLoopView,
  $localThrottleOverrides,
  laneWriteTokens,
  beginLaneControl,
  acknowledgeLaneControl
}) {
  const policyReads = new Map()
  // Revision ordering is scoped to the exact gateway/lane cache entry.
  const acceptPolicy = (key, policy, extra = {}) => {
    const previous = $lanePolicies.get()[key]
    if (!Number.isSafeInteger(policy?.revision) ||
        (Number.isSafeInteger(previous?.policy?.revision) && policy.revision < previous.policy.revision)) return
    $lanePolicies.set({ ...$lanePolicies.get(), [key]: { ...previous, ...extra, policy } })
  }
  let schemaRead
  const fetchLanePolicy = (lane, { refresh = false } = {}) => {
    const gateway = $loopsGateway.get()
    const key = JSON.stringify([gateway, lane])
    if (!refresh && policyReads.has(key)) return policyReads.get(key)
    const connectionId = selectedLoopsGateway()
    const opts = { connectionId, timeoutMs: 12_000 }
    if (!schemaRead || schemaRead.gateway !== connectionId) {
      const read = { gateway: connectionId, promise: ctx.rest('/lanes/policy/schema', opts) }
      schemaRead = read
      const clearSchemaRead = () => { if (schemaRead === read) schemaRead = null }
      void read.promise.then(clearSchemaRead, clearSchemaRead)
    }
    const read = Promise.all([
      schemaRead.promise,
      ctx.rest(`/loops/lanes/${encodeURIComponent(lane)}/role-policy`, opts)
    ]).then(([schema, policy]) => {
      if (policyReads.get(key) === read) {
        acceptPolicy(key, policy, { schema, gateway: connectionId })
      }
    }).catch(() => {}).finally(() => {
      if (policyReads.get(key) === read) policyReads.delete(key)
    })
    policyReads.set(key, read)
    return read
  }

  const updateLaneRolePolicy = async (lane, payload = {}, renderedGateway) => {
    const laneKey = str(lane).trim()
    if (!laneKey) return null
    const gateway = selectedLoopsGateway()
    if ((payload.expected_revision != null || renderedGateway != null) && renderedGateway !== gateway) {
      throw new Error('The lane policy gateway changed. Reopen the controls and try again.')
    }
    $loopActionBusy.set(`role-policy:${laneKey}`)
    try {
      const res = await ctx.rest(`/loops/lanes/${encodeURIComponent(laneKey)}/role-policy`, {
        connectionId: gateway,
        method: 'PUT',
        timeoutMs: LANE_MUTATION_TIMEOUT_MS,
        body: payload
      })
      if (gateway !== selectedLoopsGateway()) return res
      acceptPolicy(JSON.stringify([$loopsGateway.get(), laneKey]), res?.policy, { gateway })
      reportLaneRefresh(res)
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
      if (gateway === selectedLoopsGateway() && payload.expected_revision != null) {
        await fetchLanePolicy(laneKey, { refresh: true })
      }
      $loopActionBusy.set('')
    }
  }

  const ROLE_TO_DIAL_KEY = { scout: 'discover', builder: 'build', retro_probes: 'retro_hygiene', retro: 'retro_hygiene' }

  const setLaneRoleFrequency = async (lane, role, value, { ttlSeconds, expectedRevision, renderedGateway } = {}) => {
    const laneKey = str(lane).trim()
    if (!laneKey || !Number.isSafeInteger(expectedRevision)) return null
    const ttl = ttlSeconds == null ? {} : { ttl_seconds: ttlSeconds }
    const changes = role === 'critic_promoter' || role === 'vetter'
      ? { approval_overrides: { [role]: { limit_usd: value, ...ttl } } }
      : { dials: { [ROLE_TO_DIAL_KEY[role] || role]: value }, ...ttl }
    try {
      return await updateLaneRolePolicy(laneKey, { ...changes, expected_revision: expectedRevision }, renderedGateway)
    } catch {
      return null
    }
  }

  // Lane lifecycle is independent of concurrency: never serialize a numeric cap.
  const setLaneThrottle = async (lane, { mode = 'uncapped', expectedEpoch, renderedGateway } = {}) => {
    const laneKey = str(lane).trim()
    if (!laneKey) return null
    const apiMode = ({ pause: 'paused', paused: 'paused', resume: 'resume',
      auto: 'uncapped', elastic: 'uncapped', uncapped: 'uncapped' })[mode]
    if (!['paused', 'resume', 'uncapped'].includes(apiMode)) return null
    if (apiMode === 'resume' && (!Number.isSafeInteger(expectedEpoch) || expectedEpoch < 0)) return null
    const gateway = selectedLoopsGateway()
    const lifecycle = apiMode !== 'uncapped'
    if ((lifecycle || renderedGateway != null) && renderedGateway !== gateway) return null
    const nextPaused = apiMode === 'uncapped'
      ? Boolean(($localThrottleOverrides.get() || {})[laneKey]?.paused
        ?? (($loopsData.get()?.loops || []).find(item => str(item.lane) === laneKey)?.paused))
      : apiMode === 'paused'
    const myToken = beginLaneControl(laneKey)
    $localThrottleOverrides.set({
      ...($localThrottleOverrides.get() || {}),
      [laneKey]: { token: myToken, mode: apiMode, paused: nextPaused,
        ...(apiMode === 'uncapped' ? { cap: null } : {}) }
    })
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
      const res = await ctx.rest(`/lanes/${encodeURIComponent(laneKey)}/${lifecycle ? (nextPaused ? 'pause' : 'resume') : 'throttle'}`, {
        connectionId: gateway,
        method: lifecycle ? 'POST' : 'PUT',
        timeoutMs: LANE_MUTATION_TIMEOUT_MS,
        body: apiMode === 'resume' ? { expected_epoch: expectedEpoch } : lifecycle ? {} : { mode: 'uncapped' }
      })
      acknowledgeLaneControl(laneKey, res, myToken, gateway)
      void Promise.allSettled([
        fetchLoopView(laneKey, { campaign: $selectedLoopCampaign.get(), silent: true }),
        fetchLoops({ silent: true })
      ])
      return res
    } catch (e) {
      host.notifyError?.(e, 'Could not update lane lifecycle')
      void fetchLoopView(laneKey, { silent: true })
      return null
    } finally {
      clearInflightThrottleOverride()
      if (laneWriteTokens.get(laneKey) === myToken && $loopActionBusy.get() === `throttle:${laneKey}`) $loopActionBusy.set('')
    }
  }

  return {
    fetchLanePolicy,
    setLaneRoleFrequency,
    setLaneThrottle,
    updateLaneRolePolicy
  }
}
