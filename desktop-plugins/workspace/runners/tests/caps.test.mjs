import test from 'node:test'
import assert from 'node:assert/strict'
import { React, loadPlugin, hubHost, mount } from './sdk-mock.mjs'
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
const machine = name => ({ name, state: 'active', slots: 16, running: [], load: null })
const view = { at: Date.now(), gateways: { state: 'ready', machines: ['worker-a2', 'worker-a99'].map(machine) }, ci: { state: 'ready', machines: [] } }
const body = (n=16, delivery='pending', adopted=null, error=null) => ({ contract_version: 1, ok: true,
  default: n, overrides: {}, slots: [{ slot: 'worker-a2', cap: n, override: false, delivery, adopted, error }] })
test('native slot range accepts 64 and rejects 65', async () => {
  const client = n => P.createCapsClient({ rest: async () => body(n) }, hubHost(route.connectionId))
  assert.equal((await client(64).read()).limits.default, 64)
  await assert.rejects(client(65).read(), /Invalid scaler response/)
})
const source = (...args) => ({ route, limits: body(...args) })
const slider = ui => ui.container.querySelector('[aria-label="Slots per worker"]')
const busy = ui => ui.container.querySelector('[aria-label="Edit slots for worker-a2"]')
async function saveRow(ui, n) {
  await click(busy(ui))
  await input(ui.container.querySelector('[aria-label="Slots for worker-a2"]'), n)
  await click(ui.container.querySelector('[data-action="save-cap"]'))
}
async function withPoll(exercise) {
  const timers = new Map(), orig = [globalThis.setInterval, globalThis.clearInterval]
  let id = 0
  globalThis.setInterval = (fn, ms) => { timers.set(++id, { fn, ms }); return id }
  globalThis.clearInterval = key => timers.delete(key)
  try { await exercise(() => [...timers.values()].find(t => t.ms === P.POLL_OPEN_MS).fn(), timers) }
  finally { globalThis.setInterval = orig[0]; globalThis.clearInterval = orig[1] }
  assert.equal(timers.size, 0, 'unmount removes pollers')
}

for (const delivery of ['pending', 'delivered', 'failed', 'not_live']) {
  test(`saved ${delivery} is editable, pending tooltip not an error; normal poll clears adoption marker`, async () => {
    await withPoll(async (poll, timers) => {
      let current = body(), writes=0, reads=0
      const ctx = { rest: async (_, opts) => {
        if (opts.method === 'POST') { writes++; current=body(opts.body.cap, delivery, false, delivery==='failed' ? 'offline' : null) }
        else reads++
        return current
      } }
      const ui = await mount(React.createElement(P.Panel, { view, now: Date.now(),
        capsClient: P.createCapsClient(ctx, hubHost(route.connectionId)) }))
      try {
        await saveRow(ui, 12)
        assert.equal(reads, 1, 'POST receipt supplies readback, no extra GET')
        assert.equal(slider(ui).value, '12'); assert.equal(slider(ui).disabled, false)
        assert.equal(busy(ui).disabled, false)
        assert.ok(busy(ui).querySelector('[data-cap-pending]') !== null, 'pending marker on BUSY')
        assert.match(busy(ui).dataset.tip, /Saved 12.*worker adopts it when it can/)
        if (delivery==='failed') assert.match(busy(ui).dataset.tip, /delivery failed: offline/)
        if (delivery==='delivered') assert.match(busy(ui).dataset.tip, /delivered, waiting for the worker/)
        assert.ok(ui.container.querySelector('[role="alert"]') === null)
        assert.match(ui.container.querySelector('[role="status"]').textContent, /Saved/)
        assert.equal([...timers.values()].filter(t=>t.ms!==P.POLL_OPEN_MS).length, 0, 'no fast polling')
        await saveRow(ui, 13); assert.equal(writes, 2, 'a new save is never blocked by delivery')
        current=body(13, 'delivered', true)
        await React.act(async () => poll())
        assert.ok(busy(ui).querySelector('[data-cap-pending]') === null, 'adopted clears marker')
        assert.match(busy(ui).textContent, /0\/16/, 'BUSY capacity stays fleet-observed')
      } finally { await ui.close() }
    })
  })
}

test('real save failure is an error without retry; controls remain enabled', async () => {
  let writes=0
  const ctx = { rest: async (_, opts) => { if (opts.method==='POST') { writes++; throw Error('save refused') }; return body() } }
  const ui = await mount(React.createElement(P.Panel, { view, now: Date.now(),
    capsClient: P.createCapsClient(ctx, hubHost(route.connectionId)) }))
  try {
    await saveRow(ui, 12)
    assert.match(ui.container.querySelector('[role="alert"]').textContent, /save refused/)
    assert.equal(writes, 1); assert.equal(slider(ui).disabled, false)
  } finally { await ui.close() }
})

test('slider coalesces release and teardown cancels unsent save', async () => {
  const posts=[]
  const ctx = { rest: async (_, opts) => { if (opts.method==='POST') posts.push(opts.body); return body(opts.body?.all || 16) } }
  const ui = await mount(React.createElement(P.Panel, { view, now: Date.now(),
    capsClient: P.createCapsClient(ctx, hubHost(route.connectionId)) }))
  try {
    await input(slider(ui), 12)
    await React.act(async () => { for (const t of ['pointerup','keyup','focusout']) slider(ui).dispatchEvent(new window.Event(t,{bubbles:true})) })
    await wait(); assert.deepEqual(posts,[{all:12}]); assert.equal(slider(ui).value,'12')
    await input(slider(ui), 10)
    await React.act(async () => slider(ui).dispatchEvent(new window.Event('pointerup',{bubbles:true})))
  } finally { await ui.close() }
  await wait(); assert.equal(posts.length,1)
})

test('normal poll ordering accepts completions not starts and cannot roll back a newer completion', async () => {
  await withPoll(async poll => {
    const replies=[]; let initial=true
    const client={read:async()=>initial?(initial=false,source()):new Promise((resolve,reject)=>replies.push({resolve,reject}))}
    const ui=await mount(React.createElement(P.Panel,{view,now:Date.now(),capsClient:client}))
    try {
      let a,b
      await React.act(async()=>{ a=poll(); b=poll() })
      await React.act(async()=>{replies[0].resolve(source(12)); await a})
      assert.equal(slider(ui).value,'12','newer start does not starve older completion')
      await React.act(async()=>{replies[1].resolve(source(14,'delivered',true));await b})
      assert.equal(slider(ui).value,'14')
      await React.act(async()=>{a=poll(); b=poll()})
      await React.act(async()=>{replies[3].resolve(source(18,'delivered',true));await b})
      await React.act(async()=>{replies[2].resolve(source(9));await a})
      assert.equal(slider(ui).value,'18','newer accepted completion fences older response')
      await React.act(async()=>{a=poll();b=poll()})
      await React.act(async()=>{replies[5].reject(Error('gateway unreachable'));await b})
      await React.act(async()=>{replies[4].resolve(source(9));await a})
      assert.match(ui.container.querySelector('[role="alert"]').textContent,/gateway unreachable/)
    } finally {await ui.close()}
  })
})

test('write revision fences old polls; unmount fences late save and read completions', async () => {
  await withPoll(async poll => {
    let initial=true, finish, resolvePoll
    const client={read:async()=>initial?(initial=false,source()):new Promise(r=>resolvePoll=r),
      write:()=>new Promise(r=>finish=r)}
    const ui=await mount(React.createElement(P.Panel,{view,now:Date.now(),capsClient:client}))
    let late
    try {
      await React.act(async()=>{late=poll()})
      await saveRow(ui,12)
      assert.equal(slider(ui).disabled,false,'controls enabled even during save')
      await React.act(async()=>{resolvePoll(source(9));await late})
      assert.equal(slider(ui).value,'16')
      await React.act(async()=>finish(source(12)))
      assert.equal(slider(ui).value,'12')
      await React.act(async()=>{late=poll()})
      await saveRow(ui,13)
    } finally {await ui.close()}
    await React.act(async()=>{resolvePoll(source(9)); finish(source(13));await late})
  })
})

test('configured membership, input validation, override and reset; unknown capacity stays unknown', async()=>{
  let current=body(), posts=[]
  const client={read:async()=>({route,limits:current}),write:async(_,payload)=>{
    posts.push(payload)
    current=payload.clear?body():{...body(),overrides:{'worker-a2':payload.cap},slots:[{...body().slots[0],cap:payload.cap,override:true}]}
    return {route,limits:current}
  }}
  const unknown=structuredClone(view);unknown.gateways.machines[0].slots=null
  const ui=await mount(React.createElement(P.Panel,{view:unknown,now:Date.now(),capsClient:client}))
  try{
    assert.ok(ui.container.querySelector('[aria-label="Edit slots for worker-a99"]')===null)
    await click(busy(ui));await input(ui.container.querySelector('[aria-label="Slots for worker-a2"]'),12.5)
    assert.equal(ui.container.querySelector('[data-action="save-cap"]').disabled,true)
    await input(ui.container.querySelector('[aria-label="Slots for worker-a2"]'),12)
    await click(ui.container.querySelector('[data-action="save-cap"]'))
    assert.match(busy(ui).textContent,/^0 ·/); assert.match(busy(ui).dataset.tip,/16 default · 12 for this worker/)
    await click(busy(ui));await click(ui.container.querySelector('[data-action="reset-cap"]'))
    assert.deepEqual(posts.at(-1),{slot:'worker-a2',clear:true})
  }finally{await ui.close()}
})

test('caps validates primary response and never probes other owners', async () => {
  const host = { ...hubHost(route.connectionId), profileRoutes: () => { throw Error('peer scan') } }
  await assert.rejects(P.createCapsClient({ rest: async () => ({}) }, host).read(), /Invalid scaler response/)
  const calls = []
  const client = P.createCapsClient({ rest: async (_, opts) => { calls.push(opts); return body() } }, host)
  assert.equal((await client.read()).route.connectionId, route.connectionId)
  assert.equal(calls.length, 1)
  const unsupported = P.createCapsClient({ rest: async () => { throw Error('404: unsupported') } }, host)
  assert.equal(await unsupported.read(), null)
})

test('slot-only saved receipt retains every other editable row', async()=>{
  const other={...body().slots[0],slot:'worker-a99',adopted:true}
  const client={read:async()=>({route,limits:{...body(),slots:[...body().slots,other]}}),
    write:async()=>source(12)}
  const ui=await mount(React.createElement(P.Panel,{view,now:Date.now(),capsClient:client}))
  try{
    await saveRow(ui,12)
    assert.ok(ui.container.querySelector('[aria-label="Edit slots for worker-a99"]')!==null)
    assert.match(busy(ui).dataset.tip,/Saved 12/)
  }finally{await ui.close()}
})

test('a second save is accepted while HTTP save pending; old completion cannot overwrite newer receipt',async()=>{
  const replies=[]
  const client={read:async()=>source(),write:async()=>new Promise(r=>replies.push(r))}
  const ui=await mount(React.createElement(P.Panel,{view,now:Date.now(),capsClient:client}))
  try{
    await saveRow(ui,12); await saveRow(ui,14)
    assert.equal(replies.length,2)
    await React.act(async()=>replies[1](source(14)))
    assert.equal(slider(ui).value,'14')
    await React.act(async()=>replies[0](source(12)))
    assert.equal(slider(ui).value,'14')
    assert.equal(slider(ui).disabled,false)
  }finally{await ui.close()}
})

test('caps client bounds GET reads separately from POST writes and tolerates a hanging peer', async () => {
  const calls = []
  const client = P.createCapsClient({
    rest: async (path, opts) => {
      calls.push({ path, ...opts })
      if (opts.connectionId === 'local') return new Promise(() => {})
      return body(opts.body?.all || 16)
    }
  }, hubHost(route.connectionId), { readTimeoutMs: 400, peerWaitMs: 30 })
  const got = await client.read()
  assert.equal(got.route.connectionId, route.connectionId)
  assert.equal(calls.find((c) => c.connectionId === route.connectionId).timeoutMs, 400)
  await client.write(got, { all: 20 })
  assert.equal(calls.at(-1).timeoutMs, 20000)
})

test('schema mismatch renders a compact degraded indicator instead of vanishing', async () => {
  const bad = { read: async () => { throw Error('Invalid scaler response') } }
  const ui = await mount(React.createElement(P.Panel, { view, now: Date.now(), capsClient: bad, scalerClient: bad }))
  try {
    await React.act(async () => { await new Promise(r => setTimeout(r, 20)) })
    const marks = [...ui.container.querySelectorAll('[data-state="degraded"]')]
    assert.equal(marks.length, 2, 'both caps and scaler controls show degraded state')
    assert.ok(marks.every(m => /degraded: Invalid scaler response/.test(m.textContent)))
  } finally { await ui.close() }
})
