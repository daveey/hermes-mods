// Panel no longer owns a transport or cache. Exercise its real shared SDK boundary.
// Legacy registration/peek/retry/warm-cache cases are mapped in SESSION_STATE_MIGRATION.md.
import { canonicalTest, assert, publication, card, available } from '../../session-tasks/test/canonical-support.mjs'
const panel = available ? await import('../plugin.js') : null
const state=(rev=1,extra={})=>publication(rev,{cards:{c:card()},sections:{running:[{kind:'card',key:'card',id:'t_same',title:'Shared publication',detail:'Canonical running',details:[],actions:[]}]},...extra})
const route=scope=>({...scope,session:'tip'})
canonicalTest('mount/focus/unmount consumes shared snapshots without starting or stopping a status transport',async({cache,scope,host,mount,change})=>{
  const wire=cache.begin(scope);wire.receive({type:'snapshot',rev:1,objects:[state()]})
  const el=await mount(panel.Panel)
  assert.match(el.textContent,/Shared publication/)
  await change(()=>host.state.focusedStoredSessionId.set('middle'))
  assert.match(el.textContent,/Shared publication/)
  assert.equal(cache.select(scope,'tip').rev,1)
  // The harness rejects legacy HTTP/RPC calls; source ownership outlives the mounted panel.
  await change(()=>wire.receive({type:'state',object:state(2)}))
  assert.equal(el.querySelector('[data-session-state-rev]').dataset.sessionStateRev,'2')
})
canonicalTest('connection/profile/lineage/alias keys cannot borrow another publication',async({cache,scope})=>{
  const owners=[scope,{...scope,connectionId:'other'},{...scope,profile:'named'}]
  for(const [i,owner] of owners.entries()){
    const object=state(i+1);object.identity.profile=owner.profile
    cache.begin(owner).receive({type:'snapshot',rev:i+1,objects:[object]})
  }
  for(const [i,owner] of owners.entries()){
    assert.equal(panel.cachedModel(route(owner)).revision,i+1)
    assert.equal(panel.cachedModel({...owner,session:'middle'}).revision,i+1)
    assert.equal(panel.cachedModel({...owner,session:'missing'}),null)
  }
  assert.equal(panel.cachedModel({...scope,connectionId:'absent',session:'tip'}),null)
})
canonicalTest('unknown source never falls back to raw tasks, and recovery is a canonical push',async({cache,scope,mount,change})=>{
  const el=await mount(panel.Panel)
  assert.ok(el.querySelector('[data-session-state-unknown]'))
  const wire=cache.begin(scope)
  await change(()=>wire.receive({type:'snapshot',rev:1,objects:[state()]}))
  assert.match(el.textContent,/Shared publication/)
  await change(()=>cache.retire(scope))
  assert.ok(el.querySelector('[data-session-state-unknown]'))
  assert.equal(panel.cachedModel(route(scope)),null)
  const next=cache.begin(scope)
  await change(()=>next.receive({type:'snapshot',rev:2,objects:[state(2)]}))
  assert.equal(el.querySelector('[data-session-state-rev]').dataset.sessionStateRev,'2')
})
canonicalTest('ordered pushes deduplicate and reject wrong profile/gateway without cache corruption',async({cache,scope})=>{
  const wire=cache.begin(scope,'gateway-a');wire.receive({type:'snapshot',rev:1,objects:[state()]})
  wire.receive({type:'state',object:state(3)})
  wire.receive({type:'state',object:state(2)})
  assert.equal(panel.cachedModel(route(scope)).revision,3)
  for(const identity of [{...state().identity,gateway:'wrong'},{...state().identity,profile:'wrong'}]){
    assert.throws(()=>wire.receive({type:'state',object:state(4,{identity})}))
    assert.equal(panel.cachedModel(route(scope)).revision,3)
  }
})
canonicalTest('crossing snapshot retains newer push while replacing older inventory and removed sessions',async({cache,scope})=>{
  const wire=cache.begin(scope)
  wire.receive({type:'state',object:state(3)})
  wire.receive({type:'snapshot',rev:2,objects:[state(2)]})
  assert.equal(panel.cachedModel(route(scope)).revision,3)
  wire.receive({type:'snapshot',rev:4,objects:[]})
  assert.equal(panel.cachedModel(route(scope)),null)
  wire.receive({type:'state',object:state(3)})
  assert.equal(panel.cachedModel(route(scope)),null,'old pushes cannot resurrect a removed lineage')
})
canonicalTest('new socket generation may restore lower revisions but retired socket cannot publish',async({cache,scope})=>{
  const old=cache.begin(scope);old.receive({type:'snapshot',rev:100,objects:[state(100)]})
  const next=cache.begin(scope);next.receive({type:'snapshot',rev:2,objects:[state(2)]})
  old.receive({type:'state',object:state(101)})
  assert.equal(panel.cachedModel(route(scope)).revision,2)
})
canonicalTest('all subscribed sessions are readable without a focused-chat warm registration',async({cache,scope,host,mount,change})=>{
  const objects=Array.from({length:220},(_,i)=>state(i+1,{identity:{gateway:'gateway-a',profile:scope.profile,lineage:`root-${i}`,tip:`tip-${i}`}}))
  cache.begin(scope).receive({type:'snapshot',rev:220,objects})
  for(const i of [0,100,219])assert.equal(panel.cachedModel({...scope,session:`tip-${i}`}).revision,i+1)
  host.state.focusedStoredSessionId.set('tip-100')
  const el=await mount(panel.Panel)
  assert.equal(el.querySelector('[data-session-state-rev]').dataset.sessionStateRev,'101')
  await change(()=>host.state.focusedStoredSessionId.set('tip-219'))
  assert.equal(el.querySelector('[data-session-state-rev]').dataset.sessionStateRev,'220')
})
canonicalTest('only producer-published unknown replaces authority; ancient timestamps do not cause local status expiry',async({cache,scope,mount,change})=>{
  const wire=cache.begin(scope);const before=state(1,{computed_at:1})
  wire.receive({type:'snapshot',rev:1,objects:[before]})
  const el=await mount(panel.Panel)
  assert.equal(el.querySelector('[data-session-state-rev]').dataset.sessionStateRev,'1')
  assert.equal(cache.select(scope,'tip'),before)
  const unknown=state(2,{header:{...state().header,status:'unknown',colour:'grey',stripe:'none'},sources:{cards:{coverage:'unknown',reason:'source unavailable'}}})
  await change(()=>wire.receive({type:'state',object:unknown}))
  assert.equal(el.querySelector('[data-session-state-rev]').dataset.sessionStateRev,'2')
  assert.equal(cache.select(scope,'tip'),unknown)
})
canonicalTest('malformed wire collections fail closed without fabricating a known empty source',async({cache,scope})=>{
  const wire=cache.begin(scope);wire.receive({type:'snapshot',rev:1,objects:[state()]})
  for(const patch of [{cards:false},{sections:[]},{asks:{}},{session:{...state().session,processes:null}}]){
    assert.throws(()=>wire.receive({type:'state',object:state(2,patch)}))
    assert.equal(panel.cachedModel(route(scope)).revision,1)
  }
})
