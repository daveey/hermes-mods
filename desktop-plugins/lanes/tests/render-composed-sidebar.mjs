// Real producer collapsed/expanded views; SDK transport only is substituted.
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { loadPlugin, mount, React } from './sdk-mock.mjs'
const { collapsed, expanded } = JSON.parse(await readFile(process.argv[2], 'utf8'))
const P = await loadPlugin({ SIDEBAR_SECTIONS_TOP_AREA: 'sidebar.sections.top',
  SESSIONS_TAB_STRIP_AREA: 'sessions.tabStrip', SESSION_FILTER_AREA: 'sidebar.filter' })
for (const order of ['hud-first', 'strip-first']) {
  localStorage.clear()
  localStorage.setItem(P.SIDEBAR_OPEN_KEY, '1')
  localStorage.setItem(P.OPEN_KEY, '0')
  localStorage.setItem(P.STORE_KEY, '48')
  P.saveSelected(['babybear']) // invisible legacy pills must not scope modern totals
  const registered = new Map(), requests = []
  const ctx = { onDispose() {}, register(c) { registered.set(c.id, c); return () => registered.delete(c.id) } }
  const source = P.sourceFor(ctx)
  source.subscribe = (params, onView) => {
    const deliver = next => { requests.push(next); onView(next.expanded ? expanded : collapsed) }
    deliver(params)
    return Object.assign(() => {}, { update: deliver, refresh() {} })
  }
  P.default.register(ctx)
  const tabs = await mount(registered.get('tab-totals').render())
  const sidebar = await mount(registered.get('lanes-sidebar').render())
  let hud, strip
  const openHud = async () => { hud = await mount(registered.get('hud-chip').render()) }
  const openStrip = async () => { strip = await mount(registered.get('strip').render()) }
  const limits = async () => {
    await React.act(async () => window.dispatchEvent(new CustomEvent('hermes-show-lanes')))
    await hud.flush()
    const popover = document.querySelector('[data-slot="lanes-popover"]')
    assert.ok(popover, 'HUD popover opened on hermes-show-lanes')
    const row = popover.querySelector('[data-sidebar-lane="babybear"]')
    assert.ok(row, 'real producer lane rendered in HUD popover')
    if (!row.querySelector('.lanes-controls')) await hud.click(row.querySelector('button'))
    for (const [label, expected] of [['max workers', '3'], ['cards / day', '7'], ['$ / day', '12.5']])
      assert.equal(popover.querySelector(`[aria-label="babybear ${label}"]`).value, expected, `${order}: ${label}`)
    assert.equal(requests.at(-1).expanded, true, 'HUD retains expanded projection')
    assert.equal(requests.at(-1).hours, 24, 'hidden legacy window cannot change HUD scope')
    assert.equal(registered.has('session-filter'), false, 'invisible legacy selection does not register filter')
  }
  try {
    if (order === 'hud-first') { await openHud(); await openStrip() }
    else { await openStrip(); await openHud() }
    await limits()
    await strip.close(); strip = undefined
    await openStrip(); await limits()
    assert.equal(P.loadSelected()[0], 'babybear', 'legacy selection remains available to older SDKs')
  } finally {
    await strip?.close(); await hud?.close(); await sidebar?.close(); await tabs.close(); localStorage.clear()
  }
}
console.log('real producer composed HUD + alerts mount-order/remount/limits PASS')
