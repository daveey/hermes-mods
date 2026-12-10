import { useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'
import {
  ACCENT,
  BTN,
  C,
  DEFAULT_ROLE_POLICY_DIALS,
  matchRolePolicyPreset,
  normalizeRolePolicyPresets,
  resolveRolePolicyState,
  ROLE_POLICY_DIALS,
  str
} from './aurora-client.js'

export const ROLE_POLICY_LEVELS = [
  { id: 'off', label: 'Off' },
  { id: 'low', label: 'Low' },
  { id: 'med', label: 'Med' },
  { id: 'high', label: 'High' }
]

export const ROLE_POLICY_TTLS = [
  { id: '', label: 'Always', seconds: null },
  { id: '21600', label: '6h', seconds: 21600 },
  { id: '86400', label: '24h', seconds: 86400 },
  { id: '259200', label: '72h', seconds: 259200 }
]

function fmtPolicyExpiry(expiresAt) {
  const raw = str(expiresAt).trim()
  if (!raw) return ''
  const ms = Date.parse(raw)
  if (!Number.isFinite(ms)) return raw
  const remMin = Math.round((ms - Date.now()) / 60000)
  if (remMin <= 0) return 'expired'
  if (remMin < 60) return `${remMin}m left`
  const remH = Math.round(remMin / 60)
  if (remH < 48) return `${remH}h left`
  return `${Math.round(remH / 24)}d left`
}

export function RolePolicyControlBar({
  lane,
  policy = null,
  effectivePolicy = null,
  setBy = null,
  setAt = null,
  expiresAt = null,
  presets = null,
  rolePolicyPresets = null,
  onSave,
  compact = false,
  defaultExpanded = false
}) {
  const laneKey = str(lane).trim()
  const [expanded, setExpanded] = useState(Boolean(defaultExpanded))
  const [ttlId, setTtlId] = useState('')
  const [optimistic, setOptimistic] = useState(null)
  const [saving, setSaving] = useState(false)
  const [errMsg, setErrMsg] = useState('')
  const presetList = normalizeRolePolicyPresets(presets ?? rolePolicyPresets)
  const defaultDials = presetList.find(p => p.id === 'balanced')?.dials || DEFAULT_ROLE_POLICY_DIALS
  const baseState = resolveRolePolicyState(policy, effectivePolicy, presetList)
  const activePreset = optimistic ? optimistic.activePreset : baseState.activePreset
  const activeDials = optimistic ? optimistic.dials : baseState.dials
  const isCustom = optimistic ? optimistic.isCustom : baseState.isCustom
  const hasExplicit = optimistic ? !optimistic.cleared : baseState.hasExplicit
  const expiryTxt = optimistic?.cleared ? '' : fmtPolicyExpiry(expiresAt)
  const currentTtlSeconds = () => {
    const found = ROLE_POLICY_TTLS.find(t => t.id === ttlId)
    return found ? found.seconds : null
  }
  const commitPolicy = async (nextOptimistic, payload) => {
    if (!laneKey || typeof onSave !== 'function' || saving) return
    setOptimistic(nextOptimistic)
    setSaving(true)
    setErrMsg('')
    try {
      await onSave(laneKey, payload)
      setOptimistic(null)
    } catch (e) {
      setOptimistic(null)
      setErrMsg(str(e?.message || e || 'Failed to save role policy'))
    } finally {
      setSaving(false)
    }
  }
  const handlePresetClick = presetObj => {
    const nextDials = { ...presetObj.dials }
    const ttlSeconds = currentTtlSeconds()
    const payload = {
      preset: presetObj.id,
      ...(ttlSeconds ? { ttl_seconds: ttlSeconds } : {})
    }
    void commitPolicy(
      { activePreset: presetObj.id, dials: nextDials, isCustom: false, cleared: false },
      payload
    )
  }
  const handleDialClick = (dialKey, levelId) => {
    const nextDials = { ...activeDials, [dialKey]: levelId }
    const matched = matchRolePolicyPreset(nextDials, presetList)
    const nextPreset = matched || 'custom'
    const ttlSeconds = currentTtlSeconds()
    const payload = {
      preset: nextPreset,
      dials: nextDials,
      ...(ttlSeconds ? { ttl_seconds: ttlSeconds } : {})
    }
    void commitPolicy(
      { activePreset: nextPreset, dials: nextDials, isCustom: !matched, cleared: false },
      payload
    )
  }
  const handleResetClick = () => {
    void commitPolicy(
      { activePreset: 'balanced', dials: { ...defaultDials }, isCustom: false, cleared: true },
      { clear: true }
    )
  }
  return jsxs('div', {
    'data-slot': 'role-policy-control-bar',
    'data-lane': laneKey,
    style: {
      display: 'flex',
      flexDirection: 'column',
      gap: 6,
      padding: compact ? '4px 0 2px' : '10px 12px',
      ...(compact
        ? {}
        : {
            borderRadius: 10,
            border: `1px solid ${C.border}`,
            background: 'color-mix(in srgb, var(--foreground) 2%, transparent)'
          })
    },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', flexWrap: 'wrap', gap: 6 },
        children: [
          jsx('span', {
            style: {
              fontSize: compact ? '0.64rem' : '0.72rem',
              fontWeight: 650,
              color: C.muted,
              textTransform: 'uppercase',
              letterSpacing: '0.03em'
            },
            children: 'Policy'
          }),
          jsxs('div', {
            'data-slot': 'role-policy-presets',
            style: {
              display: 'inline-flex',
              alignItems: 'center',
              gap: 2,
              padding: 2,
              borderRadius: 7,
              border: `1px solid ${C.border}`,
              background: 'color-mix(in srgb, var(--foreground) 3%, transparent)'
            },
            children: presetList.map(p => {
              const selected = !isCustom && activePreset === p.id
              return jsx('button', {
                type: 'button',
                className: BTN,
                disabled: saving,
                'data-action': 'role-policy-preset',
                'data-preset': p.id,
                'data-lane': laneKey,
                'aria-pressed': selected ? 'true' : 'false',
                title: `Set ${laneKey} role policy preset to ${p.label}`,
                style: {
                  height: 20,
                  padding: '0 7px',
                  fontSize: '0.66rem',
                  border: 'none',
                  borderRadius: 5,
                  opacity: saving ? 0.7 : 1,
                  ...(selected
                    ? ACCENT
                    : { background: 'transparent', color: C.muted })
                },
                onClick: () => handlePresetClick(p),
                children: p.label
              }, p.id)
            })
          }),
          isCustom
            ? jsx('span', {
                'data-slot': 'role-policy-custom-badge',
                style: {
                  padding: '1px 6px',
                  borderRadius: 999,
                  border: '1px solid #6366f1',
                  color: '#818cf8',
                  fontSize: '0.62rem',
                  fontWeight: 700
                },
                children: 'Custom'
              })
            : null,
          jsxs('select', {
            'data-slot': 'role-policy-ttl',
            'data-lane': laneKey,
            'aria-label': `Role policy TTL for ${laneKey}`,
            disabled: saving,
            value: ttlId,
            onChange: e => setTtlId(str(e?.target?.value ?? '')),
            style: {
              height: 22,
              padding: '0 6px',
              borderRadius: 6,
              border: `1px solid ${C.border}`,
              background: 'var(--background)',
              color: C.muted,
              fontSize: '0.66rem',
              cursor: 'pointer'
            },
            children: ROLE_POLICY_TTLS.map(t =>
              jsx('option', { value: t.id, children: t.label }, t.id || 'always')
            )
          }),
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'role-policy-tune-toggle',
            'data-lane': laneKey,
            'aria-expanded': expanded ? 'true' : 'false',
            style: {
              height: 22,
              padding: '0 7px',
              fontSize: '0.66rem',
              ...(expanded ? ACCENT : {})
            },
            onClick: () => setExpanded(v => !v),
            children: expanded ? 'Tune ▴' : 'Tune ▾'
          }),
          expiryTxt
            ? jsx('span', {
                'data-slot': 'role-policy-expiry',
                title: `Expires at ${str(expiresAt)}`,
                style: { fontSize: '0.64rem', color: C.muted },
                children: expiryTxt
              })
            : null,
          !compact && setBy
            ? jsx('span', {
                style: { fontSize: '0.64rem', color: C.muted },
                title: setAt ? `Updated ${str(setAt)}` : undefined,
                children: `by ${str(setBy)}`
              })
            : null,
          saving
            ? jsx('span', {
                'data-slot': 'role-policy-saving',
                style: { fontSize: '0.64rem', color: '#818cf8', fontWeight: 600 },
                children: 'Saving…'
              })
            : null,
          errMsg
            ? jsx('span', {
                'data-slot': 'role-policy-error',
                role: 'alert',
                style: { fontSize: '0.66rem', color: '#ef4444' },
                children: errMsg
              })
            : null
        ]
      }),
      expanded
        ? jsxs('div', {
            'data-slot': 'role-policy-dials-panel',
            'data-lane': laneKey,
            style: {
              display: 'flex',
              flexDirection: 'column',
              gap: 8,
              padding: '8px 10px',
              borderRadius: 8,
              border: `1px solid color-mix(in srgb, ${C.border} 80%, transparent)`,
              background: 'color-mix(in srgb, var(--foreground) 3%, transparent)'
            },
            children: [
              jsx('div', {
                style: {
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fit, minmax(168px, 1fr))',
                  gap: 8
                },
                children: ROLE_POLICY_DIALS.map(dial => {
                  const curLv = activeDials[dial.key] || 'med'
                  return jsxs('div', {
                    'data-slot': 'role-policy-dial',
                    'data-dial': dial.key,
                    title: `${dial.label}: ${dial.hint}`,
                    style: {
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 4,
                      padding: '6px 8px',
                      borderRadius: 7,
                      border: `1px solid color-mix(in srgb, ${C.border} 70%, transparent)`,
                      background: 'color-mix(in srgb, var(--background) 65%, transparent)'
                    },
                    children: [
                      jsx('span', { style: { fontSize: '0.7rem', fontWeight: 650 }, children: dial.label }),
                      jsxs('div', {
                        style: { display: 'inline-flex', gap: 2 },
                        children: ROLE_POLICY_LEVELS.map(lv => {
                          const isSel = curLv === lv.id
                          return jsx('button', {
                            type: 'button',
                            className: BTN,
                            disabled: saving,
                            'data-action': 'role-policy-dial-level',
                            'data-lane': laneKey,
                            'data-dial': dial.key,
                            'data-level': lv.id,
                            'aria-pressed': isSel ? 'true' : 'false',
                            style: {
                              flex: 1,
                              height: 20,
                              padding: '0 4px',
                              fontSize: '0.64rem',
                              ...(isSel ? ACCENT : { color: C.muted })
                            },
                            onClick: () => handleDialClick(dial.key, lv.id),
                            children: lv.label
                          }, lv.id)
                        })
                      }),
                      jsx('span', {
                        'data-slot': 'role-policy-dial-hint',
                        style: { fontSize: '0.62rem', color: C.muted, lineHeight: 1.25 },
                        children: dial.hint
                      })
                    ]
                  }, dial.key)
                })
              }),
              jsxs('div', {
                style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 },
                children: [
                  jsx('span', {
                    style: { fontSize: '0.64rem', color: C.muted },
                    children: hasExplicit ? 'Active lane override' : 'Using default balanced policy'
                  }),
                  jsx('button', {
                    type: 'button',
                    'data-action': 'role-policy-reset',
                    'data-lane': laneKey,
                    disabled: saving,
                    onClick: handleResetClick,
                    style: {
                      background: 'transparent',
                      border: 'none',
                      padding: 0,
                      fontSize: '0.66rem',
                      color: C.muted,
                      textDecoration: 'underline',
                      cursor: saving ? 'default' : 'pointer'
                    },
                    children: 'Reset to Default'
                  })
                ]
              })
            ]
          })
        : null
    ]
  })
}
