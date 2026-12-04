import test from 'node:test'
import assert from 'node:assert/strict'

import plugin from '../plugin.js'

function makeRule(labelText, { collapsed = false } = {}) {
  const attrs = new Map()
  const styleProps = new Map()
  let clicked = 0
  const toggleBtn = collapsed ? { click() { clicked += 1 } } : null
  const labelSpan = { textContent: labelText }
  const divider = {
    hasAttribute: k => attrs.has(k),
    setAttribute: (k, v) => attrs.set(k, v),
    removeAttribute: k => attrs.delete(k),
    style: {
      setProperty: (k, v) => styleProps.set(k, v),
      removeProperty: k => styleProps.delete(k)
    },
    querySelector: sel => {
      if (sel === 'span.uppercase') return labelSpan
      if (sel === 'button[aria-expanded="false"]') return toggleBtn
      return null
    },
    get clicked() { return clicked },
    get hidden() { return attrs.has('data-hdd-hidden') && styleProps.get('display') === 'none' }
  }
  const rule = {
    closest: sel => (sel === 'div.select-none' ? divider : null)
  }
  return { rule, divider }
}

test('hide-date-dividers observes body subtree until sidebar mounts under #root, then narrows to sidebar and handles remounts', () => {
  const prevDoc = globalThis.document
  const prevMO = globalThis.MutationObserver
  const prevRAF = globalThis.requestAnimationFrame
  const prevCAF = globalThis.cancelAnimationFrame

  const observeCalls = []
  let disconnectCount = 0
  let moCallback = null
  const rafQueue = []

  let sidebar = null
  let rules = []
  const body = { id: 'body', isConnected: true }
  const doc = {
    body,
    querySelectorAll: sel => {
      if (sel === 'span.h-px.min-w-4.flex-1[aria-hidden="true"]') return rules.map(r => r.rule)
      if (sel === '[data-hdd-hidden]') return rules.filter(r => r.divider.hasAttribute('data-hdd-hidden')).map(r => r.divider)
      return []
    },
    querySelector: sel => {
      if (sel === 'span.h-px.min-w-4.flex-1[aria-hidden="true"]') return rules[0]?.rule || null
      if (sel.includes('aside')) return sidebar && sidebar.isConnected !== false ? sidebar : null
      return null
    }
  }

  class FakeMO {
    constructor(cb) {
      moCallback = cb
    }
    observe(target, opts) {
      observeCalls.push({ target, opts })
    }
    disconnect() {
      disconnectCount += 1
    }
  }

  globalThis.document = doc
  globalThis.MutationObserver = FakeMO
  globalThis.requestAnimationFrame = fn => {
    rafQueue.push(fn)
    return rafQueue.length
  }
  globalThis.cancelAnimationFrame = () => {}

  const disposers = []
  try {
    plugin.register({ onDispose: fn => disposers.push(fn) })
    // Initially sidebar isn't mounted yet -> must watch document.body with subtree: true so #root mounts trigger it
    assert.equal(observeCalls.length, 1)
    assert.equal(observeCalls[0].target, body)
    assert.deepEqual(observeCalls[0].opts, { childList: true, subtree: true })

    // Irrelevant chat mutation while waiting should not schedule RAF
    moCallback([{ type: 'childList', addedNodes: [{}], removedNodes: [], target: { closest: sel => (sel.includes('chat-panel') ? {} : null) } }])
    assert.equal(rafQueue.length, 0)

    // Now sidebar mounts inside #root with one collapsed date divider + one "Working" status divider
    const dateItem = makeRule('Yesterday', { collapsed: true })
    const statusItem = makeRule('Working')
    rules = [dateItem, statusItem]
    sidebar = {
      id: 'sidebar-1',
      isConnected: true,
      querySelectorAll: sel => (sel === 'span.h-px.min-w-4.flex-1[aria-hidden="true"]' ? rules.map(r => r.rule) : [])
    }
    dateItem.rule.closest = sel => (sel === 'div.select-none' ? dateItem.divider : sidebar)
    statusItem.rule.closest = sel => (sel === 'div.select-none' ? statusItem.divider : sidebar)

    moCallback([{ type: 'childList', addedNodes: [{}], removedNodes: [], target: { closest: () => null } }])
    assert.equal(observeCalls.length, 2)
    assert.equal(observeCalls[1].target, sidebar)
    assert.deepEqual(observeCalls[1].opts, { childList: true, subtree: true })
    assert.ok(disconnectCount >= 1)

    // Run scheduled RAF scan
    assert.equal(rafQueue.length, 1)
    rafQueue.shift()()
    assert.equal(dateItem.divider.clicked, 1, 'expands collapsed date divider before hiding')
    assert.equal(dateItem.divider.hidden, true, 'hides date divider')
    assert.equal(statusItem.divider.hidden, false, 'keeps Working status divider visible')

    // If sidebar unmounts and a new sidebar replaces it, observer re-attaches to the replacement sidebar
    sidebar.isConnected = false
    const sidebar2 = {
      id: 'sidebar-2',
      isConnected: true,
      querySelectorAll: sel => (sel === 'span.h-px.min-w-4.flex-1[aria-hidden="true"]' ? rules.map(r => r.rule) : [])
    }
    sidebar = sidebar2
    dateItem.rule.closest = sel => (sel === 'div.select-none' ? dateItem.divider : sidebar2)
    moCallback([{ type: 'childList', addedNodes: [{}], removedNodes: [], target: { closest: () => null } }])
    assert.equal(observeCalls.at(-1).target, sidebar2)

    disposers.forEach(fn => fn())
    assert.equal(dateItem.divider.hidden, false, 'onDispose unhides dividers')
  } finally {
    globalThis.document = prevDoc
    globalThis.MutationObserver = prevMO
    globalThis.requestAnimationFrame = prevRAF
    globalThis.cancelAnimationFrame = prevCAF
  }
})
