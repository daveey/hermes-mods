import { C, str } from './client-shared.js'

export const parseMaxCap = v => (v != null && v !== '' && typeof v !== 'boolean' && Number.isFinite(Number(v)) && Number(v) >= 0 ? Number(v) : null)

export const ROLE_POLICY_PRESETS = [
  {
    id: 'blitz_build',
    label: 'Blitz',
    dials: { build: 'high', accelerate: 'high', retro_hygiene: 'med', judge: 'low', discover: 'off' }
  },
  {
    id: 'balanced',
    label: 'Balanced',
    dials: { build: 'med', accelerate: 'med', retro_hygiene: 'med', judge: 'med', discover: 'low' }
  },
  {
    id: 'harden_simplify',
    label: 'Harden',
    dials: { build: 'med', accelerate: 'med', retro_hygiene: 'high', judge: 'high', discover: 'off' }
  },
  {
    id: 'explore_ideate',
    label: 'Explore',
    dials: { build: 'med', accelerate: 'med', retro_hygiene: 'med', judge: 'med', discover: 'high' }
  }
]

export const ROLE_POLICY_DIALS = [
  { key: 'build', label: 'Build', hint: 'Feature & bugfix builder dispatch share & throughput' },
  { key: 'accelerate', label: 'Accelerate', hint: 'Critical-path unblocking, CI/MQ triage & graph speed' },
  { key: 'retro_hygiene', label: 'Retro & Hygiene', hint: 'Commit cadence (Off/15/10/5) + session-gotchas' },
  { key: 'judge', label: 'Judge', hint: 'Independent verification, vet & adversarial review depth' },
  { key: 'discover', label: 'Discover', hint: 'New-feature scouts & proposals cap (0/10/20/30%)' }
]

const ROLE_POLICY_PRESET_BY_ID = Object.fromEntries(ROLE_POLICY_PRESETS.map(p => [p.id, p]))

export const DEFAULT_ROLE_POLICY_DIALS = ROLE_POLICY_PRESET_BY_ID.balanced.dials

function formatPresetLabel(id) {
  const known = ROLE_POLICY_PRESET_BY_ID[id]?.label
  if (known) return known
  return str(id)
    .split(/[_-]+/)
    .filter(Boolean)
    .map(w => w.charAt(0).toUpperCase() + w.slice(1))
    .join(' ') || id
}

function normalizePresetDials(rawDials) {
  if (!rawDials || typeof rawDials !== 'object') return null
  const out = { ...DEFAULT_ROLE_POLICY_DIALS }
  let matchedAny = false
  for (const d of ROLE_POLICY_DIALS) {
    const lv = str(rawDials[d.key] || '').trim().toLowerCase()
    if (lv === 'off' || lv === 'low' || lv === 'med' || lv === 'high') {
      out[d.key] = lv
      matchedAny = true
    }
  }
  return matchedAny ? out : null
}

export function normalizeRolePolicyPresets(rawPresets) {
  if (!rawPresets || typeof rawPresets !== 'object') return ROLE_POLICY_PRESETS
  const out = []
  const seen = new Set()
  if (Array.isArray(rawPresets)) {
    for (const item of rawPresets) {
      if (!item || typeof item !== 'object') continue
      const id = str(item.id || item.name || '').trim().toLowerCase()
      if (!id || id === 'custom' || seen.has(id)) continue
      const dials = normalizePresetDials(item.dials || item)
      if (!dials) continue
      seen.add(id)
      out.push({ id, label: str(item.label || '').trim() || formatPresetLabel(id), dials })
    }
  } else {
    for (const [rawId, val] of Object.entries(rawPresets)) {
      const id = str(rawId || '').trim().toLowerCase()
      if (!id || id === 'custom' || seen.has(id) || !val || typeof val !== 'object') continue
      const dials = normalizePresetDials(val.dials && typeof val.dials === 'object' ? val.dials : val)
      if (!dials) continue
      seen.add(id)
      out.push({ id, label: str(val.label || '').trim() || formatPresetLabel(id), dials })
    }
  }
  return out.length > 0 ? out : ROLE_POLICY_PRESETS
}

export function matchRolePolicyPreset(dials, presets = ROLE_POLICY_PRESETS) {
  const list = normalizeRolePolicyPresets(presets)
  for (const preset of list) {
    if (ROLE_POLICY_DIALS.every(d => str(dials?.[d.key] || 'med').toLowerCase() === preset.dials[d.key])) {
      return preset.id
    }
  }
  return null
}

export function resolveRolePolicyState(policy, effectivePolicy, presets = null) {
  const presetList = normalizeRolePolicyPresets(presets)
  const presetById = Object.fromEntries(presetList.map(p => [p.id, p]))
  const defaultDials = presetById.balanced?.dials || DEFAULT_ROLE_POLICY_DIALS
  const src = (effectivePolicy && typeof effectivePolicy === 'object')
    ? effectivePolicy
    : ((policy && typeof policy === 'object') ? policy : null)
  const rawPreset = str(src?.preset || '').trim().toLowerCase()
  const basePreset = presetById[rawPreset] || null
  const mergedDials = {
    ...defaultDials,
    ...(basePreset ? basePreset.dials : {})
  }
  if (src?.dials && typeof src.dials === 'object') {
    for (const d of ROLE_POLICY_DIALS) {
      const lv = str(src.dials[d.key] || '').trim().toLowerCase()
      if (lv === 'off' || lv === 'low' || lv === 'med' || lv === 'high') {
        mergedDials[d.key] = lv
      }
    }
  }
  const matchedPreset = matchRolePolicyPreset(mergedDials, presetList)
  const hasExplicit = Boolean(policy && typeof policy === 'object' && (policy.preset || (policy.dials && Object.keys(policy.dials).length)))
  const isCustom = Boolean(src) && (rawPreset === 'custom' || !matchedPreset || (basePreset && matchedPreset !== basePreset.id))
  const activePreset = isCustom ? 'custom' : (matchedPreset || rawPreset || 'balanced')
  return {
    activePreset,
    dials: mergedDials,
    isCustom,
    hasExplicit
  }
}

export function isHumanConcurrencyPin(item) {
  if (!item || typeof item !== 'object') return false
  if (item.max_concurrent_runs == null) return false
  const setBy = str(item.max_concurrent_runs_set_by).trim()
  if (!setBy) return false
  const lower = setBy.toLowerCase()
  if (lower.startsWith('repopt:') || lower.startsWith('repo-manager:')) return false
  return true
}

export function parseConcurrencyRestoreCap(reason) {
  const m = /\[restore_cap=(\d+)\]/.exec(str(reason))
  if (!m) return null
  const n = Number(m[1])
  return Number.isFinite(n) && n >= 0 ? n : null
}

// Parse a typed lane concurrency limit. Returns a positive integer, or null when
// the text is empty/invalid (no limit is applied; lanes default to unlimited).
export function parseLaneCapInput(value) {
  const t = str(value).trim()
  if (!/^\d+$/.test(t)) return null
  const n = Number(t)
  return Number.isSafeInteger(n) && n >= 1 ? n : null
}

export function isLaneMainCiRed({ watchMain = null, concAttr = null, mainState = '' } = {}) {
  const state = str(watchMain?.main_state || mainState || '').trim().toLowerCase()
  return (
    state === 'red'
    || concAttr?.kind === 'throttle'
  )
}

export function describeConcurrencyAttribution(item) {
  const cap = parseMaxCap(item?.max_concurrent_runs)
  const setBy = str(item?.max_concurrent_runs_set_by ?? '').trim()
  const reason = str(item?.max_concurrent_runs_reason ?? '').trim()
  const expiresAt = str(item?.max_concurrent_runs_expires_at ?? '').trim()
  const restoreCap = parseConcurrencyRestoreCap(reason)
  const humanPin = isHumanConcurrencyPin({ max_concurrent_runs: cap, max_concurrent_runs_set_by: setBy })
  const lowerActor = setBy.toLowerCase()
  const isRedMainThrottle = /red_main_cap/i.test(reason) || (lowerActor === 'repopt:watch-main' && !/restore|green/i.test(reason))
  const isRestored = lowerActor === 'repopt:watch-main' && /restore|green/i.test(reason)
  const mk = (kind, color, badgeLabel, tipLines, actorOverride = setBy, emptyTip = '') => ({
    kind, cap, setBy: actorOverride, reason, expiresAt, restoreCap, burstActive: false, color, badgeLabel,
    tooltip: tipLines.length ? tipLines.filter(Boolean).join(' · ') : emptyTip
  })

  if (humanPin) {
    return mk('human', '#f59e0b', `Human ceiling: ${cap} (${setBy})`, [
      `Human ceiling: max_concurrent_runs=${cap} pinned by ${setBy}`,
      reason ? `Reason: ${reason}` : '',
      expiresAt ? `Expires: ${expiresAt}` : 'No TTL (persists until cleared)',
      'watch-main auto-throttle defers to human ceilings'
    ])
  }
  if (isRedMainThrottle) {
    return mk('throttle', '#ef4444', `CI Guard${cap !== null ? ` ${cap}` : ''}${restoreCap !== null ? ` [restore_cap=${restoreCap}]` : ''}`, [
      'Red-main CI throttle by repopt:watch-main',
      cap !== null ? `cap=${cap}` : '',
      restoreCap !== null ? `[restore_cap=${restoreCap}] (restores on green main)` : '',
      reason ? `reason=${reason}` : ''
    ], setBy || 'repopt:watch-main')
  }
  if (isRestored) {
    return mk('restored', C.muted, cap !== null ? `Restored cap ${cap}` : 'Restored cap', [
      'Restored after green main by repopt:watch-main',
      cap !== null ? `cap=${cap}` : '',
      reason ? `reason=${reason}` : ''
    ])
  }
  return mk('default', C.muted, '', cap !== null ? [
    `Max concurrency ceiling: ${cap}`,
    setBy ? `set by ${setBy}` : '',
    restoreCap !== null ? `[restore_cap=${restoreCap}]` : '',
    reason || ''
  ] : [], setBy, 'Uncapped concurrency')
}
