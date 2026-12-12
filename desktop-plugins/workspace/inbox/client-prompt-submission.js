import { host } from '@hermes/plugin-sdk'
import { routeFor, routedGateway, uuid } from './client-feeds.js'
import { str } from './client-shared.js'

const GATEWAY_RETRY_BUDGET_MS = 35_000

const GATEWAY_RETRY_DELAYS_MS = [500, 1000, 1500, 2000, 2500]

export function isTransientGatewayError(err) {
  if (!err) return false
  const status = Number(err?.status ?? err?.statusCode ?? err?.response?.status)
  if (status === 502 || status === 503 || status === 504) return true
  const msg = str(err?.message ?? err).toLowerCase()
  if (!msg) return false
  return (
    msg.includes('gateway connection closed') ||
    msg.includes('gateway not connected') ||
    msg.includes('connection closed before protocol readiness') ||
    msg.includes('connection closed') ||
    msg.includes('socket closed') ||
    msg.includes('websocket closed') ||
    msg.includes('econnrefused') ||
    msg.includes('econnreset') ||
    msg.includes('etimedout') ||
    msg.includes('fetch failed') ||
    msg.includes('failed to fetch') ||
    msg.includes('networkerror') ||
    msg.includes('network error') ||
    /\bhttp\s*50[234]\b/.test(msg)
  )
}

function createSubmissionId() {
  try {
    if (typeof globalThis.crypto?.randomUUID === 'function') {
      return globalThis.crypto.randomUUID()
    }
  } catch {}
  return `sub-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

export function createPromptSubmission({ ctx }) {
  const retainHolders = new Map()

  const holdRetainUntilSettled = (route, sessionId, rpcProfile, release) => {
    if (typeof release !== 'function') return
    const key = `${route.connectionId}:${rpcProfile}:${sessionId}:${Date.now()}:${uuid()}`
    let released = false
    let attempts = 0
    const finish = () => {
      if (released) return
      released = true
      const entry = retainHolders.get(key)
      if (entry) {
        clearTimeout(entry.timer)
        retainHolders.delete(key)
      }
      try { release() } catch {}
    }
    const pollMs = Number(ctx.retainPollMs) > 0 ? Number(ctx.retainPollMs) : 2_000
    const maxAttempts = Number(ctx.retainMaxPolls) > 0 ? Number(ctx.retainMaxPolls) : 45
    const check = async () => {
      if (released) return
      attempts++
      let st = null
      try {
        st = await host.requestProfile(route, 'session.resume', { session_id: sessionId, profile: rpcProfile, lazy: true, omit_messages: true }, 10_000)
      } catch {}
      if ((st && !st.running) || attempts >= maxAttempts) {
        finish()
        return
      }
      const nextTimer = setTimeout(() => { void check() }, pollMs)
      nextTimer.unref?.()
      retainHolders.set(key, { timer: nextTimer, release: finish })
    }
    const timer = setTimeout(() => { void check() }, pollMs)
    timer.unref?.()
    retainHolders.set(key, { timer, release: finish })
  }

  const retryBudgetMs =
    Number.isFinite(Number(ctx?.gatewayRetryBudgetMs)) && Number(ctx.gatewayRetryBudgetMs) >= 0
      ? Number(ctx.gatewayRetryBudgetMs)
      : GATEWAY_RETRY_BUDGET_MS

  const retryDelaysMs =
    Array.isArray(ctx?.gatewayRetryDelaysMs) && ctx.gatewayRetryDelaysMs.length > 0
      ? ctx.gatewayRetryDelaysMs
      : GATEWAY_RETRY_DELAYS_MS

  const waitForGatewayReconnect = (delayMs, { isCancelled = null, usePrimaryState = true } = {}) => {
    if (isCancelled?.()) return Promise.resolve(false)
    const ms = Math.max(0, Number(delayMs) || 0)
    return new Promise(resolve => {
      let settled = false
      let timer = null
      let unsub = null
      const finish = ok => {
        if (settled) return
        settled = true
        if (timer) clearTimeout(timer)
        if (typeof unsub === 'function') {
          try { unsub() } catch {}
        }
        resolve(ok)
      }
      if (
        usePrimaryState &&
        host.state?.gateway?.get?.() !== 'open' &&
        typeof host.state?.gateway?.listen === 'function'
      ) {
        try {
          unsub = host.state.gateway.listen(state => {
            if (state === 'open') finish(!isCancelled?.())
          })
        } catch {}
      }
      timer = setTimeout(() => finish(!isCancelled?.()), ms)
      timer?.unref?.()
    })
  }

  const withGatewayRetry = async (fn, { isCancelled = null, usePrimaryState = true, onRetry = null } = {}) => {
    const deadline = Date.now() + retryBudgetMs
    let attempt = 0
    while (true) {
      if (isCancelled?.()) return { cancelled: true, value: undefined }
      try {
        const value = await fn(attempt)
        return { cancelled: false, value }
      } catch (err) {
        if (isCancelled?.()) return { cancelled: true, value: undefined }
        const remaining = deadline - Date.now()
        if (!isTransientGatewayError(err) || remaining <= 0) throw err
        const baseDelay = retryDelaysMs[Math.min(attempt, retryDelaysMs.length - 1)]
        const waitMs = Math.max(0, Math.min(baseDelay, remaining))
        attempt += 1
        onRetry?.(err, attempt)
        await waitForGatewayReconnect(waitMs, { isCancelled, usePrimaryState })
      }
    }
  }

  const submitSessionPrompt = async ({
    target,
    sessionId,
    promptText,
    changeErrorMessage = 'Active gateway or profile changed before prompt submission',
    isCancelled = null,
    onRetry = null,
    onRuntimeId = null,
    onBeforeSubmit = null,
    onSubmitted = null
  }) => {
    const routed = routedGateway()
    const route = routeFor(target, routed, host.state.gateways?.get?.() ?? [])
    const profile = target?.profile || 'default'
    const primaryProfile = host.state.profile?.get?.() || 'default'
    const matchesPrimary = !route || (route.connectionId === routed && profile === primaryProfile)
    const submissionId = createSubmissionId()

    const runResumeAndSubmit = async (rpc, rpcProfile, check = null) => {
      check?.()
      const attached = await rpc('session.resume', { session_id: sessionId, profile: rpcProfile, lazy: true, omit_messages: true }, 30000)
      if (isCancelled?.()) return null
      check?.()
      const runtimeSid = str(attached?.session_id || sessionId).trim() || sessionId
      onRuntimeId?.(runtimeSid)
      if (isCancelled?.()) return null
      onBeforeSubmit?.(runtimeSid)
      await rpc('prompt.submit', { session_id: runtimeSid, text: promptText, profile: rpcProfile, submission_id: submissionId }, 30000)
      onSubmitted?.(runtimeSid)
      return runtimeSid
    }

    if (matchesPrimary && typeof host.request === 'function') {
      const checkPrimary = () => {
        if (routedGateway() !== routed || (host.state.profile?.get?.() || 'default') !== primaryProfile) {
          throw new Error(changeErrorMessage)
        }
      }
      const res = await withGatewayRetry(
        () => runResumeAndSubmit((m, p, t) => host.request(m, p, t), profile, checkPrimary),
        { isCancelled, usePrimaryState: true, onRetry }
      )
      return { handled: true, cancelled: res.cancelled, runtimeSid: res.cancelled ? null : res.value }
    }
    if (route && typeof host.requestProfile === 'function') {
      const rpcProfile = route.targetProfile || route.profile || profile
      const res = await withGatewayRetry(async () => {
        const release = typeof host.retainProfile === 'function' ? await host.retainProfile(route) : null
        let submitted = false
        try {
          if (isCancelled?.()) return null
          const runtimeSid = await runResumeAndSubmit((m, p, t) => host.requestProfile(route, m, p, t), rpcProfile)
          if (!runtimeSid) return null
          submitted = true
          holdRetainUntilSettled(route, sessionId, rpcProfile, release)
          return runtimeSid
        } finally {
          if (!submitted && typeof release === 'function') release()
        }
      }, { isCancelled, usePrimaryState: false, onRetry })
      return { handled: true, cancelled: res.cancelled, runtimeSid: res.cancelled ? null : res.value }
    }
    return { handled: false, cancelled: Boolean(isCancelled?.()), runtimeSid: null }
  }

  const releaseRetainedSessions = () => {
    for (const { timer, release } of [...retainHolders.values()]) {
      clearTimeout(timer)
      try { release() } catch {}
    }
    retainHolders.clear()
  }

  return { releaseRetainedSessions, submitSessionPrompt, withGatewayRetry }
}
