import test from 'node:test'
import assert from 'node:assert/strict'
import { React, loadPlugin, mount } from './sdk-mock.mjs'
const P = await loadPlugin()
const route = { connectionId: 'scaler', targetProfile: 'default' }
const wait = () => React.act(async () => { await new Promise(r => setTimeout(r, P.SCALER_COMMIT_MS + 30)) })
async function input(el, value) {
  assert.ok(el, 'control exists')
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(el, String(value))
    el.dispatchEvent(new window.Event('input', { bubbles: true }))
  })
}
const click = el => React.act(async () => { assert.ok(el, 'button exists'); el.click() })
// The gateway's contract: POST starts the apply and answers at once; GET carries the run as `apply`.
function fixture(fail = false, { slow = false } = {}) {
  const calls = []
  let cap = 16, override = false, def = 16, apply = null
  const body = () => ({ contract_version: 1, ok: true, default: def, overrides: override ? { 'worker-a2': cap } : {},
    slots: [{ slot: 'worker-a2', cap, override }], apply })
  const f = { calls, finish: () => { apply = { ...apply, state: 'done' } } }
  const ctx = { rest: async (path, opts) => {
    calls.push({ path, ...opts })
    if (opts.method === 'POST') {
      if ('all' in opts.body) { def = opts.body.all; if (!override) cap = def }
      else { override = !opts.body.clear; cap = override ? opts.body.cap : def }
      apply = slow ? { state: 'running', request: opts.body, error: null, slots: null }
        : fail ? { state: 'failed', request: opts.body, error: 'worker-a2: worker unavailable', slots: null }
        : { state: 'done', request: opts.body, error: null, slots: null }
      return { contract_version: 1, ok: true, apply }
    }
    return body()
  } }
  f.client = () => (P.createCapsClient || P.createScalerClient)(ctx, { profileRoutes: async () => [route] })
  return f
}
const machine = name => ({ name, state: 'active', slots: 16, running: [], load: null })
const view = { at: Date.now(), gateways: { state: 'ready', machines: ['worker-a2', 'worker-a99', 'mini', 'macbook', 'vetter-hub'].map(machine) }, ci: { state: 'ready', machines: [] } }

test('caps slider release coalesces POST, reads back default and unmount cancels pending save', async () => {
  const f = fixture()
  const ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), capsClient: f.client() }))
  try {
    const slider = ui.container.querySelector('[aria-label="Slots per worker"]')
    assert.ok(slider, 'slots slider exists'); assert.equal(slider.min, '1'); assert.equal(slider.max, '32')
    await input(slider, 12)
    assert.equal(f.calls.length, 1)
    await React.act(async () => { for (const t of ['pointerup', 'keyup', 'focusout']) slider.dispatchEvent(new window.Event(t, { bubbles: true })) })
    await wait()
    assert.deepEqual(f.calls.filter(c => c.method === 'POST').map(c => c.body), [{ all: 12 }])
    assert.equal(slider.value, '12')
    assert.equal(f.calls.at(-1).method, undefined, 'GET readback after mutation')
    assert.equal(f.calls[1].path, '/v1/scaler/caps?profile=default'); assert.equal(f.calls[1].connectionId, 'scaler')
    await input(slider, 10)
    await React.act(async () => slider.dispatchEvent(new window.Event('pointerup', { bubbles: true })))
  } finally { await ui.close() }
  await wait()
  assert.equal(f.calls.filter(c => c.method === 'POST').length, 1)
})

test('only configured workers edit BUSY total; strict field validation, save, marker and reset', async () => {
  const f = fixture()
  const ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), capsClient: f.client() }))
  try {
    const row = ui.container.querySelector('[data-machine="worker-a2"]')
    for (const name of ['worker-a99', 'mini', 'macbook', 'vetter-hub'])
      assert.ok(ui.container.querySelector(`[data-machine="${name}"] [aria-label^="Edit slots"]`) === null)
    await click(row.querySelector('[aria-label="Edit slots for worker-a2"]'))
    const field = row.querySelector('[aria-label="Slots for worker-a2"]')
    await input(field, 12.5)
    assert.equal(row.querySelector('[data-action="save-cap"]').disabled, true)
    await input(field, 12)
    await click(row.querySelector('[data-action="save-cap"]'))
    assert.deepEqual(f.calls.filter(c => c.method === 'POST').map(c => c.body), [{ slot: 'worker-a2', cap: 12 }])
    assert.match(row.textContent, /0\/16/, 'BUSY remains the fleet-observed count until fleet refresh')
    assert.ok(row.querySelector('[title="16 default · 12 for this worker"]'))
    await click(row.querySelector('[aria-label="Edit slots for worker-a2"]'))
    await click(row.querySelector('[data-action="reset-cap"]'))
    assert.deepEqual(f.calls.filter(c => c.method === 'POST').at(-1).body, { slot: 'worker-a2', clear: true })
    assert.match(row.textContent, /0\/16/)
  } finally { await ui.close() }
})

test('partial failure shows error, reads desired state back, never automatically retries POST', async () => {
  const f = fixture(true)
  const ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), capsClient: f.client() }))
  try {
    const slider = ui.container.querySelector('[aria-label="Slots per worker"]')
    await input(slider, 12)
    await React.act(async () => slider.dispatchEvent(new window.Event('pointerup', { bubbles: true })))
    await wait(); await wait()
    assert.match(ui.container.querySelector('[role="alert"]').textContent, /worker unavailable/)
    assert.equal(f.calls.filter(c => c.method === 'POST').length, 1)
    assert.equal(f.calls.at(-1).method, undefined)
    assert.equal(ui.container.querySelector('[aria-label="Slots per worker"]').value, '12')
  } finally { await ui.close() }
})

// Drive the real Panel effects, holding replies rather than sleeping for a lucky interleaving.
for (const [older, newer] of [['fast', 'fast'], ['fast', 'regular'], ['regular', 'fast']]) {
  test(`caps ${older}/${newer} reads cannot roll newer failure back to running`, async () => {
    const timers = new Map(), replies = []
    const originalSet = globalThis.setInterval, originalClear = globalThis.clearInterval
    let id = 0, initial = true, ui
    const source = state => ({ route, limits: { contract_version: 1, ok: true, default: 18,
      overrides: {}, slots: [{ slot: 'worker-a2', cap: 18, override: false }],
      apply: { state, error: state === 'failed' ? 'worker-a2: offline' : null } } })
    const deferred = () => new Promise((resolve, reject) => replies.push({ resolve, reject }))
    const client = { read: () => initial ? (initial = false, Promise.resolve(source('running'))) : deferred(),
      refresh: deferred }
    globalThis.setInterval = (fn, ms) => { timers.set(++id, { fn, ms }); return id }
    globalThis.clearInterval = key => timers.delete(key)
    const poll = kind => [...timers.values()].find(t => t.ms === (kind === 'fast' ? P.CAPS_APPLY_POLL_MS : P.POLL_OPEN_MS)).fn
    try {
      ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), capsClient: client }))
      let first, second
      await React.act(async () => { first = poll(older)(); second = poll(newer)() })
      assert.equal(replies.length, 2, 'both controlled reads started')
      await React.act(async () => { replies[1].resolve(source('failed')); await second })
      const failed = () => {
        const alert = ui.container.querySelector('[role="alert"]')
        assert.ok(alert !== null, 'newer worker failure must remain visible')
        assert.match(alert.textContent, /offline/)
        assert.equal(ui.container.querySelector('[aria-label="Slots per worker"]').disabled, false)
        assert.ok(ui.container.querySelector('[role="status"]') === null, 'no stale Applying status')
      }
      failed()
      await React.act(async () => { replies[0].resolve(source('running')); await first })
      failed()
      // Newest regular transport errors also fence older successful fast reads.
      // Start again from running so the fast-poll effect is installed.
      let running
      await React.act(async () => { running = poll('regular')() })
      await React.act(async () => { replies[2].resolve(source('running')); await running })
      let stale, broken
      await React.act(async () => { stale = poll('fast')(); broken = poll('regular')() })
      await React.act(async () => { replies[4].reject(Error('read offline')); await broken })
      assert.match(ui.container.querySelector('[role="alert"]').textContent, /read offline/)
      await React.act(async () => { replies[3].resolve(source('running')); await stale })
      assert.match(ui.container.querySelector('[role="alert"]').textContent, /read offline/)
      assert.ok(ui.container.querySelector('[aria-label="Slots per worker"]') === null, 'failed discovery stays unavailable')
      let recovered
      await React.act(async () => { recovered = poll('regular')() })
      await React.act(async () => { replies[5].resolve(source('done')); await recovered })
      assert.ok(ui.container.querySelector('[role="alert"]') === null, 'current read clears transport failure')
      assert.equal(ui.container.querySelector('[aria-label="Slots per worker"]').disabled, false)
    } finally {
      if (ui) await ui.close()
      globalThis.setInterval = originalSet; globalThis.clearInterval = originalClear
    }
    assert.equal(timers.size, 0, 'unmount clears regular and fast timers')
  })
}

test('caps readback fences a pre-write poll and late unmount responses', async () => {
  const timers = new Map(), replies = []
  const originalSet = globalThis.setInterval, originalClear = globalThis.clearInterval
  let id = 0, initial = true, ui, writes = 0
  const source = cap => ({ route, limits: { contract_version: 1, ok: true, default: cap,
    overrides: {}, slots: [{ slot: 'worker-a2', cap, override: false }], apply: { state: 'done' } } })
  const client = { read: () => initial ? (initial = false, Promise.resolve(source(16))) : new Promise(resolve => replies.push(resolve)),
    write: async () => { writes++ }, refresh: async () => source(12) }
  globalThis.setInterval = (fn, ms) => { timers.set(++id, { fn, ms }); return id }
  globalThis.clearInterval = key => timers.delete(key)
  try {
    ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), capsClient: client }))
    const poll = [...timers.values()].find(t => t.ms === P.POLL_OPEN_MS).fn
    let stale
    await React.act(async () => { stale = poll() })
    const row = ui.container.querySelector('[data-machine="worker-a2"]')
    await click(row.querySelector('[aria-label="Edit slots for worker-a2"]'))
    await input(row.querySelector('[aria-label="Slots for worker-a2"]'), 12)
    await click(row.querySelector('[data-action="save-cap"]'))
    assert.equal(writes, 1)
    assert.equal(ui.container.querySelector('[aria-label="Slots per worker"]').value, '12')
    await React.act(async () => { replies[0](source(16)); await stale })
    assert.equal(ui.container.querySelector('[aria-label="Slots per worker"]').value, '12', 'readback wins over old discovery')
    let late
    await React.act(async () => { late = poll() })
    await ui.close(); ui = null
    await React.act(async () => { replies[1](source(16)); await late })
    assert.equal(timers.size, 0)
  } finally {
    if (ui) await ui.close()
    globalThis.setInterval = originalSet; globalThis.clearInterval = originalClear
  }
})

test('caps discovery validates response and refuses ambiguous owners', async () => {
  assert.equal(typeof P.createCapsClient, 'function')
  const client = P.createCapsClient({ rest: async () => ({}) }, { profileRoutes: async () => [route] })
  await assert.rejects(client.read(), /Invalid scaler response/)
  const f = fixture()
  const supported = await f.client().read()
  assert.equal(supported.route.connectionId, 'scaler')
  const response = supported.limits
  const multiple = P.createCapsClient({ rest: async () => response }, {
    profileRoutes: async () => [route, { connectionId: 'other', targetProfile: 'default' }] })
  await assert.rejects(multiple.read(), /Multiple autoscalers/)
  const unsupported = P.createCapsClient({ rest: async () => { throw Error('404: unsupported') } }, {
    profileRoutes: async () => [route] })
  assert.equal(await unsupported.read(), null)
})

test('unknown observed capacity stays unknown; desired cap is only in editor tooltip', async () => {
  const response = { contract_version: 1, ok: true, default: 16, overrides: { 'worker-a2': 12 },
    slots: [{ slot: 'worker-a2', cap: 12, override: true }] }
  const client = { read: async () => ({ route, limits: response }) }
  const unknown = structuredClone(view); unknown.gateways.machines[0].slots = null
  const ui = await mount(React.createElement(P.Panel, { view: unknown, now: Date.now(), capsClient: client }))
  try {
    const button = ui.container.querySelector('[aria-label="Edit slots for worker-a2"]')
    assert.ok(button)
    assert.equal(button.textContent, '0 ·')
    assert.equal(button.dataset.tip, '16 default · 12 for this worker', 'painted CSS tooltip, not native title only')
  } finally { await ui.close() }
})

test('a pending row POST disables slider and other writes; unmount fences late result/readback', async () => {
  const f = fixture()
  let finish, writes = 0, reads = 0
  const real = f.client()
  const client = { ...real, write: async () => { writes++; await new Promise(resolve => { finish = resolve }); return {} },
    refresh: async owner => { reads++; return real.refresh(owner) } }
  const ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), capsClient: client }))
  try {
    const row = ui.container.querySelector('[data-machine="worker-a2"]')
    await click(row.querySelector('[aria-label="Edit slots for worker-a2"]'))
    await click(row.querySelector('[data-action="save-cap"]'))
    assert.equal(ui.container.querySelector('[aria-label="Slots per worker"]').disabled, true)
    assert.equal(row.querySelector('[aria-label="Edit slots for worker-a2"]').disabled, true)
    assert.equal(writes, 1)
  } finally { await ui.close() }
  await React.act(async () => finish())
  assert.equal(reads, 0, 'no post-unmount refresh')
})

test('a slow apply never leaves "Saving…" stuck: POST returns, panel shows applying, polls, then re-enables', async () => {
  const f = fixture(false, { slow: true })
  const ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), capsClient: f.client() }))
  try {
    const slider = () => ui.container.querySelector('[aria-label="Slots per worker"]')
    await input(slider(), 18)
    await React.act(async () => slider().dispatchEvent(new window.Event('pointerup', { bubbles: true })))
    await wait()
    assert.deepEqual(f.calls.filter(c => c.method === 'POST').map(c => c.body), [{ all: 18 }])
    assert.equal(f.calls.find(c => c.method === 'POST').timeoutMs <= 20000, true, 'POST is short; the work is in the background')
    assert.match(ui.container.querySelector('[role="status"]').textContent, /Applying to workers/)
    assert.equal(slider().disabled, true, 'no second change while the first is still applying')
    assert.equal(slider().value, '18', 'desired default is already read back')
    f.finish()
    await React.act(async () => { await new Promise(r => setTimeout(r, P.CAPS_APPLY_POLL_MS + 100)) })
    assert.equal(ui.container.querySelector('[role="status"]'), null)
    assert.equal(slider().disabled, false)
    assert.equal(ui.container.querySelector('[role="alert"]'), null)
    assert.equal(f.calls.filter(c => c.method === 'POST').length, 1, 'never repeated')
  } finally { await ui.close() }
})

test('caps write revision rejects a pre-write completion while POST is still pending', async () => {
  const timers = new Map(), replies = []
  const originalSet = globalThis.setInterval, originalClear = globalThis.clearInterval
  let id = 0, initial = true, finish, ui
  const source = cap => ({ route, limits: { contract_version: 1, ok: true, default: cap,
    overrides: {}, slots: [{ slot: 'worker-a2', cap, override: false }], apply: { state: 'done' } } })
  const client = {
    read: () => initial ? (initial = false, Promise.resolve(source(16))) : new Promise(resolve => replies.push(resolve)),
    write: () => new Promise(resolve => { finish = resolve }), refresh: async () => source(12)
  }
  globalThis.setInterval = (fn, ms) => { timers.set(++id, { fn, ms }); return id }
  globalThis.clearInterval = key => timers.delete(key)
  try {
    ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), capsClient: client }))
    let stale
    await React.act(async () => { stale = [...timers.values()].find(t => t.ms === P.POLL_OPEN_MS).fn() })
    const row = ui.container.querySelector('[data-machine="worker-a2"]')
    await click(row.querySelector('[aria-label="Edit slots for worker-a2"]'))
    await input(row.querySelector('[aria-label="Slots for worker-a2"]'), 12)
    await click(row.querySelector('[data-action="save-cap"]'))
    assert.equal(typeof finish, 'function', 'POST is actually pending')
    await React.act(async () => { replies[0](source(9)); await stale })
    assert.equal(ui.container.querySelector('[aria-label="Slots per worker"]').value, '16', 'old read cannot publish during a write')
    assert.equal(ui.container.querySelector('[aria-label="Slots per worker"]').disabled, true)
    await React.act(async () => finish())
    assert.equal(ui.container.querySelector('[aria-label="Slots per worker"]').value, '12', 'readback publishes desired state')
    assert.equal(ui.container.querySelector('[aria-label="Slots per worker"]').disabled, false)
  } finally {
    if (finish) await React.act(async () => finish())
    if (ui) await ui.close()
    globalThis.setInterval = originalSet; globalThis.clearInterval = originalClear
  }
  assert.equal(timers.size, 0)
})

// Logical interval clock recovered from review_slow_ui.mjs (review 6202724084).
// Only the transport is fictional: mount the real Panel and real validating/routing client.
// Timers and completions run at exact deadlines; no wall-clock sleeps or request shortcuts.
async function logicalCaps(schedule, exercise, automatic = true) {
  const timers = new Map(), pending = [], calls = []
  const originalSet = globalThis.setInterval, originalClear = globalThis.clearInterval
  let id = 0, clock = 0, initial = true, ui
  const body = state => ({ contract_version: 1, ok: true, default: 18, overrides: {},
    slots: [{ slot: 'worker-a2', cap: 18, override: false }],
    apply: { state, error: state === 'failed' ? 'worker-a2: offline' : null } })
  const ctx = { rest: async (url, options) => {
    assert.equal(url, '/v1/scaler/caps?profile=default')
    assert.equal(options.connectionId, route.connectionId)
    assert.equal(options.method, undefined, 'GET only; never automatically retry a mutation')
    if (initial) { initial = false; return body('running') }
    const plan = schedule(calls.length, clock)
    assert.ok(plan.ms > 0 && plan.ms < options.timeoutMs, 'healthy reply inside real client timeout')
    const call = { ...plan, start: clock, at: clock + plan.ms, completed: false }
    calls.push(call)
    return new Promise((resolve, reject) => pending.push({ ...call, resolve, reject, call }))
  } }
  globalThis.setInterval = (fn, ms) => { timers.set(++id, { fn, ms, at: clock + ms }); return id }
  globalThis.clearInterval = key => timers.delete(key)
  const flush = async () => { for (let i = 0; i < 12; i++) await Promise.resolve() }
  const advance = async to => {
    while (true) {
      const next = Math.min(...(automatic ? [...timers.values()].map(t => t.at) : []), ...pending.map(p => p.at))
      if (next > to) break
      clock = next
      await React.act(async () => {
        // Explicit tie policy: starts precede completions. A newer start is NOT acceptance.
        for (const t of (automatic ? [...timers.values()] : [])) if (t.at === clock) { t.at += t.ms; void t.fn() }
        for (const p of pending.splice(0)) {
          if (p.at === clock) {
            p.call.completed = true
            if (p.error) p.reject(Error(p.error)); else p.resolve(body(p.state))
          } else pending.push(p)
        }
        await flush()
      })
    }
    clock = to
  }
  const poll = kind => [...timers.values()].find(t => t.ms ===
    (kind === 'fast' ? P.CAPS_APPLY_POLL_MS : P.POLL_OPEN_MS)).fn
  try {
    ui = await mount(React.createElement(P.Panel, { view, now: Date.now(),
      capsClient: P.createCapsClient(ctx, { profileRoutes: async () => [route] }) }))
    await exercise({ ui, calls, advance, poll })
  } finally {
    if (ui) await ui.close()
    assert.equal(timers.size, 0, 'unmount clears both interval paths')
    await React.act(async () => { for (const p of pending.splice(0)) p.resolve(body('running')); await flush() })
    globalThis.setInterval = originalSet; globalThis.clearInterval = originalClear
  }
}
function terminalCaps(ui, state) {
  assert.ok(ui.container.querySelector('[role="status"]') === null, 'completed terminal reply must end Applying')
  const slider = ui.container.querySelector('[aria-label="Slots per worker"]')
  assert.ok(slider !== null, 'confirmed source remains available')
  assert.equal(slider.disabled, false, 'terminal reply enables controls')
  assert.equal(slider.value, '18')
  const alert = ui.container.querySelector('[role="alert"]')
  if (state === 'failed') {
    assert.ok(alert !== null, 'completed worker failure must be displayed')
    assert.match(alert.textContent, /worker-a2: offline/)
  } else assert.ok(alert === null, 'done clears worker failure')
}
for (const state of ['done', 'failed']) for (const ms of [4000, 19000]) {
  test(`caps real client sustained ${ms}ms ${state} replies progress despite newer starts`, async () => {
    await logicalCaps(() => ({ ms, state }), async ({ ui, calls, advance }) => {
      assert.equal(ui.container.querySelector('[aria-label="Slots per worker"]').disabled, true)
      await advance(3000 + ms)
      assert.ok(calls.length > 1, 'overlapping reads actually started')
      assert.equal(calls.filter(c => c.completed).length, 1, 'first healthy completion, not a timeout')
      terminalCaps(ui, state)
      await advance(61000)
      assert.ok(calls.filter(c => c.completed).length >= 4, 'sustained healthy completions')
      terminalCaps(ui, state)
    })
  })
}
for (const [older, newer] of [['fast', 'fast'], ['fast', 'regular'], ['regular', 'fast'], ['regular', 'regular']]) {
  test(`caps real client variable ${older}/${newer} latency accepts completions monotonically and recovers`, async () => {
    await logicalCaps(n => n === 0 ? { ms: 8000, state: 'running' }
      : n === 1 ? { ms: 4000, state: 'failed' } : { ms: 1000, state: 'done' },
    async ({ ui, calls, advance, poll }) => {
      await React.act(async () => {
        void poll(older)()
        // Discovery resolves routes asynchronously; establish actual transport start order.
        for (let i = 0; i < 12; i++) await Promise.resolve()
        void poll(newer)()
      })
      assert.equal(calls.length, 2)
      await advance(4000)
      terminalCaps(ui, 'failed')
      await advance(8000)
      assert.equal(calls[0].completed, true, 'older running response really arrived')
      terminalCaps(ui, 'failed')
      await React.act(async () => { void poll('regular')() })
      await advance(9000)
      terminalCaps(ui, 'done')
    }, false)
  })
}
// A newer fast-path transport failure is deliberately ignored, not an accepted observation.
// It must not discard an older healthy terminal reply. Regular-path errors DO supersede
// older observations (the existing cross-path tests verify error precedence and recovery).
test('caps real client ignored fast error does not supersede a healthy pending completion', async () => {
  await logicalCaps(n => n === 0 ? { ms: 8000, state: 'failed' }
    : { ms: 4000, error: 'temporary fast transport fault' }, async ({ ui, calls, advance, poll }) => {
    await React.act(async () => {
      void poll('regular')()
      for (let i = 0; i < 12; i++) await Promise.resolve()
      void poll('fast')()
    })
    await advance(4000)
    assert.match(ui.container.querySelector('[role="status"]').textContent, /Applying/)
    await advance(8000)
    assert.equal(calls[0].completed, true)
    terminalCaps(ui, 'failed')
  }, false)
})