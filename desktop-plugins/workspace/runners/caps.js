// Split from runners/view.js: caps
import { host } from '@hermes/plugin-sdk'
import { createElement as h, useEffect, useRef, useState } from 'react'
import { SCALER_COMMIT_MS, createScalerClient } from './scaler-client.js'
import { POLL_OPEN_MS, busySlots, text } from './core.js'

const validCap = n => Number.isInteger(n) && n >= 1 && n <= 32
function validCaps(body) {
  if (body?.contract_version !== 1 || body.ok !== true || !validCap(body.default) ||
      !Array.isArray(body.slots) || !body.slots.every(row => /^worker-a[1-9][0-9]*$/.test(row.slot) &&
        validCap(row.cap) && typeof row.override === 'boolean' &&
        ['delivered', 'pending', 'failed', 'not_live'].includes(row.delivery) &&
        (row.adopted === null || typeof row.adopted === 'boolean') &&
        (row.error === null || typeof row.error === 'string')) ||
      new Set(body.slots.map(row => row.slot)).size !== body.slots.length)
    throw Error('Invalid scaler response')
  return body
}
const CAPS_TIMEOUT_MS = 20000
// Both methods return confirmed saved desire. Delivery/adoption are independent per-slot observations.
export function createCapsClient(ctx, hostRef = host, options = {}) {
  return createScalerClient(ctx, hostRef, '/v1/scaler/caps', validCaps, { writeTimeoutMs: CAPS_TIMEOUT_MS, ...options })
}

// One normal fleet-cadence poll. Starts allocate order; only accepted completions supersede reads.
// Draft/write revisions and client-generation/unmount are hard fences; never retry a POST.
export function useCaps(client) {
  const [source, setSource] = useState(null), [draft, setDraft] = useState(null)
  const [error, setError] = useState(null), [saving, setSaving] = useState(false), [saved, setSaved] = useState(false)
  const current = useRef(null), pending = useRef(null), busy = useRef(0)
  const timer = useRef(null), savedTimer = useRef(null), generation = useRef(0), revision = useRef(0)
  const readSequence = useRef(0), acceptedRead = useRef(0)
  const acceptRead = (epoch, rev, read) => {
    if (epoch !== generation.current || rev !== revision.current || read <= acceptedRead.current) return false
    acceptedRead.current = read
    return true
  }
  useEffect(() => {
    const epoch = ++generation.current
    current.current = null; pending.current = null; busy.current = 0
    setSource(null); setDraft(null); setSaving(false); setSaved(false); setError(null)
    const load = async () => {
      if (!client || busy.current || pending.current || document.visibilityState === 'hidden') return
      const read = ++readSequence.current, rev = revision.current
      try {
        const next = await client.read()
        if (acceptRead(epoch, rev, read)) {
          current.current = next; setSource(next); setError(null)
        }
      } catch (e) {
        if (acceptRead(epoch, rev, read)) {
          current.current = null; setSource(null); setError(text(e?.message || e))
        }
      }
    }
    load()
    const poll = setInterval(load, POLL_OPEN_MS)
    return () => { generation.current++; clearInterval(poll); clearTimeout(timer.current); clearTimeout(savedTimer.current) }
  }, [client])
  const save = async payload => {
    if (!current.current) return
    clearTimeout(timer.current); clearTimeout(savedTimer.current); pending.current = null
    const owner = current.current, epoch = generation.current, rev = ++revision.current
    const alive = () => epoch === generation.current
    busy.current++; setSaving(true); setSaved(false); setError(null)
    try {
      const receipt = await client.write(owner, payload)
      if (!alive() || rev !== revision.current) return
      // A slot POST returns just that slot. Preserve the other rows until the normal full status poll.
      const rows = new Map((current.current || owner).limits.slots.map(row => [row.slot, row]))
      for (const row of receipt.limits.slots) rows.set(row.slot, row)
      const next = { ...receipt, limits: { ...receipt.limits, slots: [...rows.values()] } }
      current.current = next; setSource(next); setSaved(true)
      savedTimer.current = setTimeout(() => { if (alive()) setSaved(false) }, 2000)
    } catch (e) {
      if (alive() && rev === revision.current) setError(`Slots not saved: ${text(e?.message || e)}. No automatic retry.`)
    } finally {
      if (alive()) {
        busy.current--; setSaving(busy.current > 0)
        if (rev === revision.current) setDraft(null)
      }
    }
  }
  const change = value => {
    if (!current.current || !validCap(Number(value))) return
    clearTimeout(timer.current); revision.current++
    pending.current = Number(value); setDraft(Number(value))
  }
  const commit = () => {
    clearTimeout(timer.current)
    if (pending.current === null) return
    timer.current = setTimeout(() => {
      const value = pending.current
      if (value === current.current?.limits.default) { pending.current = null; setDraft(null); return }
      if (validCap(value)) void save({ all: value })
    }, SCALER_COMMIT_MS)
  }
  return { source, draft, error, saving, saved, save, change, commit }
}
export function CapsControls({ caps }) {
  if (!caps.source && !caps.error) return null
  return h('div', { className: 'hermes-fleet-scaler' },
    caps.source ? h('label', { title: 'Default for all managed workers; explicit per-worker overrides are preserved' },
      'Slots per worker ', h('input', { type: 'range', min: 1, max: 32, step: 1,
        'aria-label': 'Slots per worker',
        value: caps.draft ?? caps.source.limits.default,
        onChange: e => caps.change(e.target.value), onPointerUp: caps.commit, onKeyUp: caps.commit, onBlur: caps.commit }),
      h('output', null, String(caps.draft ?? caps.source.limits.default))) : null,
    caps.saving || caps.saved ? h('span', { role: 'status' }, caps.saving ? 'Saving…' : 'Saved') : null,
    caps.error ? h('span', { role: 'alert', 'data-state': 'degraded', className: 'hermes-fleet-warning', title: 'Slot controls degraded: response did not match the expected schema' }, `Slots degraded: ${caps.error}`) : null)
}
export function CapEditor({ m, caps, row }) {
  const [open, setOpen] = useState(false), [value, setValue] = useState(String(row.cap))
  const pending = row.adopted !== true
  const delivery = row.delivery === 'failed' ? `delivery failed: ${text(row.error || 'unknown error')}`
    : row.delivery === 'delivered' ? 'delivered, waiting for the worker'
    : row.delivery === 'not_live' ? 'worker not live' : 'delivery pending'
  const title = `${caps.source.limits.default} default · ${row.cap} for this worker` +
    (pending ? ` · Saved ${row.cap} · worker adopts it when it can (${delivery})` : '')
  return h('span', { className: 'hermes-fleet-cap' },
    h('button', { type: 'button', 'aria-label': `Edit slots for ${m.name}`, title, 'data-tip': title,
      onClick: () => { setValue(String(row.cap)); setOpen(!open) } },
      `${m.slots == null ? busySlots(m) : `${busySlots(m)}/${m.slots}`}${row.override ? ' ·' : ''}`,
      pending ? h('span', { 'data-cap-pending': true, 'aria-label': 'Saved, pending worker adoption',
        style: { opacity: .6, marginLeft: '3px' } }, '◌') : null),
    open ? h('span', { className: 'hermes-fleet-cap-editor', role: 'group', 'aria-label': `Edit ${m.name}` },
      h('input', { type: 'number', min: 1, max: 32, step: 1, value,
        'aria-label': `Slots for ${m.name}`, onChange: e => setValue(e.target.value) }),
      h('button', { type: 'button', 'data-action': 'save-cap', disabled: !/^\d+$/.test(value) || !validCap(Number(value)),
        onClick: () => { setOpen(false); void caps.save({ slot: m.name, cap: Number(value) }) } }, 'Save'),
      h('button', { type: 'button', 'data-action': 'reset-cap',
        onClick: () => { setOpen(false); void caps.save({ slot: m.name, clear: true }) } }, 'Reset to default'),
      h('button', { type: 'button', onClick: () => setOpen(false) }, 'Cancel')) : null)
}
