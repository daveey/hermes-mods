import { jsx } from 'react/jsx-runtime'
import { BTN, C, str } from './aurora-client.js'

const _SATURATION_TIER_SPECS = {
  fix_main: ['#ef4444', 'Tier 1 (fix_main): Red main CI — repair card + read-only research_cap slots active'],
  burst_build: ['#06b6d4', 'Tier 2a (burst_build): Elastic burst capacity active while fleet is under-utilized'],
  decompose: ['#3b82f6', 'Tier 2b (decompose): Decomposing active specs to replenish ready buffer'],
  promote: ['#a855f7', 'Tier 3 (promote): Critic/promoter triage of ideas & proposed specs'],
  ideate_research: ['#10b981', 'Tier 4 (ideate_research): Rotating-lens scout research & ideation'],
  ideate: ['#10b981', 'Starved lane ideation & research refill'],
  build: [C.muted, 'Steady-state builder execution'],
  idle: [C.muted, 'Idle / within activity floor'],
  paused: ['#f59e0b', 'Lane paused']
}

export function saturationTierMeta(tier) {
  const key = str(tier).trim()
  if (!key) return null
  const spec = _SATURATION_TIER_SPECS[key]
  return {
    tier: key,
    label: key,
    color: spec ? spec[0] : C.muted,
    description: spec ? spec[1] : `Saturation tier: ${key}`
  }
}

// Parse a typed lane concurrency limit. Returns a positive integer, or null when
// the text is empty/invalid (no limit is applied; lanes default to unlimited).
export function parseLaneCapInput(value) {
  const t = str(value).trim()
  if (!/^\d+$/.test(t)) return null
  const n = Number(t)
  return Number.isSafeInteger(n) && n >= 1 ? n : null
}

export function renderSaturationPills({
  isDetail = false,
  lane = '',
  hasLoop = true,
  missingLane = false,
  isPaused = false,
  running = 0,
  ready = 0,
  hasMaxCap = false,
  maxCap = 0,
  utilPct = null,
  showUtilPill = false,
  isStarved = false,
  isBurstActive = false,
  concAttr = null,
  tierMeta = null,
  floorVal = null,
  researchCapVal = null,
  isRedMain = false,
  hasBacklog = false,
  saturation = null,
  refillBusy = false,
  actionBusy = '',
  onRefill = null
}) {
  const pfx = isDetail ? 'detail' : 'loop'
  const laneAttr = isDetail ? {} : { 'data-lane': lane }
  const tokenBase = {
    display: 'inline-flex',
    alignItems: 'center',
    gap: 3,
    fontSize: '0.63rem',
    fontVariantNumeric: 'tabular-nums',
    whiteSpace: 'nowrap',
    lineHeight: 1.35
  }
  const bIdeas = Number(saturation?.ideas_count ?? 0) || 0
  const bProp = Number(saturation?.proposed_count ?? 0) || 0
  const bAct = Number(saturation?.active_specs_count ?? 0) || 0

  return [
    isStarved && hasLoop && !missingLane
      ? jsx('button', {
          type: 'button',
          className: BTN,
          'data-slot': `${pfx}-refill-btn`,
          'data-action': 'refill-lane',
          'data-lane': lane,
          title: isDetail ? `Run repopt saturate for ${lane}` : `Refill ${lane} via repopt saturate`,
          disabled: Boolean(actionBusy),
          onClick: e => {
            e?.stopPropagation?.()
            void onRefill?.()
          },
          style: {
            height: 16,
            padding: '0 6px',
            borderRadius: 4,
            fontSize: '0.6rem',
            fontWeight: 600,
            whiteSpace: 'nowrap',
            border: '1px solid color-mix(in srgb, var(--foreground) 16%, transparent)',
            background: 'transparent',
            color: 'var(--theme-primary, var(--accent))'
          },
          children: refillBusy ? 'Refilling…' : 'Refill'
        }, 'refill')
      : null,
    !isDetail && isBurstActive
      ? jsx('span', {
          'data-slot': 'loop-burst-pill',
          'data-lane': lane,
          'data-restore-cap': concAttr?.restoreCap != null ? String(concAttr.restoreCap) : undefined,
          title: concAttr?.tooltip || '',
          style: { ...tokenBase, padding: '0 4px', borderRadius: 4, background: 'color-mix(in srgb, #06b6d4 10%, transparent)', color: '#06b6d4', fontWeight: 650 },
          children: concAttr?.restoreCap != null && hasMaxCap ? `BURST ${concAttr.restoreCap}→${maxCap}` : 'BURST'
        }, 'burst')
      : null,
    showUtilPill
      ? jsx('span', {
          'data-slot': `${pfx}-utilization-pill`,
          ...laneAttr,
          title: `Aurora lane utilization: ${running} / ${maxCap} active (${utilPct ?? 0}%)`,
          style: { ...tokenBase, color: running > 0 ? '#22c55e' : C.muted, fontWeight: 550 },
          children: `${running}/${maxCap} (${utilPct ?? 0}%)`
        }, 'util')
      : null,
    tierMeta
      ? jsx('span', {
          'data-slot': `${pfx}-tier-pill`,
          ...laneAttr,
          'data-tier': tierMeta.tier,
          title: tierMeta.description,
          style: {
            ...tokenBase,
            color: tierMeta.tier === 'fix_main' ? '#ef4444' : C.muted,
            fontWeight: tierMeta.tier === 'fix_main' ? 650 : 500
          },
          children: isDetail ? `tier: ${tierMeta.label}` : tierMeta.label
        }, 'tier')
      : null,
    floorVal !== null
      ? jsx('span', {
          'data-slot': `${pfx}-floor-pill`,
          ...laneAttr,
          'data-floor-met': isStarved ? 'false' : 'true',
          title: `Activity floor: ${running} running + ${ready} ready ${isStarved ? '<' : '≥'} floor ${floorVal}`,
          style: { ...tokenBase, color: C.muted, fontWeight: 500 },
          children: `floor ${floorVal}`
        }, 'floor')
      : null,
    researchCapVal !== null
      ? jsx('span', {
          'data-slot': `${pfx}-research-cap-pill`,
          ...laneAttr,
          'data-red-main': isRedMain ? 'true' : 'false',
          title: isRedMain
            ? `Read-only research slots kept active while main is red (up to ${researchCapVal} non-merging promote/scout cards)`
            : `Read-only research slot cap: ${researchCapVal}`,
          style: {
            ...tokenBase,
            padding: isRedMain && researchCapVal > 0 ? '0 4px' : 0,
            borderRadius: isRedMain && researchCapVal > 0 ? 4 : 0,
            background: isRedMain && researchCapVal > 0 ? 'color-mix(in srgb, #14b8a6 10%, transparent)' : 'transparent',
            color: isRedMain && researchCapVal > 0 ? '#14b8a6' : C.muted,
            fontWeight: isRedMain && researchCapVal > 0 ? 650 : 500
          },
          children: isDetail && isRedMain && researchCapVal > 0 ? `R:${researchCapVal} · red-main active` : `R:${researchCapVal}`
        }, 'rcap')
      : null,
    hasBacklog
      ? jsx('span', {
          'data-slot': `${pfx}-backlog-pill`,
          ...laneAttr,
          ...(isDetail ? {} : { 'data-ideas': String(bIdeas), 'data-proposed': String(bProp), 'data-active-specs': String(bAct) }),
          title: `Backlog depth (ideas / proposed / active): ${bIdeas} ideas / ${bProp} proposed specs / ${bAct} active specs`,
          style: { ...tokenBase, color: C.muted, fontWeight: 500 },
          children: `backlog ${bIdeas}/${bProp}/${bAct}`
        }, 'backlog')
      : null
  ]
}
