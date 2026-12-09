/**
 * Session Rotate — pre-compaction context rotator (paired with spin-out).
 *
 * Once an interactive session reaches 75% of its compaction threshold, the backend agent hook
 * (`plugins/session-rotate`) pre-stages an active continuation brief in the background. When a turn
 * finishes (or you switch into a high-context session), this plugin shows a compact composer banner:
 *
 *   [Rotate]        launch `<Title> (Cont.)` in the same cwd/profile with the active brief + @session
 *                   pointer, adopt open Kanban cards on turn 1, archive the bloated parent, and focus
 *                   the fresh continuation.
 *   [Keep parent]   same rotation, leaving the parent session unarchived in the sidebar.
 *   [Dismiss]       hide the automatic banner for the rest of this session.
 *
 * Manual trigger: ⌥⌘R (`mod+alt+r`) or Command Palette "Rotate session into fresh continuation"
 * rotates at any context size (synthesizing the brief on demand if not pre-staged yet).
 * Unattended opt-in: Command Palette "Session rotate: toggle unattended auto-rotate at 88% threshold"
 * (`session-rotate.unattended`) automatically rotates idle finished turns once context reaches >=88%
 * of compaction with a ready brief.
 */
import { COMPOSER_AREAS, host, KEYBINDS_AREA, PALETTE_AREA, useValue } from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'
import { useSyncExternalStore } from 'react'

const ID = 'session-rotate'
const COMBO = 'mod+alt+r'
const AUTO_KEY = 'session-rotate.auto'
const UNATTENDED_KEY = 'session-rotate.unattended'
const TURN_DELAY_MS = 1200
const FOCUS_DELAY_MS = 350

let ctxRef = null
let apiVersion = 0

async function probeApi() {
  if (!ctxRef) return 0
  try {
    const r = await ctxRef.rest('/ping', { timeoutMs: 10000 })
    apiVersion = Number(r?.api) || 0
  } catch {
    apiVersion = 0
  }
  return apiVersion
}

let banner = null // { parent, profile, phase: 'ready'|'rotating'|'done'|'error', auto, status, step, childStored, nextTitle, error, busReported }
const subs = new Set()
const emit = () => subs.forEach(fn => fn())
const setBanner = next => {
  banner = next
  emit()
}
const patchBanner = (parent, patch) => {
  if (banner && banner.parent === parent) setBanner({ ...banner, ...patch })
}
const useBanner = () => useSyncExternalStore(fn => (subs.add(fn), () => subs.delete(fn)), () => banner, () => banner)

const dismissed = new Set()
const log = (...a) => console.info('[session-rotate]', ...a)

const autoOn = () => {
  try {
    return window.localStorage.getItem(AUTO_KEY) !== 'off'
  } catch {
    return true
  }
}

const unattendedOn = () => {
  try {
    return window.localStorage.getItem(UNATTENDED_KEY) === 'on'
  } catch {
    return false
  }
}

function fmtTokens(n) {
  const v = Number(n) || 0
  if (v >= 1000000) return `${(v / 1000000).toFixed(2).replace(/\.?0+$/, '')}M`
  if (v >= 1000) return `${Math.round(v / 1000)}k`
  return String(v)
}

function busReport(targetParent, event) {
  if (!banner || banner.parent !== targetParent || !banner.auto || banner.busReported) return
  banner.busReported = true
  window.__coach?.report(targetParent, ID, event)
}

function nextContTitle(raw) {
  const base = String(raw || '').trim() || 'Session'
  const m = base.match(/\s*\(Cont\.(?:\s+(\d+))?\)\s*$/)
  if (!m) return `${base.slice(0, 90)} (Cont.)`
  const n = Number(m[1] || '1') + 1
  const stem = base.slice(0, m.index).trim() || 'Session'
  return `${stem.slice(0, 86)} (Cont. ${n})`
}

async function checkSession(parent, profile, { fromFocus = false } = {}) {
  if (!autoOn() || !parent || !ctxRef) return
  if (dismissed.has(parent)) return
  if (apiVersion < 1 && (await probeApi()) < 1) return
  if (!ctxRef || banner?.phase === 'rotating') return

  let st
  try {
    const q = new URLSearchParams({ session_id: parent, profile: profile || 'default' })
    st = await ctxRef.rest(`/v1/status?${q.toString()}`, { timeoutMs: 15000 })
  } catch (err) {
    log('status check failed', err)
    return
  }
  if (!ctxRef || !st?.ok || dismissed.has(parent) || banner?.phase === 'rotating') return
  if (host.state.focusedStoredSessionId.get() !== parent) return

  if (!st.should_suggest || st.rotated_to) {
    if (banner?.parent === parent && banner.phase === 'ready') setBanner(null)
    return
  }

  if (!fromFocus && unattendedOn() && st.should_unattended) {
    const runtime = host.state.focusedSessionId.get()
    const busyMap = host.state.busyBySession.get() || {}
    if (!runtime || !busyMap[runtime]) {
      log('unattended auto-rotate triggered', parent, st)
      await rotateSession({ archiveParent: true, auto: true, statusSnapshot: st })
      return
    }
  }

  if (banner?.parent === parent && banner.phase === 'ready') {
    patchBanner(parent, { status: st })
    return
  }

  if (window.__coach && !window.__coach.claim(parent, ID)) {
    log('coach gate deferred banner', parent)
    return
  }
  setBanner({
    parent,
    profile: st.profile || profile || 'default',
    phase: 'ready',
    auto: true,
    status: st,
    step: null,
    error: null,
    busReported: false
  })
  window.__coach?.report(parent, ID, 'shown')
}

async function rotateSession({ archiveParent = true, auto = false, statusSnapshot = null } = {}) {
  if (!ctxRef || (banner && banner.phase === 'rotating')) return false
  const parent = host.state.focusedStoredSessionId.get()
  if (!parent) {
    host.notify({ kind: 'info', message: 'Session rotate: open a session first' })
    return false
  }
  const runtime = host.state.focusedSessionId.get()
  const busyMap = host.state.busyBySession.get() || {}
  if (runtime && busyMap[runtime]) {
    host.notify({ kind: 'warning', message: 'Session rotate: wait for the current turn to finish (or stop it) before rotating' })
    return false
  }
  if (apiVersion < 1 && (await probeApi()) < 1) {
    host.notify({ kind: 'warning', message: 'Session rotate: backend plugin unavailable on this gateway' })
    return false
  }
  if (!ctxRef) return false

  const profile = host.state.focusedSessionProfile.get() || (banner?.parent === parent ? banner.profile : null) || 'default'
  const prevStatus = statusSnapshot || (banner?.parent === parent ? banner.status : null)
  const wasAuto = Boolean(auto || (banner?.parent === parent && banner.auto))
  const prevReported = Boolean(banner?.parent === parent && banner.busReported)
  setBanner({
    parent,
    profile,
    phase: 'rotating',
    auto: wasAuto,
    status: prevStatus,
    step: prevStatus?.handoff_ready ? 'Loading pre-staged handoff…' : 'Synthesizing active handoff brief…',
    error: null,
    busReported: prevReported
  })

  let handoff
  try {
    handoff = await ctxRef.rest('/v1/handoff', {
      method: 'POST',
      body: { session_id: parent, profile },
      timeoutMs: 120000
    })
  } catch (err) {
    patchBanner(parent, { phase: 'error', step: null, error: `handoff failed: ${err?.message || err}` })
    return false
  }
  if (!ctxRef) return false
  if (!handoff?.ok || !handoff?.message) {
    patchBanner(parent, { phase: 'error', step: null, error: handoff?.error || 'empty handoff brief' })
    return false
  }

  // Re-check busy state after /v1/handoff resolves so we never archive a parent that started streaming mid-synthesis.
  if (runtime && (host.state.busyBySession.get() || {})[runtime]) {
    patchBanner(parent, { phase: 'error', step: null, error: 'parent session started a new turn during handoff; rotation aborted' })
    return false
  }

  const effProfile = handoff.profile || profile || 'default'
  const nextTitle = handoff.next_title || nextContTitle(handoff.title)
  patchBanner(parent, { step: `Creating ${nextTitle}…` })

  try {
    const createParams = {
      profile: effProfile,
      title: nextTitle,
      ...(handoff.cwd ? { cwd: handoff.cwd } : {})
    }
    const created = await host.request('session.create', createParams, 60000)
    const childRuntime = created?.session_id
    if (!childRuntime) throw new Error('session.create returned no session_id')
    const childStored = created?.stored_session_id || childRuntime

    patchBanner(parent, { step: 'Submitting continuation brief…' })
    const sub = await host.request(
      'prompt.submit',
      { session_id: childRuntime, text: handoff.message, profile: effProfile },
      60000
    )
    if (!['streaming', 'queued'].includes(sub?.status)) {
      throw new Error(`prompt.submit returned status ${sub?.status || 'unknown'}`)
    }

    ctxRef
      ?.rest('/v1/rotated', {
        method: 'POST',
        body: { session_id: parent, child_session_id: childStored, profile: effProfile, title: nextTitle },
        timeoutMs: 15000
      })
      .catch(err => log('record rotated failed', err))

    let archivedOk = false
    if (archiveParent && !(runtime && (host.state.busyBySession.get() || {})[runtime])) {
      archivedOk = await archiveParentSession(parent, effProfile)
    }

    busReport(parent, 'accepted')
    dismissed.add(parent)
    setBanner({
      parent,
      profile: effProfile,
      phase: 'done',
      auto: wasAuto,
      status: prevStatus,
      step: null,
      childStored,
      nextTitle,
      error: null,
      busReported: true
    })
    if (childStored && host.state.focusedStoredSessionId.get() === parent) {
      void host.openSession?.(childStored)
    }
    host.notify({
      kind: archiveParent && !archivedOk ? 'warning' : 'success',
      message: `Rotated into ${nextTitle}${archivedOk ? ' (parent archived)' : archiveParent ? ' (could not archive parent)' : ''}`
    })
    return true
  } catch (err) {
    patchBanner(parent, { phase: 'error', step: null, error: String(err?.message || err) })
    return false
  }
}

async function archiveParentSession(parent, effProfile) {
  const rpcOk = await host
    .request('session.archive', { session_id: parent, archived: true, profile: effProfile }, 30000)
    .then(r => Boolean(r?.archived ?? true))
    .catch(err => {
      log('session.archive RPC failed, trying fenced HTTP archive', err)
      return false
    })
  if (rpcOk) return true
  const api = typeof ctxRef?.api === 'function' ? ctxRef.api : globalThis.window?.hermesDesktop?.api
  if (typeof api !== 'function') return false
  try {
    const encodedId = encodeURIComponent(parent)
    const encodedProfile = encodeURIComponent(effProfile || 'default')
    const snap = await api({
      path: `/api/sessions/${encodedId}/mutation-snapshot?profile=${encodedProfile}`,
      timeoutMs: 15000
    })
    if (snap?.exists === false) return false
    const expected_revision = snap?.runtime_revision ?? snap?.revision ?? snap?.expected_revision
    const expected_generation = snap?.runtime_generation ?? snap?.generation ?? snap?.expected_generation
    if (expected_revision == null) return false
    const request_id = `session-rotate-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
    const body = {
      archived: true,
      profile: effProfile || 'default',
      request_id,
      expected_revision,
      ...(expected_generation != null ? { expected_generation } : {})
    }
    const res = await api({
      path: `/api/sessions/${encodedId}`,
      method: 'PATCH',
      body,
      timeoutMs: 30000
    })
    return Boolean(res?.ok ?? res?.archived ?? true)
  } catch (err) {
    log('fenced HTTP archive parent failed', err)
    return false
  }
}

function dismiss() {
  if (banner) {
    busReport(banner.parent, 'dismissed')
    dismissed.add(banner.parent)
  }
  setBanner(null)
}

function watchSessions(ctx) {
  let prevBusy = {}
  let turnTimer = null
  let focusTimer = null
  let lastFocused = host.state.focusedStoredSessionId.get()

  const onBusyChange = () => {
    const map = host.state.busyBySession.get() || {}
    const runtime = host.state.focusedSessionId.get()
    const finished = runtime && prevBusy[runtime] && !map[runtime]
    prevBusy = { ...map }
    if (!finished) return
    const sid = host.state.focusedStoredSessionId.get()
    const profile = host.state.focusedSessionProfile.get() || 'default'
    clearTimeout(turnTimer)
    turnTimer = setTimeout(() => void checkSession(sid, profile, { fromFocus: false }), TURN_DELAY_MS)
  }

  const onFocusChange = () => {
    const sid = host.state.focusedStoredSessionId.get()
    if (!sid || sid === lastFocused) {
      lastFocused = sid
      return
    }
    lastFocused = sid
    const profile = host.state.focusedSessionProfile.get() || 'default'
    clearTimeout(focusTimer)
    focusTimer = setTimeout(() => void checkSession(sid, profile, { fromFocus: true }), FOCUS_DELAY_MS)
  }

  const unsubBusy = host.state.busyBySession?.subscribe(onBusyChange)
  const unsubFocus = host.state.focusedStoredSessionId?.subscribe(onFocusChange)
  if (unsubBusy) ctx.onDispose?.(unsubBusy)
  if (unsubFocus) ctx.onDispose?.(unsubFocus)
  ctx.onDispose?.(() => {
    clearTimeout(turnTimer)
    clearTimeout(focusTimer)
  })
}

const BTN =
  'inline-flex h-6 items-center rounded-md px-2 text-[0.75rem] font-medium transition-colors disabled:opacity-50 '
const PRIMARY = BTN + 'border border-(--ui-accent) text-(--ui-accent) hover:bg-(--chrome-action-hover)'
const GHOST =
  BTN + 'border border-(--ui-stroke-secondary) text-(--ui-text-secondary) hover:bg-(--chrome-action-hover) hover:text-foreground'

function Banner() {
  const b = useBanner()
  const focused = useValue(host.state.focusedStoredSessionId)
  if (!b || b.parent !== focused) return null
  const st = b.status
  const pct = st?.ratio ? Math.round(st.ratio * 100) : null
  const cardsCount = Array.isArray(st?.open_cards) ? st.open_cards.length : 0
  const working = b.phase === 'rotating'

  let detail = ''
  if (b.phase === 'rotating') {
    detail = b.step || 'Rotating session…'
  } else if (b.phase === 'done') {
    detail = `Continued in ${b.nextTitle || 'new session'}`
  } else if (st) {
    const parts = []
    if (pct != null) parts.push(`${pct}% of compaction (${fmtTokens(st.prompt_tokens)} / ${fmtTokens(st.threshold_tokens)})`)
    parts.push(st.handoff_ready ? 'handoff ready' : 'brief on demand')
    if (cardsCount > 0) parts.push(`${cardsCount} open card${cardsCount === 1 ? '' : 's'}`)
    detail = parts.join(' · ')
  }

  return jsxs('div', {
    'data-slot': 'session-rotate-banner',
    className:
      'flex flex-wrap items-center gap-2 rounded-md border border-(--ui-stroke-secondary) px-2.5 py-1.5 text-[0.75rem]',
    children: [
      jsx('span', { className: 'text-(--ui-accent)', children: '↻' }),
      jsxs('span', {
        className: 'min-w-0 flex-1 text-(--ui-text-secondary)',
        children: [
          jsx('span', { className: 'font-medium text-foreground', children: 'Rotate session' }),
          detail && jsx('span', { className: 'ml-1.5', children: `· ${detail}` }),
          b.error && jsx('span', { className: 'ml-1.5 text-(--ui-danger,#f85149)', children: `· ${b.error}` })
        ]
      }),
      b.phase !== 'done' &&
        jsx('button', {
          type: 'button',
          'data-slot': 'session-rotate-go',
          className: PRIMARY,
          disabled: working,
          title: 'Launch <Title> (Cont.) with the active handoff brief, adopt open Kanban cards, and archive this parent session',
          onClick: () => void rotateSession({ archiveParent: true }),
          children: 'Rotate'
        }),
      b.phase !== 'done' &&
        jsx('button', {
          type: 'button',
          'data-slot': 'session-rotate-keep',
          className: GHOST,
          disabled: working,
          title: 'Rotate into <Title> (Cont.) while keeping this parent session unarchived in the sidebar',
          onClick: () => void rotateSession({ archiveParent: false }),
          children: 'Keep parent'
        }),
      b.phase === 'done' &&
        b.childStored &&
        jsx('button', {
          type: 'button',
          'data-slot': 'session-rotate-open',
          className: PRIMARY,
          onClick: () => void host.openSession?.(b.childStored),
          children: 'Open continuation'
        }),
      !working &&
        jsx('button', {
          type: 'button',
          'data-slot': 'session-rotate-dismiss',
          className: GHOST,
          onClick: () => dismiss(),
          children: 'Dismiss'
        })
    ]
  })
}

export default {
  id: ID,
  name: 'Session Rotate',
  register(ctx) {
    ctxRef = ctx
    ctx.register({
      id: 'rotate-key',
      area: KEYBINDS_AREA,
      data: {
        id: 'sessionRotate.run',
        category: 'session',
        defaults: [COMBO],
        label: 'Rotate session into a fresh continuation before compaction',
        run: () => void rotateSession({ archiveParent: true })
      }
    })
    ctx.register({
      id: 'rotate-palette',
      area: PALETTE_AREA,
      data: {
        id: 'sessionRotate.run',
        label: 'Rotate session into fresh continuation',
        keywords: ['rotate', 'handoff', 'compaction', 'context', 'continue', 'fresh', 'sweeper'],
        run: () => void rotateSession({ archiveParent: true })
      }
    })
    ctx.register({
      id: 'auto-toggle',
      area: PALETTE_AREA,
      data: {
        id: 'sessionRotate.autoToggle',
        label: 'Session rotate: toggle automatic pre-compaction banner',
        keywords: ['rotate', 'handoff', 'compaction', 'auto', 'banner'],
        run: () => {
          const next = autoOn() ? 'off' : 'on'
          try {
            window.localStorage.setItem(AUTO_KEY, next)
          } catch {}
          if (next === 'off') setBanner(null)
          host.notify({ kind: 'info', message: `Session rotate: automatic banner ${next}` })
        }
      }
    })
    ctx.register({
      id: 'unattended-toggle',
      area: PALETTE_AREA,
      data: {
        id: 'sessionRotate.unattendedToggle',
        label: 'Session rotate: toggle unattended auto-rotate at 88% threshold',
        keywords: ['rotate', 'unattended', 'handoff', 'compaction', 'sweeper'],
        run: () => {
          const next = unattendedOn() ? 'off' : 'on'
          try {
            window.localStorage.setItem(UNATTENDED_KEY, next)
          } catch {}
          host.notify({ kind: 'info', message: `Session rotate: unattended auto-rotate ${next}` })
        }
      }
    })
    ctx.register({ id: 'banner', area: COMPOSER_AREAS.top, render: () => jsx(Banner, {}) })
    watchSessions(ctx)
    void probeApi()

    window.__sessionRotate = {
      get banner() {
        return banner
      },
      get apiVersion() {
        return apiVersion
      },
      probeApi,
      checkSession,
      rotateSession,
      setBanner,
      dismiss
    }
    ctx.onDispose?.(() => {
      if (ctxRef === ctx) ctxRef = null
      setBanner(null)
      delete window.__sessionRotate
    })
  }
}
