import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin, mount, React, Tooltip, button } from './sdk-mock.mjs'
const T = await loadPlugin()

// The titlebar tool hosts the chip: the status-bar fallback stands down, only one Throughput subscription runs,
// the chip is a span (no button nested in the titlebar's button), and Enter on the titlebar button opens the panel.
test('titlebar placement hosts the single chip; status-bar fallback stands down', async () => {
  let active = 0, peak = 0
  function Probe() {
    React.useEffect(() => { active++; peak = Math.max(peak, active); return () => { active-- } }, [])
    return React.createElement('span', { 'data-throughput-probe': true }, 'tok/m')
  }
  const bar = await mount(React.createElement(T.ChipPlacement, { ctx: {}, component: Probe }))
  assert.equal(bar.container.querySelectorAll('[data-throughput-probe]').length, 1)
  const tool = T.titlebarTool({}, Probe)
  const tb = await mount(tool.icon)
  try {
    await bar.flush()
    assert.equal(tb.container.querySelectorAll('[data-throughput-probe]').length, 1)
    assert.equal(bar.container.querySelectorAll('[data-throughput-probe]').length, 0)
    assert.equal(active, 1)
    assert.equal(peak, 1, "never two active subscriptions")
    await tb.close()
    await bar.flush()
    assert.equal(bar.container.querySelectorAll('[data-throughput-probe]').length, 1, 'fallback returns when the titlebar unmounts')
  } finally {
    await bar.close()
  }
  assert.equal(T.stripArea().hosts.size, 0)
})

test('titlebar tool: keyboard select opens the panel, mouse select leaves it to the span trigger', () => {
  const tool = T.titlebarTool({})
  let shown = 0
  const on = () => shown++
  window.addEventListener(T.TOGGLE_EVENT, on)
  try {
    tool.onSelect({ detail: 1 })
    assert.equal(shown, 0)
    tool.onSelect({ detail: 0 })
    assert.equal(shown, 1)
    const outer = {}
    tool.onSelect({ detail: 1, target: outer, currentTarget: outer })
    assert.equal(shown, 2, 'outer button padding toggles')
    tool.onSelect({ detail: 1, target: {}, currentTarget: outer })
    assert.equal(shown, 2, 'span descendants are handled by Radix, not twice')
  } finally {
    window.removeEventListener(T.TOGGLE_EVENT, on)
  }
})

test('titlebar tooltip only opens when mousing over the minimized bar, never over the open dialog or menu', async () => {
  const ctx = {
    rest: async (path) => {
      if (path.startsWith('/v1/throttle')) return { percent: 0, mode: 'manual', cap_per_s: 100, user_cap_per_s: 100 }
      if (path.startsWith('/v1/budget')) return { pools: {}, history: {} }
      const m = /range=([^&]+)/.exec(path)
      return {
        range: m ? m[1] : '6h',
        bucket_s: 60,
        gateways: ['hub'],
        buckets: [1000, 1060, 1120, 1180],
        series: { hub: { tokens: [100, 120, 140, 160], cache: [0, 0, 0, 0], sess_in: [1, 1, 1, 1], sess_out: [1, 1, 1, 1], cards_in: [0, 1, 0, 1], cards_out: [0, 1, 0, 1] } }
      }
    }
  }
  const tool = T.titlebarTool(ctx)
  let tipOpen = false
  const h = React.createElement
  const host = h(Tooltip.Provider, { delayDuration: 0, disableHoverableContent: true },
    h(Tooltip.Root, { delayDuration: 0, disableHoverableContent: true, onOpenChange: (v) => { tipOpen = v } },
      h(Tooltip.Trigger, { asChild: true },
        h('button', { type: 'button', className: tool.className, onClick: (e) => tool.onSelect?.(e) }, tool.icon)),
      h(Tooltip.Portal, null, h(Tooltip.Content, { 'data-slot': 'tooltip-content' }, tool.title))))
  const ui = await mount(host)
  try {
    const chip = ui.container.querySelector('[data-slot="throughput-chip"]')
    assert.ok(chip, 'titlebar chip rendered')
    // Open the dialog by clicking the minimized bar.
    await ui.click(chip, { detail: 1 })
    const panel = document.querySelector('.hermes-tp-popover')
    assert.ok(panel, 'throughput dialog opened')
    assert.equal(tipOpen, false, 'clicking the bar leaves the tooltip closed')

    // Moving the pointer over the dialog (including the duration switcher) must never open the titlebar tooltip.
    const range1h = button('1h')
    assert.ok(range1h, 'duration switcher 1h button present')
    await React.act(async () => {
      panel.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, pointerType: 'mouse' }))
      range1h.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, pointerType: 'mouse' }))
    })
    await ui.flush()
    assert.equal(tipOpen, false, 'mousing over the dialog or duration switcher must not open the titlebar tooltip')

    // Clicking the duration switcher works and keeps the tooltip closed.
    await ui.click(range1h)
    assert.equal(tipOpen, false, 'clicking the duration switcher keeps the tooltip closed')

    // Hovering the minimized bar DOES open the titlebar tooltip.
    await React.act(async () => {
      chip.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, pointerType: 'mouse' }))
    })
    await ui.flush()
    assert.equal(tipOpen, true, 'mousing over the minimized bar opens the titlebar tooltip')

    // Moving straight from the minimized bar onto the open dialog dismisses the tooltip.
    await React.act(async () => {
      chip.dispatchEvent(new PointerEvent('pointerout', { bubbles: true, relatedTarget: panel }))
      panel.dispatchEvent(new PointerEvent('pointerover', { bubbles: true, relatedTarget: chip }))
      panel.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, pointerType: 'mouse' }))
    })
    await ui.flush()
    assert.equal(tipOpen, false, 'moving from the minimized bar onto the dialog closes the titlebar tooltip')

    // Moving back onto the minimized bar opens the tooltip again.
    await React.act(async () => {
      chip.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, pointerType: 'mouse' }))
    })
    await ui.flush()
    assert.equal(tipOpen, true, 're-hovering the minimized bar opens the tooltip again')

    // Leave the bar cleanly, then open the right-click context menu and verify hovering it never opens the tooltip.
    await React.act(async () => {
      chip.dispatchEvent(new PointerEvent('pointerout', { bubbles: true, relatedTarget: document.body }))
    })
    await ui.flush()
    assert.equal(tipOpen, false)
    await ui.event(chip, 'contextmenu', { clientX: 10, clientY: 10 })
    const menu = document.querySelector('[data-slot="throughput-menu"]')
    assert.ok(menu, 'context menu opened')
    await React.act(async () => {
      menu.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, pointerType: 'mouse' }))
    })
    await ui.flush()
    assert.equal(tipOpen, false, 'mousing over the context menu must not open the titlebar tooltip')
  } finally {
    await ui.close()
  }
})
