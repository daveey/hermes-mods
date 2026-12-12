// Split from session-panel/view.js: decisions
import { applyDecisionRefresh, cachedModel, feedLog, modelChanged, panelRoute, routeKey, unsupportedFeed } from './aurora-projection.js'
import { host } from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'
import { MODEL_SECTIONS, askRows, connectionForHubGateway, getOsApi, log, modelApi, provisionalDecisions, sectionsPips, str } from './base.js'

const MODEL_INTENT_PREFIX = 'hermes.sessionPanel.decision.v1:'
const modelDecisions = new Map()
export function decisionPresentation(model, route) {
  if (!model) return model
  const moving = askRows(model).filter(row => [...provisionalDecisions.values()].some(p =>
    routeKey(p.sourceRoute) === routeKey(route) && p.key === modelDecisionKey(row)))
  if (!moving.length) return model
  const fromStuck = moving.filter(row => row.kind === 'overdue').length
  const sections = { ...model.sections,
    needs_you: model.sections.needs_you.filter(row => !moving.includes(row)),
    stuck: model.sections.stuck.filter(row => !moving.includes(row)),
    waiting: [...model.sections.waiting, ...moving.map(row => ({ ...row, detail: '', options: [],
      ...(row.kind === 'overdue' ? { kind: 'card', attention: undefined } : {}),
      actions: row.actions.filter(a => a.kind !== 'decide'),
      decision: { request_id: row.request_id, text: modelDecisionStatus(row)?.text || 'Decision recorded; updating status…' } }))] }
  const counts = { ...model.header.counts, needs_you: model.header.counts.needs_you - (moving.length - fromStuck),
    stuck: model.header.counts.stuck - fromStuck,
    waiting: model.header.counts.waiting + moving.length }
  const pips = sectionsPips(sections, counts, model.header.pips)
  return { ...model, sections, header: { ...model.header, counts, pips,
    ...(counts.needs_you === 0 ? { label: 'Decision recorded' } : {}) } }
}
export const isAuroraAction = a => !!a && a.kind === 'decide' && (a.target === 'aurora' || !!(a.ask_id || a.card_id || a.request_id))
const modelDecisionKey = row => {
  const a = (row.actions || []).find(x => x.kind === 'decide')
  return JSON.stringify([
    'aurora',
    a?.session_id || a?.owner?.storedSessionId || row.session_id || '',
    a?.ask_id || row.ask_id || (row.request_id && !String(row.request_id).startsWith('card:') ? row.request_id : '') || '',
    a?.card_id || row.card_id || (row.source === 'card' ? row.id : '') || '',
    row.request_revision ?? a?.revision ?? 1,
  ])
}
export function modelDecisionStatus(row) {
  const key = modelDecisionKey(row)
  if (modelDecisions.has(key)) return modelDecisions.get(key)
  try {
    const intent = JSON.parse(window.localStorage.getItem(MODEL_INTENT_PREFIX + key) || 'null')
    if (intent?.notStarted) return { locked: true, retry: true, text: 'Decision was not started. Retry the same decision.' }
    if (intent) return { locked: true, auroraRetry: intent.target === 'aurora', text: 'Decision outcome unknown — check status before choosing again.' }
  } catch {}
  return null
}
async function chooseAuroraOption(row, option, action, sourceRoute, { call, clicked }) {
  const rawAskId = action.ask_id ?? row.ask_id ?? (row.request_id && !String(row.request_id).startsWith('card:') ? row.request_id : null)
  const cardId = action.card_id ?? row.card_id ?? (row.source === 'card' ? row.id : null)
  const session = action.session_id || row.session_id || action.owner?.storedSessionId || sourceRoute?.session
  if ((!rawAskId && !cardId) || !session || !option?.choice_id) throw Error('No canonical decision binding')
  if ((action.request_id && row.request_id && action.request_id !== row.request_id) ||
      (Number.isSafeInteger(action.revision) && Number.isSafeInteger(row.request_revision) && action.revision !== row.request_revision)) {
    throw Error('No canonical decision binding')
  }
  const key = modelDecisionKey(row)
  if (modelDecisionStatus(row)?.locked) return
  if (action.admission !== undefined) {
    try {
      const a = action.admission
      if (!a || !Array.isArray(a.choices) || typeof a.scope_complete !== 'boolean' || typeof a.resolved !== 'boolean') throw Error('Invalid decision binding. Refresh the panel before choosing.')
      const choice = a.choices.find(c => c.id === option.choice_id)
      if (a.state !== 'open' || a.resolved || !choice || !['approve', 'answer', 'revise', 'decline'].includes(choice.effect)) throw Error('Request changed. Refresh the panel before choosing.')
      if (['approve', 'answer'].includes(choice.effect) && !a.scope_complete) throw Error('The complete scope is not available. No decision posted.')
    } catch (e) {
      decisionFailed(key, e, true)
      return
    }
  }
  const choices = Array.isArray(action.choices) ? action.choices : (Array.isArray(action.admission?.choices) ? action.admission.choices : [])
  const choiceMeta = choices.find(c => c?.id === option.choice_id)
  const choiceAction = option.choice_action || option.action || choiceMeta?.choice_action || choiceMeta?.action || undefined
  const answerText = option.answer_text ?? choiceMeta?.label ?? option.name ?? option.label ?? undefined
  const idempotencyKey = globalThis.crypto?.randomUUID ? globalThis.crypto.randomUUID() : `aurora-${Date.now()}-${Math.random().toString(36).slice(2)}`
  const route = {
    connectionId: sourceRoute?.connectionId,
    profile: action.owner?.profile || sourceRoute?.profile || 'default',
    session,
  }
  const body = {
    session,
    ...(rawAskId ? { askId: rawAskId } : {}),
    ...(cardId ? { cardId } : {}),
    choiceId: option.choice_id,
    ...(choiceAction ? { choiceAction, choice_action: choiceAction } : {}),
    ...(answerText != null ? { answerText: String(answerText) } : {}),
    idempotencyKey,
  }
  const intent = { target: 'aurora', key, route, sourceRoute: sourceRoute || route, session, askId: rawAskId || null, cardId: cardId || null, body, decision: body }
  try {
    // Retain BEFORE POST. A timeout or reload must not permit a second choice or new key.
    window.localStorage.setItem(MODEL_INTENT_PREFIX + key, JSON.stringify(intent))
    modelDecisions.set(key, { locked: true, text: 'Submitting decision…' }); modelChanged()
    const posted = performance.now()
    const data = await call('/api/plugins/session-panel/decide', { ...route, method: 'POST', body })
    feedLog(`aurora decision response state=${data?.state || 'unknown'} post_ms=${(performance.now() - posted).toFixed(1)} elapsed_ms=${(performance.now() - clicked).toFixed(1)}`)
    if (!data?.ok) throw Error(data?.detail || data?.error || 'Decision delivery failed')
    const operationId = data.idempotency_key || idempotencyKey
    modelDecisions.set(key, { locked: true, text: 'Decision delivered.' })
    provisionalDecisions.set(operationId, { ...intent, operationId })
    modelChanged()
    void refreshDecisionPanel(intent, call, { operationId })
  } catch (e) {
    decisionFailed(key, e, true)
  }
}
const auroraRetriesInFlight = new Set()
export async function replyToAuroraAsk(row, text, sourceRoute, { call = modelApi } = {}) {
  const trimmed = str(text).trim()
  if (!trimmed) return
  const action = (row.actions || []).find(isAuroraAction)
  if (!action) return
  const rawAskId = action.ask_id ?? row.ask_id ?? (row.request_id && !String(row.request_id).startsWith('card:') ? row.request_id : null)
  const cardId = action.card_id ?? row.card_id ?? (row.source === 'card' ? row.id : null)
  const session = action.session_id || row.session_id || action.owner?.storedSessionId || sourceRoute?.session
  const key = modelDecisionKey(row)
  if ((!rawAskId && !cardId) || !session) {
    modelDecisions.set(key, { locked: false, text: 'Reply unavailable: missing decision binding.' }); modelChanged()
    return
  }
  if (modelDecisionStatus(row)?.locked) return
  const idempotencyKey = globalThis.crypto?.randomUUID ? globalThis.crypto.randomUUID() : `aurora-reply-${Date.now()}-${Math.random().toString(36).slice(2)}`
  const route = {
    connectionId: sourceRoute?.connectionId,
    profile: action.owner?.profile || sourceRoute?.profile || 'default',
    session,
  }
  const body = {
    session,
    ...(rawAskId ? { askId: rawAskId } : {}),
    ...(cardId ? { cardId } : {}),
    choiceAction: 'release',
    answerText: trimmed,
    idempotencyKey,
  }
  const intent = { target: 'aurora', key, route, sourceRoute: sourceRoute || route, session, askId: rawAskId || null, cardId: cardId || null, body, decision: body }
  try {
    window.localStorage.setItem(MODEL_INTENT_PREFIX + key, JSON.stringify(intent))
    modelDecisions.set(key, { locked: true, text: 'Sending reply…' }); modelChanged()
    const data = await call('/api/plugins/session-panel/decide', { ...route, method: 'POST', body })
    if (!data?.ok) throw Error(data?.detail || data?.error || 'Reply delivery failed')
    const operationId = data.idempotency_key || idempotencyKey
    modelDecisions.set(key, { locked: true, text: 'Reply delivered.' })
    provisionalDecisions.set(operationId, { ...intent, operationId })
    modelChanged()
    void refreshDecisionPanel(intent, call, { operationId })
  } catch (e) {
    decisionFailed(key, e, true)
  }
}
export async function retryAuroraDecision(row, { call = modelApi } = {}) {
  const key = modelDecisionKey(row)
  if (auroraRetriesInFlight.has(key)) return
  let intent = null
  try { intent = JSON.parse(window.localStorage.getItem(MODEL_INTENT_PREFIX + key) || 'null') } catch { return }
  if (!intent || intent.target !== 'aurora' || !intent.body) return
  const route = intent.route || intent.sourceRoute
  auroraRetriesInFlight.add(key)
  try {
    modelDecisions.set(key, { locked: true, text: 'Retrying decision…' }); modelChanged()
    const data = await call('/api/plugins/session-panel/decide', { ...route, method: 'POST', body: intent.body })
    if (!data?.ok) throw Error(data?.detail || data?.error || 'Decision delivery failed')
    const operationId = data.idempotency_key || intent.body?.idempotencyKey
    modelDecisions.set(key, { locked: true, text: 'Decision delivered.' })
    provisionalDecisions.set(operationId, { ...intent, key, operationId })
    modelChanged()
    void refreshDecisionPanel(intent, call, { operationId })
  } catch (e) {
    decisionFailed(key, e, true)
  } finally {
    auroraRetriesInFlight.delete(key)
  }
}
export async function chooseModelOption(row, option, sourceRoute, { call = modelApi } = {}) {
  const clicked = performance.now()
  const action = (row.actions || []).find(isAuroraAction)
  if (!action) throw Error('No canonical decision binding')
  return await chooseAuroraOption(row, option, action, sourceRoute, { call, clicked })
}
function decisionFailed(key, e, admission = false, operationId = null) {
  for (const [id, p] of provisionalDecisions) if (p.key === key && (operationId == null || id === operationId)) provisionalDecisions.delete(id)
  const retained = JSON.parse(window.localStorage.getItem(MODEL_INTENT_PREFIX + key) || 'null')
  const message = String(e?.message || e).replace(/^Error invoking remote method '[^']*':\s*/, '').replace(/^Error:\s*/, '')
  // Aurora CP executes POST /v1/state/actions inside a single transaction, so a
  // definitive 400/403/422 admission rejection rolls back without committing.
  // Unlock the buttons instead of stranding the user in "Outcome unknown".
  const definitiveReject = admission && retained?.target === 'aurora' && /^(?:400|403|422)\b/.test(message)
  if (definitiveReject) {
    window.localStorage.removeItem(MODEL_INTENT_PREFIX + key)
    modelDecisions.set(key, { locked: false, retry: false, text: `Decision rejected: ${message}` })
    modelChanged()
    return
  }
  // This exact server refusal occurs BEFORE the work is admitted. Generic 503,
  // transport failures and timeouts remain uncertain and can never repost.
  const notStarted = admission && !!retained && /^503\b[^\n]*Decision not started: capacity busy/.test(message)
  // Aurora /v1/state/actions is idempotent on idempotencyKey, so retained Aurora
  // intents always keep a safe same-key retry button alongside Check status.
  const auroraRetry = retained?.target === 'aurora' && !notStarted
  if (retained && notStarted) window.localStorage.setItem(MODEL_INTENT_PREFIX + key, JSON.stringify({ ...retained, notStarted: true }))
  modelDecisions.set(key, {
    locked: !!retained,
    retry: notStarted,
    auroraRetry,
    text: notStarted ? 'Decision was not started. Retry the same decision.' : retained ? `Outcome unknown: ${e.message}. Check status; do not choose again.` : e.message,
  })
  modelChanged()
}
export function reconcileInboxAfterWrite() {
  const projection = window.__sessionPanel?.projection
  const inbox = projection?.get?.('inbox') || window.__inbox?.store
  void Promise.resolve(projection?.invalidate?.('inbox')).then(done => {
    if (done === false || !projection) return inbox?.refreshCommitted?.()
  }).catch(() => {})
}
async function refreshDecisionPanel(intent, call, timing = null) {
  const route = intent.sourceRoute || intent.route
  const started = performance.now()
  // A background response belongs to one frozen intent, not every same-ID ask
  // in this panel. Another owner/revision may have been answered in the meantime.
  const ownReceipt = (id, p) => id === timing?.operationId &&
    routeKey(p.sourceRoute) === routeKey(route) &&
    p.key === intent.key
  // Mutation has already been acknowledged; global reconciliation must not
  // depend on availability or revision admission of the scoped model read.
  reconcileInboxAfterWrite()
  try {
    const data = await call('/api/plugins/session-panel/decision-refresh', { ...route, method: 'POST', body: { session: route.session } })
    // A late refresh must not clear the receipt for a newer canonical revision.
    if (!applyDecisionRefresh(route, data)) throw Error('Panel refresh superseded; check status')
    for (const [id, p] of provisionalDecisions) if (ownReceipt(id, p)) provisionalDecisions.delete(id)
    modelChanged()
    feedLog(`decision model-applied refresh_ms=${(performance.now()-started).toFixed(1)} rev=${data.rev}`)
  } catch (e) {
    log('decision recorded; panel refresh deferred', e?.message || e)
    for (const [id, p] of provisionalDecisions) if (ownReceipt(id, p)) decisionFailed(p.key, e, false, id)
  }
}
export async function checkModelDecision(row, { call = modelApi } = {}) {
  const key = modelDecisionKey(row)
  const intent = JSON.parse(window.localStorage.getItem(MODEL_INTENT_PREFIX + key) || 'null')
  if (!intent) return
  let retryPost = false
  try {
    if (intent.target !== 'aurora' || (!intent.askId && !intent.cardId && !intent.body)) {
      throw Error('No canonical decision binding')
    }
    const route = intent.route || intent.sourceRoute
    if (intent.notStarted) {
      delete intent.notStarted
      window.localStorage.setItem(MODEL_INTENT_PREFIX + key, JSON.stringify(intent))
      modelDecisions.set(key, { locked: true, text: 'Submitting decision…' }); modelChanged()
      retryPost = true
      const data = await call('/api/plugins/session-panel/decide', { ...route, method: 'POST', body: intent.body })
      if (!data?.ok) throw Error(data?.detail || data?.error || 'Decision delivery failed')
      const operationId = data.idempotency_key || intent.body?.idempotencyKey
      modelDecisions.set(key, { locked: true, text: 'Decision delivered.' })
      provisionalDecisions.set(operationId, { ...intent, key, operationId })
      modelChanged()
      await refreshDecisionPanel(intent, call, { operationId })
      return
    }
    const session = intent.session || route?.session
    const statusData = await call(`/api/plugins/session-panel/asks?session=${encodeURIComponent(session)}`, route)
    if (!statusData?.ok || !Array.isArray(statusData.asks)) {
      throw Error(statusData?.detail || statusData?.error || 'Aurora asks status check failed')
    }
    const asks = statusData.asks
    const stillOpen = asks.some(a =>
      (intent.askId && (a.id === intent.askId || a.ask_id === intent.askId)) ||
      (intent.cardId && a.card_id === intent.cardId)
    )
    if (!stillOpen) {
      const operationId = intent.body?.idempotencyKey || key
      modelDecisions.set(key, { locked: true, text: 'Decision delivered.' })
      provisionalDecisions.set(operationId, { ...intent, key, operationId })
      modelChanged()
      await refreshDecisionPanel(intent, call, { operationId })
    } else {
      window.localStorage.removeItem(MODEL_INTENT_PREFIX + key)
      modelDecisions.set(key, { locked: false, text: 'Decision was not recorded yet; you can choose again.' })
      modelChanged()
    }
  } catch (e) { decisionFailed(key, e, retryPost) }
  modelChanged()
}
/** Open the chat that owns a card, on that card's gateway (a remote gateway gets an explicit owner route). */
export async function openSessionAction(action, panel = panelRoute()) {
  const t = action?.target
  if (!str(t?.session) || typeof host.openSession !== 'function') return false
  const profile = str(t.profile) || 'default'
  const connectionId = t.gateway ? connectionForHubGateway(t.gateway) : panel.connectionId
  if (!connectionId) { host.notify?.({ kind: 'error', message: 'The gateway that holds this session is not connected.' }); return false }
  let kind = null
  try { kind = (host.state?.gateways?.get?.() || []).find(g => g?.id === connectionId)?.kind || null } catch {}
  const route = { connectionId, mode: kind === 'local' ? 'local' : 'remote', profile, targetProfile: profile }
  try { await host.openSession(str(t.session), { route }); return true }
  catch (e) { host.notify?.({ kind: 'error', message: `Couldn’t open session: ${e?.message || e}` }); return false }
}
/** Unhide/materialize a card's working session on its gateway, then navigate Desktop directly into that session. */
export async function openWorkingSessionAction(action, panel = panelRoute()) {
  const t = action?.target
  const cardId = str(t?.id)
  if (!cardId) return false
  const profile = str(t?.profile || panel?.profile || 'default')
  const isAurora = str(t?.gateway).toLowerCase() === 'aurora'
  const connectionId = t?.gateway && !isAurora ? connectionForHubGateway(t.gateway) : panel?.connectionId
  if (!connectionId) { host.notify?.({ kind: 'error', message: 'The gateway that holds this working session is not connected.' }); return false }
  const bridge = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
  let sessionId = str(t?.session) || `card_sess_${cardId}`
  if (typeof bridge === 'function') {
    try {
      const body = { cardId, session: str(panel?.session) || undefined }
      if (str(t?.wip_branch)) body.wipBranch = str(t.wip_branch)
      const res = await bridge({
        path: '/api/plugins/session-panel/open-working-session',
        connectionId,
        profile,
        method: 'POST',
        timeoutMs: 40_000,
        body,
      })
      if (str(res?.worker_session_id)) sessionId = str(res.worker_session_id)
      if (str(res?.takeover_error)) {
        host.notify?.({
          kind: 'warning',
          message: `Opened transcript only for ${sessionId}: local worktree was not bound (${str(res.takeover_error)}).`,
        })
      } else if (res?.cwd_bound === false || (res?.takeover_worktree_path && res?.cwd_bound !== true)) {
        const wtInfo = str(res?.takeover_worktree_path) ? ` (${str(res.takeover_worktree_path)})` : ''
        host.notify?.({
          kind: 'warning',
          message: `Opening working session ${sessionId}; server did not confirm takeover directory binding${wtInfo}.`,
        })
      }
    } catch (e) {
      host.notify?.({ kind: 'error', message: `Couldn’t materialize working session: ${e?.message || e}` })
      return false
    }
  }
  return openSessionAction(
    { kind: 'open_session', target: { session: sessionId, gateway: isAurora ? '' : str(t?.gateway), profile } },
    panel,
  )
}
/** Open an http(s) link from a row (CI run, PR) with the OS handler; never a navigation of the Desktop window. */
export async function openUrl(url) {
  if (!/^https?:\/\//.test(str(url))) return false
  try { if (await getOsApi()?.openExternal?.(url)) return true } catch {}
  try { if (typeof window !== 'undefined' && window.open?.(url, '_blank', 'noopener')) return true } catch {}
  host.notify?.({ kind: 'error', message: `Couldn’t open ${url}` })
  return false
}
/** True while the focused chat's cached hub model carries the one status line for this answered request. */
export function showsDecision(requestId, route = panelRoute()) {
  if (unsupportedFeed(route)) return false
  const model = decisionPresentation(cachedModel(route), route)
  return !!requestId && !!model && MODEL_SECTIONS.some(([section]) => model.sections?.[section]?.some(row => row?.decision?.request_id === requestId))
}
export function PendingModel({ waiting, onRetry }) {
  return jsxs('div', { 'data-hub-model-pending': '', role: 'status', children: [
    waiting ? 'Loading session status…' : 'Session status is taking longer than usual. ',
    !waiting && jsx('button', { type: 'button', onClick: onRetry, children: 'Retry' })
  ] })
}
