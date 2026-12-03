// Session-rotate desktop flow: threshold banner, 1-click Rotate + archive, Keep parent, dismiss, unattended opt-in.
import { renderTree } from 'react/jsx-runtime'

const store = {}
globalThis.window = {
  localStorage: {
    getItem: k => store[k] ?? null,
    setItem: (k, v) => {
      store[k] = String(v)
    }
  }
}

const { host, calls } = await import('./sdk-mock.mjs')
const plugin = (await import('./plugin.mjs')).default
const sleep = ms => new Promise(r => setTimeout(r, ms))
let fails = 0
const ok = (cond, msg) => {
  console.log(`${cond ? 'ok' : 'FAIL'} - ${msg}`)
  if (!cond) fails++
}

let statusReply = {
  ok: true,
  api: 1,
  session_id: 'S1',
  profile: 'default',
  title: 'Auth refactor',
  next_title: 'Auth refactor (Cont.)',
  cwd: '/workspace/app',
  prompt_tokens: 90000,
  threshold_tokens: 180000,
  ratio: 0.5,
  handoff_ready: false,
  open_cards: [],
  rotated_to: null,
  should_suggest: false,
  should_unattended: false
}
const handoffReply = {
  ok: true,
  session_id: 'S1',
  profile: 'default',
  title: 'Auth refactor',
  next_title: 'Auth refactor (Cont.)',
  cwd: '/workspace/app',
  brief: '## Active Goal\nShip auth',
  message: 'Continue work\n\n---\nRotated from parent session @session:default/S1 ("Auth refactor").',
  open_cards: [{ task_id: 't_01a1ce6d3d682365', board: 'default' }],
  cached: true
}

const restCalls = []
const regs = {}
plugin.register({
  register: r => (regs[r.id] = r),
  onDispose() {},
  rest: async (path, opts = {}) => {
    restCalls.push([path, opts.body || null])
    if (path === '/ping') return { ok: true, api: 1 }
    if (path.startsWith('/v1/status')) return statusReply
    if (path === '/v1/handoff') return handoffReply
    if (path === '/v1/rotated') return { ok: true, ref: `@session:default/${opts.body.child_session_id}` }
    throw new Error('unexpected ' + path)
  }
})

const html = () => renderTree(regs.banner.render())
const SR = window.__sessionRotate
const B = host.state.busyBySession
const finishTurn = async () => {
  B.set({ ...B.get(), R1: true })
  B.set({ ...B.get(), R1: false })
  await sleep(1350)
}
await sleep(30)

// 1. Below 75% threshold: no banner
await finishTurn()
ok(html() === '', 'no banner below 75% threshold')

// 2. At 82% threshold with pre-staged handoff: banner renders with percentage, handoff ready, and open card count
statusReply = {
  ...statusReply,
  prompt_tokens: 148000,
  ratio: 0.822,
  handoff_ready: true,
  open_cards: [{ task_id: 't_01a1ce6d3d682365', board: 'default' }],
  should_suggest: true
}
await finishTurn()
let h = html()
ok(h.includes('82% of compaction') && h.includes('handoff ready') && h.includes('1 open card'), 'banner shows context stats + handoff ready + card count')

// 3. Click Rotate: creates <Title> (Cont.), submits brief, records /v1/rotated, archives parent, opens child
const rotated = await SR.rotateSession({ archiveParent: true })
await sleep(20)
ok(rotated === true, 'rotateSession succeeded')
ok(
  calls.some(c => c[0] === 'request' && c[1] === 'session.create' && c[2].title === 'Auth refactor (Cont.)' && c[2].cwd === '/workspace/app'),
  'session.create preserved title + cwd'
)
ok(
  calls.some(c => c[0] === 'request' && c[1] === 'prompt.submit' && c[2].session_id === 'R_CONT' && c[2].text.includes('@session:default/S1')),
  'prompt.submit sent active continuation brief + @session pointer'
)
ok(
  calls.some(c => c[0] === 'request' && c[1] === 'session.archive' && c[2].session_id === 'S1' && c[2].archived === true),
  'parent session archived'
)
ok(calls.some(c => c[0] === 'openSession' && c[1] === 'S_CONT'), 'focused new continuation session')
ok(restCalls.some(r => r[0] === '/v1/rotated' && r[1].child_session_id === 'S_CONT'), 'recorded /v1/rotated ledger')

// 4. Keep parent mode on S2: does NOT call session.archive for S2
calls.length = 0
host.state.focusedStoredSessionId.set('S2')
host.state.focusedSessionId.set('R2')
SR.setBanner(null)
await SR.rotateSession({ archiveParent: false })
ok(!calls.some(c => c[0] === 'request' && c[1] === 'session.archive'), 'Keep parent skips session.archive')

// 5. Unattended auto-rotate opt-in at >=88%
calls.length = 0
host.state.focusedStoredSessionId.set('S3')
host.state.focusedSessionId.set('R1')
SR.setBanner(null)
regs['unattended-toggle'].data.run()
statusReply = {
  ...statusReply,
  session_id: 'S3',
  prompt_tokens: 162000,
  ratio: 0.9,
  should_suggest: true,
  should_unattended: true
}
await finishTurn()
ok(calls.some(c => c[0] === 'request' && c[1] === 'session.create'), 'unattended auto-rotate launches continuation at >=88%')

console.log(fails ? `# fail ${fails}` : '# pass')
process.exit(fails ? 1 : 0)
