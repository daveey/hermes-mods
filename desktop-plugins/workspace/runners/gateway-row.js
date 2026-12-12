// Split from runners/view.js: gateway-row
import { createElement as h, useEffect, useState } from 'react'
import { MeterCell, SLOT_TITLE, Slot, ago, busySlots, canonicalMachine, fmtTokens, holdWord, loadParts, openCard, slotLimit, text, workerTroubleSummary } from './core.js'
import { CapEditor } from './caps.js'

export function GatewayRow({ m, now, snapshotNow = now, limit, caps }) {
  const capRow = caps?.source?.limits.slots.find(row => row.slot === m.name)
  const lim = slotLimit(m, limit)
  const over = (i) => !!lim && i >= lim.allowed
  const busy = busySlots(m)
  const runs = canonicalMachine(m) ? m.running.slice(0, busy) : m.running
  const free = canonicalMachine(m) ? m.free_schedulable_slots : m.slots == null ? 0 : Math.max(0, m.slots - busy)
  const freeState = m.state === 'active' ? 'idle' : m.state === 'draining' ? 'draining' : 'unknown'
  const v = loadParts(m.load, snapshotNow)
  const trouble = workerTroubleSummary(m, snapshotNow)
  const staleMetrics = !!trouble?.troubles.some((t) => t.kind === 'stale_metrics')
  const diskTrouble = trouble?.troubles.find((t) => t.kind === 'low_disk') || null
  // A held machine that is still up or still holds a card. Once it is off ('stopped') it has no row: StoppedNote.
  const held = m.state === 'draining'
  const word = holdWord(m)
  const holdTail = word === 'enrolling' ? 'a new machine, takes cards once it passes its checks' : 'finishes running cards, takes no new ones'
  const drainNote = held
    ? m.hold_reason === undefined
      ? `${word}: reason unavailable (dashboard older than hold metadata); ${holdTail}`
      : `${word}: ${m.hold_reason ? text(m.hold_reason) : 'no reason recorded'} (held by ${m.hold_owner ? text(m.hold_owner) : m.hold_by ? text(m.hold_by) : 'unknown'}, ${typeof m.hold_at === 'number' ? ago(now - m.hold_at) : 'time unknown'}); ${holdTail}`
    : null
  const meta = [
    trouble ? trouble.tooltip : null,
    m.pinned_only ? 'pinned only' : null,
    m.slots == null ? 'slots not set' : m.slots_source === 'local' ? 'slots from local cap' : null,
    lim && lim.throttled ? `${lim.throttled} slot(s) crossed out: ${lim.why}` : null,
    drainNote || m.reason,
    staleMetrics ? null : (v ? (v.stale ? `load ${v.stale}` : null) : 'load not reported')
  ].filter(Boolean).join(' · ')
  // Flags and reasons are a small (i) at the end of the row; its tooltip is drawn by CSS from data-tip
  // (native title tooltips do not show inside the Desktop popover).
  return h('div', {
    className: `hermes-fleet-row is-${m.state}${trouble ? ` is-trouble is-trouble-${trouble.severity}` : ''}`,
    'data-machine': m.name,
    'data-trouble': trouble ? trouble.troubles.map((t) => t.kind).join(',') : undefined
  },
    h('span', { className: 'hermes-fleet-name' },
      trouble ? h('span', { className: `hermes-fleet-trouble-dot is-${trouble.severity}`, 'aria-hidden': 'true' }) : null,
      h('span', { className: 'hermes-fleet-machine-name' }, text(m.name)),
      trouble ? h('span', {
        className: `hermes-fleet-trouble-badge is-${trouble.severity}`,
        'data-trouble-badge': trouble.troubles[0].kind,
        title: trouble.tooltip
      }, trouble.badge) : null,
      drainNote ? h('span', { className: 'hermes-fleet-drain-label', title: drainNote }, word) : null),
    h('span', { className: 'hermes-fleet-slots' },
      ...runs.map((r, i) => h(Slot, {
        key: `${r.board}/${r.task}`, state: m.state === 'lost' ? 'lost' : 'busy', throttled: over(i),
        title: `${r.task} · ${text(r.title)}\nboard ${r.board}${r.started_at ? ` · running ${ago(now - r.started_at * 1000)}` : ''}${over(i) ? `\nover the limit: ${lim.why}` : ''}`,
        onClick: () => openCard(r)
      })),
      ...Array.from({ length: Math.max(0, busy - runs.length) }, (_, i) => h(Slot, {
        key: `busy-${i}`, state: m.state === 'lost' ? 'lost' : 'busy', title: 'Busy slot (card details unavailable)'
      })),
      ...Array.from({ length: free }, (_, i) => {
        const x = over(m.running.length + i)
        return h(Slot, { key: `free-${i}`, state: freeState, throttled: x, title: drainNote || (x ? `cannot start: ${lim.why}` : SLOT_TITLE[freeState]) })
      }),
      ...Array.from({ length: canonicalMachine(m) ? Math.max(0, m.slots - busy - free) : 0 }, (_, i) => h(Slot, {
        key: `unavailable-${i}`, state: 'unknown', throttled: true,
        title: 'Slot unavailable according to canonical fleet capacity'
      }))),
    h('span', { className: 'hermes-fleet-cell hermes-fleet-waiting', title: m.waiting != null ? `${m.waiting} unleased ready card(s) for gateway-dispatched profiles match placement labels (including skill labels) on ${m.name}. Need a slot here; portable cards can also fit other machines. Does not include transient admission limits or machine availability.` : undefined }, m.waiting != null ? `${m.waiting}` : ''),
    h('span', { className: 'hermes-fleet-cell hermes-fleet-ineligible', title: m.ineligible != null ? `${m.ineligible} unleased ready card(s) for gateway-dispatched profiles cannot run here: placement labels, skill labels, machine pins or pinned-only policy do not match ${m.name}, or the card is another gateway's default-placement card that ${m.name} never picks up.` : undefined }, m.ineligible != null ? `${m.ineligible}` : ''),
    h(MeterCell, { k: 'cpu', v, staleMetrics }),
    h(MeterCell, { k: 'ram', v, staleMetrics }),
    h(MeterCell, { k: 'disk', v, staleMetrics, diskSeverity: diskTrouble?.severity || null }),
    h('span', {
      className: `hermes-fleet-cell hermes-fleet-tok${limit?.cost_source === 'measured' ? '' : ' is-none'}`,
      title: typeof limit?.tokens_per_slot_per_s === 'number'
        ? (limit.cost_source === 'measured' ? 'measured on this machine, last 15 min' : 'fleet median: too little run time here to measure')
        : 'not measured'
    }, typeof limit?.tokens_per_slot_per_s === 'number' ? fmtTokens(limit.tokens_per_slot_per_s * 60) : '–'),
    h('span', { className: 'hermes-fleet-count' },
      capRow ? h(CapEditor, { m, caps, row: capRow }) : m.slots == null ? `${busy}` : `${busy}/${m.slots}`),
    meta ? h('span', { className: 'hermes-fleet-info', role: 'img', tabIndex: 0, 'data-tip': meta, 'aria-label': `${text(m.name)}: ${meta}` }, 'i')
      : h('span', { className: 'hermes-fleet-info is-empty', 'aria-hidden': 'true' })
  )
}


export function SlotRepair({ slot, route, repairClient, sourceError }) {
  const [prep, setPrep] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    let cancel = false
    repairClient.prepare(route, slot, sourceError).then(
      (p) => { if (!cancel) setPrep(p) },
      (e) => { if (!cancel) setError(e?.safe ? e.message : 'Could not check repair status') }
    )
    return () => { cancel = true }
  }, [slot.id])
  return h('div', {
    className: 'hermes-fleet-pop', role: 'dialog', 'aria-label': `Actions for ${text(slot.runner)}`
  },
    h('div', { className: 'hermes-fleet-pop-title' }, text(slot.runner)),
    h('button', {
      type: 'button',
      'data-repair-action': slot.id || '',
      'data-repair-ready': prep ? '1' : '0',
      disabled: !prep?.enabled || busy,
      title: prep?.reason || prep?.label || 'Checking repair status',
      onClick: async () => {
        if (!prep?.enabled || busy || !prep.row) return
        setBusy(true)
        setError('')
        try { await repairClient.repair(prep.row) }
        catch (e) { setError(e?.safe ? e.message : 'Could not open repair session') }
        finally { setBusy(false) }
      }
    }, busy ? 'Opening repair session…' : (prep?.label || 'Repair in new session')),
    error ? h('div', { role: 'alert' }, error) : null,
    prep && !prep.enabled ? h('div', { className: 'hermes-fleet-note' }, prep.reason) : null
  )
}
