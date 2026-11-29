// Isolated from structural renderer doubles: actual shared cache/selector/SDK.
import { canonicalTest, assert, publication, card, available } from '../../../session-tasks/test/canonical-support.mjs'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
const panel = available ? await import('../../plugin.js') : null
const sources = JSON.parse(execFileSync(process.env.HERMES_MODS_PYTHON || 'python3',
  [fileURLToPath(new URL('./hub-model-source-publications.py', import.meta.url))],{encoding:'utf8'}))
const owner={gatewayId:'install-a',profile:'research',storedSessionId:'tip'}
const row=()=>({kind:'card',source:'card',id:'t_same',key:'row-a',title:'Bound decision',detail:'Owner has not decided',details:['Full scope'],
  request_id:'ask',request_revision:1,options:[{letter:'A',name:'Approve',detail:'Bound action',choice_id:'yes'},{letter:'B',name:'Decline',detail:'Keep stopped',choice_id:'no'}],
  actions:[{kind:'decide',owner,request_id:'ask',revision:1,admission:{state:'open',resolved:false,scope_complete:true,choices:[{id:'yes',effect:'approve'},{id:'no',effect:'decline'}]}}]})
const decision=(rev=1)=>publication(rev,{cards:{c:card({red:true,section:'needs_you',view:{key:'row-a'}})},
  header:{...publication().header,status:'needs_you',colour:'red',stripe:'stuck',counts:{needs_you:1},pips:[{section:'needs_you',count:1}]},
  asks:[{id:'ask',card:'board/t_same',state:'open',question:'Choose',choices:[]}],sections:{needs_you:[row()]}})
for(const kind of ['ci','deploy']) canonicalTest(`real canonical producer ${kind}: source deadline, unknown, expiry and recovery`,async({cache,scope,host,mount,change})=>{
  const source=sources[kind],route={...scope,profile:source.fresh.identity.profile},tip=source.fresh.identity.tip
  host.state.focusedSessionOwner.set(route);host.state.focusedStoredSessionId.set(tip)
  const wire=cache.begin(route);wire.receive({type:'snapshot',rev:source.fresh.rev,objects:[source.fresh]})
  const el=await mount(panel.Panel),before=JSON.stringify(source.fresh)
  const colour=kind==='deploy'?'rgb(163, 113, 247)':'rgb(56, 189, 248)'
  assert.equal(el.querySelector('[data-row-pip]').style.borderColor,colour)
  // Display age and vouch options are not classifiers. Source authority survives
  // arbitrary local ticks until a newer producer publication withdraws it.
  const raw=panel.cachedModel({...route,session:tip})
  panel.renderModel(raw,{now:source.deadline+7200,vouched:false})
  assert.equal(panel.cachedModel({...route,session:tip}).sections.waiting[0].wait_kind,kind)
  await change(()=>wire.receive({type:'state',object:source.unknown}))
  assert.equal(el.querySelector('[data-wait-eta]'),null)
  assert.equal(cache.select(route,tip).cards[`default/${source.task}`].blocked_on,'unknown')
  await change(()=>wire.receive({type:'state',object:source.expired}))
  const current=panel.cachedModel({...route,session:tip}),r=current.sections.waiting[0]
  assert.equal(r.evidence_state,'unknown');assert.equal(r.last_wait_kind,kind)
  assert.equal(r.wait_kind,undefined)
  assert.match(r.detail,/source expired/)
  assert.equal(el.querySelector('[data-row-pip]').style.borderColor,colour,'historical delivery keeps its category')
  assert.equal(el.querySelector('[data-choice-letter]'),null)
  assert.equal(el.querySelector('[data-wait-eta]'),null)
  const recovered={...structuredClone(source.fresh),rev:source.expired.rev+1}
  await change(()=>wire.receive({type:'state',object:recovered}))
  assert.equal(panel.cachedModel({...route,session:tip}).sections.waiting[0].wait_kind,kind)
  assert.equal(JSON.stringify(source.fresh),before)
  await change(()=>cache.retire(route))
  assert.ok(el.querySelector('[data-session-state-unknown]'))
  assert.equal(el.querySelector('[data-row-pip]'),null)
  wire.receive({type:'state',object:{...recovered,rev:recovered.rev+1}})
  assert.equal(cache.select(route,tip),null,'retired transport cannot restore source authority')
})
canonicalTest('mounted cold publication recovers by push, preserves progress ownership and exact route custody',async({cache,scope,host,mount,change})=>{
  const route={...scope,session:'tip'},el=await mount(panel.Panel)
  assert.ok(el.querySelector('[data-session-state-unknown]'))
  assert.equal(panel.ownsProgress(route),true);assert.equal(panel.covers(route),false)
  for(const other of [{...route,connectionId:'foreign'},{...route,profile:'foreign'},{...route,session:'foreign'}])assert.equal(panel.ownsProgress(other),false)
  const wire=cache.begin(scope);await change(()=>wire.receive({type:'snapshot',rev:1,objects:[decision()]}))
  assert.equal(panel.covers(route),true);assert.equal(panel.showsDecision('ask',route),false,'an open ask is not a delivered decision receipt')
  await change(()=>host.state.focusedStoredSessionId.set('missing'))
  assert.ok(el.querySelector('[data-session-state-unknown]'))
  assert.equal(panel.covers({...route,session:'missing'}),false)
  await change(()=>host.state.focusedStoredSessionId.set('tip'))
  assert.ok(el.querySelector('[data-choice-letter]'))
})
for(const variant of ['owner','revision','canonical-revision','request','canonical-request','choice','scope','state','resolved','effect','missing-admission','retired','profile']) canonicalTest(`canonical action custody refuses ${variant} without a decision POST`,async({cache,scope,mount,change})=>{
  panel.resetDecisionForTests();window.localStorage.clear();const source=decision()
  cache.begin(scope).receive({type:'snapshot',rev:1,objects:[source]})
  await mount(panel.Panel);let calls=0;globalThis.__canonicalApi=()=>{calls++;throw Error('must not send')}
  const q=structuredClone(row()),option=q.options[0],route={...scope,session:'tip'}
  if(variant==='owner')q.actions[0].owner={...owner,gatewayId:'foreign'}
  if(variant==='revision')q.request_revision++
  if(variant==='request')q.request_id='foreign'
  if(variant==='canonical-revision'){q.request_revision++;q.actions[0].revision++}
  if(variant==='canonical-request'){q.request_id='foreign';q.actions[0].request_id='foreign'}
  if(variant==='scope')q.actions[0].admission.scope_complete=false
  if(variant==='state')q.actions[0].admission.state='withdrawn'
  if(variant==='resolved')q.actions[0].admission.resolved=true
  if(variant==='effect')q.actions[0].admission.choices[0].effect='invented'
  if(variant==='missing-admission')q.actions[0].admission=null
  if(variant==='choice')option.choice_id='invented'
  if(variant==='retired')await change(()=>cache.retire(scope))
  if(variant==='profile')route.profile='foreign'
  await change(async()=>{
    if(['owner','canonical-revision','canonical-request'].includes(variant)) {
      let rejection
      try { await panel.chooseModelOption(q,option,route) } catch(error) { rejection=error }
      assert.ok(rejection || panel.modelDecisionStatus(q)?.locked,'invalid custody must be refused or locked')
      if(!rejection) assert.match(panel.modelDecisionStatus(q).text,/Outcome unknown/)
    } else await assert.rejects(panel.chooseModelOption(q,option,route))
  })
  assert.equal(calls,0);assert.equal(cache.select(scope,'tip')?.asks.length,variant==='retired'?undefined:1)
})
canonicalTest('lost answer stays locked, alternate choice never posts, recovery retains the identical operation key',async({cache,scope,mount,change})=>{
  panel.resetDecisionForTests();window.localStorage.clear();const source=decision()
  cache.begin(scope).receive({type:'snapshot',rev:1,objects:[source]})
  const el=await mount(panel.Panel),posts=[]
  globalThis.__canonicalApi=async({body})=>{posts.push(structuredClone(body));throw Error('response lost')}
  await change(async()=>{el.querySelector('[data-choice-letter]').click();await new Promise(r=>setImmediate(r))})
  assert.equal(posts.length,1);assert.match(el.textContent,/Outcome unknown/)
  assert.ok([...el.querySelectorAll('[data-choice-letter]')].every(b=>b.disabled))
  await change(()=>panel.chooseModelOption(row(),row().options[1],{...scope,session:'tip'}))
  assert.equal(posts.length,1)
  await change(()=>panel.checkModelDecision(row()))
  assert.equal(posts.length,2);assert.deepEqual(posts[1],posts[0])
  assert.equal(posts[0].choice_id,'yes');assert.deepEqual(posts[0].request_owner,owner)
  assert.equal(posts[0].request_revision,1);assert.equal(posts[0].episode,'episode')
})
canonicalTest('receipt cannot replace a newer push or an unrelated owner/revision/request',async({cache,scope,mount,change})=>{
  panel.resetDecisionForTests();window.localStorage.clear();const wire=cache.begin(scope)
  wire.receive({type:'snapshot',rev:1,objects:[decision()]})
  const el=await mount(panel.Panel);let release,body
  globalThis.__canonicalApi=request=>{body=request.body;return new Promise(r=>{release=r})}
  await change(()=>el.querySelector('[data-choice-letter]').click())
  assert.match(el.textContent,/Resolving/);assert.equal(el.querySelector('[data-choice-letter]'),null)
  const later=decision(3);later.cards.c.block_episode='later';later.sections.needs_you[0].request_id='later';later.sections.needs_you[0].actions[0].request_id='later';later.asks[0].id='later'
  await change(()=>wire.receive({type:'state',object:later}))
  const resolution={request_id:body.request_id,card:body.card,action:'answer',choice_id:body.choice_id,label:'Approve',by:'you',at:1001,delivery:'pending',episode:body.episode}
  const old=decision(2);old.asks=[];old.resolutions=[resolution];old.cards.c={...old.cards.c,red:false,resolution,section:'waiting'}
  await change(async()=>{release({ok:true,rev:2,object:old,resolution});await new Promise(r=>setImmediate(r))})
  assert.equal(cache.select(scope,'tip').rev,3)
  assert.equal(el.querySelector('[data-session-state-rev]').dataset.sessionStateRev,'3')
  assert.ok(el.querySelector('[data-choice-letter]'),'new ask retains choices despite the older receipt')
})
for(const variant of ['pending','foreign-owner','foreign-profile','foreign-request','foreign-episode','foreign-choice','missing-resolution']) canonicalTest(`canonical returned receipt ${variant} preserves exact custody`,async({cache,scope,mount,change})=>{
  panel.resetDecisionForTests();window.localStorage.clear();const source=decision()
  cache.begin(scope).receive({type:'snapshot',rev:1,objects:[source]})
  const el=await mount(panel.Panel);let calls=0
  globalThis.__canonicalApi=async({body})=>{
    calls++
    const resolution={request_id:body.request_id,card:body.card,action:'answer',choice_id:body.choice_id,label:'Approve',by:'you',at:1001,delivery:'pending',episode:body.episode}
    if(variant==='foreign-request')resolution.request_id='foreign'
    if(variant==='foreign-episode')resolution.episode='foreign'
    if(variant==='foreign-choice')resolution.choice_id='foreign'
    const returned=decision(2)
    if(variant==='foreign-owner')returned.identity.gateway='foreign'
    if(variant==='foreign-profile')returned.identity.profile='foreign'
    returned.cards.c={...returned.cards.c,red:false,resolution,section:'waiting'}
    returned.sections={waiting:[{...row(),options:[],actions:[],detail:'Decision recorded; delivery pending',decision:{request_id:'ask',text:'Decision recorded; delivery pending'}}]}
    returned.asks=[];returned.resolutions=variant==='missing-resolution'?[]:[resolution]
    returned.header={...returned.header,status:'waiting',colour:'light_blue',stripe:'waiting',counts:{waiting:1},pips:[{section:'waiting',count:1}]}
    return {ok:true,object:returned,rev:2,resolution}
  }
  const started=performance.now()
  await change(async()=>{el.querySelector('[data-choice-letter]').click();await new Promise(r=>setImmediate(r))})
  assert.ok(performance.now()-started<1000)
  assert.equal(calls,1)
  if(variant==='pending') {
    assert.equal(cache.select(scope,'tip').rev,2)
    assert.equal(el.querySelector('[data-choice-letter]'),null)
    assert.match(el.textContent,/delivery pending/)
    assert.equal(panel.showsDecision('ask',{...scope,session:'tip'}),true)
    assert.equal(cache.select(scope,'tip').resolutions[0].delivery,'pending','a recorded answer is not successful delivery')
  } else {
    assert.equal(cache.select(scope,'tip').rev,1,'unbound receipt never replaces the canonical publication')
    assert.ok(el.querySelector('[data-choice-letter]'))
    assert.ok([...el.querySelectorAll('[data-choice-letter]')].every(b=>b.disabled))
    assert.match(el.textContent,/Outcome unknown/)
  }
  await change(()=>panel.chooseModelOption(row(),row().options[1],{...scope,session:'tip'}))
  assert.equal(calls,1,'receipt ambiguity never authorizes an alternate choice')
})
