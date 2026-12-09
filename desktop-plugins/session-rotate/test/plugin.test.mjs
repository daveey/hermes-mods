// Desktop-half suite for session-rotate (collected by .github/workflows/desktop-plugin-tests.yml via node --test).
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import { test } from 'node:test'

const rawSource = await fs.readFile(new URL('../plugin.js', import.meta.url), 'utf8')

function sig(initial) {
  const subs = new Set()
  return {
    v: initial,
    get() {
      return this.v
    },
    set(next) {
      this.v = next
      subs.forEach(fn => fn(next))
    },
    subscribe(fn) {
      subs.add(fn)
      return () => subs.delete(fn)
    }
  }
}

function renderTree(node) {
  if (node == null || typeof node === 'boolean') return ''
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(renderTree).join('')
  if (typeof node.type === 'function') return renderTree(node.type(node.props || {}))
  const { children, ...attrs } = node.props || {}
  const slot = attrs['data-slot'] ? ` data-slot="${attrs['data-slot']}"` : ''
  return `<${node.type}${slot}>${renderTree(children)}</${node.type}>`
}

async function mountPlugin({ restImpl, requestImpl, apiImpl, coachImpl } = {}) {
  const store = {}
  const calls = []
  const disposers = []
  const regs = {}

  const state = {
    focusedStoredSessionId: sig('S1'),
    focusedSessionId: sig('R1'),
    focusedSessionProfile: sig('default'),
    busyBySession: sig({ R1: false, R2: false })
  }
  const host = {
    state,
    notify: m => calls.push(['notify', m.kind, m.message]),
    openSession: id => calls.push(['openSession', id]),
    request: async (method, params) => {
      calls.push(['request', method, params])
      if (requestImpl) return requestImpl(method, params)
      if (method === 'session.create') return { session_id: 'R_CONT', stored_session_id: 'S_CONT' }
      if (method === 'prompt.submit') return { status: 'streaming' }
      if (method === 'session.archive') return { archived: Boolean(params.archived), session_key: params.session_id }
      return {}
    }
  }

  globalThis.__srTest = {
    host,
    useValue: s => s.get(),
    COMPOSER_AREAS: { top: 'top' },
    PALETTE_AREA: 'palette',
    KEYBINDS_AREA: 'keybinds',
    jsx: (type, props = {}) => ({ type, props }),
    useSyncExternalStore: (_sub, getSnap) => getSnap()
  }
  globalThis.window = {
    localStorage: {
      getItem: k => store[k] ?? null,
      setItem: (k, v) => {
        store[k] = String(v)
      }
    },
    ...(apiImpl
      ? {
          hermesDesktop: {
            api: async opts => {
              calls.push(['api', opts.method || 'GET', opts.path, opts.body || null])
              return apiImpl(opts)
            }
          }
        }
      : {}),
    ...(coachImpl ? { __coach: coachImpl } : {})
  }

  const rewritten = rawSource
    .replace(
      "import { COMPOSER_AREAS, host, KEYBINDS_AREA, PALETTE_AREA, useValue } from '@hermes/plugin-sdk'",
      'const { COMPOSER_AREAS, host, KEYBINDS_AREA, PALETTE_AREA, useValue } = globalThis.__srTest'
    )
    .replace(
      "import { jsx, jsxs } from 'react/jsx-runtime'",
      'const { jsx } = globalThis.__srTest; const jsxs = jsx'
    )
    .replace(
      "import { useSyncExternalStore } from 'react'",
      'const { useSyncExternalStore } = globalThis.__srTest'
    )

  const mod = await import('data:text/javascript;base64,' + Buffer.from(rewritten + `\n//${Math.random()}`).toString('base64'))
  const ctx = {
    register: r => {
      regs[r.id] = r
    },
    onDispose: fn => disposers.push(fn),
    rest: async (path, opts = {}) => {
      calls.push(['rest', path, opts.body || null])
      return restImpl(path, opts)
    }
  }
  mod.default.register(ctx)
  return {
    host,
    calls,
    regs,
    html: () => renderTree(regs.banner.render()),
    sr: globalThis.window.__sessionRotate,
    dispose: () => disposers.forEach(fn => fn())
  }
}

const sleep = ms => new Promise(r => setTimeout(r, ms))

test('threshold banner, 1-click Rotate + archive, Keep parent, and unattended opt-in', async () => {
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
  const coachEvents = []
  const env = await mountPlugin({
    coachImpl: {
      claim: () => true,
      report: (sid, id, ev) => coachEvents.push([sid, id, ev])
    },
    restImpl: async (path, opts) => {
      if (path === '/ping') return { ok: true, api: 1 }
      if (path.startsWith('/v1/status')) return statusReply
      if (path === '/v1/handoff') return handoffReply
      if (path === '/v1/rotated') return { ok: true, ref: `@session:default/${opts.body.child_session_id}` }
      throw new Error(`unexpected path: ${path}`)
    }
  })

  await sleep(20)
  await env.sr.checkSession('S1', 'default')
  assert.equal(env.html(), '')

  // Crosses 75%: shows banner with percentage, handoff ready, and open card count
  statusReply = {
    ...statusReply,
    prompt_tokens: 148000,
    ratio: 0.822,
    handoff_ready: true,
    open_cards: [{ task_id: 't_01a1ce6d3d682365', board: 'default' }],
    should_suggest: true
  }
  await env.sr.checkSession('S1', 'default')
  const h = env.html()
  assert.match(h, /82% of compaction/)
  assert.match(h, /handoff ready/)
  assert.match(h, /1 open card/)

  // 1-click Rotate: creates continuation, submits brief, archives parent, focuses child, reports coach accepted
  const ok = await env.sr.rotateSession({ archiveParent: true })
  assert.equal(ok, true)
  assert.ok(env.calls.some(c => c[0] === 'request' && c[1] === 'session.create' && c[2].title === 'Auth refactor (Cont.)'))
  assert.ok(env.calls.some(c => c[0] === 'request' && c[1] === 'session.archive' && c[2].session_id === 'S1'))
  assert.ok(env.calls.some(c => c[0] === 'openSession' && c[1] === 'S_CONT'))
  assert.deepEqual(coachEvents, [
    ['S1', 'session-rotate', 'shown'],
    ['S1', 'session-rotate', 'accepted']
  ])

  // Second session S2 in unattended mode still reports accepted (no cross-session busReported leak!)
  env.host.state.focusedStoredSessionId.set('S2')
  env.host.state.focusedSessionId.set('R2')
  env.regs['unattended-toggle'].data.run()
  statusReply = {
    ...statusReply,
    session_id: 'S2',
    prompt_tokens: 162000,
    ratio: 0.9,
    should_suggest: true,
    should_unattended: true
  }
  await env.sr.checkSession('S2', 'default', { fromFocus: false })
  assert.deepEqual(coachEvents[2], ['S2', 'session-rotate', 'accepted'])

  env.dispose()
  assert.equal(globalThis.window.__sessionRotate, undefined)
})

test('aborts rotation cleanly if parent starts a new turn while /v1/handoff is in flight and never steals focus', async () => {
  const env = await mountPlugin({
    restImpl: async path => {
      if (path === '/ping') return { ok: true, api: 1 }
      if (path === '/v1/handoff') {
        // Parent starts streaming a new turn while /v1/handoff is synthesizing
        env.host.state.busyBySession.set({ R1: true, R2: false })
        return {
          ok: true,
          session_id: 'S1',
          profile: 'default',
          title: 'Auth',
          next_title: 'Auth (Cont.)',
          message: 'brief'
        }
      }
      return { ok: true }
    }
  })
  await sleep(20)
  const ok = await env.sr.rotateSession({ archiveParent: true })
  assert.equal(ok, false)
  assert.ok(!env.calls.some(c => c[0] === 'request' && c[1] === 'session.create'))
  assert.ok(!env.calls.some(c => c[0] === 'request' && c[1] === 'session.archive'))
  assert.match(env.html(), /started a new turn during handoff/)
  env.dispose()
})

test('falls back to fenced HTTP PATCH /api/sessions/{id} when session.archive RPC fails', async () => {
  const env = await mountPlugin({
    restImpl: async path => {
      if (path === '/ping') return { ok: true, api: 1 }
      if (path === '/v1/handoff') {
        return {
          ok: true,
          session_id: 'S1',
          profile: 'default',
          title: 'repopt: Hermes',
          next_title: 'repopt: Hermes (Cont.)',
          message: 'brief'
        }
      }
      return { ok: true }
    },
    requestImpl: async (method, params) => {
      if (method === 'session.create') return { session_id: 'R_CONT', stored_session_id: 'S_CONT' }
      if (method === 'prompt.submit') return { status: 'streaming' }
      if (method === 'session.archive') throw new Error('unknown_method')
      return {}
    },
    apiImpl: async opts => {
      if (opts.path.includes('/mutation-snapshot')) return { session_id: 'S1', exists: true, runtime_revision: 5, runtime_generation: 5 }
      if (opts.method === 'PATCH' && opts.path === '/api/sessions/S1') return { ok: true, archived: true }
      return {}
    }
  })
  await sleep(20)
  const ok = await env.sr.rotateSession({ archiveParent: true })
  assert.equal(ok, true)
  assert.ok(env.calls.some(c => c[0] === 'api' && c[1] === 'GET' && c[2] === '/api/sessions/S1/mutation-snapshot?profile=default'))
  assert.ok(
    env.calls.some(
      c =>
        c[0] === 'api' &&
        c[1] === 'PATCH' &&
        c[2] === '/api/sessions/S1' &&
        c[3]?.archived === true &&
        c[3]?.expected_revision === 5 &&
        c[3]?.expected_generation === 5
    )
  )
  assert.ok(env.calls.some(c => c[0] === 'notify' && c[1] === 'success' && /parent archived/.test(c[2])))
  env.dispose()
})
