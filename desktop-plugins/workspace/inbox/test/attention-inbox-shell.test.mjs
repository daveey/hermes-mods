// Attention Inbox: shell.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { m, host, sleep, render, all, text, slot } from '../test-support/attention-inbox.mjs'
const { tokenRatePipFills, TokenRatePips } = await import('../lanes-sidebar.js')

test('token rate circles encode four neutral decades without changing numeric precision', () => {
  for (const v of [0, -1, null, undefined, NaN, Infinity, 'invalid', 9999]) {
    assert.deepEqual(tokenRatePipFills(v), [0, 0, 0, 0])
  }
  for (const [v, expected] of [
    [10_000, [0, 0, 0, 0.1]],
    [99_999, [0, 0, 0, 0.9]],
    [100_000, [0, 0, 0.1, 1]],
    [118_000, [0, 0, 0.1, 1]],
    [803_000, [0, 0, 0.8, 1]],
    [1_000_000, [0, 0.1, 1, 1]],
    [10_000_000, [0.1, 1, 1, 1]],
    [100_000_000, [1, 1, 1, 1]],
  ]) assert.deepEqual(tokenRatePipFills(v), expected, String(v))
  const meter = TokenRatePips({ tokensPerMin: 803_000, title: '803k tok/m' })
  assert.equal(meter.type, 'svg')
  assert.equal(meter.props.title, '803k tok/m')
  assert.equal(meter.props['aria-label'], '803k tok/m')
  assert.equal(meter.props.children == null || !String(meter.props.children).includes('803k'), true)
  assert.ok(meter.props.width <= 25)
  assert.ok(meter.props.height <= 6)
  assert.deepEqual(meter.props.children.map(c => c.props['data-place']), ['10M', '1M', '100k', '10k'])
  assert.deepEqual(meter.props.children.map(c => c.props['data-fill']), ['0', '0', '0.8', '1'])
  assert.equal(m.fmtLaneTokensPerMin(803_000), '803k')
})

test('syncInboxSelectionStyle mounts and cleanly removes stylesheet including project_inbox row hiding', () => {
  const children = []
  globalThis.document = {
    createElement: tag => ({
      tagName: tag,
      attrs: {},
      dataset: {},
      textContent: '',
      setAttribute(k, v) { this.attrs[k] = v },
      getAttribute(k) { return this.attrs[k] },
      remove() {
        const i = children.indexOf(this)
        if (i >= 0) children.splice(i, 1)
      }
    }),
    head: {
      children,
      appendChild(el) { children.push(el) },
      querySelector(sel) {
        return sel.includes(m.INBOX_STYLE_ATTR) ? children.find(c => c.attrs[m.INBOX_STYLE_ATTR] === 'true') || null : null
      }
    }
  }
  try {
    const el = m.syncInboxSelectionStyle(true)
    assert.ok(el)
    assert.equal(children.length, 1)
    assert.match(el.textContent, /\[data-sidebar-session-id="needs_you_inbox"\]/)
    assert.match(el.textContent, /\[data-sidebar-session-id\^="project_inbox_"\]/)
    assert.equal(el.textContent.includes('needs-you-toggle-pill'), false, 'no orphaned needs-you-toggle-pill CSS')
    m.syncInboxSelectionStyle(false)
    assert.equal(children.length, 0)
  } finally {
    delete globalThis.document
  }
})

test('Horizontal Mail Top-Drawer layout: keeps left sidebar open, calm Titlebar pills, single-stage /attention, Seam #2 openWorkingSession, ProjectInboxRowMarker, and Loop Provenance', async () => {
  const prevWin = globalThis.window
  const prevDoc = globalThis.document
  const prevFocus = host.state.focusedStoredSessionId
  const prevPaneVis = host.paneVisibility
  const prevRevealPane = host.revealPane
  const prevUndismissPane = host.undismissPane
  const prevNavigate = host.navigate
  const prevViewport = host.state.viewport
  const prevOpenSession = host.openSession

  const sessionsVisAtom = { _v: true, get() { return this._v }, set(v) { this._v = v } }
  const drawerVisAtom = { _v: true, get() { return this._v }, set(v) { this._v = v } }
  const navCalls = []
  const revealCalls = []
  const undismissCalls = []
  const runActionCalls = []
  const openedSessions = []
  const desktopApiCalls = []
  const listeners = new Map()
  const registrations = []
  const disposers = []

  const fakeWin = {
    location: { hash: '#/', search: '' },
    hermesDesktop: {
      api: async req => {
        desktopApiCalls.push(req)
        if (req.path === '/api/plugins/session-panel/open-working-session') {
          return { ok: true, worker_session_id: `card_sess_${req.body.card_id}` }
        }
        return { ok: true }
      }
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, [])
      listeners.get(type).push(fn)
    },
    removeEventListener(type, fn) {
      const arr = listeners.get(type)
      if (!arr) return
      const i = arr.indexOf(fn)
      if (i >= 0) arr.splice(i, 1)
    }
  }
  const emitHash = newHash => {
    fakeWin.location.hash = newHash
    for (const fn of [...(listeners.get('hashchange') || [])]) fn()
  }

  try {
    globalThis.window = fakeWin
    globalThis.document = { hidden: false, documentElement: { dataset: {} } }
    host.state.focusedStoredSessionId = { get: () => null, listen: () => () => {} }
    host.state.viewport = { get: () => ({ width: 1440, height: 900, narrow: false }) }
    host.paneVisibility = id => (
      id === 'sessions' ? sessionsVisAtom : id === m.NEEDS_YOU_DRAWER_PANE_ID ? drawerVisAtom : null
    )
    host.revealPane = id => {
      revealCalls.push(id)
      if (id === 'sessions') sessionsVisAtom.set(true)
      if (id === m.NEEDS_YOU_DRAWER_PANE_ID) drawerVisAtom.set(true)
    }
    host.undismissPane = id => {
      undismissCalls.push(id)
      if (id === m.NEEDS_YOU_DRAWER_PANE_ID) drawerVisAtom.set(true)
    }
    host.navigate = p => {
      navCalls.push(p)
      emitHash(`#${p}`)
    }
    host.openSession = async sid => {
      openedSessions.push(sid)
      emitHash(`#/${sid}`)
    }

    const ctx = {
      storage: { get: (_k, f) => f, set() {} },
      rest: async path => {
        if (path === '/loops') {
          return {
            available: true,
            cp_available: true,
            loops: [{ lane: 'babybear', repo_name: 'babybear', settled: 41, total: 100, pct: 41, running: 12, max_concurrent_runs: 16 }],
            unconfigured_repos: []
          }
        }
        return {
          items: [],
          asks: [
            {
              ask_id: 'ask-nav-1',
              card_id: 'c_nav_1',
              session_id: 'project_inbox_babybear',
              lane: 'babybear',
              waterfall_tier: 'T2',
              fanout: 7,
              spec_sections: [{ heading: 'Goal', text: 'Unblock GPU lane' }],
              ask_kind: 'decision',
              title: 'Deploy canary?',
              choices: [{ id: 'ship', label: 'Ship', recommended: true }]
            },
            {
              ask_id: 'ask-nav-2',
              card_id: 'c_nav_2',
              session_id: 'sess-worker-2',
              ask_kind: 'decision',
              title: 'Approve migration?',
              choices: [{ id: 'yes', label: 'Approve', recommended: true }]
            }
          ],
          asks_ok: true,
          social_sessions: []
        }
      },
      setInterval() {},
      register: r => registrations.push(r),
      onDispose: fn => disposers.push(fn),
      addEventListener: (target, type, fn) => {
        target.addEventListener(type, fn)
        disposers.push(() => target.removeEventListener(type, fn))
      },
      runAction: id => {
        runActionCalls.push(id)
        return { ok: true }
      }
    }

    // 1. Cold boot navigates '#/' -> '/attention' while keeping left Sessions sidebar OPEN (never calls view.toggleSidebar)
    m.default.register(ctx)
    await sleep(10)
    const store = fakeWin.__inbox.store
    await store.refresh()
    await store.fetchLoops()
    assert.deepEqual(navCalls, ['/attention'])
    assert.equal(sessionsVisAtom.get(), true, 'left Sessions sidebar stays open on cold boot')
    assert.equal(runActionCalls.includes('view.toggleSidebar'), false, 'never auto-collapses left sidebar')

    // Registrations: horizontal top drawer auto-expanded when items arrived, /loops single-segment route, sessionRow.trailing marker
    const drawerReg = registrations.find(r => r.id === 'needs-you-drawer' && r.area === 'panes')
    assert.ok(drawerReg, 'registers inbox:needs-you-drawer in panes area once items arrive')
    assert.deepEqual(drawerReg.data.dock, { pane: 'workspace', pos: 'top' }, 'omits enforce: true so enforceDockedPanes never decays workspace vertical split weight')
    assert.equal(drawerReg.data.height, '178px')
    assert.equal(drawerReg.data.headerVeto, true, 'suppresses duplicate pane tab strip on Needs You right-pane section')
    assert.equal(drawerReg.data.collapsible, true)
    assert.equal(drawerReg.data.hideOnly, true)

    const loopsRouteReg = registrations.find(r => r.id === 'loops-page' && r.area === 'routes')
    assert.ok(loopsRouteReg && loopsRouteReg.data.path === '/loops', 'registers exact single-segment /loops route')

    assert.equal(
      registrations.some(r => r.area === 'sessionRow.trailing'),
      false,
      'no per-row sessionRow.trailing React component needed; CSS hides synthetic rows via data-sidebar-session-id'
    )
    assert.ok(m.INBOX_SELECTION_CSS.includes('data-sidebar-session-id="needs_you_inbox"'), 'hides needs_you_inbox via core data-sidebar-session-id attribute')
    assert.ok(m.INBOX_SELECTION_CSS.includes('data-sidebar-session-id$=":needs_you_inbox"'), 'hides gateway-scoped needs_you_inbox')
    assert.ok(m.INBOX_SELECTION_CSS.includes('data-sidebar-session-id^="project_inbox_"'), 'hides project_inbox_* rows')
    assert.ok(m.INBOX_SELECTION_CSS.includes('data-session-pin-drop'), 'collapses PINNED drop group when only synthetic rows are pinned')

    // 2. Calm Titlebar omits top-left Needs You button completely and renders ONLY Loops pill [12↻]
    const navTabReg = registrations.find(r => r.id === 'nav-tabs' && r.area === 'titleBar.center')
    assert.ok(navTabReg)
    const barTree = render(navTabReg.render())
    assert.equal(slot(barTree, 'inbox-nav-tab').length, 0, 'legacy 3-tab switcher removed')
    assert.equal(slot(barTree, 'inbox-nav-new').length, 0, 'duplicate + button removed')
    assert.equal(slot(barTree, 'layout-mode-switcher').length, 0, '1|2 layout switcher removed')
    assert.equal(slot(barTree, 'needs-you-toggle-pill').length, 0, 'top-left Needs You pill removed')
    const loopsPill = slot(barTree, 'loops-nav-pill')[0]
    assert.ok(loopsPill, 'renders Loops pill')
    assert.equal(text(slot(barTree, 'loops-nav-badge')[0]), '12↻')

    // 2b. Left sidebar Lanes section (`sidebar.sections`): fixed-column table (`lane | run | max | asks | tok/m`); row click -> lane detail; header click -> global /loops
    const lanesReg = registrations.find(r => r.id === 'lanes-section' && r.area === 'sidebar.sections')
    assert.ok(lanesReg, 'registers LanesSidebarSection in sidebar.sections')
    const lanesTree = render(lanesReg.render())
    assert.equal(slot(lanesTree, 'sidebar-lanes-section').length, 1)
    assert.match(text(slot(lanesTree, 'lanes-header-running')[0]), /^12(?:\/\d+)?↻$/)
    assert.equal(slot(lanesTree, 'lanes-header-blocked').length, 0, 'header omits blocked count')
    assert.equal(text(slot(lanesTree, 'lanes-header-needs-you')[0]), '1 ask')
    const colHdrs = slot(lanesTree, 'lanes-column-headers')[0]
    assert.ok(colHdrs, 'renders fixed-column header strip')
    assert.equal(colHdrs.props.style.gridTemplateColumns, m.LANES_GRID_COLS)
    assert.equal(text(colHdrs), 'laneruntotaskstok/m')
    const laneRows = slot(lanesTree, 'lane-table-row')
    assert.equal(laneRows.length, 1)
    assert.equal(laneRows[0].props.style.gridTemplateColumns, m.LANES_GRID_COLS, 'rows share exact gridTemplateColumns with header strip')
    assert.match(text(slot(laneRows[0], 'lane-col-name')[0]), /babybear/)
    assert.equal(slot(laneRows[0], 'lane-row-needs-you').length, 0, 'row omits duplicate inline ask badge')
    assert.equal(text(slot(laneRows[0], 'lane-col-run')[0]), '12')
    assert.equal(slot(laneRows[0], 'lane-col-total').length, 1)
    assert.equal(text(slot(laneRows[0], 'lane-col-asks')[0]), '1')
    laneRows[0].props.onClick()
    assert.equal(fakeWin.location.hash, '#/', '3-column lane click opens/focuses chat in middle column instead of hijacking middle pane to #/loops')
    assert.equal(store.$loopsMode.get(), 'detail')
    assert.equal(store.$laneDeckMode.get(), 'detail')
    assert.equal(store.$selectedLoopLane.get(), 'babybear')
    const laneDeckReg = [...registrations].reverse().find(r => r.id === 'lane-deck' && r.area === 'panes')
    assert.ok(laneDeckReg, 'registers right-docked inbox:lane-deck in panes area')
    assert.equal(laneDeckReg.data.placement, 'main')
    assert.deepEqual(laneDeckReg.data.dock, { pane: 'workspace', pos: 'right' })
    slot(lanesTree, 'lanes-section-header')[0].props.onClick()
    assert.equal(store.$loopsMode.get(), 'portfolio')
    assert.equal(store.$laneDeckMode.get(), 'portfolio')
    let stoppedProp = false
    slot(lanesTree, 'lanes-header-needs-you')[0].props.onClick({ stopPropagation() { stoppedProp = true } })
    assert.equal(stoppedProp, true, 'clicking N asks pill in LANES header stops propagation')
    assert.equal(fakeWin.location.hash, '#/attention', 'clicking N asks pill opens Attention Inbox directly')
    store.syncRouteState()

    // 3. HorizontalMailDrawer renders section title + rows, hides 0-count filter pills, single Hide button, j/k nav, and row click -> /attention
    const drawerTree = render(drawerReg.render())
    const drawerTitleBtn = all(drawerTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'drawer-collapse-title')[0]
    assert.ok(drawerTitleBtn && text(drawerTitleBtn) === '▾ Needs You')
    const drawerFilterBtns = all(drawerTree, n => n && n.type === 'button' && n.props?.['data-drawer-category'])
    assert.deepEqual(
      drawerFilterBtns.map(b => b.props['data-drawer-category']),
      ['all', 'decisions'],
      'HorizontalMailDrawer hides 0-count category chips (proposals, handson, tweets)'
    )
    assert.equal(all(drawerTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'drawer-density-compact').length, 0, 'Compact button removed')
    assert.equal(all(drawerTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'drawer-density-expanded').length, 0, 'Expand button removed')
    const hideBtn = all(drawerTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'drawer-collapse')[0]
    assert.ok(hideBtn, 'renders single Hide button')
    assert.equal(text(hideBtn), 'Hide')

    const mailRows = slot(drawerTree, 'horizontal-mail-row')
    assert.equal(mailRows.length, 2)
    assert.match(text(mailRows[0]), /Unblocks 7/)
    mailRows[1].props.onClick()
    assert.equal(store.$selectedUid.get(), store.$attention.get()[1].uid)
    assert.equal(fakeWin.location.hash, '#/attention')

    // j/k keyboard navigation inside HorizontalMailDrawer
    let prevented = false
    drawerTree.props.onKeyDown({ key: 'k', preventDefault() { prevented = true } })
    assert.equal(prevented, true)
    assert.equal(store.$selectedUid.get(), store.$attention.get()[0].uid)

    // 4. Single-stage /attention when top drawer is open (no redundant left attention-queue) + Loop Provenance banner
    const singleStageTree = render(m.AttentionInboxPage({ store }))
    assert.equal(slot(singleStageTree, 'attention-single-stage').length, 1, 'renders single-stage when drawer is open')
    assert.equal(slot(singleStageTree, 'attention-queue').length, 0, 'omits redundant left queue column when drawer is open')
    const provBanner = slot(singleStageTree, 'attention-loop-provenance')[0]
    assert.ok(provBanner, 'renders Campaign & Loop Provenance banner for loop-backed card')
    assert.match(text(provBanner), /↻ babybear loop/)
    assert.match(text(provBanner), /Waterfall T2/)
    assert.match(text(provBanner), /unblocks 7/)

    // 5. Seam #2 Fix: Open in Session calls POST /api/plugins/session-panel/open-working-session and opens materialized card_sess_<card_id>
    const openInSessBtn = all(singleStageTree, n => n.type === 'button' && n.props?.['data-action'] === 'open-in-session')[0]
    assert.ok(openInSessBtn)
    await openInSessBtn.props.onClick()
    await sleep(5)
    const workingSessCalls = desktopApiCalls.filter(c => c.path === '/api/plugins/session-panel/open-working-session')
    assert.equal(workingSessCalls.length, 1)
    assert.equal(workingSessCalls[0].body.card_id, 'c_nav_1')
    assert.deepEqual(openedSessions, ['card_sess_c_nav_1'])

    // 6. Collapsing the Needs You section on /attention shrinks it to the 30px header bar and falls /attention back to split view; clicking ▸ Needs You expands back to 178px
    emitHash('#/attention')
    hideBtn.props.onClick()
    assert.equal(store.$drawerCollapsed.get(), true)
    const latestDrawerReg = [...registrations].reverse().find(r => r.id === 'needs-you-drawer' && r.area === 'panes')
    assert.equal(latestDrawerReg.data.height, '30px', 'keeps 30px collapsed section header on right pane while items > 0')
    assert.equal(latestDrawerReg.data.maxHeight, '30px', 'clamps maxHeight to 30px so prior sash drag heightOverride cannot stretch collapsed bar')
    const collapsedDrawerTree = render(latestDrawerReg.render())
    assert.equal(collapsedDrawerTree.props['data-collapsed'], 'true')
    const splitFallbackTree = render(m.AttentionInboxPage({ store }))
    assert.equal(slot(splitFallbackTree, 'attention-split-view').length, 1, 'falls back to split view when drawer collapsed')
    assert.equal(slot(splitFallbackTree, 'attention-queue').length, 1)

    const expandBtn = all(collapsedDrawerTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'drawer-expand')[0]
    assert.ok(expandBtn)
    expandBtn.props.onClick()
    assert.equal(store.$drawerCollapsed.get(), false)
    const reopenedDrawerReg = [...registrations].reverse().find(r => r.id === 'needs-you-drawer' && r.area === 'panes')
    assert.equal(reopenedDrawerReg.data.height, '178px')
    assert.ok(undismissCalls.includes(m.NEEDS_YOU_DRAWER_PANE_ID))
    assert.ok(revealCalls.includes(m.NEEDS_YOU_DRAWER_PANE_ID))

    // 7. Clicking Loops pill navigates to /loops portfolio
    loopsPill.props.onClick()
    assert.equal(fakeWin.location.hash, '#/loops')
    assert.equal(store.$loopsMode.get(), 'portfolio')

    // 8. Auxiliary windows (?win=hud) and Portal shell skip boot redirect / hide TitlebarNavTabs
    fakeWin.location.search = '?win=hud'
    fakeWin.location.hash = '#/'
    delete fakeWin.__hermesInboxBootRouted
    const navBeforeAux = navCalls.length
    m.default.register(ctx)
    assert.equal(navCalls.length, navBeforeAux, 'HUD window skips Inbox boot redirect')
    assert.equal(render(navTabReg.render()), null, 'TitlebarNavTabs hides in auxiliary HUD window')
    fakeWin.location.search = ''
    globalThis.document.documentElement.dataset.shell = 'portal'
    assert.equal(render(navTabReg.render()), null, 'TitlebarNavTabs hides when Portal shell is active')
  } finally {
    disposers.forEach(fn => fn())
    globalThis.window = prevWin
    globalThis.document = prevDoc
    host.state.focusedStoredSessionId = prevFocus
    host.paneVisibility = prevPaneVis
    host.revealPane = prevRevealPane
    host.undismissPane = prevUndismissPane
    host.navigate = prevNavigate
    host.state.viewport = prevViewport
    host.openSession = prevOpenSession
  }
})

test('Needs You drawer lifecycle: auto-collapses when empty, auto-expands on item arrival, and manual toggle/Hide dispose and re-register pane', async () => {
  const prevWin = globalThis.window
  const prevDoc = globalThis.document
  const prevPaneVis = host.paneVisibility
  const prevRevealPane = host.revealPane
  const prevUndismissPane = host.undismissPane
  const prevNavigate = host.navigate
  const prevFocus = host.state.focusedStoredSessionId

  const listeners = new Map()
  const registrations = []
  const disposers = []
  const drawerVisAtom = { _v: false, get() { return this._v }, set(v) { this._v = v } }
  let activeDrawerPanes = 0
  let paneRegistrations = 0
  let paneDisposals = 0
  let currentDrawerReg = null

  const fakeWin = {
    location: { hash: '#/attention', search: '' },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, [])
      listeners.get(type).push(fn)
    },
    removeEventListener(type, fn) {
      const arr = listeners.get(type)
      if (!arr) return
      const i = arr.indexOf(fn)
      if (i >= 0) arr.splice(i, 1)
    }
  }

  let serverAsks = []
  try {
    globalThis.window = fakeWin
    globalThis.document = { hidden: false, documentElement: { dataset: {} } }
    host.state.focusedStoredSessionId = { get: () => null, listen: () => () => {} }
    host.paneVisibility = id => (id === m.NEEDS_YOU_DRAWER_PANE_ID ? drawerVisAtom : null)
    host.revealPane = id => { if (id === m.NEEDS_YOU_DRAWER_PANE_ID) drawerVisAtom.set(true) }
    // undismissPane clears dismissed state in core without revealing an unrevealed pane
    host.undismissPane = () => {}
    host.navigate = p => { fakeWin.location.hash = `#${p}` }

    const ctx = {
      storage: { get: (_k, f) => f, set() {} },
      rest: async () => ({
        items: [],
        asks: serverAsks.slice(),
        asks_ok: true,
        social_sessions: []
      }),
      setInterval() {},
      register: r => {
        registrations.push(r)
        if (r.id === 'needs-you-drawer' && r.area === 'panes') {
          paneRegistrations += 1
          activeDrawerPanes += 1
          currentDrawerReg = r
          return () => {
            paneDisposals += 1
            activeDrawerPanes -= 1
            drawerVisAtom.set(false)
            if (currentDrawerReg === r) currentDrawerReg = null
          }
        }
        return () => {}
      },
      onDispose: fn => disposers.push(fn),
      addEventListener: (target, type, fn) => {
        target.addEventListener(type, fn)
        disposers.push(() => target.removeEventListener(type, fn))
      }
    }

    // 1. Cold boot with 0 items: drawer starts collapsed, 0 panes registered, no legacy Mod+1/Mod+2 keybinds
    m.default.register(ctx)
    await sleep(5)
    const store = fakeWin.__inbox.store
    await store.refresh()
    assert.equal(store.$drawerCollapsed.get(), true, 'starts collapsed on boot when empty')
    assert.equal(activeDrawerPanes, 0, 'no top drawer pane registered when empty on boot')
    assert.equal(registrations.some(r => r.data?.defaultBinding === 'Mod+1' || r.data?.defaultBinding === 'Mod+2'), false, 'no legacy Mod+1/Mod+2 keybinds')
    assert.equal(fakeWin.__inboxLayoutKeyDown, undefined, 'no legacy window.__inboxLayoutKeyDown listener')

    // 2. Items arrive (0 -> 1): auto-expands and registers top drawer pane
    serverAsks = [
      { ask_id: 'ask-auto-1', card_id: 'c_auto_1', session_id: 'hub:project_inbox_babybear', ask_kind: 'decision', title: 'Ship PR?', choices: [{ id: 'yes', label: 'Ship', recommended: true }] }
    ]
    await store.refresh()
    assert.equal(store.$drawerCollapsed.get(), false, 'auto-expands when attention transitions 0 -> >0')
    assert.equal(activeDrawerPanes, 1, 'registers top drawer pane on auto-expand')
    assert.equal(paneRegistrations, 1)

    // 3. Items drop back to 0 (1 -> 0): auto-collapses and disposes top drawer pane
    serverAsks = []
    await store.refresh()
    assert.equal(store.$drawerCollapsed.get(), true, 'auto-collapses when attention drops to 0')
    assert.equal(activeDrawerPanes, 0, 'disposes top drawer pane on auto-collapse')
    assert.equal(paneDisposals, 1)

    // 4. Items arrive again -> auto-expands; clicking Hide collapses to slim 30px right-pane bar while items > 0, and stays at 30px across subsequent refreshes
    serverAsks = [
      { ask_id: 'ask-auto-2', card_id: 'c_auto_2', session_id: 'project_inbox_babybear', ask_kind: 'decision', title: 'Another PR?', choices: [{ id: 'yes', label: 'Ship', recommended: true }] }
    ]
    await store.refresh()
    assert.equal(store.$drawerCollapsed.get(), false)
    assert.equal(activeDrawerPanes, 1)
    assert.equal(currentDrawerReg.data.height, '178px')

    const openDrawerTree = render(currentDrawerReg.render())
    const hideBtn = all(openDrawerTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'drawer-collapse')[0]
    assert.ok(hideBtn && text(hideBtn) === 'Hide')
    hideBtn.props.onClick()
    assert.equal(store.$drawerCollapsed.get(), true, 'Hide button collapses drawer to 30px bar')
    assert.equal(activeDrawerPanes, 1, 'mounts slim 30px collapsed Needs You header on right pane when items > 0')
    assert.equal(currentDrawerReg.data.height, '30px')
    assert.equal(currentDrawerReg.data.maxHeight, '30px')
    assert.equal(drawerVisAtom.get(), true, '30px collapsed Needs You bar stays revealed after pane re-registration')

    // Dropping to 0 and re-arriving still respects explicit user Hide at 30px bar
    serverAsks = []
    await store.refresh()
    assert.equal(activeDrawerPanes, 0, 'disposes drawer completely when items drop to 0')
    serverAsks = [
      { ask_id: 'ask-auto-3', card_id: 'c_auto_3', session_id: 'project_inbox_babybear', ask_kind: 'decision', title: 'Third PR?', choices: [{ id: 'yes', label: 'Ship', recommended: true }] }
    ]
    await store.refresh()
    assert.equal(store.$drawerCollapsed.get(), true, 'respects explicit user Hide when new items arrive')
    assert.equal(activeDrawerPanes, 1)
    assert.equal(currentDrawerReg.data.height, '30px')

    // Clicking ▸ Needs You on the 30px right-pane header re-opens drawer to 178px
    const slimTree = render(currentDrawerReg.render())
    const slimExpand = all(slimTree, n => n && n.type === 'button' && n.props?.['data-action'] === 'drawer-expand')[0]
    slimExpand.props.onClick()
    assert.equal(store.$drawerCollapsed.get(), false)
    assert.equal(activeDrawerPanes, 1)
    assert.equal(currentDrawerReg.data.height, '178px')
  } finally {
    disposers.forEach(fn => fn())
    globalThis.window = prevWin
    globalThis.document = prevDoc
    host.paneVisibility = prevPaneVis
    host.revealPane = prevRevealPane
    host.undismissPane = prevUndismissPane
    host.navigate = prevNavigate
    host.state.focusedStoredSessionId = prevFocus
  }
})

test('ensureSingleLeftSidebarPanel, LanesSidebarSection velocity/asks/detail nav, and fetchLoops primary error guard', async () => {
  const prevWin = globalThis.window
  const prevDoc = globalThis.document
  const prevActive = host.activeConnectionId
  const prevGws = host.state.gateways
  const prevNavigate = host.navigate

  const mem = new Map([
    ['hermes.desktop.cardStatusFilter', '["red"]'],
    ['hermes.desktop.layoutTree.v2', JSON.stringify({
      type: 'split',
      orientation: 'row',
      children: [
        { type: 'group', id: 'g-left', panes: ['sessions', 'hermes-bots:pane'], active: 'sessions', tabStrip: 'always' },
        { type: 'group', id: 'g-main', panes: ['workspace'], active: 'workspace' }
      ]
    })]
  ])
  let reloads = 0
  const fakeWin = {
    location: { hash: '#/', search: '', reload() { reloads += 1 } },
    localStorage: {
      getItem: k => (mem.has(k) ? mem.get(k) : null),
      setItem: (k, v) => { mem.set(k, String(v)) },
      removeItem: k => { mem.delete(k) }
    }
  }
  try {
    globalThis.window = fakeWin
    globalThis.document = { hidden: false, documentElement: { dataset: {} } }
    host.activeConnectionId = () => 'hub-gw'
    host.state.gateways = { get: () => [{ id: 'hub-gw', kind: 'ssh' }, { id: 'mini-gw', kind: 'ssh' }] }
    host.navigate = p => { fakeWin.location.hash = `#${p}` }

    // 1. One-time single-panel migration hides hermes-bots:pane, clears cardStatusFilter, and strips tabStrip pin
    assert.equal(m.ensureSingleLeftSidebarPanel(fakeWin), true)
    assert.deepEqual(JSON.parse(mem.get('hermes.desktop.hiddenStripTabs.v1')), ['hermes-bots:pane'])
    assert.deepEqual(JSON.parse(mem.get('hermes.desktop.hiddenStripTabs.v1.simple')), ['hermes-bots:pane'])
    assert.equal(mem.has('hermes.desktop.cardStatusFilter'), false)
    const cleanedTree = JSON.parse(mem.get('hermes.desktop.layoutTree.v2'))
    assert.equal(cleanedTree.children[0].tabStrip, undefined)
    assert.equal(reloads, 1)
    assert.equal(m.ensureSingleLeftSidebarPanel(fakeWin), false, 'idempotent once migrated so ⌘K Bots toggle stays respected')
    assert.equal(reloads, 1)

    // 2. fmtLaneTokensPerMin (unitless tabular tok/m cells) & retired legacy exports absent
    assert.equal(m.fmtLaneTokensPerMin(1_240_000), '1.2M')
    assert.equal(m.fmtLaneTokensPerMin(127_400), '127k')
    assert.equal(m.fmtLaneTokensPerMin(65_784), '65.8k')
    assert.equal(m.fmtLaneTokensPerMin(1722), '1.7k')
    assert.equal(m.fmtLaneTokensPerMin(660.2), '660')
    assert.equal(m.fmtLaneTokensPerMin(0.4), '<1')
    assert.equal(m.fmtLaneTokensPerMin(0), '—')
    for (const dead of ['fmtLaneTokensPerSec', 'RowActions', 'rowActions', 'rowMeta', 'sessionPath']) {
      assert.equal(dead in m, false, `${dead} must stay pruned`)
    }

    // 3. LanesSidebarSection + fetchLoops primary error / fallback guard
    let failAll = false
    const stored = {}
    const store = m.createStore({
      storage: { get: (k, f) => (k in stored ? stored[k] : f), set: (k, v) => { stored[k] = v } },
      rest: async (path, opts) => {
        if (path === '/items') {
          return {
            items: [],
            asks: [
              { ask_id: 'a-chr', card_id: 'c1', session_id: 'hub:project_inbox_chromax', title: 'Approve Chromax?', choices: [{ id: 'ok', label: 'OK', recommended: true }] },
              { ask_id: 'a-def', card_id: 'c2', lane: 'default', session_id: 'needs_you_inbox', title: 'Approve default?', choices: [{ id: 'ok', label: 'OK', recommended: true }] }
            ],
            asks_ok: true,
            social_sessions: []
          }
        }
        if (path.startsWith('/loops')) {
          if (failAll) {
            if (opts?.connectionId === 'mini-gw') throw new Error("404: {'detail': 'Not Found'}")
            throw new Error('Request timed out on hub-gw')
          }
          return {
            available: true,
            cp_available: true,
            window: '7d',
            loops: [
              { lane: 'hermes', title: 'hermes', running: 5, max_concurrent_runs: 1, max_concurrent_runs_set_by: 'repopt:watch-main', max_concurrent_runs_reason: 'red_main_cap', concurrency_capped: true, blocked: 53, tokens_per_min: 65_784, needs_you: 0 },
              { lane: 'chromax', title: 'Chromax', running: 1, max_concurrent_runs: 6, blocked: 6, tokens_per_min: 8172, needs_you: 1 }
            ],
            project_role_mixes: [],
            lanes_without_loop: [
              { lane: 'default', name: 'default', title: 'default', running: 3, max_concurrent_runs: null, blocked: 7, tokens_per_sec: 45.0, needs_you: 1 }
            ]
          }
        }
        return { ok: true }
      }
    })

    failAll = true
    await store.fetchLoops()
    assert.match(store.$loopsError.get(), /hub-gw/, 'prefers primary gateway error over secondary gateway 404 when cold')

    failAll = false
    await store.refresh()
    await store.fetchLoops()
    assert.equal(store.$loopsError.get(), '')

    // Subsequent transient failure preserves hydrated loops without clobbering with 404
    failAll = true
    await store.fetchLoops()
    assert.equal(store.$loopsError.get(), '', 'preserves loaded loopsData without flashing 404 on transient error')
    assert.equal(store.$loopsData.get().loops.length, 2)

    const secTree = render(m.LanesSidebarSection({ store }))
    assert.equal(text(slot(secTree, 'lanes-header-running')[0]), '9↻', 'header shows running processes without a slot denominator')
    assert.equal(text(slot(secTree, 'lanes-header-total-tasks')[0]), '· 75', 'header shows total open tasks across all lanes')
    assert.equal(slot(secTree, 'lanes-header-blocked').length, 0, 'header omits blocked count in favor of asks')
    assert.equal(text(slot(secTree, 'lanes-header-throttled')[0]), '1 throt', 'header flags throttled lanes')
    assert.equal(text(slot(secTree, 'lanes-header-needs-you')[0]), '2 asks', 'header flags lanes needing attention')

    const rows = slot(secTree, 'lane-table-row')
    assert.deepEqual(rows.map(r => r.props['data-lane']), ['chromax', 'default', 'hermes'], 'initial lane order is deterministic, independent of asks/running/velocity')
    const rowsByLane = Object.fromEntries(rows.map(row => [row.props['data-lane'], row]))
    // Row 0: default (uncapped max -> '—', 10 open tasks, 1 human ask, 45 tok/s * 60 = 2.7k tok/m)
    assert.equal(slot(rowsByLane.default, 'lane-row-needs-you').length, 0)
    assert.equal(text(slot(rowsByLane.default, 'lane-col-run')[0]), '3')
    assert.equal(slot(rowsByLane.default, 'lane-col-max').length, 0)
    assert.equal(text(slot(rowsByLane.default, 'lane-col-total')[0]), '10')
    assert.equal(text(slot(rowsByLane.default, 'lane-col-asks')[0]), '1')
    assert.equal(slot(rowsByLane.default, 'lane-tpm-value').length, 0, 'exact rate is not drawn beside the circles')
    assert.equal(text(slot(rowsByLane.default, 'lane-col-tpm')[0]), '')
    assert.equal(slot(rowsByLane.default, 'lane-col-tpm')[0].props.title, '2.7k tok/m')
    // Row 1: chromax (1/6 running, 7 open tasks, 1 human ask, 8.2k tok/m)
    assert.equal(slot(rowsByLane.chromax, 'lane-row-needs-you').length, 0)
    assert.equal(rowsByLane.chromax.props['data-ci-red'], undefined)
    assert.equal(slot(rowsByLane.chromax, 'lane-row-ci-red').length, 0)
    assert.equal(text(slot(rowsByLane.chromax, 'lane-col-run')[0]), '1')
    assert.equal(slot(rowsByLane.chromax, 'lane-col-max').length, 0)
    assert.equal(text(slot(rowsByLane.chromax, 'lane-col-total')[0]), '7')
    assert.equal(text(slot(rowsByLane.chromax, 'lane-col-asks')[0]), '1')
    assert.equal(text(slot(rowsByLane.chromax, 'lane-col-tpm')[0]), '')
    assert.equal(slot(rowsByLane.chromax, 'lane-col-tpm')[0].props.title, '8.2k tok/m')
    // Row 2: hermes (5/1 throttled by repopt:watch-main -> red CI indicator + throt badge, 58 open tasks, 0 human asks -> '—', 65.8k tok/m)
    assert.equal(rowsByLane.hermes.props['data-ci-red'], 'true')
    assert.equal(slot(rowsByLane.hermes, 'lane-row-dot')[0].props.style.background, '#ef4444', 'red-CI lane shows red status dot')
    assert.equal(text(slot(rowsByLane.hermes, 'lane-row-ci-red')[0]), 'CI', 'red-CI lane renders red CI indicator badge')
    assert.equal(slot(rowsByLane.hermes, 'lane-row-ci-red')[0].props.style.color, '#ef4444')
    assert.match(rowsByLane.hermes.props.title, /main CI red/)
    assert.equal(rowsByLane.hermes.props['data-throttled'], 'true')
    assert.equal(text(slot(rowsByLane.hermes, 'lane-row-throttled')[0]), 'throt')
    assert.equal(text(slot(rowsByLane.hermes, 'lane-col-run')[0]), '5')
    assert.equal(slot(rowsByLane.hermes, 'lane-col-max').length, 0)
    assert.equal(text(slot(rowsByLane.hermes, 'lane-col-total')[0]), '58')
    assert.equal(text(slot(rowsByLane.hermes, 'lane-col-asks')[0]), '—')
    assert.equal(text(slot(rowsByLane.hermes, 'lane-col-tpm')[0]), '')
    assert.equal(slot(rowsByLane.hermes, 'lane-col-tpm')[0].props.title, '65.8k tok/m')

    // Clicking Aurora-only lane opens detail view and populates lane selector
    rowsByLane.default.props.onClick()
    assert.equal(store.$loopsMode.get(), 'detail')
    assert.equal(store.$selectedLoopLane.get(), 'default')
    const detailTree = render(m.LoopsPage({ store }))
    const selOpts = all(slot(detailTree, 'loops-lane-select')[0], n => n && n.type === 'option').map(o => o.props.value)
    assert.ok(selOpts.includes('default'), 'detail lane selector includes Aurora-only lane')

    // Toggle caret collapses Lanes rows & column headers without changing route/mode
    slot(secTree, 'lanes-section-toggle')[0].props.onClick({ stopPropagation() {} })
    assert.equal(store.$lanesOpen.get(), false)
    assert.equal(stored.lanesOpen, false)
    const collapsedSec = render(m.LanesSidebarSection({ store }))
    assert.equal(slot(collapsedSec, 'lane-table-row').length, 0)
    assert.equal(slot(collapsedSec, 'lanes-column-headers').length, 0)

    // Counts use the same attention snapshot as Lane Deck, even when a gateway is unhealthy.
    // Also verifies openTasks does not double-count in_ci_mq on top of scheduled + blocked / remaining
    const mgRows = m.buildSidebarLaneRows({
      loopsData: {
        loops: [
          { lane: 'repoptimizer', title: 'softmax-universe/repoptimizer', running: 1, needs_you: 2, tokens_per_sec: 50 },
          { lane: 'gamma', title: 'gamma', running: 5, needs_you: 0, next_gate: { hasHumanHold: true } },
          { lane: 'legacy-hold', title: 'legacy-hold', running: 0, next_gate: { hasHumanHold: true } },
          { lane: 'babybear', title: 'babybear', running: 2, ready: 1, scheduled: 5, blocked: 2, in_ci_mq: 3, remaining: 10, max_concurrent_runs: 16, max_concurrent_runs_set_by: 'repopt:watch-main', max_concurrent_runs_reason: 'main_green_restore: abc123 [restore_cap=16]', concurrency_capped: false },
          { lane: 'craftmax', title: 'craftmax', running: 2, max_concurrent_runs: 12, max_concurrent_runs_set_by: 'david', health: { watch_main: { main_state: 'red' } } }
        ]
      },
      loopsGateway: 'hub-gw',
      attention: [
        { uid: 'local-tweet', category: 'tweets', raw: {} },
        { uid: 'idea-1', kind: 'idea_approval', raw: { kind: 'idea_approval', lane: 'gamma' } }
      ],
      asksHealthy: { local: true, 'hub-gw': false }
    })
    assert.equal(mgRows.find(r => r.lane === 'repoptimizer').needsYou, 0, 'does not invent asks from backend counts when asks are unhealthy')
    assert.equal(mgRows.find(r => r.lane === 'gamma').needsYou, 0, 'explicit backend needs_you=0 is not overridden by next_gate.hasHumanHold or idea_approval')
    assert.equal(mgRows.find(r => r.lane === 'legacy-hold').needsYou, 0, 'does not invent asks from next_gate.hasHumanHold')
    assert.equal(mgRows.find(r => r.lane === 'repoptimizer').title, 'repoptimizer', 'strips owner/ org prefix from repo slug titles in sidebar lanes')
    const bbRestored = mgRows.find(r => r.lane === 'babybear')
    assert.equal(bbRestored.openTasks, 10, 'openTasks must not double-count in_ci_mq on top of scheduled + blocked / remaining')
    assert.equal(bbRestored.isThrottled, false, 'watch-main main_green_restore must not falsely mark lane as throttled')
    assert.equal(bbRestored.isCiRed, false, 'watch-main main_green_restore must not falsely mark lane CI as red')
    const cmRed = mgRows.find(r => r.lane === 'craftmax')
    assert.equal(cmRed.isCiRed, true, 'watch_main main_state=red marks lane CI red even when human-pinned')
    assert.equal(cmRed.isThrottled, false, 'red main CI on a human-pinned non-throttled lane must not falsely mark lane throttled')

    // Concurrent fetchLoops calls for the same window coalesce into a single REST request and upgrade loading state
    let loopsRestCalls = 0
    let resolveLoopsRest = null
    const coalesceStore = m.createStore({
      rest: path => {
        if (path === '/loops') {
          loopsRestCalls += 1
          return new Promise(resolve => { resolveLoopsRest = resolve })
        }
        return Promise.resolve({ items: [], asks: [], asks_ok: true, social_sessions: [] })
      }
    })
    const p1 = coalesceStore.fetchLoops({ silent: true })
    assert.equal(coalesceStore.$loopsLoading.get(), false)
    const p2 = coalesceStore.fetchLoops({ silent: false })
    assert.equal(coalesceStore.$loopsLoading.get(), true, 'loud caller upgrades in-flight silent fetchLoops to loading=true')
    const p3 = coalesceStore.fetchLoops({ silent: true })
    assert.equal(loopsRestCalls, 1, 'coalesces concurrent /loops fetches into 1 backend request')
    resolveLoopsRest({ available: true, cp_available: true, window: '7d', loops: [{ lane: 'hermes', title: 'hermes', running: 1 }] })
    await Promise.all([p1, p2, p3])
    assert.equal(coalesceStore.$loopsLoading.get(), false, 'clears loading once coalesced flight settles')
    assert.equal(coalesceStore.$loopsData.get().loops.length, 1)

    // 4. Live retro regression guards:
    // (a) Empty [data-sessions-project] folders collapse when all rendered rows are hidden inbox sessions
    assert.equal(m.INBOX_SELECTION_CSS.includes('[data-sessions-project]:has([data-sidebar-session-id])'), true)
    // (b) React Router pushState navigation off #/loops (without hashchange) clears $currentRoutePath on LoopsPage unmount
    globalThis.window.location.hash = '#/loops'
    coalesceStore.setOnLoopsRoute(true)
    assert.equal(coalesceStore.$currentRoutePath.get(), '/loops')
    globalThis.window.location.hash = '#/'
    coalesceStore.setOnLoopsRoute(false)
    assert.equal(coalesceStore.$currentRoutePath.get(), '/', 'clears stale /loops route path on unmount when pushState skipped hashchange')
    // (c) Idle 7d-historical unlinked rows and missing_lane discovery ghosts stay hidden when CP is available; CP outage (cp_available: false) retains discovered loops
    const filteredRows = m.buildSidebarLaneRows({
      loopsData: {
        cp_available: true,
        loops: [
          { lane: 'babybear', title: 'babybear', running: 8, max_concurrent_runs: 12, blocked: 5, tokens_per_min: 3200 },
          { lane: 'repoptimizer', title: 'repoptimizer', status: 'missing_lane', running: 0, max_concurrent_runs: null, blocked: 0, tokens_per_min: 0 }
        ],
        lanes_without_loop: [
          { lane: 'default', running: 10, max_concurrent_runs: null, blocked: 27, tokens_per_min: 380 },
          { lane: 'askeve', running: 0, max_concurrent_runs: null, blocked: 0, tokens_per_min: 0 }
        ],
        project_role_mixes: [
          { lane: 'askeve', running: 0, max_concurrent_runs: null, blocked: 0, tokens_per_min: 0, totals: { runs: 9, tokens: 0 } }
        ]
      }
    })
    assert.deepEqual(filteredRows.map(r => r.lane), ['default', 'babybear'], 'omits idle unconfigured askeve row and missing_lane discovery ghost when CP is available')
    const outageRows = m.buildSidebarLaneRows({
      loopsData: {
        cp_available: false,
        loops: [
          { lane: 'repoptimizer', title: 'repoptimizer', status: 'missing_lane', running: 0, max_concurrent_runs: null, blocked: 0, tokens_per_min: 0 }
        ]
      }
    })
    assert.deepEqual(outageRows.map(r => r.lane), ['repoptimizer'], 'retains discovered loops in sidebar during CP outage (cp_available: false)')
    coalesceStore.$loopsData.set({
      loops: [{ lane: 'babybear', title: 'babybear', running: 8, max_concurrent_runs: 12, blocked: 5, tokens_per_min: 3200 }],
      lanes_without_loop: [{ lane: 'default', running: 10, max_concurrent_runs: null, blocked: 27, tokens_per_min: 380 }]
    })
    coalesceStore.$lanesOpen.set(true)
    const splitHeaderTree = render(m.LanesSidebarSection({ store: coalesceStore }))
    assert.equal(text(slot(splitHeaderTree, 'lanes-header-running')[0]), '18↻', 'running total has no cap denominator')
    assert.equal(slot(splitHeaderTree, 'lanes-section-header')[0].props['aria-pressed'], 'false', 'LANES header is not stuck aria-pressed after leaving #/loops')
    coalesceStore.dispose()

    store.dispose()
  } finally {
    globalThis.window = prevWin
    globalThis.document = prevDoc
    host.activeConnectionId = prevActive
    host.state.gateways = prevGws
    host.navigate = prevNavigate
  }
})
