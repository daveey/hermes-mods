import { jsx, jsxs } from 'react/jsx-runtime'
import {
  ACCENT,
  BTN,
  C,
  isLaneMainCiRed,
  parseMaxCap,
  str
} from './aurora-client.js'
import { filterBurnSeriesByWindow, LoopsMiniSparkline } from './deck-burn-charts.js'
import { LaneGuardianPill } from './deck-guardian.js'
import {
  fmtRoleMinutes,
  fmtRoleTokens,
  roleColor,
  roleMetricPct,
  roleMetricVal,
  RoleMixSparkline
} from './deck-role-mix.js'
import { RolePolicyControlBar } from './deck-role-policy.js'
import { RoleRoiStrip } from './deck-role-roi.js'
import { renderSaturationPills, saturationTierMeta } from './deck-saturation.js'

export function renderPortfolioProjects({
  unifiedProjects,
  activeWin,
  actionBusy,
  expandedProjects,
  roleMetric,
  toggleProjectExpand,
  store,
  loopsData,
  rolePolicyPresets
}) {
  return jsxs('div', {
    'data-slot': 'loops-portfolio',
    style: {
      display: 'flex',
      flexDirection: 'column',
      borderRadius: 10,
      border: `1px solid ${C.border}`,
      background: 'color-mix(in srgb, var(--foreground) 2%, transparent)',
      overflowX: 'auto'
    },
    children: unifiedProjects.length
      ? [
          jsxs('div', {
            'data-slot': 'loops-portfolio-header',
            style: {
              display: 'grid',
              gridTemplateColumns: UNIFIED_GRID_COLS,
              alignItems: 'center',
              columnGap: 8,
              padding: '8px 12px',
              borderBottom: `1px solid ${C.border}`,
              fontSize: '0.65rem',
              fontWeight: 650,
              textTransform: 'uppercase',
              letterSpacing: '0.03em',
              color: C.muted,
              minWidth: 900
            },
            children: [
              jsx('span', { children: 'Project' }),
              jsx('span', { children: 'Status' }),
              jsx('span', { children: 'Progress' }),
              jsx('span', { style: { textAlign: 'right' }, children: 'Live' }),
              jsx('span', { children: 'Mix' }),
              jsx('span', { children: `${activeWin} Trend` }),
              jsx('span', { style: { textAlign: 'right' }, children: 'Time' }),
              jsx('span', { style: { textAlign: 'right' }, children: 'Tokens' }),
              jsx('span', { style: { textAlign: 'right' }, children: 'Cost' }),
              jsx('span', { style: { textAlign: 'right' }, children: 'Runs' }),
              jsx('span', { children: '' })
            ]
          }, 'hdr'),
          ...unifiedProjects.map(item => renderPortfolioProject({
            item,
            actionBusy,
            expandedProjects,
            activeWin,
            roleMetric,
            toggleProjectExpand,
            store,
            loopsData,
            rolePolicyPresets
          }))
        ]
      : [jsx('div', { style: { fontSize: '0.8125rem', color: C.muted, padding: 14 }, children: 'No configured repo loops found yet. Click "+ Add Repo" to set one up.' }, 'empty')]
  })
}

const UNIFIED_GRID_COLS = 'minmax(108px, 136px) 104px 104px 62px minmax(78px, 1fr) 96px 58px 74px 66px 64px 32px'

function fmtLoopEta(v) {
  if (v == null || v === '' || !Number.isFinite(Number(v))) return ''
  return `${Number(Number(v).toFixed(1))}d`
}

function fmtHeartbeatAge(ageS, isoTs) {
  let sec = Number.isFinite(Number(ageS)) && ageS !== null && ageS !== '' ? Number(ageS) : NaN
  if (!Number.isFinite(sec) && isoTs) {
    const parsed = Date.parse(str(isoTs))
    if (Number.isFinite(parsed)) sec = Math.max(0, (Date.now() - parsed) / 1000)
  }
  if (!Number.isFinite(sec) || sec < 0) return ''
  if (sec < 60) return '<1m'
  if (sec < 3600) return `${Math.floor(sec / 60)}m`
  if (sec < 86400) return `${Math.floor(sec / 3600)}h`
  return `${Math.floor(sec / 86400)}d`
}

function fmtShortPinExpiry(expiresAt) {
  const raw = str(expiresAt).trim()
  if (!raw) return ''
  const ms = Date.parse(raw)
  if (!Number.isFinite(ms)) return raw
  const remMin = Math.round((ms - Date.now()) / 60000)
  if (remMin > 0 && remMin < 60) return `in ${remMin}m`
  if (remMin >= 60 && remMin < 48 * 60) return `in ${Math.round(remMin / 60)}h`
  if (remMin >= 48 * 60) return `in ${Math.round(remMin / 1440)}d`
  return new Date(ms).toISOString().slice(11, 16) + 'Z'
}

function renderProjectHeartbeats({
  lane,
  loop,
  auroraLane,
  projMix,
  loopsData,
  mgrHealth,
  wmHealth,
  hasHeartbeats,
  hasLoop,
  missingLane,
  isPaused,
  running,
  ready,
  hasMaxCap,
  maxR,
  utilPct,
  showAuroraUtilPill,
  isStarved,
  isBurstActive,
  concAttr,
  tierMeta,
  floorVal,
  researchCapVal,
  isRedMainResearch,
  hasBacklogCounts,
  saturation,
  isRefillBusy,
  actionBusy,
  store,
  hasHumanPin,
  pinMaxRuns,
  pinSetBy,
  pinExpiresAt,
  pinReason
}) {
  return jsxs('div', {
    'data-slot': 'loop-heartbeat-pills',
    'data-lane': lane,
    style: {
      display: 'flex',
      alignItems: 'center',
      flexWrap: 'wrap',
      gap: '2px 9px',
      padding: '0 12px 5px 27px',
      fontSize: '0.63rem',
      fontVariantNumeric: 'tabular-nums',
      lineHeight: 1.35
    },
    children: [
      jsx(LaneGuardianPill, {
        lane,
        compact: true,
        guardian: loop || auroraLane || projMix || (loopsData?.aurora_lanes?.[lane] ?? null)
      }),
      mgrHealth
        ? (() => {
            const enabled = mgrHealth.enabled !== false
            const consec = Number(mgrHealth.consecutive_failures ?? 0) || 0
            const isFail = enabled && consec >= 1
            const isStale = enabled && !isFail && Boolean(mgrHealth.stale)
            const ageRef = isFail || isStale
              ? fmtHeartbeatAge(mgrHealth.last_success_age_s ?? mgrHealth.last_run_age_s, mgrHealth.last_success_at || mgrHealth.last_run_at)
              : fmtHeartbeatAge(mgrHealth.last_run_age_s ?? mgrHealth.last_success_age_s, mgrHealth.last_run_at || mgrHealth.last_success_at)
            const label = isFail
              ? `mgr FAIL x${consec}${ageRef ? ` · ${ageRef}` : (mgrHealth.stale ? ' · stale' : '')}`
              : isStale
                ? `mgr stale${ageRef ? ` ${ageRef}` : ''}`
                : enabled
                  ? `mgr${ageRef ? ` ${ageRef}` : ' ok'}`
                  : 'mgr paused'
            const fullLabel = isFail
              ? `Mgr: FAIL x${consec}${ageRef ? ` · ${ageRef} stale` : (mgrHealth.stale ? ' · stale' : '')}`
              : isStale
                ? `Mgr: STALE${ageRef ? ` · ${ageRef}` : ''}`
                : enabled
                  ? `Mgr: OK${ageRef ? ` ${ageRef} ago` : ''}`
                  : 'Mgr: paused'
            const tipParts = [
              fullLabel,
              mgrHealth.last_error ? `Error: ${str(mgrHealth.last_error)}` : '',
              mgrHealth.job_id ? `Job: ${str(mgrHealth.job_id)}` : '',
              mgrHealth.last_status ? `Status: ${str(mgrHealth.last_status)}` : '',
              mgrHealth.last_run_at ? `Last run: ${str(mgrHealth.last_run_at)}` : '',
              mgrHealth.last_success_at ? `Last OK: ${str(mgrHealth.last_success_at)}` : ''
            ].filter(Boolean)
            return jsxs('span', {
              'data-slot': 'heartbeat-pill-manager',
              'data-health-state': isFail ? 'error' : (isStale ? 'warn' : (enabled ? 'ok' : 'paused')),
              title: tipParts.join(' · '),
              style: {
                display: 'inline-flex',
                alignItems: 'center',
                gap: 4,
                padding: isFail ? '0 4px' : 0,
                borderRadius: isFail ? 4 : 0,
                background: isFail ? 'color-mix(in srgb, #ef4444 10%, transparent)' : 'transparent',
                color: isFail ? '#ef4444' : (isStale ? '#f59e0b' : C.muted),
                opacity: !enabled && !isFail && !isStale ? 0.65 : 1,
                fontWeight: isFail ? 650 : (isStale ? 600 : 500),
                whiteSpace: 'nowrap'
              },
              children: [
                !isFail && !isStale && enabled
                  ? jsx('span', { style: { width: 4, height: 4, borderRadius: '50%', background: '#22c55e', opacity: 0.65, flexShrink: 0 } })
                  : null,
                jsx('span', { children: label })
              ]
            })
          })()
        : null,
      wmHealth
        ? (() => {
            const consec = Number(wmHealth.consecutive_errors ?? 0) || 0
            const isErr = wmHealth.ok === false || Boolean(wmHealth.error) || consec >= 1
            const isStale = !isErr && Boolean(wmHealth.stale)
            const ageRef = fmtHeartbeatAge(wmHealth.age_s, wmHealth.last_run_at || wmHealth.last_ok_at)
            const label = isErr
              ? `ci ERR${consec > 1 ? ` x${consec}` : ''}`
              : isStale
                ? `ci stale${ageRef ? ` ${ageRef}` : ''}`
                : `ci${ageRef ? ` ${ageRef}` : ' ok'}`
            const fullLabel = isErr
              ? `CI Guard: ERR${consec > 1 ? ` x${consec}` : ''}`
              : isStale
                ? `CI Guard: STALE${ageRef ? ` (${ageRef})` : ''}`
                : `CI Guard: OK${ageRef ? ` ${ageRef} ago` : ''}`
            const tipParts = [
              fullLabel,
              wmHealth.error ? `Error: ${str(wmHealth.error)}` : '',
              wmHealth.main_state ? `main=${str(wmHealth.main_state)}` : '',
              wmHealth.action ? `action=${str(wmHealth.action)}` : '',
              wmHealth.last_run_at ? `Last run: ${str(wmHealth.last_run_at)}` : ''
            ].filter(Boolean)
            return jsxs('span', {
              'data-slot': 'heartbeat-pill-watch-main',
              'data-health-state': isErr ? 'error' : (isStale ? 'warn' : 'ok'),
              title: tipParts.join(' · '),
              style: {
                display: 'inline-flex',
                alignItems: 'center',
                gap: 4,
                padding: isErr ? '0 4px' : 0,
                borderRadius: isErr ? 4 : 0,
                background: isErr ? 'color-mix(in srgb, #ef4444 10%, transparent)' : 'transparent',
                color: isErr ? '#ef4444' : (isStale ? '#f59e0b' : C.muted),
                fontWeight: isErr ? 650 : (isStale ? 600 : 500),
                whiteSpace: 'nowrap'
              },
              children: [
                !isErr && !isStale
                  ? jsx('span', { style: { width: 4, height: 4, borderRadius: '50%', background: '#22c55e', opacity: 0.65, flexShrink: 0 } })
                  : null,
                jsx('span', { children: label })
              ]
            })
          })()
        : null,
      ...(hasHeartbeats
        ? renderSaturationPills({
            isDetail: false,
            lane,
            hasLoop,
            missingLane,
            isPaused,
            running,
            ready,
            hasMaxCap,
            maxCap: maxR,
            utilPct,
            showUtilPill: showAuroraUtilPill,
            isStarved,
            isBurstActive,
            concAttr,
            tierMeta,
            floorVal,
            researchCapVal,
            isRedMain: isRedMainResearch,
            hasBacklog: hasBacklogCounts,
            saturation,
            refillBusy: isRefillBusy,
            actionBusy,
            onRefill: () => store.saturateLoops?.({ lane })
          })
        : []),
      hasHumanPin
        ? jsx('span', {
            'data-slot': 'human-concurrency-pin-badge',
            title: [
              `Pinned: ${pinMaxRuns} by ${str(pinSetBy).trim()} · watch-main paused ${pinExpiresAt ? `(expires ${fmtShortPinExpiry(pinExpiresAt)})` : '(no TTL)'}`,
              pinReason ? `Reason: ${str(pinReason)}` : '',
              'repopt watch-main skips red-main throttling while a human pin is active.'
            ].filter(Boolean).join(' · '),
            style: {
              display: 'inline-flex',
              alignItems: 'center',
              padding: '0 5px',
              borderRadius: 4,
              background: 'color-mix(in srgb, #f59e0b 10%, transparent)',
              color: '#f59e0b',
              fontSize: '0.63rem',
              fontWeight: 600,
              fontVariantNumeric: 'tabular-nums',
              whiteSpace: 'nowrap'
            },
            children: `pin ${pinMaxRuns} (${pinExpiresAt ? fmtShortPinExpiry(pinExpiresAt).replace(/^in\s+/, '') : 'no TTL'})`
          })
        : null
    ]
  })
}

function renderExpandedProject({
  lane,
  isThrottled,
  throttleReason,
  nextGate,
  nextGateUnblocks,
  hasHumanHold,
  running,
  hasMaxCap,
  maxR,
  utilPct,
  ready,
  scheduled,
  blocked,
  floorVal,
  isStarved,
  concAttr,
  hasLoop,
  cbTripped,
  pendingSpecs,
  probesSum,
  groupsTotal,
  groupsDone,
  closedToday,
  rollingRate,
  etaStr,
  windowedBurnSeries,
  activeWin,
  sortedRoles,
  roleShare,
  projMix,
  policySource,
  rolePolicyPresets,
  store,
  loop,
  passInfo
}) {
  return jsxs('div', {
    'data-slot': 'project-row-expanded',
    'data-lane': lane,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 10,
      padding: '10px 16px 14px 28px',
      borderTop: `1px dashed color-mix(in srgb, ${C.border} 65%, transparent)`,
      background: 'color-mix(in srgb, var(--foreground) 3%, transparent)'
    },
    children: [
      // Throttle reason & Next Fan-Out Gate callouts
      isThrottled && throttleReason
        ? jsx('div', {
            'data-slot': 'loop-throttle-reason',
            title: throttleReason,
            style: { padding: '5px 8px', borderRadius: 7, border: '1px solid color-mix(in srgb, #ef4444 45%, transparent)', background: 'color-mix(in srgb, #ef4444 8%, transparent)', color: '#ef4444', fontSize: '0.72rem' },
            children: `⚠ ${throttleReason}`
          })
        : null,
      nextGate
        ? jsxs('div', {
            'data-slot': 'loop-card-next-gate',
            style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.73rem', color: '#f59e0b' },
            children: [
              nextGateUnblocks > 0
                ? jsx('span', { style: { padding: '1px 5px', borderRadius: 5, border: '1px solid color-mix(in srgb, #f59e0b 45%, transparent)', fontWeight: 700, fontSize: '0.65rem' }, children: `Unblocks ${nextGateUnblocks}` })
                : null,
              jsx('span', { style: { flex: 1 }, children: `Next Gate: ${str(nextGate.title || nextGate.nodeKey || nextGate)}` }),
              hasHumanHold
                ? jsx('span', { style: { padding: '0 5px', borderRadius: 999, border: '1px solid #ef4444', color: '#ef4444', fontSize: '0.6rem' }, children: 'HOLD' })
                : null
            ]
          })
        : null,

      // Pipeline stats + Velocity + Windowed Burnup mini-chart (configured loops & Aurora-only lanes)
      jsxs('div', {
        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 10 },
        children: [
          jsxs('div', {
            'data-slot': 'loop-pipeline-stats',
            style: { display: 'flex', flexWrap: 'wrap', gap: 6, fontSize: '0.7rem', fontVariantNumeric: 'tabular-nums' },
            children: [
              jsx('span', {
                style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${C.border}`, color: running > 0 ? '#3b82f6' : C.muted },
                children: hasMaxCap ? `${running}/${maxR} running${utilPct !== null ? ` (${utilPct}%)` : ''}` : `${running} running`
              }),
              ready > 0 ? jsx('span', { style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${C.border}`, color: C.muted }, children: `${ready} ready` }) : null,
              scheduled > 0 ? jsx('span', { style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${C.border}`, color: C.muted }, children: `${scheduled} sched` }) : null,
              blocked > 0 ? jsx('span', { style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${C.border}`, color: C.muted }, children: `${blocked} blocked` }) : null,
              floorVal !== null
                ? jsx('span', {
                    style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${isStarved ? 'color-mix(in srgb, #f59e0b 50%, transparent)' : C.border}`, color: isStarved ? '#f59e0b' : C.muted },
                    children: `floor ${floorVal} (${running}+${ready})`
                  })
                : null,
              concAttr && concAttr.badgeLabel
                ? jsx('span', {
                    'data-slot': 'expanded-concurrency-attribution',
                    title: concAttr.tooltip,
                    style: { padding: '2px 7px', borderRadius: 6, border: `1px solid color-mix(in srgb, ${concAttr.color} 50%, transparent)`, color: concAttr.color, fontWeight: 650 },
                    children: concAttr.badgeLabel
                  })
                : null,
              hasLoop && cbTripped > 0 ? jsx('span', { style: { padding: '2px 7px', borderRadius: 6, border: '1px solid color-mix(in srgb, #f59e0b 50%, transparent)', color: '#f59e0b', fontWeight: 650 }, children: `${cbTripped} CB tripped` }) : null,
              hasLoop && pendingSpecs > 0 ? jsx('span', { style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${C.accent}`, color: C.accent, fontWeight: 600 }, children: `${pendingSpecs} pending spec${pendingSpecs === 1 ? '' : 's'}` }) : null,
              hasLoop && probesSum && (probesSum.passing > 0 || probesSum.failing > 0)
                ? jsx('span', { style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${probesSum.failing > 0 ? '#ef4444' : C.border}`, color: probesSum.failing > 0 ? '#ef4444' : '#22c55e' }, children: `probes ${probesSum.passing}/${probesSum.total}` })
                : null,
              hasLoop && groupsTotal > 0 ? jsx('span', { style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${C.border}`, color: C.muted }, children: `${groupsDone}/${groupsTotal} tracks` }) : null,
              hasLoop && (closedToday > 0 || rollingRate > 0)
                ? jsx('span', { style: { padding: '2px 7px', borderRadius: 6, border: `1px solid ${C.border}`, color: C.muted }, children: [closedToday > 0 ? `+${closedToday} today` : '', rollingRate > 0 ? `${Math.round(rollingRate)}/d` : '', etaStr ? `ETA ${etaStr}` : ''].filter(Boolean).join(' · ') })
                : null
            ]
          }),
          hasLoop && windowedBurnSeries.length >= 2
            ? jsxs('div', {
                style: { width: 180, marginLeft: 'auto', display: 'flex', flexDirection: 'column', gap: 2 },
                children: [
                  jsx('span', { style: { fontSize: '0.62rem', color: C.muted, textAlign: 'right' }, children: `${activeWin} burnup` }),
                  jsx(LoopsMiniSparkline, { series: windowedBurnSeries, windowLabel: activeWin })
                ]
              })
            : null
        ]
      }),

      // Detailed role breakdown for this project
      sortedRoles.length > 0
        ? jsxs('div', {
            'data-slot': 'project-expanded-roles',
            style: { display: 'flex', flexWrap: 'wrap', gap: 10, fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
            children: sortedRoles.map(r => {
              const rName = str(r.role)
              const rPct = roleShare(r)
              return jsxs('span', {
                style: { display: 'inline-flex', alignItems: 'center', gap: 4 },
                children: [
                  jsx('span', { style: { width: 6, height: 6, borderRadius: '50%', background: roleColor(rName) } }),
                  jsx('span', { style: { color: 'var(--foreground)', fontWeight: 600 }, children: rName }),
                  jsx('span', { children: `${rPct.toFixed(1)}% (${fmtRoleMinutes(r.active_minutes)}, ${fmtRoleTokens(r.tokens)} tok, $${(Number(r.cost_usd) || 0).toFixed(2)})` })
                ]
              }, rName)
            })
          })
        : null,

      // Role ROI Strip + Policy Control Bar (available even when quiet in 1h window)
      projMix?.role_roi ? jsx(RoleRoiStrip, { roleRoi: projMix.role_roi, compact: true }) : null,
      policySource
        ? jsx(RolePolicyControlBar, {
            lane,
            policy: policySource.role_policy ?? null,
            effectivePolicy: policySource.effective_role_policy ?? null,
            setBy: policySource.role_policy_set_by ?? null,
            setAt: policySource.role_policy_set_at ?? null,
            expiresAt: policySource.role_policy_expires_at ?? null,
            rolePolicyPresets,
            onSave: (l, payload) => store.updateLaneRolePolicy?.(l, payload),
            compact: true
          })
        : null,

      // Navigation & Metadata Footer
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', paddingTop: 4, borderTop: `1px solid color-mix(in srgb, ${C.border} 45%, transparent)` },
        children: [
          hasLoop
            ? jsx('span', {
                style: { fontSize: '0.68rem', color: C.muted },
                children: [loop.merge_mode ? str(loop.merge_mode) : '', passInfo?.schedule ? `pass ${str(passInfo.schedule)}${passInfo.last_status ? ` (${str(passInfo.last_status)})` : ''}` : ''].filter(Boolean).join(' · ')
              })
            : null,
          hasLoop
            ? jsxs('div', {
                style: { marginLeft: 'auto', display: 'inline-flex', gap: 6 },
                children: [
                  jsx('button', { type: 'button', className: BTN, 'data-action': 'open-expanded-dag', onClick: () => store.openLoopDetail?.(lane, 'dag'), children: 'DAG →' }),
                  jsx('button', { type: 'button', className: BTN, 'data-action': 'open-expanded-roles', onClick: () => store.openLoopDetail?.(lane, 'roles'), children: 'Roles & ROI →' }),
                  jsx('button', { type: 'button', className: BTN, style: ACCENT, 'data-action': 'open-expanded-detail', onClick: () => store.openLoopDetail?.(lane, 'progress'), children: 'Flight Deck →' })
                ]
              })
            : null
        ]
      })
    ]
  })
}

function renderPortfolioProject({
  item,
  actionBusy,
  expandedProjects,
  activeWin,
  roleMetric,
  toggleProjectExpand,
  store,
  loopsData,
  rolePolicyPresets
}) {
  const {
    lane, title, hasLoop, loop, auroraLane, projMix, roleMix, health, saturation, concAttr, totals,
    settled, total, pct, running, ready, hasMaxCap, maxR, scheduled, blocked,
    cbTripped, missingLane, isPaused, throttleReason, isThrottled,
    nextGate, hasHumanHold, statusBadge,
    pinMaxRuns, pinSetBy, pinReason, pinExpiresAt, hasHumanPin
  } = item
  const mgrHealth = health?.manager && typeof health.manager === 'object' ? health.manager : null
  const wmHealth = health?.watch_main && typeof health.watch_main === 'object' ? health.watch_main : null
  const isStarved = Boolean(saturation?.starved)
  const isBurstActive = concAttr?.kind === 'burst'
  const tierMeta = hasLoop ? saturationTierMeta(saturation?.tier) : null
  const floorVal = !missingLane && saturation && saturation.min_active_runs != null
    ? parseMaxCap(saturation.min_active_runs)
    : null
  const researchCapVal = hasLoop && saturation && saturation.research_cap != null
    ? (Number(saturation.research_cap) || 0)
    : null
  const isRedMainResearch = isLaneMainCiRed({ watchMain: wmHealth, saturation, concAttr })
  const hasBacklogCounts = Boolean(saturation && (
    saturation.ideas_count != null
    || saturation.proposed_count != null
    || saturation.active_specs_count != null
  ))
  const showAuroraUtilPill = Boolean(!hasLoop && hasMaxCap && maxR > 0 && (saturation || isBurstActive || concAttr?.kind === 'throttle'))
  const hasHeartbeats = Boolean(
    mgrHealth
    || wmHealth
    || isStarved
    || isBurstActive
    || tierMeta
    || floorVal !== null
    || researchCapVal !== null
    || hasBacklogCounts
    || showAuroraUtilPill
  )
  const isRefillBusy = actionBusy === `saturate:${lane}`
  const utilPct = hasMaxCap && maxR > 0
    ? (saturation?.utilization_pct != null && Number.isFinite(Number(saturation.utilization_pct))
        ? Math.round(Number(saturation.utilization_pct))
        : Math.round((running / maxR) * 100))
    : null
  const liveCellTooltip = [
    hasLoop
      ? (hasMaxCap ? `${running}/${maxR} active${utilPct !== null ? ` (${utilPct}%)` : ''}` : `${running} active (uncapped Aurora lane)`)
      : (hasMaxCap ? `Aurora lane · ${running}/${maxR} active${utilPct !== null ? ` (${utilPct}%)` : ''}` : `Aurora lane · ${running} active (uncapped)`),
    floorVal !== null ? `floor ${floorVal} (${running}+${ready})` : '',
    concAttr && concAttr.kind !== 'default' ? concAttr.tooltip : '',
    hasLoop && etaStrForTip() ? etaStrForTip() : ''
  ].filter(Boolean).join(' · ')
  function etaStrForTip() {
    const es = fmtLoopEta(loop?.rolling_eta_days ?? loop?.rollingEtaDays)
    const ct = Number(loop?.closed_today ?? loop?.closedToday ?? 0) || 0
    return [es ? `ETA ${es}` : '', ct > 0 ? `+${ct} today` : ''].filter(Boolean).join(' · ')
  }
  const policySource = projMix || (!missingLane ? loop : null) || auroraLane
  const isExpanded = Boolean(expandedProjects[lane])
  const closedToday = Number(loop?.closed_today ?? loop?.closedToday ?? 0) || 0
  const rollingRate = Number(loop?.rolling_rate_per_day ?? loop?.rollingRatePerDay ?? 0) || 0
  const etaStr = fmtLoopEta(loop?.rolling_eta_days ?? loop?.rollingEtaDays)
  const burnSeries = Array.isArray(loop?.burn_series) ? loop.burn_series : []
  const windowedBurnSeries = filterBurnSeriesByWindow(burnSeries, activeWin)
  const nextGateUnblocks = nextGate ? (Number(nextGate.downstreamCount ?? nextGate.unblocks ?? 0) || 0) : 0
  const pendingSpecs = Number(loop?.pending_specs ?? 0) || 0
  const probesSum = loop?.probes_summary && typeof loop.probes_summary === 'object' ? loop.probes_summary : null
  const groupsTotal = Number(loop?.groups_total ?? 0) || 0
  const groupsDone = Number(loop?.groups_done ?? 0) || 0
  const passInfo = loop?.pass && typeof loop.pass === 'object' ? loop.pass : null

  const pRoles = Array.isArray(roleMix?.by_role) ? roleMix.by_role : []
  const pRoleMetricTot = pRoles.reduce((s, r) => s + roleMetricVal(r, roleMetric), 0)
  const pRoleTimeTot = pRoles.reduce((s, r) => s + roleMetricVal(r, 'time'), 0)
  const pRoleRunsTot = pRoles.reduce((s, r) => s + (Number(r?.runs) || 0), 0)
  const roleShare = r => {
    if (pRoleMetricTot > 0) return roleMetricPct(r, roleMetric, pRoleMetricTot)
    if (pRoleTimeTot > 0) return roleMetricPct(r, 'time', pRoleTimeTot)
    if (pRoleRunsTot > 0) return ((Number(r?.runs) || 0) / pRoleRunsTot) * 100
    return 0
  }
  const sortedRoles = [...pRoles]
    .filter(r => (Number(r?.runs) || 0) > 0 || roleMetricVal(r, roleMetric) > 0)
    .sort((a, b) => roleMetricVal(b, roleMetric) - roleMetricVal(a, roleMetric) || (Number(b?.runs) || 0) - (Number(a?.runs) || 0))
  const topRole = str(sortedRoles[0]?.role || 'builder')
  const mixTooltip = sortedRoles.length
    ? `${title} (${activeWin}) — ` + sortedRoles.map(r => `${str(r.role)} ${roleShare(r).toFixed(1)}%`).join(' · ')
    : `${title} (${activeWin})`
  const projSeries = Array.isArray(projMix?.series) && projMix.series.length >= 2
    ? projMix.series
    : (Array.isArray(sortedRoles[0]?.series) && sortedRoles[0].series.length >= 2 ? sortedRoles[0].series : [])

  return jsxs('div', {
    'data-slot': 'loop-portfolio-row',
    'data-lane': lane,
    'data-expanded': isExpanded ? 'true' : 'false',
    style: {
      display: 'flex',
      flexDirection: 'column',
      borderBottom: `1px solid color-mix(in srgb, ${C.border} 50%, transparent)`,
      minWidth: 900
    },
    children: [
      // Collapsed / Summary Row (clickable to expand inline)
      jsxs('div', {
        role: 'button',
        tabIndex: 0,
        'data-action': 'toggle-project-row',
        onClick: () => toggleProjectExpand(lane),
        onKeyDown: e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleProjectExpand(lane) } },
        style: {
          display: 'grid',
          gridTemplateColumns: UNIFIED_GRID_COLS,
          alignItems: 'center',
          columnGap: 8,
          padding: '5px 12px 2px',
          cursor: 'pointer',
          fontSize: '0.75rem',
          fontVariantNumeric: 'tabular-nums',
          background: isExpanded ? 'color-mix(in srgb, var(--foreground) 4%, transparent)' : 'transparent'
        },
        children: [
          // Col 1: Compact Chevron + Project Name
          jsxs('div', {
            title,
            style: { display: 'inline-flex', alignItems: 'center', gap: 5, minWidth: 0 },
            children: [
              jsx('span', { style: { color: C.muted, fontSize: '0.7rem', width: 10, flexShrink: 0 }, children: isExpanded ? '▾' : '▸' }),
              jsx('strong', { style: { fontSize: '0.78rem', fontWeight: 700, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: title })
            ]
          }),

          // Col 2: Fixed Status Column (quiet dot + label; subtle tint only for red alerts)
          jsx('div', {
            'data-slot': 'project-status-cell',
            style: { display: 'inline-flex', alignItems: 'center', minWidth: 0 },
            children: jsxs('span', {
              'data-slot': statusBadge.slot,
              'data-status-tone': statusBadge.tone,
              title: statusBadge.title,
              style: {
                display: 'inline-flex',
                alignItems: 'center',
                gap: 5,
                padding: statusBadge.tone === 'red' ? '0 5px' : 0,
                borderRadius: statusBadge.tone === 'red' ? 4 : 0,
                background: statusBadge.tone === 'red' ? 'color-mix(in srgb, #ef4444 10%, transparent)' : 'transparent',
                color: statusBadge.tone === 'green' ? C.muted : statusBadge.color,
                fontSize: '0.66rem',
                fontWeight: statusBadge.tone === 'red' ? 650 : 550,
                whiteSpace: 'nowrap',
                maxWidth: '100%',
                overflow: 'hidden',
                textOverflow: 'ellipsis'
              },
              children: [
                jsx('span', { style: { width: 5.5, height: 5.5, borderRadius: '50%', background: statusBadge.color, flexShrink: 0 } }),
                jsx('span', { style: { overflow: 'hidden', textOverflow: 'ellipsis' }, children: statusBadge.label })
              ]
            })
          }),

          // Col 3: Progress (settled/total + slim bar)
          hasLoop
            ? jsxs('div', {
                style: { display: 'flex', flexDirection: 'column', gap: 3 },
                title: `${settled}/${total} (${pct}%)${etaStr ? ` · ETA ${etaStr}` : ''}`,
                children: [
                  jsx('span', { style: { fontSize: '0.72rem', fontWeight: 600, whiteSpace: 'nowrap' }, children: `${settled}/${total} (${pct}%)` }),
                  jsxs('div', {
                    style: { display: 'flex', height: 4, borderRadius: 999, background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', overflow: 'hidden' },
                    children: [
                      jsx('div', { style: { width: `${total ? (settled / total) * 100 : 0}%`, height: '100%', background: '#22c55e' } }),
                      jsx('div', { style: { width: `${total ? (running / total) * 100 : 0}%`, height: '100%', background: '#3b82f6' } })
                    ]
                  })
                ]
              })
            : jsx('span', { style: { color: C.muted, fontSize: '0.7rem' }, children: '—' }),

          // Col 4: Live concurrency (configured loops + Aurora-only lanes)
          !missingLane && (hasLoop || running > 0 || hasMaxCap)
            ? jsx('span', {
                'data-slot': 'project-live-cell',
                title: liveCellTooltip || undefined,
                style: { textAlign: 'right', fontSize: '0.74rem', fontWeight: 650, color: isThrottled ? '#ef4444' : (running > 0 ? '#22c55e' : C.muted), whiteSpace: 'nowrap' },
                children: hasMaxCap ? `${running}/${maxR}↻` : `${running}↻`
              })
            : jsx('span', { 'data-slot': 'project-live-cell', style: { textAlign: 'right', color: C.muted, fontSize: '0.7rem' }, children: '—' }),

          // Col 5: Work Mix stacked bar (mouseover shows full role breakdown — no dot-pill clutter)
          sortedRoles.length > 0
            ? jsxs('div', {
                'data-slot': 'project-role-stacked-bar',
                title: mixTooltip,
                style: { display: 'flex', width: '100%', height: 7, borderRadius: 999, overflow: 'hidden', background: 'color-mix(in srgb, var(--foreground) 10%, transparent)', gap: 1 },
                children: sortedRoles.map(r => {
                  const rName = str(r.role)
                  const rPct = roleShare(r)
                  if (rPct <= 0) return null
                  return jsx('div', {
                    'data-role': rName,
                    title: `${rName}: ${rPct.toFixed(1)}%`,
                    style: { width: `${rPct}%`, minWidth: 2, height: '100%', background: roleColor(rName) }
                  }, rName)
                })
              })
            : jsx('span', { style: { color: C.muted, fontSize: '0.68rem' }, children: '—' }),

          // Col 6: Trend line sparkline (mouseover shows role mix + totals)
          projSeries.length >= 2
            ? jsx('div', {
                title: mixTooltip,
                style: { display: 'flex', alignItems: 'center' },
                children: jsx(RoleMixSparkline, { series: projSeries, metric: roleMetric, color: roleColor(topRole), width: 92, height: 22 })
              })
            : jsx('span', { style: { width: 92, fontSize: '0.65rem', color: C.muted, textAlign: 'center' }, children: '—' }),

          // Col 7-10: Right-aligned tabular Time / Tokens / Cost / Runs
          jsx('span', { 'data-slot': 'project-total-time', style: { textAlign: 'right', fontSize: '0.72rem', color: roleMetric === 'time' ? 'var(--foreground)' : C.muted, fontWeight: roleMetric === 'time' ? 650 : 400, whiteSpace: 'nowrap' }, children: fmtRoleMinutes(totals.active_minutes) }),
          jsx('span', { 'data-slot': 'project-total-tokens', style: { textAlign: 'right', fontSize: '0.72rem', color: roleMetric === 'tokens' ? 'var(--foreground)' : C.muted, fontWeight: roleMetric === 'tokens' ? 650 : 400, whiteSpace: 'nowrap' }, children: `${fmtRoleTokens(totals.tokens)} tok` }),
          jsx('span', { 'data-slot': 'project-total-cost', style: { textAlign: 'right', fontSize: '0.72rem', color: roleMetric === 'cost' ? 'var(--foreground)' : C.muted, fontWeight: roleMetric === 'cost' ? 650 : 400, whiteSpace: 'nowrap' }, children: `$${Number(totals.cost_usd || 0).toFixed(2)}` }),
          jsx('span', { 'data-slot': 'project-total-runs', style: { textAlign: 'right', fontSize: '0.72rem', color: C.muted, whiteSpace: 'nowrap' }, children: `${Number(totals.runs) || 0} runs` }),

          // Col 11: Direct Flight Deck jump button
          hasLoop
            ? jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'open-loop-detail',
                'data-lane': lane,
                title: `Open ${title} Flight Deck`,
                onClick: e => { e.stopPropagation(); store.openLoopDetail?.(lane, 'progress') },
                style: { height: 22, padding: '0 6px', fontSize: '0.72rem', justifySelf: 'end' },
                children: '→'
              })
            : jsx('span', { children: '' })
        ]
      }),

      // Single compact inline metadata strip (Guardian + Heartbeats + Saturation + Human Pin)
      renderProjectHeartbeats({
        lane,
        loop,
        auroraLane,
        projMix,
        loopsData,
        mgrHealth,
        wmHealth,
        hasHeartbeats,
        hasLoop,
        missingLane,
        isPaused,
        running,
        ready,
        hasMaxCap,
        maxR,
        utilPct,
        showAuroraUtilPill,
        isStarved,
        isBurstActive,
        concAttr,
        tierMeta,
        floorVal,
        researchCapVal,
        isRedMainResearch,
        hasBacklogCounts,
        saturation,
        isRefillBusy,
        actionBusy,
        store,
        hasHumanPin,
        pinMaxRuns,
        pinSetBy,
        pinExpiresAt,
        pinReason
      }),

      // Inline Expanded Details Drawer (burnup, pipeline, blockers, role breakdown, policy bar, nav links)
      isExpanded
        ? renderExpandedProject({
          lane,
          isThrottled,
          throttleReason,
          nextGate,
          nextGateUnblocks,
          hasHumanHold,
          running,
          hasMaxCap,
          maxR,
          utilPct,
          ready,
          scheduled,
          blocked,
          floorVal,
          isStarved,
          concAttr,
          hasLoop,
          cbTripped,
          pendingSpecs,
          probesSum,
          groupsTotal,
          groupsDone,
          closedToday,
          rollingRate,
          etaStr,
          windowedBurnSeries,
          activeWin,
          sortedRoles,
          roleShare,
          projMix,
          policySource,
          rolePolicyPresets,
          store,
          loop,
          passInfo
        })
        : null
    ]
  }, lane)
}
