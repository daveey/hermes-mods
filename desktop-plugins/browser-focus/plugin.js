/**
 * Browser Focus & Live Chrome —
 * 1. Status-bar toggle for the agent-driven Chrome on local Mac (invisible-chrome-agent):
 *      "Browser hidden" click → bring the agent's Chrome onto the main display, in front
 *      "Browser shown"  click → send it back to its off-screen virtual display
 * 2. Live Chrome interactive pane (`browser-focus:live-chrome`, `area: 'panes'`, `placement: 'main'`):
 *    streams any reachable gateway Chrome (hermes-hub or local Mac) over CDP `Page.startScreencast`,
 *    forwards mouse/wheel/keyboard/paste/navigation/tab actions, and auto-reveals when the agent
 *    triggers `browser_focus` (e.g. login / 2FA / captcha).
 */

import { atom, host, STATUSBAR_AREAS, useValue } from '@hermes/plugin-sdk'
import * as sdk from '@hermes/plugin-sdk'
import { useEffect, useRef, useState } from 'react'
import { jsx, jsxs } from 'react/jsx-runtime'

const ID = 'browser-focus'
const POLL_MS = 5_000
const LOCAL = 'local'
export const PANES_AREA = sdk.PANES_AREA || 'panes'
export const LIVE_PANE_ID = 'browser-focus:live-chrome'

const BAR_CLASS =
  'inline-flex h-full items-center gap-1.5 rounded-none px-1.5 text-[0.6875rem] text-(--ui-text-tertiary) transition-colors hover:bg-(--chrome-action-hover) hover:text-foreground'

const TOOL_BTN_STYLE = {
  display: 'inline-flex',
  alignItems: 'center',
  justifyContent: 'center',
  height: 26,
  minWidth: 26,
  padding: '0 7px',
  borderRadius: 5,
  border: '1px solid var(--border, rgba(255,255,255,0.12))',
  background: 'transparent',
  color: 'var(--foreground, inherit)',
  fontSize: '0.75rem',
  cursor: 'pointer'
}

// ── pure helpers (exported for tests) ─────────────────────────────────────

export function chipFor(status, busy = false) {
  if (!status || typeof status !== 'object' || !status.available) return null
  const shown = !!status.shown
  return {
    shown,
    label: busy ? (shown ? 'Hiding browser…' : 'Showing browser…') : shown ? 'Browser shown' : 'Browser hidden',
    title: shown
      ? "The agent's Chrome is on your screen. Click to send it back off-screen."
      : "The agent's Chrome is off-screen. Click to bring it to the front.",
    icon: shown ? 'codicon-eye' : 'codicon-eye-closed',
    action: shown ? '/hide' : '/show'
  }
}

export function isLiveAvailable(localStatus, activeStatus) {
  return Boolean(
    localStatus?.live_available ||
    localStatus?.cdp_available ||
    activeStatus?.live_available ||
    activeStatus?.cdp_available
  )
}

/** REST options that pin a call to this machine's gateway: none only when it is the routed one by id (an
 *  unknown active connection still names local explicitly). */
export function localRoute(gateways, active) {
  const local = (Array.isArray(gateways) ? gateways : []).find(g => g && g.kind === LOCAL)?.id || LOCAL
  return active && active === local ? {} : { connectionId: local }
}

export function gatewayRoute(gatewayId, active) {
  if (!gatewayId || (active && gatewayId === active)) return {}
  return { connectionId: gatewayId }
}

export function mapPointerCoords(clientX, clientY, rect, frameWidth, frameHeight) {
  const rw = rect && rect.width > 0 ? rect.width : 1
  const rh = rect && rect.height > 0 ? rect.height : 1
  const rx = Math.max(0, Math.min(1, (clientX - (rect?.left || 0)) / rw))
  const ry = Math.max(0, Math.min(1, (clientY - (rect?.top || 0)) / rh))
  const fw = frameWidth > 0 ? frameWidth : 1280
  const fh = frameHeight > 0 ? frameHeight : 800
  return {
    x: Math.round(rx * fw),
    y: Math.round(ry * fh)
  }
}

export function keyModifiers(e) {
  let m = 0
  if (e?.altKey) m |= 1
  if (e?.ctrlKey) m |= 2
  if (e?.metaKey) m |= 4
  if (e?.shiftKey) m |= 8
  return m
}

const PURE_MODIFIERS = new Set(['Shift', 'Control', 'Alt', 'Meta', 'CapsLock', 'NumLock', 'ScrollLock'])

export function classifyKeyEvent(e) {
  const key = String(e?.key || '')
  if (!key || PURE_MODIFIERS.has(key)) return null
  const mods = keyModifiers(e)
  if (e?.ctrlKey || e?.metaKey || e?.altKey || key.length > 1) {
    return {
      kind: 'key',
      key,
      code: String(e?.code || ''),
      modifiers: mods
    }
  }
  return { kind: 'text', text: key }
}

export function mouseButtonName(button) {
  if (button === 2) return 'right'
  if (button === 1) return 'middle'
  return 'left'
}

const activeId = () => {
  try { return host.activeConnectionId?.() || null } catch { return null }
}

const getGateways = () => {
  try {
    const g = host.state?.gateways?.get?.()
    return Array.isArray(g) ? g : []
  } catch {
    return []
  }
}

const localGatewayId = () => getGateways().find(g => g && g.kind === LOCAL)?.id || LOCAL

const route = () => localRoute(getGateways(), activeId())

const isHidden = () => typeof document !== 'undefined' && !!document.hidden

// ── store ──────────────────────────────────────────────────────────────────

export function createStore(ctx) {
  const $status = atom(null)
  const $activeStatus = atom(null)
  const $busy = atom(false)
  const $liveGateway = atom(null) // null = active gateway
  const $liveTabId = atom(null)
  const $liveFrame = atom(null)
  const $liveError = atom(null)
  const $liveConnecting = atom(false)

  const seenRevealSeq = new Map()
  let inflight = null
  let inflightActive = null

  const openLivePane = ({ gatewayId, tabId } = {}) => {
    if (gatewayId !== undefined) $liveGateway.set(gatewayId || null)
    if (tabId !== undefined) $liveTabId.set(tabId || null)
    host.undismissPane?.(LIVE_PANE_ID)
    host.revealPane?.(LIVE_PANE_ID)
  }

  const handleReveal = (gwKey, s) => {
    const rev = s && typeof s === 'object' ? s.reveal : null
    const seq = Number(rev?.seq || 0)
    if (!seq) return
    const prev = seenRevealSeq.get(gwKey)
    seenRevealSeq.set(gwKey, seq)
    if (prev === undefined) {
      // On initial hydration, only auto-reveal if the request happened within the last 15s.
      const ts = Number(rev?.ts || 0)
      if (!ts || Date.now() / 1000 - ts > 15) return
    } else if (seq <= prev) {
      return
    }
    openLivePane({
      gatewayId: gwKey,
      tabId: rev.tab_id || null
    })
  }

  const refresh = () => {
    if (inflight) return inflight
    const localId = localGatewayId()
    inflight = Promise.resolve().then(() => ctx.rest('/status', { ...route(), passive: true }))
      .then(s => {
        const val = s && typeof s === 'object' ? s : null
        $status.set(val)
        if (val) handleReveal(localId, val)
      })
      .catch(() => { $status.set(null) })
      .finally(() => { inflight = null })
    return inflight
  }

  const refreshActive = () => {
    const act = activeId()
    const localId = localGatewayId()
    if (!act || act === localId) {
      $activeStatus.set(null)
      return Promise.resolve()
    }
    if (inflightActive) return inflightActive
    inflightActive = Promise.resolve().then(() => ctx.rest('/status', { ...gatewayRoute(act, act), passive: true }))
      .then(s => {
        const val = s && typeof s === 'object' ? s : null
        $activeStatus.set(val)
        if (val) handleReveal(act, val)
      })
      .catch(() => { $activeStatus.set(null) })
      .finally(() => { inflightActive = null })
    return inflightActive
  }

  const toggle = async action => {
    $busy.set(true)
    try {
      await ctx.rest(action, { method: 'POST', ...route() })
    } catch (e) {
      host.notify?.({ kind: 'error', message: 'Browser toggle failed: ' + String((e && e.message) || e) })
    } finally {
      $busy.set(false)
      refresh()
    }
  }

  const resolvedGateway = gwId => {
    if (gwId) return gwId
    const chosen = $liveGateway.get()
    if (chosen) return chosen
    const act = activeId()
    const actSt = $activeStatus.get()
    const locSt = $status.get()
    if (act && (actSt?.live_available || actSt?.cdp_available)) return act
    if (locSt?.live_available || locSt?.cdp_available) return localGatewayId()
    return act || localGatewayId()
  }

  const fetchLiveFrame = async ({ since = 0, tabId = null, width = 1280, height = 800, timeout = 1.5, gatewayId = null } = {}) => {
    const gw = resolvedGateway(gatewayId)
    const qs = new URLSearchParams({
      since: String(Math.max(0, Number(since) || 0)),
      width: String(Math.max(320, Math.min(2560, Math.round(Number(width) || 1280)))),
      height: String(Math.max(240, Math.min(1600, Math.round(Number(height) || 800)))),
      timeout: String(Math.max(0, Math.min(10, Number(timeout) || 1.5)))
    })
    if (tabId) qs.set('tab_id', String(tabId))
    return ctx.rest(`/live/frame?${qs.toString()}`, gatewayRoute(gw, activeId()))
  }

  const sendLiveInput = async (payload, gatewayId = null) => {
    const gw = resolvedGateway(gatewayId)
    return ctx.rest('/live/input', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(payload || {}),
      ...gatewayRoute(gw, activeId())
    })
  }

  const stopLive = async (gatewayId = null) => {
    const gw = resolvedGateway(gatewayId)
    try {
      await ctx.rest('/live/stop', { method: 'POST', ...gatewayRoute(gw, activeId()) })
    } catch {
      // best-effort cleanup
    }
  }

  return {
    $status,
    $activeStatus,
    $busy,
    $liveGateway,
    $liveTabId,
    $liveFrame,
    $liveError,
    $liveConnecting,
    refresh,
    refreshActive,
    toggle,
    openLivePane,
    resolvedGateway,
    fetchLiveFrame,
    sendLiveInput,
    stopLive
  }
}

// ── status-bar chips ───────────────────────────────────────────────────────

function Chip({ store }) {
  const status = useValue(store.$status)
  const activeStatus = useValue(store.$activeStatus)
  const busy = useValue(store.$busy)
  const chip = chipFor(status, busy)
  const liveOk = isLiveAvailable(status, activeStatus)
  if (!chip && !liveOk) return null

  return jsxs('span', {
    style: { display: 'inline-flex', alignItems: 'center', height: '100%' },
    children: [
      chip
        ? jsxs('button', {
            type: 'button',
            className: BAR_CLASS,
            'data-slot': 'browser-focus-chip',
            'data-shown': chip.shown ? 'true' : 'false',
            title: chip.title,
            disabled: busy,
            style: chip.shown ? { color: 'var(--ui-accent, #58a6ff)' } : undefined,
            onClick: () => store.toggle(chip.action),
            children: [
              jsx('span', { className: `codicon ${chip.icon}`, 'aria-hidden': true }),
              jsx('span', { children: chip.label })
            ]
          })
        : null,
      liveOk
        ? jsxs('button', {
            type: 'button',
            className: BAR_CLASS,
            'data-slot': 'live-chrome-chip',
            title: 'Open interactive Live Chrome pane',
            onClick: () => store.openLivePane(),
            children: [
              jsx('span', { className: 'codicon codicon-browser', 'aria-hidden': true }),
              jsx('span', { children: 'Live Chrome' })
            ]
          })
        : null
    ]
  })
}

// ── Live Chrome Pane ───────────────────────────────────────────────────────

function tabLabel(tab) {
  const title = String(tab?.title || '').trim()
  if (title) return title.length > 26 ? title.slice(0, 25) + '…' : title
  const url = String(tab?.url || '').trim()
  if (!url) return 'New Tab'
  try {
    return new URL(url).hostname || url.slice(0, 26)
  } catch {
    return url.slice(0, 26)
  }
}

export function LiveChromePane({ ctx, store }) {
  const localStatus = useValue(store.$status)
  const selectedGateway = useValue(store.$liveGateway)
  const selectedTabId = useValue(store.$liveTabId)
  const frame = useValue(store.$liveFrame)
  const error = useValue(store.$liveError)
  const connecting = useValue(store.$liveConnecting)
  const gateways = getGateways()
  const activeGw = activeId()
  const localGw = localGatewayId()
  const effectiveGw = store.resolvedGateway(selectedGateway)
  const canPopOut = Boolean(effectiveGw === localGw && (localStatus?.can_show_hide || localStatus?.available))

  const [urlInput, setUrlInput] = useState('')
  const [urlFocused, setUrlFocused] = useState(false)
  const [retryTick, setRetryTick] = useState(0)

  const imgRef = useRef(null)
  const viewportRef = useRef(null)
  const lastMoveTs = useRef(0)
  const wheelAcc = useRef({ dx: 0, dy: 0, x: 0, y: 0, timer: null })

  useEffect(() => {
    if (!urlFocused && frame?.url !== undefined) {
      setUrlInput(String(frame.url || ''))
    }
  }, [frame?.url, urlFocused])

  useEffect(() => {
    let cancelled = false
    let seq = 0
    let resumeResolve = null

    const wake = () => {
      if (resumeResolve) {
        const r = resumeResolve
        resumeResolve = null
        r()
      }
    }

    const onVis = () => {
      if (!isHidden()) wake()
    }
    if (typeof document !== 'undefined' && document.addEventListener) {
      document.addEventListener('visibilitychange', onVis)
    }

    const loop = async () => {
      store.$liveConnecting.set(true)
      store.$liveError.set(null)
      while (!cancelled) {
        if (isHidden()) {
          await new Promise(r => {
            resumeResolve = r
            setTimeout(r, 1000)
          })
          continue
        }
        try {
          const rect = viewportRef.current?.getBoundingClientRect?.()
          const width = rect && rect.width > 320 ? Math.min(1920, Math.round(rect.width)) : 1280
          const height = rect && rect.height > 240 ? Math.min(1200, Math.round(rect.height)) : 800
          const res = await store.fetchLiveFrame({
            since: seq,
            tabId: selectedTabId,
            width,
            height,
            timeout: 1.5,
            gatewayId: effectiveGw
          })
          if (cancelled) break
          store.$liveConnecting.set(false)
          if (res && typeof res === 'object') {
            if (res.available) {
              if (res.seq) seq = Number(res.seq) || seq
              store.$liveFrame.set(res)
              store.$liveError.set(res.error || null)
              await new Promise(r => setTimeout(r, 33))
            } else {
              store.$liveFrame.set(res)
              store.$liveError.set(res.error || 'Chrome is not reachable on this gateway')
              await new Promise(r => setTimeout(r, 2000))
            }
          }
        } catch (err) {
          if (cancelled) break
          store.$liveConnecting.set(false)
          store.$liveError.set(String((err && err.message) || err || 'Connection failed'))
          await new Promise(r => setTimeout(r, 2000))
        }
      }
    }

    void loop()

    return () => {
      cancelled = true
      wake()
      if (wheelAcc.current.timer) {
        clearTimeout(wheelAcc.current.timer)
        wheelAcc.current.timer = null
      }
      if (typeof document !== 'undefined' && document.removeEventListener) {
        document.removeEventListener('visibilitychange', onVis)
      }
    }
  }, [effectiveGw, selectedTabId, retryTick])

  useEffect(() => () => {
    void store.stopLive(effectiveGw)
  }, [effectiveGw])

  const send = payload => {
    void store.sendLiveInput({ ...payload, tab_id: selectedTabId || frame?.tab_id || undefined }, effectiveGw)
  }

  const pointerCoords = e => {
    const rect = imgRef.current?.getBoundingClientRect?.()
    if (!rect || rect.width <= 0 || rect.height <= 0) return null
    return mapPointerCoords(e.clientX, e.clientY, rect, frame?.width || 1280, frame?.height || 800)
  }

  const handlePointerDown = e => {
    viewportRef.current?.focus?.()
    const pt = pointerCoords(e)
    if (!pt) return
    e.preventDefault()
    send({
      kind: 'mouse',
      action: 'down',
      x: pt.x,
      y: pt.y,
      button: mouseButtonName(e.button),
      clickCount: e.detail || 1,
      modifiers: keyModifiers(e)
    })
  }

  const handlePointerUp = e => {
    const pt = pointerCoords(e)
    if (!pt) return
    e.preventDefault()
    send({
      kind: 'mouse',
      action: 'up',
      x: pt.x,
      y: pt.y,
      button: mouseButtonName(e.button),
      clickCount: e.detail || 1,
      modifiers: keyModifiers(e)
    })
  }

  const handlePointerMove = e => {
    const now = Date.now()
    if (now - lastMoveTs.current < 40) return
    const pt = pointerCoords(e)
    if (!pt) return
    lastMoveTs.current = now
    send({
      kind: 'mouse',
      action: 'move',
      x: pt.x,
      y: pt.y,
      modifiers: keyModifiers(e)
    })
  }

  const handleWheel = e => {
    const pt = pointerCoords(e)
    if (!pt) return
    e.preventDefault()
    const acc = wheelAcc.current
    acc.dx += Number(e.deltaX) || 0
    acc.dy += Number(e.deltaY) || 0
    acc.x = pt.x
    acc.y = pt.y
    if (!acc.timer) {
      acc.timer = setTimeout(() => {
        const dx = acc.dx
        const dy = acc.dy
        const x = acc.x
        const y = acc.y
        acc.dx = 0
        acc.dy = 0
        acc.timer = null
        if (dx || dy) {
          send({ kind: 'wheel', x, y, deltaX: dx, deltaY: dy })
        }
      }, 50)
    }
  }

  const handleKeyDown = e => {
    // Allow native paste event (Cmd+V / Ctrl+V) to fire so handlePaste forwards clipboard text via Input.insertText
    if ((e?.metaKey || e?.ctrlKey) && !e?.altKey && String(e?.key || '').toLowerCase() === 'v') {
      return
    }
    const ev = classifyKeyEvent(e)
    if (!ev) return
    e.preventDefault()
    e.stopPropagation()
    send(ev)
  }

  const handlePaste = e => {
    const text = e.clipboardData?.getData?.('text') || ''
    if (!text) return
    e.preventDefault()
    send({ kind: 'text', text })
  }

  const handleNavigateSubmit = e => {
    e.preventDefault()
    const target = String(urlInput || '').trim()
    if (!target) return
    send({ kind: 'navigate', url: target })
    viewportRef.current?.focus?.()
  }

  const tabs = Array.isArray(frame?.tabs) ? frame.tabs : []
  const activeTabId = frame?.tab_id || selectedTabId || null

  return jsxs('div', {
    'data-slot': 'live-chrome-pane',
    style: {
      display: 'flex',
      flexDirection: 'column',
      height: '100%',
      width: '100%',
      minHeight: 0,
      background: 'var(--background, #0d1117)',
      color: 'var(--foreground, #e6edf3)',
      overflow: 'hidden'
    },
    children: [
      // Top navigation & gateway bar
      jsxs('div', {
        'data-slot': 'live-chrome-toolbar',
        style: {
          display: 'flex',
          alignItems: 'center',
          gap: 6,
          padding: '6px 8px',
          borderBottom: '1px solid var(--border, rgba(255,255,255,0.1))',
          flexShrink: 0
        },
        children: [
          jsx('select', {
            'data-slot': 'live-chrome-gateway',
            value: selectedGateway || '',
            title: 'Select gateway Chrome',
            style: {
              ...TOOL_BTN_STYLE,
              padding: '0 6px',
              maxWidth: 130,
              background: 'var(--ui-surface, rgba(255,255,255,0.04))'
            },
            onChange: e => {
              const val = e.target.value || null
              store.$liveGateway.set(val)
              store.$liveTabId.set(null)
              store.$liveFrame.set(null)
            },
            children: [
              jsx('option', { value: '', children: activeGw ? `Active (${activeGw})` : 'Active' }, '__active'),
              ...gateways.map(g =>
                jsx('option', { value: g.id, children: g.label || g.name || g.id }, g.id)
              )
            ]
          }),
          jsx('button', {
            type: 'button',
            style: TOOL_BTN_STYLE,
            title: 'Back',
            'data-action': 'back',
            onClick: () => send({ kind: 'back' }),
            children: '←'
          }),
          jsx('button', {
            type: 'button',
            style: TOOL_BTN_STYLE,
            title: 'Forward',
            'data-action': 'forward',
            onClick: () => send({ kind: 'forward' }),
            children: '→'
          }),
          jsx('button', {
            type: 'button',
            style: TOOL_BTN_STYLE,
            title: 'Reload',
            'data-action': 'reload',
            onClick: () => send({ kind: 'reload' }),
            children: '↻'
          }),
          jsx('form', {
            onSubmit: handleNavigateSubmit,
            style: { flex: 1, minWidth: 80, display: 'flex' },
            children: jsx('input', {
              type: 'text',
              'data-slot': 'live-chrome-url',
              value: urlInput,
              placeholder: 'Enter URL…',
              onFocus: () => setUrlFocused(true),
              onBlur: () => setUrlFocused(false),
              onChange: e => setUrlInput(e.target.value),
              style: {
                flex: 1,
                height: 26,
                padding: '0 8px',
                borderRadius: 5,
                border: '1px solid var(--border, rgba(255,255,255,0.14))',
                background: 'var(--ui-surface, rgba(255,255,255,0.04))',
                color: 'var(--foreground, inherit)',
                fontSize: '0.75rem',
                outline: 'none'
              }
            })
          }),
          jsx('button', {
            type: 'button',
            style: TOOL_BTN_STYLE,
            title: 'New tab',
            'data-action': 'new-tab',
            onClick: async () => {
              const res = await store.sendLiveInput({ kind: 'new_tab', url: 'about:blank' }, effectiveGw)
              if (res?.tab_id) store.$liveTabId.set(res.tab_id)
            },
            children: '+'
          }),
          canPopOut
            ? jsx('button', {
                type: 'button',
                style: { ...TOOL_BTN_STYLE, color: 'var(--ui-accent, #58a6ff)' },
                title: 'Bring local Chrome window to the front (for Touch ID / Passkeys)',
                'data-action': 'pop-out',
                onClick: () => store.toggle('/show'),
                children: 'Pop out to Chrome'
              })
            : null
        ]
      }),

      // Tab strip
      tabs.length > 0
        ? jsx('div', {
            'data-slot': 'live-chrome-tabs',
            style: {
              display: 'flex',
              alignItems: 'center',
              gap: 4,
              padding: '4px 8px',
              borderBottom: '1px solid var(--border, rgba(255,255,255,0.08))',
              overflowX: 'auto',
              flexShrink: 0
            },
            children: tabs.map(t => {
              const isAct = t.id === activeTabId
              const label = tabLabel(t)
              const letter = (label[0] || '•').toUpperCase()
              return jsxs(
                'div',
                {
                  'data-slot': 'live-chrome-tab',
                  'data-active': isAct ? 'true' : 'false',
                  title: t.url || t.title || label,
                  onClick: () => {
                    store.$liveTabId.set(t.id)
                    send({ kind: 'activate_tab', tab_id: t.id })
                  },
                  style: {
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 5,
                    height: 24,
                    padding: '0 8px',
                    borderRadius: 5,
                    cursor: 'pointer',
                    fontSize: '0.72rem',
                    whiteSpace: 'nowrap',
                    background: isAct ? 'var(--chrome-action-hover, rgba(255,255,255,0.12))' : 'transparent',
                    border: isAct
                      ? '1px solid var(--border, rgba(255,255,255,0.18))'
                      : '1px solid transparent'
                  },
                  children: [
                    jsx('span', {
                      style: {
                        display: 'inline-flex',
                        alignItems: 'center',
                        justifyContent: 'center',
                        width: 14,
                        height: 14,
                        borderRadius: 3,
                        fontSize: '0.625rem',
                        fontWeight: 600,
                        background: 'rgba(128,128,128,0.25)'
                      },
                      children: letter
                    }),
                    jsx('span', { children: label }),
                    jsx('button', {
                      type: 'button',
                      title: 'Close tab',
                      'data-action': 'close-tab',
                      onClick: e => {
                        e.stopPropagation()
                        send({ kind: 'close_tab', tab_id: t.id })
                        if (t.id === selectedTabId) store.$liveTabId.set(null)
                      },
                      style: {
                        border: 'none',
                        background: 'transparent',
                        color: 'inherit',
                        opacity: 0.65,
                        cursor: 'pointer',
                        padding: '0 2px',
                        fontSize: '0.75rem',
                        lineHeight: 1
                      },
                      children: '×'
                    })
                  ]
                },
                t.id
              )
            })
          })
        : null,

      // Interactive viewport
      jsx('div', {
        ref: viewportRef,
        tabIndex: 0,
        'data-slot': 'live-chrome-viewport',
        onKeyDown: handleKeyDown,
        onPaste: handlePaste,
        onContextMenu: e => e.preventDefault(),
        style: {
          flex: 1,
          minHeight: 0,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          position: 'relative',
          overflow: 'hidden',
          outline: 'none',
          background: '#000'
        },
        children: frame?.image
          ? jsx('img', {
              ref: imgRef,
              'data-slot': 'live-chrome-frame',
              src: frame.image,
              alt: frame.title || 'Live Chrome',
              draggable: false,
              onPointerDown: handlePointerDown,
              onPointerUp: handlePointerUp,
              onPointerMove: handlePointerMove,
              onWheel: handleWheel,
              style: {
                maxWidth: '100%',
                maxHeight: '100%',
                width: 'auto',
                height: 'auto',
                display: 'block',
                userSelect: 'none',
                cursor: 'default'
              }
            })
          : jsxs('div', {
              'data-slot': 'live-chrome-empty',
              style: {
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                gap: 10,
                padding: 24,
                textAlign: 'center',
                color: 'var(--ui-text-tertiary, #8b949e)',
                fontSize: '0.8125rem'
              },
              children: [
                jsx('div', {
                  children: connecting
                    ? 'Connecting to Live Chrome…'
                    : error || 'Waiting for Chrome frame…'
                }),
                jsx('button', {
                  type: 'button',
                  'data-action': 'retry',
                  style: TOOL_BTN_STYLE,
                  onClick: () => setRetryTick(t => t + 1),
                  children: 'Retry'
                })
              ]
            })
      })
    ]
  })
}

// ── plugin registration ────────────────────────────────────────────────────

export default {
  id: ID,
  name: 'Browser Focus',
  description: "Status-bar toggle and embedded interactive Live Chrome pane for the agent's browser.",
  register(ctx) {
    const store = createStore(ctx)
    const poll = () => {
      store.refresh()
      store.refreshActive()
    }
    poll()
    ctx.setInterval(() => { if (!isHidden()) poll() }, POLL_MS)
    if (typeof document !== 'undefined' && document.addEventListener) {
      const onVis = () => { if (!isHidden()) poll() }
      document.addEventListener('visibilitychange', onVis)
      ctx.onDispose?.(() => document.removeEventListener('visibilitychange', onVis))
    }
    ctx.register({ id: 'chip', area: STATUSBAR_AREAS.right, order: 2, render: () => jsx(Chip, { store }) })
    ctx.register({
      id: 'live-chrome',
      area: PANES_AREA,
      title: 'Live Chrome',
      data: {
        id: LIVE_PANE_ID,
        title: 'Live Chrome',
        tabTitle: () => 'Live Chrome',
        tabTitleText: () => 'Live Chrome',
        icon: 'browser',
        placement: 'main',
        defaultVisible: false,
        collapsible: true,
        hideOnly: true
      },
      render: () => jsx(LiveChromePane, { ctx, store })
    })
  }
}
