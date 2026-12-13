import { host } from '@hermes/plugin-sdk'
import { gatewayIds, hubGateway, routedGateway } from './client-feeds.js'
import { normalizeLoopSpecs } from './client-lane-model.js'
import { str } from './client-shared.js'
import { currentHashPath } from './client-desktop-layout.js'

// Policy writes may need a revision read, then a mutation and a bounded refresh.
export const LANE_MUTATION_TIMEOUT_MS = 45_000

export function reportLaneRefresh(acknowledgement) {
  if (acknowledgement?.refresh_confirmed === false) {
    host.notify?.({ kind: 'info', message: 'Lane update accepted. The lane refresh could not be confirmed.' })
  }
}

export function createLoopReads({
  $loopsGateway,
  $loopsData,
  $loopViewByLane,
  ctx,
  $asks,
  $loopsWindow,
  $loopsLoading,
  $loopsError,
  refreshGateway,
  $loopViewLoading,
  $loopViewError,
  $loopViewErrorByLane,
  $selectedLoopCampaign,
  $loopActionBusy
}, deferred) {
  const selectedLoopsGateway = () => str($loopsGateway.get()).trim() || routedGateway()
  const loopsRestOpts = (extra = {}) => {
    const gw = str($loopsGateway.get()).trim()
    const routed = routedGateway()
    const base = gw && gw !== routed ? { connectionId: gw } : {}
    return { ...base, ...extra }
  }

  // Keep acknowledged controls while slower projections catch up. Read snapshots
  // also fence responses that started before a newer acknowledgement.
  let throttleOvSeq = 0
  const laneWriteTokens = new Map()
  const laneControlAcks = new Map()

  const nextThrottleOverrideToken = () => ++throttleOvSeq

  const beginLaneControl = lane => {
    const token = nextThrottleOverrideToken()
    laneWriteTokens.set(lane, token)
    return token
  }

  const applyControlPatch = (row, patch) => {
    const merged = { ...row, ...patch }
    // paused is canonical; invalidate only a stale paused status alias on resume.
    if (patch.paused === false && merged.status === 'paused') merged.status = null
    return merged
  }

  // Current CP contract permits clearing legacy caps, not installing new caps.
  // Retain that accepted clear across unversioned, delayed lane projections.
  const clearedCaps = new Set()
  const preserveClear = (lane, row, gateway) => {
    if (!row || !clearedCaps.has(JSON.stringify([gateway, lane]))) return row
    return { ...row, max_concurrent_runs: row.paused === true ? 0 : null,
      available_actions: (row.available_actions || []).filter(action => action !== 'clear_concurrency') }
  }
  const lifecycleStates = new Map()
  const preserveLifecycle = (lane, row, gateway) => {
    if (!row) return row
    const key = JSON.stringify([gateway, lane])
    const accepted = lifecycleStates.get(key)
    // Resume retains its pause epoch. Within an epoch, an acknowledged resume
    // cannot be reversed by a delayed paused read; a new pause advances epoch.
    if (accepted && (!Number.isSafeInteger(row.pause_epoch) || row.pause_epoch < accepted.pause_epoch ||
        (row.pause_epoch === accepted.pause_epoch && accepted.paused === false))) {
      return applyControlPatch(row, accepted)
    }
    if (Number.isSafeInteger(row.pause_epoch) && typeof row.paused === 'boolean') {
      lifecycleStates.set(key, { paused: row.paused, pause_epoch: row.pause_epoch })
    }
    return row
  }

  const mergeLaneControls = (lane, row, snapshot, surface, gateway) => {
    const finish = value => preserveClear(lane, preserveLifecycle(lane, value, gateway), gateway)
    const ack = laneControlAcks.get(lane)
    if (ack?.gateway !== gateway) return finish(row)
    row = row || {}
    // Detail summaries project cap metadata + paused, but not portfolio share.
    // Other surfaces have narrower shapes: compare their projected keys, including
    // TTL/reason, rather than letting a same-cap stale row acknowledge new metadata.
    if (Number.isSafeInteger(row.pause_epoch) && (row.pause_epoch > ack.patch.pause_epoch ||
        (row.pause_epoch === ack.patch.pause_epoch && row.paused === false && ack.patch.paused === true))) {
      ack[surface] = false
      return finish(row)
    }
    const keys = Object.keys(ack.patch).filter(key => surface === 'viewPending'
      ? ['max_concurrent_runs', 'max_concurrent_runs_set_by', 'max_concurrent_runs_reason', 'max_concurrent_runs_expires_at', 'paused', 'pause_epoch'].includes(key)
      : key in row)
    const matches = keys.length > 0 && keys.every(key => row[key] === ack.patch[key])
    if (snapshot.get(lane) === ack && matches) ack[surface] = false
    return finish(snapshot.get(lane) !== ack || ack[surface] ? applyControlPatch(row, ack.patch) : row)
  }

  const mergeControlList = (rows, snapshot, surface, gateway) => Array.isArray(rows)
    ? rows.map(row => mergeLaneControls(str(row?.lane || row?.name), row, snapshot, surface, gateway)) : []

  const acknowledgeLaneControl = (lane, res, token, gateway) => {
    if (gateway !== selectedLoopsGateway() || laneWriteTokens.get(lane) !== token) return
    reportLaneRefresh(res)
    const row = res?.lane && typeof res.lane === 'object' ? res.lane : res
    if (!row || typeof row !== 'object') return
    const patch = {}
    for (const [key, value] of Object.entries(row)) {
      if (key.startsWith('max_concurrent_runs') || ['available_actions', 'paused', 'pause_epoch', 'target_share_pct', 'target_share_pct_set_by', 'target_share_pct_expires_at'].includes(key)) patch[key] = value
    }
    if (!Object.keys(patch).length) return
    if (patch.max_concurrent_runs === null && Array.isArray(patch.available_actions) &&
        !patch.available_actions.includes('clear_concurrency')) clearedCaps.add(JSON.stringify([gateway, lane]))
    Object.assign(patch, preserveLifecycle(lane, patch, gateway))
    laneControlAcks.set(lane, { token, patch, gateway, listPending: true, mixPending: true, noLoopPending: true, auroraPending: true, viewPending: true, governorPending: true })
    const data = $loopsData.get() || {}
    // Only the written lane changes here; other lanes may already have accepted
    // newer authoritative values after their own acknowledgements converged.
    const patchRows = rows => Array.isArray(rows) ? rows.map(row =>
      str(row?.lane || row?.name) === lane ? applyControlPatch(row, patch) : row) : []
    $loopsData.set({ ...data,
      loops: patchRows(data.loops),
      project_role_mixes: patchRows(data.project_role_mixes),
      lanes_without_loop: patchRows(data.lanes_without_loop),
      aurora_lanes: Object.fromEntries(Object.entries(data.aurora_lanes || {}).map(([key, value]) => [key, key === lane ? applyControlPatch(value, patch) : value]))
    })
    const views = $loopViewByLane.get() || {}
    const view = views[lane]?.gateway === gateway ? views[lane] : null
    $loopViewByLane.set({ ...views, [lane]: { ...view, gateway,
      lane_summary: applyControlPatch(view?.lane_summary || {}, patch),
      governor: applyControlPatch(view?.governor || {}, patch)
    } })
  }

  let loopsFetchSeq = 0

  let loopsInflight = null

  let loopsInflightWin = ''

  let loopsInflightLoud = false

  let lastAskDriftRefreshAt = 0

  const fetchLoops = async ({ silent = false, window = null, force = false, revalidate = false, afterInflight = false, signal = null } = {}) => {
    if (signal?.aborted) return null
    // An invalidation needs a snapshot newer than any read already in flight.
    // Ordinary polls still coalesce; explicit force refreshes bypass caches.
    if (afterInflight && loopsInflight) {
      await loopsInflight
      return fetchLoops({ silent, window, force, revalidate, signal })
    }
    const win = str(window || $loopsWindow.get() || '7d').trim() || '7d'
    if (window) $loopsWindow.set(win)
    if (!force && loopsInflight && loopsInflightWin === win) {
      if (!silent && !loopsInflightLoud) {
        loopsInflightLoud = true
        $loopsLoading.set(true)
      }
      return loopsInflight
    }
    const controlSnapshot = new Map(laneControlAcks)
    const viewSnapshot = new Map(loopViewFetchSeq)
    const seq = ++loopsFetchSeq
    loopsInflightWin = win
    loopsInflightLoud = !silent || Boolean($loopsLoading.get())
    if (!silent) $loopsLoading.set(true)
    $loopsError.set('')
    const run = (async () => {
      const hub = hubGateway()
      // Central loops are observed only through the primary hub; never follow the active chat gateway or probe peers.
      const routed = hub || routedGateway()
      // Fleet capacity is its own contract: read it even when the Loops read fails.
      const fleetGw = hub || selectedLoopsGateway() // keep the gateway that last served Loops until a read picks another
      void deferred.refreshFleet?.(fleetGw)
      const gws = hub ? [hub] : [routed, ...gatewayIds().filter(g => g !== routed)]
      const qs = []
      if (win !== '7d') qs.push(`window=${encodeURIComponent(win)}`)
      if (force) qs.push('refresh=1')
      else if (revalidate) qs.push('revalidate=1')
      const loopsPath = qs.length > 0 ? `/loops?${qs.join('&')}` : '/loops'
      let chosen = null
      let chosenGw = routed
      let primaryErr = null
      let lastErr = null
      for (const gw of gws) {
        try {
          const opts = { connectionId: gw, timeoutMs: 35_000 }
          const res = await ctx.rest(loopsPath, opts)
          if (signal?.aborted || seq !== loopsFetchSeq) return $loopsData.get()
          if (res && typeof res === 'object') {
            const hasLoops = Array.isArray(res.loops) && res.loops.length > 0
            const hasProjMix = Array.isArray(res.project_role_mixes) && res.project_role_mixes.length > 0
            const chosenHasProjMix = Array.isArray(chosen?.project_role_mixes) && chosen.project_role_mixes.length > 0
            if (!chosen || (!chosen.available && !chosenHasProjMix && hasProjMix)) {
              chosen = res
              chosenGw = gw
            }
            if (res.available || hasLoops) {
              chosen = res
              chosenGw = gw
              break
            }
          }
        } catch (e) {
          if (gw === routed && !primaryErr) primaryErr = e
          lastErr = e
        }
      }
      if (signal?.aborted || seq !== loopsFetchSeq) return $loopsData.get()
      if (chosen) {
        const rawPresets = (chosen.role_policy_presets && typeof chosen.role_policy_presets === 'object')
          ? chosen.role_policy_presets
          : null
        $loopsGateway.set(chosenGw)
        // /loops fell back to another gateway: read fleet there too (a discovered hub still wins).
        if (chosenGw !== fleetGw) void deferred.refreshFleet?.(chosenGw)
        $loopsData.set({
          gateway: chosenGw,
          available: Boolean(chosen.available),
          cp_available: Boolean(chosen.cp_available),
          window: str(chosen.window || win),
          loops: mergeControlList(chosen.loops, controlSnapshot, 'listPending', chosenGw),
          workers: Array.isArray(chosen.workers) ? chosen.workers : [],
          role_mix: chosen.role_mix && typeof chosen.role_mix === 'object' ? chosen.role_mix : null,
          factory_share: chosen.factory_share && typeof chosen.factory_share === 'object' ? chosen.factory_share : null,
          project_role_mixes: mergeControlList(chosen.project_role_mixes, controlSnapshot, 'mixPending', chosenGw),
          role_policy_presets: rawPresets,
          rolePolicyPresets: rawPresets,
          lanes_without_loop: mergeControlList(chosen.lanes_without_loop, controlSnapshot, 'noLoopPending', chosenGw),
          aurora_lanes: Object.fromEntries(Object.entries(chosen.aurora_lanes || {}).map(([key, row]) => [key, mergeLaneControls(key, row, controlSnapshot, 'auroraPending', chosenGw)])),
          unconfigured_repos: Array.isArray(chosen.unconfigured_repos) ? chosen.unconfigured_repos : [],
          system_health: chosen.system_health && typeof chosen.system_health === 'object' ? chosen.system_health : null
        })
        // Portfolio enrichment already computed these views. Publish seeds in
        // the same turn as the list so all right-pane sections paint together.
        const views = { ...($loopViewByLane.get() || {}) }
        for (const entry of chosen.loops || []) {
          const lane = str(entry?.lane).trim()
          const seed = entry?.deck_view
          const previous = views[lane]
          if (!lane || !seed || (previous?.gateway === chosenGw && !previous.compact)) continue
          // A list read must not overwrite a detail read started after it.
          if ((loopViewFetchSeq.get(lane) || 0) !== (viewSnapshot.get(lane) || 0)) continue
          views[lane] = { ...seed, gateway: chosenGw,
            lane_summary: mergeLaneControls(lane, seed.lane_summary, controlSnapshot, 'viewPending', chosenGw),
            governor: mergeLaneControls(lane, seed.governor, controlSnapshot, 'governorPending', chosenGw) }
        }
        $loopViewByLane.set(views)
        void deferred.hydrateThreeColumnAfterLoops()
        if (chosen.cp_available && Array.isArray(chosen.loops) && chosen.loops.some(lp => lp && typeof lp.needs_you === 'number')) {
          const gwAsks = ($asks.get() || []).filter(a => a && a.gateway === chosenGw)
          const liveByLane = new Map()
          for (const a of gwAsks) {
            const ln = str(a.lane || a.context?.lane || a.card?.lane || '').trim().toLowerCase()
            if (ln) liveByLane.set(ln, (liveByLane.get(ln) || 0) + 1)
          }
          const drifted = chosen.loops.some(lp => {
            const ln = str(lp?.lane || '').trim().toLowerCase()
            if (!ln || typeof lp.needs_you !== 'number') return false
            return lp.needs_you !== (liveByLane.get(ln) || 0)
          })
          const nowMs = Date.now()
          if (drifted && (nowMs - lastAskDriftRefreshAt) > 10_000) {
            lastAskDriftRefreshAt = nowMs
            void refreshGateway(chosenGw)
          }
        }
      } else if (primaryErr || lastErr) {
        const prev = $loopsData.get()
        const hasPrev = (Array.isArray(prev?.loops) && prev.loops.length > 0) || (Array.isArray(prev?.project_role_mixes) && prev.project_role_mixes.length > 0)
        if (!hasPrev) {
          const errToShow = (primaryErr && !/^\s*404\b/.test(str(primaryErr?.message || primaryErr)))
            ? primaryErr
            : (lastErr || primaryErr)
          $loopsError.set(str(errToShow?.message || errToShow))
        }
      }
      return $loopsData.get()
    })().finally(() => {
      if (seq === loopsFetchSeq) {
        if (loopsInflightLoud) $loopsLoading.set(false)
        loopsInflight = null
        loopsInflightWin = ''
        loopsInflightLoud = false
      }
    })
    loopsInflight = run
    return run
  }

  const setLoopsWindow = win => {
    const next = ['1h', '1d', '7d', '30d'].includes(str(win)) ? str(win) : '7d'
    $loopsWindow.set(next)
    return fetchLoops({ window: next })
  }

  const loopViewFetchSeq = new Map()

  const loopViewInFlight = new Map()
  let loopViewLoadingRequest

  const fetchLoopView = async (lane, { campaign = null, silent = false, coalesce = false, afterInflight = false, signal = null, compact = currentHashPath() !== '/loops', force = false } = {}) => {
    if (signal?.aborted) return null
    const laneKey = str(lane).trim()
    if (!laneKey) return null
    if (currentHashPath() === '/loops') compact = false
    const campKey = str(campaign).trim()
    const gateway = selectedLoopsGateway()
    const inflightKey = JSON.stringify([gateway, laneKey, campKey, compact])
    if (afterInflight && loopViewInFlight.has(inflightKey)) {
      await loopViewInFlight.get(inflightKey)
      if (gateway !== selectedLoopsGateway()) return null
      return fetchLoopView(laneKey, { campaign, silent, coalesce: true, signal, compact, force })
    }
    if (coalesce && loopViewInFlight.has(inflightKey)) {
      return loopViewInFlight.get(inflightKey)
    }
    const controlSnapshot = new Map(laneControlAcks)
    const seq = (loopViewFetchSeq.get(laneKey) || 0) + 1
    loopViewFetchSeq.set(laneKey, seq)
    const isCurrent = () => !signal?.aborted && gateway === selectedLoopsGateway() && seq === loopViewFetchSeq.get(laneKey)
    const request = {}
    if (!silent) {
      loopViewLoadingRequest = request
      $loopViewLoading.set(true)
    }
    $loopViewError.set('')
    const run = (async () => {
      try {
        const qs = new URLSearchParams({ lane: laneKey })
        if (campKey) qs.set('campaign', campKey)
        qs.set('compact', compact ? '1' : '0')
        if (force) qs.set('refresh', '1')
        const res = await ctx.rest(`/loops/view?${qs.toString()}`, { connectionId: gateway, timeoutMs: 25_000 })
        if (!isCurrent()) return null
        if (res && typeof res === 'object') {
          $loopViewByLane.set({ ...($loopViewByLane.get() || {}), [laneKey]: { ...res, gateway, lane_summary: mergeLaneControls(laneKey, res.lane_summary, controlSnapshot, 'viewPending', gateway), governor: mergeLaneControls(laneKey, res.governor, controlSnapshot, 'governorPending', gateway) } })
        }
        const prevErrs = $loopViewErrorByLane.get() || {}
        if (prevErrs[laneKey]) {
          const nextErrs = { ...prevErrs }
          delete nextErrs[laneKey]
          $loopViewErrorByLane.set(nextErrs)
        }
        return res
      } catch (e) {
        if (!isCurrent()) return null
        const msg = str(e?.message || e)
        $loopViewError.set(msg)
        $loopViewErrorByLane.set({ ...($loopViewErrorByLane.get() || {}), [laneKey]: msg })
        return null
      } finally {
        if (loopViewInFlight.get(inflightKey) === run) loopViewInFlight.delete(inflightKey)
        if (loopViewLoadingRequest === request) $loopViewLoading.set(false)
      }
    })()
    loopViewInFlight.set(inflightKey, run)
    return run
  }

  const updateLoopGovernor = async (lane, payload = {}, writeToken = null, renderedGateway) => {
    if (payload.max_concurrent_runs != null || payload.target_share_pct != null) return null
    if (payload.paused === false && (!Number.isSafeInteger(payload.expected_epoch) || payload.expected_epoch < 0)) return null
    const laneKey = str(lane).trim()
    if (!laneKey) return null
    const gateway = selectedLoopsGateway()
    const lifecycle = typeof payload.paused === 'boolean'
    if ((lifecycle || renderedGateway != null) && renderedGateway !== gateway) return null
    const token = writeToken ?? beginLaneControl(laneKey)
    $loopActionBusy.set(`governor:${laneKey}`)
    try {
      // Compatibility entry point: lifecycle or clearing only, never a cap write.
      const action = lifecycle ? (payload.paused ? 'pause' : 'resume') : 'throttle'
      const res = await ctx.rest(`/lanes/${encodeURIComponent(laneKey)}/${action}`, {
        connectionId: gateway,
        method: lifecycle ? 'POST' : 'PUT',
        timeoutMs: LANE_MUTATION_TIMEOUT_MS,
        body: action === 'resume' ? { expected_epoch: payload.expected_epoch } : lifecycle ? {} : { mode: 'uncapped' }
      })
      acknowledgeLaneControl(laneKey, res, token, gateway)
      void Promise.allSettled([
        fetchLoopView(laneKey, { campaign: $selectedLoopCampaign.get(), silent: true }),
        fetchLoops({ silent: true })
      ])
      return res
    } catch (e) {
      host.notifyError?.(e, 'Could not update loop governor')
      return null
    } finally {
      if (laneWriteTokens.get(laneKey) === token && $loopActionBusy.get() === `governor:${laneKey}`) $loopActionBusy.set('')
    }
  }

  const matchLoopForEntry = entry => {
    if (!entry) return null
    const raw = entry.raw && typeof entry.raw === 'object' ? entry.raw : {}
    const ctxObj = raw.context && typeof raw.context === 'object' ? raw.context : {}
    const meta = raw.metadata && typeof raw.metadata === 'object' ? raw.metadata : {}
    const sid = str(entry.session_id || '')
    const inboxMatch = sid.match(/(?:^|:)project_inbox_(.+)$/)
    const inboxLane = inboxMatch ? inboxMatch[1] : ''
    const cardObj = raw.card && typeof raw.card === 'object' ? raw.card : {}
    const explicitLane = str(raw.lane || ctxObj.lane || meta.lane || cardObj.lane || inboxLane).trim()
    const ld = $loopsData.get() || {}
    const loops = Array.isArray(ld.loops) ? ld.loops : []
    const extraLanes = [
      ...(Array.isArray(ld.project_role_mixes) ? ld.project_role_mixes : []),
      ...(Array.isArray(ld.lanes_without_loop) ? ld.lanes_without_loop : [])
    ]
    let loop = explicitLane
      ? loops.find(l => str(l.lane).toLowerCase() === explicitLane.toLowerCase()) || null
      : null
    let matchedExtra = !loop && explicitLane
      ? extraLanes.find(l => str(l.lane || l.name).toLowerCase() === explicitLane.toLowerCase()) || null
      : null
    if (!loop && !matchedExtra && entry.origin) {
      const origLower = str(entry.origin).toLowerCase()
      loop = loops.find(l => {
        const ln = str(l.lane).toLowerCase()
        const rn = str(l.repo_name || l.name).toLowerCase()
        return (ln && origLower.includes(ln)) || (rn && origLower.includes(rn))
      }) || null
      if (!loop) {
        matchedExtra = extraLanes.find(l => {
          const ln = str(l.lane || l.name).toLowerCase()
          const tl = str(l.title).toLowerCase()
          return (ln && origLower.includes(ln)) || (tl && origLower.includes(tl))
        }) || null
      }
    }
    const lane = explicitLane || str(loop?.lane || matchedExtra?.lane || matchedExtra?.name).trim()
    if (!lane) return null
    const view = $loopViewByLane.get()?.[lane] || null
    const cid = str(entry.card_id).trim()
    const cards = Array.isArray(view?.telemetry?.cards) ? view.telemetry.cards : []
    const dagNodes = Array.isArray(view?.telemetry?.dagNodes) ? view.telemetry.dagNodes : []
    const cardMatch = cid ? (cards.find(c => str(c.id || c.card_id) === cid) || dagNodes.find(n => str(n.card_id || n.cardId || n.id || n.key) === cid) || null) : null
    const nextGate = view?.telemetry?.nextFanoutGate || loop?.next_gate || null
    const gateIds = nextGate ? [nextGate.nodeKey, nextGate.cardId, nextGate.card_id, nextGate.key, nextGate.id].map(v => str(v)).filter(Boolean) : []
    const gateMatch = nextGate && cid && gateIds.includes(cid) ? nextGate : null
    const specs = normalizeLoopSpecs(view)
    const rawSpecBase = str(raw.spec_file).trim().split('/').pop()
    const specMatch = specs.find(s =>
      (cid && str(s.card_id) === cid) ||
      (rawSpecBase && (str(s.basename) === rawSpecBase || str(s.file || s.path) === str(raw.spec_file))) ||
      (entry.title && str(s.title) && str(entry.title).toLowerCase().includes(str(s.title).toLowerCase()))
    ) || null
    const specSections = raw.spec_sections || ctxObj.spec_guide || specMatch?.sections || null
    const tier = raw.waterfall_tier || ctxObj.waterfall_tier || meta.waterfall_tier || cardMatch?.tier || null
    const fanout = gateMatch?.downstreamCount ?? gateMatch?.unblocks ?? cardMatch?.unblocks ?? cardMatch?.fanout ?? raw.fanout ?? ctxObj.fanout ?? null
    return { lane, loop, view, cardMatch, gateMatch, specMatch, specSections, tier, fanout }
  }

  return {
    acknowledgeLaneControl,
    beginLaneControl,
    fetchLoopView,
    fetchLoops,
    laneWriteTokens,
    loopsRestOpts,
    selectedLoopsGateway,
    matchLoopForEntry,
    nextThrottleOverrideToken,
    setLoopsWindow,
    updateLoopGovernor
  }
}
