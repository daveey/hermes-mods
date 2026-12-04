/**
 * Hide Date Dividers — removes the chronological "Earlier today" / "Yesterday" /
 * "Last week" / "<Month>" separators from the session sidebar, leaving one flat
 * recency-ordered list. Status dividers ("Working" / "Done") are kept.
 *
 * Core has no "no grouping" option (SIDEBAR_GROUPING_ORDER = date|project|status|profile),
 * so this hides the rendered SidebarDateDivider (app/chat/sidebar/chrome.tsx). The virtual
 * list measures rows with a ResizeObserver, so a hidden divider collapses to 0px cleanly.
 * A divider that was collapsed is expanded first so its sessions aren't stranded.
 */

const PLUGIN_ID = 'hide-date-dividers'
const MARK = 'data-hdd-hidden'
// SidebarDateDivider's hairline: <span aria-hidden class="h-px min-w-4 flex-1 ...">
const RULE_SELECTOR = 'span.h-px.min-w-4.flex-1[aria-hidden="true"]'
const KEEP = new Set(['working', 'done'])

const SIDEBAR_SELECTOR = 'aside, nav, [data-sidebar], [data-slot="sidebar"], [data-pane="sidebar"]'
const IGNORE_MUTATION_SELECTOR = '[data-slot="chat-panel"], [data-chat-messages], pre, code'

function findSidebarRoot() {
  const firstRule = document.querySelector(RULE_SELECTOR)
  if (firstRule) {
    const container = firstRule.closest(SIDEBAR_SELECTOR)
    if (container) return container
  }
  return document.querySelector(SIDEBAR_SELECTOR)
}

function isIrrelevantMutation(rec) {
  if (!rec) return false
  if (rec.type === 'childList' && !rec.addedNodes?.length && !rec.removedNodes?.length) return true
  const t = rec.target
  if (t && typeof t.closest === 'function' && t.closest(IGNORE_MUTATION_SELECTOR)) return true
  return false
}

function scan(root = findSidebarRoot() || document) {
  for (const rule of root.querySelectorAll(RULE_SELECTOR)) {
    const divider = rule.closest('div.select-none')
    if (!divider) continue
    const label = (divider.querySelector('span.uppercase')?.textContent || '').trim().toLowerCase()
    if (!label || KEEP.has(label)) {
      if (divider.hasAttribute(MARK)) {
        divider.removeAttribute(MARK)
        divider.style.removeProperty('display')
      }
      continue
    }
    const toggle = divider.querySelector('button[aria-expanded="false"]')
    if (toggle) toggle.click()
    if (!divider.hasAttribute(MARK)) {
      divider.setAttribute(MARK, '')
      divider.style.setProperty('display', 'none', 'important')
    }
  }
}

function unhideAll() {
  for (const el of document.querySelectorAll(`[${MARK}]`)) {
    el.removeAttribute(MARK)
    el.style.removeProperty('display')
  }
}

export default {
  id: PLUGIN_ID,
  name: 'Hide Date Dividers',
  register(ctx) {
    if (typeof document === 'undefined' || typeof MutationObserver === 'undefined') return
    let raf = 0
    let observedRoot = null
    let observer = null
    const attach = () => {
      if (!observer) return
      const sidebar = findSidebarRoot()
      const target = sidebar || document.body
      if (!target || (observedRoot === target && (sidebar || !observedRoot))) return
      observer.disconnect()
      observedRoot = target
      // Scope full subtree observation strictly to the sidebar container; only watch direct children of body until sidebar mounts.
      observer.observe(target, sidebar ? { childList: true, subtree: true } : { childList: true, subtree: false })
    }
    const schedule = records => {
      if (Array.isArray(records) && records.length > 0 && records.every(isIrrelevantMutation)) return
      attach()
      if (raf) return
      raf = requestAnimationFrame(() => {
        raf = 0
        const sidebar = findSidebarRoot()
        if (sidebar) scan(sidebar)
        else scan()
        attach()
      })
    }
    observer = new MutationObserver(schedule)
    attach()
    scan()
    ctx.onDispose?.(() => {
      observer.disconnect()
      observer = null
      observedRoot = null
      if (raf) cancelAnimationFrame(raf)
      unhideAll()
    })
  }
}
