// Invoked by the isolated Python configured-owner fixture, never against installed services.
import { readFileSync } from 'node:fs'
import { canonicalTest, assert } from '../../../session-tasks/test/canonical-support.mjs'
const panel = await import('../../plugin.js')
const fixture = JSON.parse(readFileSync(process.env.SESSION_STATE_ACTION_FIXTURE, 'utf8'))
canonicalTest('configured owner endpoint -> real adapter/store -> mounted panel/chips', async ({cache,scope,host,atom,mount,change,React,plugin,sdk}) => {
  scope.profile = fixture.object.identity.profile
  host.state.focusedStoredSessionId.set(fixture.object.identity.tip)
  host.state.focusedSessionOwner.set({...scope})
  panel.resetDecisionForTests();window.localStorage.clear()
  const wire=cache.begin(scope,fixture.object.identity.gateway)
  wire.receive({type:'snapshot',rev:fixture.object.rev,objects:[fixture.object]})
  const calls=[]
  globalThis.__canonicalApi=async request=>{
    calls.push(request.body)
    const response=await fetch(fixture.url+request.path,{method:request.method,headers:{'Content-Type':'application/json'},body:JSON.stringify(request.body)})
    const result=await response.json()
    if(!response.ok)throw new Error(result.message||'refused')
    return result
  }
  const Pair=()=>React.createElement(React.Fragment,null,React.createElement(panel.Panel),React.createElement(plugin.Strip))
  const el=await mount(Pair)
  assert.ok(el.querySelector('[data-choice-letter]'),'real reducer exposes bound choice')
  await change(()=>assert.rejects(sdk.act(scope,{...fixture.payload,request_revision:999}),/revision|stale/i))
  assert.equal(cache.select(scope,fixture.object.identity.tip).rev,fixture.object.rev)
  const started=performance.now()
  await change(()=>el.querySelector('[data-choice-letter]').click())
  assert.ok(performance.now()-started<100,'clicking renderer withdraws decision before HTTP completes')
  assert.match(el.textContent,/Resolving/)
  // Wait for actual HTTP adapter completion, not a fabricated action result.
  await change(async()=>{
    const limit=performance.now()+10000
    while(cache.resolving(scope,fixture.payload.request_id)){
      assert.ok(performance.now()<limit,'bounded configured response')
      await new Promise(resolve=>setImmediate(resolve))
    }
  })
  const after=cache.select(scope,fixture.object.identity.tip)
  assert.ok(after.rev>fixture.object.rev)
  assert.equal(after.cards[fixture.payload.card].red,false)
  assert.equal(after.resolutions.at(-1).delivery,'pending')
  assert.equal(el.querySelector('[data-choice-letter]'),null)
  assert.match(el.textContent,/delivers when this turn ends/i)
  const click=calls.at(-1)
  for(const field of ['request_id','request_owner','request_revision','choice_id','card','episode'])assert.deepEqual(click[field],fixture.payload[field],field)
  const beforeDuplicate=after.resolutions.length
  await change(()=>sdk.act(scope,click))
  assert.equal(cache.select(scope,fixture.object.identity.tip).resolutions.length,beforeDuplicate)
  assert.equal(calls.at(-1).idempotency_key,click.idempotency_key)
  const revs=[Number(el.querySelector('[data-session-state-rev]').dataset.sessionStateRev),
    Number(el.querySelector('[data-slot="session-tasks"]').dataset.rev)]
  assert.ok(revs.every(rev=>rev===cache.select(scope,fixture.object.identity.tip).rev))
})
