import { useValue } from '@hermes/plugin-sdk'
import { useEffect, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'
import { ACCENT, BTN, C, FALLBACK_BOOL_ATOM, ROLE_POLICY_DIALS, str } from './aurora-client.js'

const label = value => str(value).replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase())
const presetLabels = { blitz_build: 'Blitz', harden_simplify: 'Harden', explore_ideate: 'Explore' }

export function useLanePolicy(store, lane) {
  const gateway = useValue(store?.$loopsGateway || FALLBACK_BOOL_ATOM)
  const snapshots = useValue(store?.$lanePolicies || FALLBACK_BOOL_ATOM)
  useEffect(() => {
    if (!lane || !store?.fetchLanePolicy) return
    let pending = false
    const refresh = async () => {
      if (pending) return
      pending = true
      try { await store.fetchLanePolicy(lane) } catch {} finally { pending = false }
    }
    void refresh()
    const timer = setInterval(refresh, 15_000)
    return () => clearInterval(timer)
  }, [store, gateway, lane])
  return snapshots?.[JSON.stringify([gateway, lane])]
}

export function policyControls(snapshot) {
  const registry = Object.fromEntries((snapshot?.schema?.switches || []).map(entry => [entry.key, entry]))
  const policy = snapshot?.policy
  const switches = policy?.switches || {}
  const preset = registry['roles.preset']
  const dials = Object.values(registry).filter(entry => entry.key.startsWith('roles.dials.')).map(entry => {
    const key = entry.key.slice('roles.dials.'.length)
    const display = ROLE_POLICY_DIALS.find(dial => dial.key === key)
    return { ...entry, key, label: display?.label || label(key), hint: entry.description || display?.hint }
  })
  return {
    registry, switches, preset, dials, gateway: snapshot?.gateway,
    revision: Array.isArray(snapshot?.schema?.switches) ? policy?.revision : undefined,
    presets: (preset?.values || []).filter(id => id !== 'custom').map(id => ({ id, label: presetLabels[id] || label(id) })),
    activePreset: switches['roles.preset']?.effective,
    hasExplicit: Object.entries(switches).some(([key, entry]) => key.startsWith('roles.') && entry.active)
  }
}

export function policyTtl(entry, value) {
  const seconds = Number(value)
  if (!Number.isSafeInteger(seconds) || seconds <= 0) return {}
  const range = entry?.ttl_range
  if (entry?.ttl_values?.includes(seconds) ||
      (range && seconds >= (range.min ?? range[0]) && seconds <= (range.max ?? range[1]))) {
    return { ttl_seconds: seconds }
  }
  return {}
}

export function PolicyTtlInput({ entry, value, onChange, disabled, ...props }) {
  const range = entry?.ttl_range
  const common = { ...props, value, disabled, onChange: e => onChange(e.target.value) }
  if (entry?.ttl_values?.length) return jsx('select', {
    ...common,
    children: [jsx('option', { value: '', children: 'Always' }, 'always'),
      ...entry.ttl_values.map(seconds => jsx('option', { value: seconds, children: `${seconds}s` }, seconds))]
  })
  if (range) return jsx('input', {
    ...common, type: 'number', min: range.min ?? range[0], max: range.max ?? range[1], step: 1, placeholder: 'Always'
  })
  return null
}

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
  store,
  compact = false,
  defaultExpanded = false
}) {
  const laneKey = str(lane).trim()
  const snapshot = useLanePolicy(store, laneKey)
  const { switches, preset, dials, revision, gateway, presets: presetList, activePreset, hasExplicit } = policyControls(snapshot)
  const [expanded, setExpanded] = useState(Boolean(defaultExpanded))
  const [ttls, setTtls] = useState({})
  const ttlId = ttls['roles.preset'] ?? ''
  const [saving, setSaving] = useState(false)
  const [errMsg, setErrMsg] = useState('')
  if (!Number.isSafeInteger(revision)) return null
  const isCustom = activePreset === 'custom' || dials.some(dial => switches[`roles.dials.${dial.key}`]?.active)
  const attribution = switches['roles.preset']
  const { set_by: setBy, set_at: setAt, expires_at: expiresAt } = attribution || {}
  const expiryTxt = fmtPolicyExpiry(expiresAt)
  const invalidPresetTtl = ttlId !== '' && !policyTtl(preset, ttlId).ttl_seconds
  const commitPolicy = async payload => {
    if (!laneKey || !store?.updateLaneRolePolicy || saving) return
    setSaving(true)
    setErrMsg('')
    try {
      await store.updateLaneRolePolicy(laneKey, { ...payload, expected_revision: revision }, gateway)
    } catch (e) {
      setErrMsg(str(e?.message || e || 'Failed to save role policy'))
    } finally {
      setSaving(false)
    }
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
                disabled: saving || invalidPresetTtl,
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
                onClick: () => void commitPolicy({ preset: p.id, ...policyTtl(preset, ttlId) }),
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
          jsx(PolicyTtlInput, {
            entry: preset,
            'data-slot': 'role-policy-ttl',
            'data-lane': laneKey,
            'aria-label': `Role policy TTL (seconds) for ${laneKey}`,
            disabled: saving,
            value: ttlId,
            onChange: value => setTtls(previous => ({ ...previous, 'roles.preset': value })),
            style: {
              height: 22,
              padding: '0 6px',
              borderRadius: 6,
              border: `1px solid ${C.border}`,
              background: 'var(--background)',
              color: C.muted,
              fontSize: '0.66rem',
              cursor: 'pointer'
            }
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
                children: dials.map(dial => {
                  const dialTtl = ttls[dial.key] ?? ''
                  const ttl = policyTtl(dial, dialTtl)
                  const curLv = switches[`roles.dials.${dial.key}`]?.effective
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
                        children: (dial.values || []).map(lv => {
                          const isSel = curLv === lv
                          return jsx('button', {
                            type: 'button',
                            className: BTN,
                            disabled: saving || (dialTtl !== '' && !ttl.ttl_seconds),
                            'data-action': 'role-policy-dial-level',
                            'data-lane': laneKey,
                            'data-dial': dial.key,
                            'data-level': lv,
                            'aria-pressed': isSel ? 'true' : 'false',
                            style: {
                              flex: 1,
                              height: 20,
                              padding: '0 4px',
                              fontSize: '0.64rem',
                              ...(isSel ? ACCENT : { color: C.muted })
                            },
                            onClick: () => void commitPolicy({ dials: { [dial.key]: lv }, ...ttl }),
                            children: label(lv)
                          }, lv)
                        })
                      }),
                      jsx(PolicyTtlInput, {
                        entry: dial,
                        value: dialTtl,
                        onChange: value => setTtls(previous => ({ ...previous, [dial.key]: value })),
                        disabled: saving,
                        'aria-label': `${dial.label} TTL (seconds) for ${laneKey}`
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
                    children: hasExplicit ? 'Active lane override' : 'Using default policy'
                  }),
                  jsx('button', {
                    type: 'button',
                    'data-action': 'role-policy-reset',
                    'data-lane': laneKey,
                    disabled: saving,
                    onClick: () => void commitPolicy({ clear: true }),
                    style: {
                      background: 'transparent',
                      border: 'none',
                      padding: 0,
                      fontSize: '0.66rem',
                      color: C.muted,
                      textDecoration: 'underline',
                      cursor: saving ? 'default' : 'pointer'
                    },
                    title: 'Apply CP default values as an explicit lane override; this does not remove the override.',
                    children: 'Apply defaults as lane override'
                  })
                ]
              })
            ]
          })
        : null
    ]
  })
}
