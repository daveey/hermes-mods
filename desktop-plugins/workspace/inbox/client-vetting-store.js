import { str } from './client-shared.js'

function finiteNum(v) {
  if (v == null || v === '') return null
  const n = Number(v)
  return Number.isFinite(n) ? n : null
}

function isFailedVetterRun(run) {
  if (!run || typeof run !== 'object') return true
  const outcome = str(run.outcome).trim().toLowerCase()
  const status = str(run.status).trim().toLowerCase()
  const action = str(run.action_taken).trim().toLowerCase()
  return outcome === 'failed' || status === 'failed' || action === 'none'
}

export function extractCardVettingInfo(entry, cachedRuns = null) {
  const raw = entry?.raw && typeof entry.raw === 'object' ? entry.raw : {}
  const ctx = raw.context && typeof raw.context === 'object' ? raw.context : {}
  const vet = raw.vetting && typeof raw.vetting === 'object' ? raw.vetting : {}
  const runs = Array.isArray(cachedRuns) ? cachedRuns : (Array.isArray(vet.runs) ? vet.runs : [])
  const completedRuns = runs.filter(r => !isFailedVetterRun(r))
  const latestRun = completedRuns[0] || null

  const inlinePasses = finiteNum(
    ctx.vetting_passes ?? vet.vetting_passes ?? raw.vetting_passes ?? ctx.pass_count
  )
  const passes = inlinePasses ?? (
    completedRuns.length > 0
      ? (finiteNum(latestRun?.pass_number ?? latestRun?.vetting_passes) ?? completedRuns.length)
      : 0
  )

  const vettedBy = str(
    ctx.vetted_by ?? vet.vetted_by ?? raw.vetted_by ?? latestRun?.vetted_by ?? ''
  ).trim()

  const escalationCategory = str(
    ctx.escalation_category ?? vet.escalation_category ?? raw.escalation_category ?? latestRun?.escalation_category ?? ''
  ).trim()

  const whyNotDecided = str(
    ctx.why_agent_could_not_decide ?? vet.why_agent_could_not_decide ?? raw.why_agent_could_not_decide ??
    ctx.vetter_rationale ?? vet.rationale ?? latestRun?.rationale ?? latestRun?.why_agent_could_not_decide ?? ''
  ).trim()

  if (!passes && !vettedBy && !escalationCategory && !whyNotDecided) return null
  return { passes, vettedBy, escalationCategory, whyNotDecided, runs: completedRuns }
}

export function createVettingStore({ ctx, $cardVettingCache, $cardVettingExpanded }) {
  const cardVettingInFlight = new Set()

  const fetchCardVetting = async cardId => {
    const cid = str(cardId).trim()
    if (!cid || cardVettingInFlight.has(cid)) return null
    cardVettingInFlight.add(cid)
    const cur = $cardVettingCache.get() || {}
    $cardVettingCache.set({ ...cur, [cid]: { ...(cur[cid] || {}), loading: true, error: null } })
    try {
      const res = await ctx.rest(`/vetting/history?card_id=${encodeURIComponent(cid)}&limit=10&include_failed=false`, { timeoutMs: 8000 })
      const runs = Array.isArray(res) ? res : (Array.isArray(res?.runs) ? res.runs : (Array.isArray(res?.items) ? res.items : []))
      $cardVettingCache.set({ ...($cardVettingCache.get() || {}), [cid]: { loading: false, runs, error: null } })
      return runs
    } catch (e) {
      $cardVettingCache.set({
        ...($cardVettingCache.get() || {}),
        [cid]: { loading: false, runs: [], error: str(e && e.message ? e.message : e) }
      })
      return null
    } finally {
      cardVettingInFlight.delete(cid)
    }
  }

  const toggleCardVettingExpanded = uid => {
    const key = str(uid).trim()
    if (!key) return
    const cur = $cardVettingExpanded.get() || {}
    $cardVettingExpanded.set({ ...cur, [key]: !cur[key] })
  }

  return { fetchCardVetting, toggleCardVettingExpanded }
}
