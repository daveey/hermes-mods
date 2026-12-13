import { useEffect, useState } from 'react'
import { jsxs, jsx } from 'react/jsx-runtime'

const DEFAULT_HEIGHT = 288
const MIN_HEIGHT = 80
const PROJECTS_SPACE = 128
const HANDLE_HEIGHT = 10

// DOM-local geometry only: no lane policy or gateway writes. The persisted
// preference is not rewritten when a smaller window temporarily clamps it.
export function attachLanesResize(root, store) {
  const list = root.querySelector('[data-slot="lanes-section-list"]')
  const handle = root.querySelector('[data-slot="lanes-section-resize"]')
  const sidebar = root.closest('[data-slot="sidebar-content"]') || root.parentElement
  const win = root.ownerDocument.defaultView
  let drag = null
  let preferred = store.$lanesHeight?.get() ?? DEFAULT_HEIGHT
  let limits = { min: MIN_HEIGHT, max: DEFAULT_HEIGHT }
  const clamp = value => Math.min(limits.max, Math.max(limits.min, value))
  const measure = () => {
    const bottom = Math.min(win.innerHeight, sidebar.getBoundingClientRect().bottom)
    const available = Math.max(0, bottom - list.getBoundingClientRect().top - HANDLE_HEIGHT - PROJECTS_SPACE)
    limits = { min: Math.min(MIN_HEIGHT, available), max: available }
  }
  const paint = value => {
    const height = clamp(value)
    list.style.maxHeight = `${height}px`
    handle.setAttribute('aria-valuemin', String(Math.round(limits.min)))
    handle.setAttribute('aria-valuemax', String(Math.round(limits.max)))
    handle.setAttribute('aria-valuenow', String(Math.round(height)))
    handle.setAttribute('aria-valuetext', `${Math.round(height)} pixels for Lanes`)
    return height
  }
  const refresh = () => { measure(); paint(preferred) }
  const save = value => { preferred = paint(value); store.setLanesHeight(preferred) }
  const finish = () => {
    if (!drag) return
    const { pointerId, cursor } = drag
    drag = null
    root.ownerDocument.body.style.cursor = cursor
    delete handle.dataset.resizing
    if (handle.hasPointerCapture(pointerId)) handle.releasePointerCapture(pointerId)
  }
  const down = event => {
    if (event.button !== 0 || drag) return
    event.preventDefault()
    event.stopPropagation()
    measure()
    handle.setPointerCapture(event.pointerId)
    handle.focus({ preventScroll: true })
    drag = { pointerId: event.pointerId, y: event.clientY, height: list.getBoundingClientRect().height, cursor: root.ownerDocument.body.style.cursor }
    root.ownerDocument.body.style.cursor = 'row-resize'
    handle.dataset.resizing = 'true'
  }
  const move = event => {
    if (event.pointerId !== drag?.pointerId) return
    event.preventDefault()
    measure()
    save(drag.height + event.clientY - drag.y)
  }
  const end = event => { if (event.pointerId === drag?.pointerId) finish() }
  const key = event => {
    measure()
    const current = list.getBoundingClientRect().height
    const next = { ArrowDown: current + (event.shiftKey ? 64 : 16), ArrowUp: current - (event.shiftKey ? 64 : 16), Home: limits.min, End: limits.max }[event.key]
    if (next === undefined) return
    event.preventDefault()
    event.stopPropagation()
    save(next)
  }
  const events = { pointerdown: down, pointermove: move, pointerup: end, pointercancel: end, lostpointercapture: end, keydown: key }
  for (const [name, fn] of Object.entries(events)) handle.addEventListener(name, fn)
  win.addEventListener('blur', finish)
  win.addEventListener('resize', refresh)
  const observer = win.ResizeObserver ? new win.ResizeObserver(refresh) : null
  observer?.observe(sidebar)
  // Pins and other preceding sections can change the available height without
  // resizing the sidebar itself. Do not observe Projects (our dependent size).
  for (let ancestor = root; ancestor && ancestor !== sidebar; ancestor = ancestor.parentElement) {
    for (let previous = ancestor.previousElementSibling; previous; previous = previous.previousElementSibling) observer?.observe(previous)
  }
  const unlisten = store.$lanesHeight?.listen(value => { preferred = value; refresh() })
  refresh()
  return () => {
    finish()
    observer?.disconnect()
    unlisten?.()
    win.removeEventListener('blur', finish)
    win.removeEventListener('resize', refresh)
    for (const [name, fn] of Object.entries(events)) handle.removeEventListener(name, fn)
  }
}

export function ResizableLanesList({ store, children }) {
  const [root, setRoot] = useState(null)
  useEffect(() => root ? attachLanesResize(root, store) : undefined, [root, store])
  return jsxs('div', {
    ref: setRoot,
    children: [
      jsx('div', {
        'data-slot': 'lanes-section-list',
        className: 'scrollbar-fade flex flex-col gap-px overflow-x-hidden overflow-y-auto overscroll-contain pb-1.75',
        style: { maxHeight: DEFAULT_HEIGHT, minHeight: 0, boxSizing: 'border-box' },
        children
      }),
      jsx('div', {
        'data-slot': 'lanes-section-resize',
        role: 'separator',
        tabIndex: 0,
        'aria-label': 'Resize Lanes and Projects',
        'aria-orientation': 'horizontal',
        'aria-valuemin': MIN_HEIGHT,
        'aria-valuemax': DEFAULT_HEIGHT,
        'aria-valuenow': DEFAULT_HEIGHT,
        title: 'Drag to resize Lanes · ↑/↓ to resize · Home/End for limits',
        className: 'group flex items-center justify-center rounded focus-visible:outline focus-visible:outline-1 focus-visible:outline-ring hover:bg-(--chrome-action-hover)',
        style: { height: HANDLE_HEIGHT, cursor: 'row-resize', touchAction: 'none', userSelect: 'none', WebkitAppRegion: 'no-drag' },
        children: jsx('span', {
          'aria-hidden': true,
          style: { width: 28, height: 2, borderRadius: 2, background: 'var(--ui-text-tertiary, var(--muted-foreground, currentColor))', opacity: 0.35, pointerEvents: 'none' }
        })
      })
    ]
  })
}
