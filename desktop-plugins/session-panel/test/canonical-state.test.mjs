import { canonicalTest, assert, publication, card, available } from '../../session-tasks/test/canonical-support.mjs'
const panel = available ? await import('../plugin.js') : null
const owner = {gatewayId:'install-a',profile:'research',storedSessionId:'tip'}
const row = () => ({kind:'card',source:'card',id:'t_same',key:'row-a',title:'Bound decision',detail:'Backend wait',details:['Complete scope and limits'],
  situation:'Choose the bounded operation',only_you:'Only you can approve',request_id:'ask',request_revision:1,
  options:[{letter:'C',name:'Approve',detail:'Bound action',choice_id:'yes',recommended:true,reason:'Reversible'},{letter:'A',name:'Decline',detail:'Keep stopped',choice_id:'no'}],
  actions:[{kind:'decide',owner,request_id:'ask',revision:1,admission:{state:'open',resolved:false,scope_complete:true,choices:[{id:'yes',effect:'approve'},{id:'no',effect:'decline'}]}},{kind:'open_card',target:{id:'t_same',gateway:'gateway-a',profile:'research',board:'board'},label:'Open card'}]})
const object = (rev=1) => publication(rev,{header:{...publication().header,status:'needs_you',colour:'red',stripe:'stuck',counts:{needs_you:1},pips:[{section:'needs_you',count:1,label:'Needs you'}]},
  cards:{c:card({red:true,section:'needs_you',view:{key:'row-a'}})},asks:[{id:'ask',card:'board/t_same',state:'open',question:'Choose',choices:[]}],sections:{needs_you:[row()]}})
canonicalTest('mounted panel paints canonical pushes and no consumer freshness TTL',async({cache,scope,mount,change})=>{
  panel.resetDecisionForTests(); window.localStorage.clear()
  const wire=cache.begin(scope); wire.receive({type:'snapshot',rev:1,objects:[object()]})
  const el=await mount(panel.Panel)
  assert.equal(el.querySelector('[data-session-state-rev]').dataset.sessionStateRev,'1')
  assert.deepEqual([...el.querySelectorAll('[data-choice-letter]')].map(n=>n.dataset.choiceLetter),['C','A'])
  assert.match(el.textContent,/Only you can approve/); assert.match(el.textContent,/Complete scope and limits/)
  assert.ok(el.querySelector('[data-panel-toggle]'))
  await change(()=>wire.receive({type:'snapshot',rev:2,objects:[object(2)]}))
  assert.equal(el.querySelector('[data-session-state-rev]').dataset.sessionStateRev,'2')
  assert.equal(panel.cachedModel({...scope,session:'tip'}).sections.needs_you.length,1,'ancient computed_at is not a client TTL')
  await change(()=>cache.retire(scope))
  assert.ok(el.querySelector('[data-session-state-unknown]'))
  assert.equal(el.querySelector('[data-choice-letter]'),null)
})
canonicalTest('actual click uses shared action latch under 100ms, fenced binding, refusal and later reblock',async({cache,scope,mount,change})=>{
  panel.resetDecisionForTests(); window.localStorage.clear(); const wire=cache.begin(scope); wire.receive({type:'snapshot',rev:1,objects:[object()]})
  const el=await mount(panel.Panel); let reject,body,calls=0
  globalThis.__canonicalApi = request => {calls++;body=request.body;return new Promise((_,no)=>{reject=no})}
  const started=performance.now()
  await change(()=>el.querySelector('[data-choice-letter="C"]').click())
  assert.ok(performance.now()-started<100)
  assert.match(el.textContent,/Resolving/); assert.equal(el.querySelector('[data-choice-letter]'),null)
  assert.equal(body.action,'answer');assert.deepEqual(body.request_owner,owner);assert.equal(body.request_revision,1);assert.equal(body.episode,'episode');assert.equal(body.choice_id,'yes')
  await change(async()=>{reject(new Error('stale owner'));await new Promise(resolve=>setImmediate(resolve))})
  assert.ok(el.querySelector('[data-choice-letter]'),'refusal restores canonical ask, but locked against new keys')
  assert.match(el.textContent,/Outcome unknown/)
  assert.equal(calls,1)
  const next=object(2);next.cards.c.block_episode='new';next.sections.needs_you[0].request_id='ask-new';next.sections.needs_you[0].actions[0].request_id='ask-new';next.asks[0].id='ask-new'
  await change(()=>wire.receive({type:'snapshot',rev:2,objects:[next]}))
  assert.equal(el.querySelector('[data-choice-letter]').disabled,false)
})
canonicalTest('returned bound canonical receipt replaces resolving, same-key recovery is durable and later blocks repaint',async({cache,scope,mount,change})=>{
  panel.resetDecisionForTests(); window.localStorage.clear(); const wire=cache.begin(scope); wire.receive({type:'snapshot',rev:1,objects:[object()]})
  const el=await mount(panel.Panel); const keys=[]
  globalThis.__canonicalApi = async ({body}) => {
    keys.push(body.idempotency_key)
    const resolution={request_id:body.request_id,card:body.card,action:'answer',choice_id:body.choice_id,label:'Approve',by:'you',at:1001,delivery:'pending',episode:body.episode}
    const returned=object(2); returned.cards.c={...returned.cards.c,red:false,resolution,section:'waiting'}
    returned.sections={waiting:[{...row(),options:[],actions:row().actions.filter(a=>a.kind!=='decide'),detail:'Decision recorded; delivery pending',decision:{request_id:'ask',text:'Decision recorded; delivery pending'}}]}
    returned.asks=[]; returned.resolutions=[resolution]; returned.header={...returned.header,status:'waiting',colour:'light_blue',stripe:'waiting',counts:{waiting:1},pips:[{section:'waiting',count:1}]}
    return {ok:true,object:returned,rev:2,resolution}
  }
  await change(async()=>{el.querySelector('[data-choice-letter="C"]').click();await new Promise(resolve=>setImmediate(resolve))})
  assert.equal(el.querySelector('[data-session-state-rev]').dataset.sessionStateRev,'2')
  assert.equal(el.querySelector('[data-choice-letter]'),null)
  assert.match(el.textContent,/delivery pending/)
  await change(()=>panel.checkModelDecision(row()))
  assert.equal(keys.length,2);assert.equal(keys[1],keys[0])
  assert.equal(cache.select(scope,'tip').resolutions.length,1)
})
canonicalTest('historical uncertain intents stay locked and recover read-only under the exact owner',async({cache,scope,mount,change})=>{
  panel.resetDecisionForTests();window.localStorage.clear();cache.begin(scope).receive({type:'snapshot',rev:1,objects:[object()]})
  const key='hermes.sessionPanel.decision.v1:'+JSON.stringify([owner,'ask',1])
  window.localStorage.setItem(key,JSON.stringify({route:{...scope,session:'tip'},owner,requestId:'ask',decision:{expectedRevision:1,idempotencyKey:'old-key'}}))
  const calls=[];window.hermesDesktop.api=async request=>{calls.push(request);return {operation:{requestId:'ask',idempotencyKey:'old-key',owner,dispatchState:'pending'}}}
  const el=await mount(panel.Panel)
  assert.equal(el.querySelector('[data-choice-letter]').disabled,true)
  await change(()=>panel.checkModelDecision(row()))
  assert.equal(calls.length,1);assert.equal(calls[0].method,undefined);assert.equal(calls[0].connectionId,scope.connectionId)
  assert.match(el.textContent,/Earlier decision delivery: pending/)
  assert.ok(window.localStorage.getItem(key),'historical custody is retained')
  panel.resetDecisionForTests();window.localStorage.setItem(key,'malformed')
  await change(()=>panel.checkModelDecision(row()))
  assert.equal(calls.length,1);assert.match(el.textContent,/No new choice submitted/)
})
canonicalTest('canonical shape adapter does not mutate source or borrow a foreign profile',async({cache,scope})=>{
  const source=object();const saved=JSON.stringify(source);cache.begin(scope).receive({type:'snapshot',rev:1,objects:[source]})
  const model=panel.cachedModel({...scope,session:'tip'});panel.renderModel(model,{now:1e12})
  assert.equal(JSON.stringify(source),saved)
  assert.equal(panel.cachedModel({...scope,profile:'foreign',session:'tip'}),null)
})
canonicalTest('group-only red resolving withdraws the group without counting it as a displayed card',async({cache,scope,sdk,mount,change})=>{
  panel.resetDecisionForTests();window.localStorage.clear()
  const group={...row(),key:'blocker:row-a',kind:'blocker',section:'stuck',attention:'triage_overdue',options:[],actions:[],detail:'overdue triage'}
  const child={...row(),key:'child',id:'child',parent:group.key,depth:1,options:[],actions:[],detail:'waiting for parent',nested_detail:'retained child reason'}
  const source=object();source.asks=[];source.cards.c={...source.cards.c,section:'stuck'}
  source.groups=[group];source.sections={waiting:[child,{...child,key:'child-2',id:'child-2'}]}
  source.header={...source.header,status:'stuck',counts:{waiting:2},pips:[{section:'waiting',count:2}]}
  cache.begin(scope).receive({type:'snapshot',rev:1,objects:[source]})
  const before=JSON.stringify(cache.select(scope,'tip')),el=await mount(panel.Panel)
  assert.match(el.querySelector('[data-tree-node="blocker:row-a"] [data-panel-row]').textContent,/overdue triage/)
  let reject;globalThis.__canonicalApi=()=>new Promise((_,no)=>{reject=no})
  let pending
  await change(()=>{pending=sdk.act(scope,{action:'unblock',session_id:'tip',card:'board/t_same',episode:'episode',request_id:'group-operation',idempotency_key:'group-key'}).catch(()=>{})})
  try {
    const model=panel.cachedModel({...scope,session:'tip'})
    assert.equal(model.header.label,'Resolving…')
    assert.equal(model.groups[0].section,'waiting')
    assert.equal(model.groups[0].attention,undefined)
    assert.match(el.querySelector('[data-tree-node="blocker:row-a"] [data-panel-row]').textContent,/Resolving/)
    assert.doesNotMatch(el.textContent,/overdue triage/)
    assert.equal(el.querySelectorAll('[data-panel-row]').length,3,'one uncounted group plus its two children')
    assert.equal(model.header.counts.waiting,2)
    assert.equal(JSON.stringify(cache.select(scope,'tip')),before,'the publication remains untouched')
  } finally {await change(async()=>{reject(new Error('refused'));await pending})}
  assert.match(el.textContent,/overdue triage/,'refusal restores the group attention')
})
canonicalTest('resolving a nested ask cannot retain its old nested or clock-authored red reason',async({cache,scope,mount,change})=>{
  panel.resetDecisionForTests();window.localStorage.clear()
  const source=object();source.sections.running=[{...row(),key:'parent',options:[],actions:[]}]
  Object.assign(source.sections.needs_you[0],{parent:'parent',depth:1,nested_detail:'OLD nested red reason',clock_text:{detail:['OLD clock red reason'],nested_detail:['OLD nested red reason']}})
  cache.begin(scope).receive({type:'snapshot',rev:1,objects:[source]})
  let reject;globalThis.__canonicalApi=()=>new Promise((_,no)=>{reject=no})
  const el=await mount(panel.Panel)
  await change(()=>el.querySelector('[data-choice-letter="C"]').click())
  try {
    assert.match(el.querySelector('[data-panel-row="row-a"]').textContent,/Resolving/)
    assert.doesNotMatch(el.textContent,/OLD .*red reason/)
    assert.equal(el.querySelectorAll('[data-panel-row="row-a"]').length,1)
  } finally {await change(async()=>{reject(new Error('refused'));await new Promise(resolve=>setImmediate(resolve))})}
})
canonicalTest('a group latch never withdraws a different red group or fabricates group counts',async({cache,scope,sdk,mount,change})=>{
  const group=key=>({...row(),key:`blocker:${key}`,kind:'blocker',section:'stuck',attention:'triage_overdue',options:[],actions:[],detail:`overdue ${key}`})
  const child=key=>({...row(),key:`child:${key}`,parent:`blocker:${key}`,depth:1,options:[],actions:[]})
  const source=object();source.asks=[]
  source.cards={a:{...card(),section:'stuck',red:true,view:{key:'a'}},b:{...card(),key:'board/other',section:'stuck',red:true,view:{key:'b'}}}
  source.groups=[group('a'),group('b')];source.sections={waiting:[child('a'),{...child('a'),key:'child:a2'},child('b'),{...child('b'),key:'child:b2'}]}
  source.header={...source.header,status:'stuck',counts:{waiting:4},pips:[{section:'waiting',count:4}]}
  cache.begin(scope).receive({type:'snapshot',rev:1,objects:[source]})
  const el=await mount(panel.Panel);let reject,pending
  globalThis.__canonicalApi=()=>new Promise((_,no)=>{reject=no})
  await change(()=>{pending=sdk.act(scope,{action:'unblock',session_id:'tip',card:'board/t_same',episode:'episode',request_id:'op-a',idempotency_key:'key-a'}).catch(()=>{})})
  try {
    assert.match(el.querySelector('[data-tree-node="blocker:a"] [data-panel-row]').textContent,/Resolving/)
    assert.match(el.querySelector('[data-tree-node="blocker:b"] [data-panel-row]').textContent,/overdue b/)
    assert.equal(el.querySelector('[data-session-status]').style.color,'rgb(248, 81, 73)')
    assert.equal(el.querySelector('[data-model-count="waiting"]').textContent,'4')
  } finally {await change(async()=>{reject(new Error('refused'));await pending})}
})
for (const kind of ['ci','deploy','clock']) for (const estimate of ['normal','over','unknown']) {
  canonicalTest(`canonical ETA ${kind}/${estimate} paints, ticks and keeps exact card opening`,async({cache,scope,mount,change})=>{
    window.localStorage.clear();let now=1000;const opened=[]
    const wait={...row(),options:[],wait_kind:kind,wait_eta:{waited_since:900,...(estimate==='unknown'?{}:{expected_s:estimate==='normal'?200:50})},detail:'backend wait'}
    const source=publication(1,{header:{...publication().header,status:'waiting',colour:kind==='deploy'?'purple':'light_blue',stripe:'waiting',counts:{waiting:1},pips:[{section:'waiting',wait_kind:kind,count:1}]},sections:{waiting:[wait]}})
    cache.begin(scope).receive({type:'snapshot',rev:1,objects:[source]})
    const View=()=>panel.renderModel(panel.cachedModel({...scope,session:'tip'}),{now,onAction:(r,a)=>opened.push([r.key,a.target])})
    const el=await mount(View),pip=el.querySelector('[data-row-pip]'),eta=el.querySelector('[data-wait-eta]')
    assert.equal(pip.style.borderColor,kind==='deploy'?'rgb(163, 113, 247)':'rgb(56, 189, 248)')
    assert.equal(el.querySelector('[data-pip-category]').dataset.pipCategory,kind==='deploy'?'violet':'blue')
    const left=eta.querySelector('[data-eta-left]')
    assert.equal(left.textContent,estimate==='unknown'?'—':estimate==='over'?'+50s':'2m')
    assert.equal(left.style.color,estimate==='over'?'rgb(240, 136, 62)':kind==='deploy'?'rgb(163, 113, 247)':'rgb(56, 189, 248)')
    assert.match(eta.title,estimate==='unknown'?/no estimate/:estimate==='over'?/50s over/:/2m left/)
    const earlier=eta.textContent;now=1060;await mount(View)
    assert.notEqual(el.querySelector('[data-wait-eta]').textContent,earlier)
    await change(()=>el.querySelector('[data-wait-eta][data-open-own-card]').dispatchEvent(new MouseEvent('dblclick',{bubbles:true})))
    assert.deepEqual(opened,[['row-a',{id:'t_same',gateway:'gateway-a',profile:'research',board:'board'}]])
  })
}
canonicalTest('canonical ordinary, agent, card and historical waits retain palettes without fabricated ETA',async({cache,scope,mount})=>{
  const cases=[['plain',{},'rgb(210, 153, 34)','amber'],['agent',{wait_kind:'agent'},'rgb(59, 130, 246)','blue'],['card',{wait_kind:'card'},'rgb(56, 189, 248)','blue'],['historical',{last_wait_kind:'deploy',wait_eta:{waited_since:900,expected_s:200}},'rgb(163, 113, 247)','violet']]
  const rows=cases.map(([key,fields])=>({...row(),key,options:[],actions:[],...fields}))
  const source=publication(1,{header:{...publication().header,counts:{waiting:4},pips:rows.map(r=>({section:'waiting',count:1,wait_kind:r.wait_kind,last_wait_kind:r.last_wait_kind}))},sections:{waiting:rows}})
  cache.begin(scope).receive({type:'snapshot',rev:1,objects:[source]});const el=await mount(panel.Panel)
  for (const [key,,color,category] of cases) {
    assert.equal(el.querySelector(`[data-panel-row="${key}"] [data-row-pip]`).style.borderColor,color)
    assert.equal(el.querySelectorAll('[data-pip-category]')[cases.findIndex(c=>c[0]===key)].dataset.pipCategory,category)
  }
  assert.equal(el.querySelector('[data-wait-eta]'),null,'historical estimates cannot claim current producer ETA')
})
canonicalTest('canonical hierarchy draws cross-section children exactly once with nested reason and stable counts',async({cache,scope,mount})=>{
  const parent={...row(),key:'parent',options:[],actions:[]},child={...row(),key:'child',id:'child',options:[],actions:[],parent:'parent',depth:1,nested_detail:'only child reason'}
  const source=publication(1,{header:{...publication().header,counts:{running:1,waiting:1},pips:[{section:'running',count:1},{section:'waiting',count:1}]},sections:{running:[parent],waiting:[child]}})
  cache.begin(scope).receive({type:'snapshot',rev:1,objects:[source]});const el=await mount(panel.Panel)
  const nodes=[...el.querySelectorAll('[data-tree-node]')];assert.equal(nodes.length,2)
  assert.equal(nodes[1].dataset.treeParent,'parent');assert.equal(nodes[1].dataset.treeDepth,'1')
  assert.ok(nodes[0].contains(nodes[1]));assert.match(nodes[1].textContent,/only child reason/)
  assert.equal(el.querySelector('[data-model-count="waiting"]').textContent,'1')
  assert.equal(el.querySelectorAll('[data-panel-row="child"]').length,1)
})
