import { canonicalTest, assert, publication, card } from '../../session-tasks/test/canonical-support.mjs'
const panel = await import('../plugin.js')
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
