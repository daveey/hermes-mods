import {
  ARCHIVE,
  barActions,
  isSocialItem,
  isWeeklyDraftsItem,
  kindLabel,
  parseSources,
  parseThread,
  socialBarActions
} from './client-card-actions.js'
import { askDedupeKey } from './client-feeds.js'
import {
  LOCAL,
  firstLine,
  posterShort,
  str,
  toUnixSec
} from './client-shared.js'

// ── Unified Attention Inbox normalization ───────────────────────────────────

const HANDSON_ASK_KINDS = new Set(['physical_step', 'user_terminal'])

const HANDSON_HOLD_KINDS = new Set(['human_physical_step', 'capability_tcc', 'auth_revoked'])

function ensureRecommended(rec, fallback) {
  const r = rec && typeof rec === 'object' ? rec : {}
  const id = str(r.id || r.choice_id || fallback.id || 'approve').trim() || 'approve'
  const choiceId = str(r.choice_id || r.id || fallback.choice_id || id).trim() || id
  const label = str(r.label || fallback.label || 'Accept recommended').trim() || 'Accept recommended'
  const why = str(r.why || r.reason || fallback.why || 'Recommended action proposed by Hermes.').trim() || 'Recommended action proposed by Hermes.'
  const action = str(r.action || fallback.action || '').trim() || undefined
  return { id, choice_id: choiceId, label, why, ...(action ? { action } : {}) }
}

function normalizeInboxEntry(item) {
  const gw = str(item.gateway || LOCAL)
  const profile = str(item.profile || 'default')
  const sid = str(item.session_id)
  const social = isSocialItem(item)
  const interaction = str(item.ask && item.ask.interaction).trim().toLowerCase()
  const category = social
    ? 'tweets'
    : interaction === 'approval'
      ? 'decisions'
      : interaction === 'physical' || interaction === 'credential'
        ? 'handson'
        : 'proposals'

  const baseArchetype = social
    ? kindLabel(item) || 'Social Post'
    : (str(item.type_label).trim() && item.type !== 'default'
        ? str(item.type_label).trim()
        : category === 'decisions'
          ? 'Approval'
          : category === 'handson'
            ? 'Hands-On'
            : 'Proposal')
  const riffCount = Number(item.riff_count) || 0
  const drafting = !!item.drafting
  const archetypeLabel = drafting
    ? `${baseArchetype} · Drafting…`
    : riffCount > 0
      ? `${baseArchetype} · v${1 + riffCount}`
      : baseArchetype

  const f = (item && item.fields) || {}
  const turns = parseThread(item)
  const targetTurn = turns ? (turns.find(t => t.target && !t.self) || turns.find(t => !t.self)) : null
  const origin = social
    ? (targetTurn && targetTurn.author
        ? `pr · ${str(targetTurn.author).replace(/\.bsky\.social$/, '')}`
        : f.handle || f.account
          ? `pr · ${str(f.handle || f.account)}`
          : posterShort(item.poster) || 'pr')
    : str(item.poster).trim() || gw

  const primary = socialBarActions(item, {})[0] || barActions(item)[0] || ARCHIVE
  const fallbackWhy =
    str(f.recommendation_why).trim() ||
    str(f.option_1_angle).trim() ||
    str(f.grounding).trim() ||
    str(item.ask && item.ask.why_human).trim() ||
    str(item.prompt_label).trim() ||
    str(item.accept_prompt).trim() ||
    'Recommended action proposed by Hermes.'
  const recommended = ensureRecommended(item.recommended, {
    id: primary.id || 'archive',
    choice_id: primary.id || 'archive',
    label: str(primary.label || item.prompt_label || 'Archive').trim() || 'Archive',
    why: fallbackWhy
  })

  const unblocks = Number(item.unblocks_count) || 0
  const impact = str(item.impact).trim() || (
    unblocks > 0
      ? `Unblocks ${unblocks} card${unblocks === 1 ? '' : 's'}`
      : social
        ? 'Public post'
        : category === 'decisions'
          ? 'Awaiting approval'
          : category === 'handson'
            ? 'Needs hands-on step'
            : 'Proposal'
  )

  const isWeekly = isWeeklyDraftsItem(item)
  const situation = str(
    item.situation ||
    f.summary ||
    (isWeekly ? (item.title || `Weekly X drafts (${str(f.week || 'upcoming week')})`) : (item.body || f.text || item.title)) ||
    'Hermes prepared an item for your review.'
  ).trim()
  const tried = str(
    item.tried ||
    f.grounding ||
    (isWeekly
      ? 'Drafted weekly X queue in QUEUE.md. Review each tweet below to approve, skip, or request changes.'
      : social
        ? 'Drafted grounded reply options from conversation context.'
        : 'Validated context before posting to your Inbox.')
  ).trim()
  const ifSkipped = str(
    item.if_skipped ||
    item.ifSkipped ||
    (isWeekly
      ? 'Drafts stay unapproved [ ]; approved items still get per-slot review ~24h before posting.'
      : social
        ? 'Nothing is published unless you approve.'
        : 'Remains in Inbox; no changes are applied.')
  ).trim()
  const evidence = Array.isArray(item.evidence) ? item.evidence : parseSources(f.sources)
  const updatedAt = toUnixSec(item.updated_at ?? item.created_at)
  const createdAt = toUnixSec(item.created_at ?? item.updated_at)

  return {
    uid: `inbox:${gw}:${sid}`,
    kind: 'inbox',
    category,
    archetypeLabel,
    gateway: gw,
    profile,
    session_id: sid,
    title: str(item.title).trim() || firstLine(f.summary || f.text || f.option_1) || 'Untitled proposal',
    origin,
    impact,
    recommended,
    situation,
    tried,
    ifSkipped,
    evidence,
    peekMessages: Array.isArray(item.peek_messages) ? item.peek_messages : [],
    latestAssistantText: str(item.latest_assistant_text || ''),
    drafting,
    riffCount,
    lastRiffPrompt: str(item.last_riff_prompt || ''),
    workerSessionId: str(item.worker_session_id || '').trim() || null,
    peekSessionId: str(item.peek_session_id || item.worker_session_id || sid).trim(),
    unread: !!item.unread,
    urgent: !!item.unread || category === 'handson' || category === 'decisions',
    updated_at: updatedAt,
    created_at: createdAt,
    raw: item
  }
}

const BOILERPLATE_IF_SKIPPED_RE = /^(?:card remains parked waiting on your input|remains in inbox;\s*no changes are applied|nothing is published unless you approve|draft remains unpublished in your pr session|draft stays unpublished until you approve(?:\s+or\s+archive)?|drafts stay unapproved \[ \];\s*approved items still get per-slot review ~24h before posting)\.?$/i

export function isBoilerplateIfSkipped(value) {
  const s = str(value).trim()
  return !s || BOILERPLATE_IF_SKIPPED_RE.test(s)
}

function normalizeAskEntry(ask) {
  const gw = str(ask.gateway || ask.owner?.connectionId || LOCAL)
  const profile = str(ask.profile || ask.owner?.profile || 'default')
  const rawAskId = str(ask.ask_id).trim()
  const cardId = str(ask.card_id || (rawAskId.startsWith('card:') ? rawAskId.slice(5) : '')).trim() || null
  const askId = rawAskId && !rawAskId.startsWith('card:') ? rawAskId : null
  const requestId = str(ask.requestId || ask.request_id || rawAskId || (cardId ? `card:${cardId}` : '') || ask.id || '').trim()
  const sessionId = str(ask.session_id || ask.owner?.storedSessionId || '').trim()
  const askKind = str(ask.ask_kind || ask.kind || '').trim().toLowerCase()
  const holdKind = str(ask.hold_kind || ask.hold?.kind || ask.reason_kind || '').trim().toLowerCase()
  const peekMessages = Array.isArray(ask.peek_messages) ? ask.peek_messages : []
  const workerSessionId = str(ask.worker_session_id || '').trim() || null
  const peekSessionId = str(ask.peek_session_id || workerSessionId || sessionId).trim()
  const updatedAt = toUnixSec(ask.updated_at ?? ask.created_at)
  const createdAt = toUnixSec(ask.created_at ?? ask.updated_at)
  const dedupe = askDedupeKey(ask) || `${gw}:${sessionId}`
  const baseEntry = {
    uid: `ask:${dedupe}`,
    kind: 'ask',
    gateway: gw,
    profile,
    session_id: sessionId,
    ask_id: askId,
    card_id: cardId,
    requestId,
    ask_kind: askKind,
    hold_kind: holdKind,
    evidence: Array.isArray(ask.evidence) ? ask.evidence : [],
    workerSessionId,
    peekSessionId,
    peekMessages,
    latestAssistantText: str(ask.latest_assistant_text || ''),
    drafting: false,
    unread: ask.unread !== false,
    urgent: true,
    updated_at: updatedAt,
    created_at: createdAt,
    raw: ask
  }

  const interaction = str(ask.interaction || '').trim().toLowerCase()
  const isHandsOn =
    ask.category === 'handson' ||
    (ask.category !== 'decisions' &&
      (HANDSON_ASK_KINDS.has(askKind) ||
        HANDSON_HOLD_KINDS.has(holdKind) ||
        HANDSON_HOLD_KINDS.has(askKind) ||
        interaction === 'physical' ||
        interaction === 'credential'))
  const lane = str(ask.lane || ask.repo || ask.board || 'default').trim() || 'default'
  const unblocksCount = Number(ask.unblocks_count ?? ask.unblocksCount ?? 0) || 0
  const title = str(ask.title || firstLine(ask.question) || (cardId ? `Card ${cardId}` : 'Needs your decision')).trim()
  const question = str(ask.question || '').trim()
  const upRec = ask.recommendation && typeof ask.recommendation === 'object' ? ask.recommendation : null
  const recChoiceId = str(ask.recommended_choice_id || upRec?.choice_id || upRec?.id || '').trim()
  const choices = (Array.isArray(ask.choices) ? ask.choices : [])
    .filter(c => c && typeof c === 'object' && str(c.id || c.choice_id).trim())
    .map(c => {
      const id = str(c.id || c.choice_id).trim()
      return {
        id,
        choice_id: id,
        label: str(c.label || c.name || c.title || id).trim() || id,
        consequence: str(c.consequence || c.description || c.explain || c.detail || '').trim(),
        cost_estimate: str(c.cost_estimate || '').trim(),
        reason: str(c.reason || '').trim(),
        action: str(c.action || c.choice_action || '').trim(),
        effect: str(c.effect || '').trim(),
        recommended: Boolean(c.recommended || (recChoiceId && id === recChoiceId))
      }
    })
  const picked = choices.find(c => c.recommended) || choices[0] || null
  const fallbackWhy = str(
    upRec?.why ||
      upRec?.reason ||
      picked?.consequence ||
      ask.why_human ||
      ask.unblock_effect ||
      firstLine(question) ||
      (isHandsOn ? 'Complete this hands-on step so the worker can resume.' : 'Discuss with Hermes inline to unblock waiting work.')
  ).trim()
  const recommended = picked
    ? ensureRecommended(upRec, { id: picked.id, choice_id: picked.id, action: picked.action, label: picked.label, why: fallbackWhy })
    : isHandsOn
      ? {
          id: str(upRec?.choice_id || upRec?.id || 'release').trim() || 'release',
          choice_id: str(upRec?.choice_id || '').trim() || null,
          action: str(upRec?.action || 'release').trim() || 'release',
          label: str(upRec?.label || ask.unblock_effect || 'Run / Verify & Unblock').trim() || 'Run / Verify & Unblock',
          why: fallbackWhy
        }
      : {
          id: str(upRec?.id || 'open_discuss').trim() || 'open_discuss',
          choice_id: null,
          action: upRec?.action === 'open_nuance' ? 'open_nuance' : 'open_discuss',
          label: str(upRec?.label && upRec.label !== title ? upRec.label : 'Discuss with Hermes').trim() || 'Discuss with Hermes',
          why: fallbackWhy
        }
  const rawSteps = [ask.step_list, ask.steps, ask.context?.steps, ask.user_steps, ask.context?.user_steps].find(a => Array.isArray(a) && a.length > 0) || []
  const stepList = ask.attention_normalized && Array.isArray(ask.step_list)
    ? ask.step_list
    : rawSteps.map(s => str(typeof s === 'string' ? s : s?.text || s?.step || s?.label || '').replace(/^\s*(?:\d+[.)]\s+|[-*•]\s+)/, '').trim()).filter(Boolean)
  const stepInstructions = str(ask.step_instructions ?? ask.instructions ?? ask.context?.instructions ?? '').trim()
  const situation = ask.attention_normalized
    ? str(ask.situation || '')
    : str(ask.situation || ask.scope?.markdown || question || title || 'Worker needs your input to continue.').trim()
  const actionQuestion = ask.attention_normalized
    ? str(ask.action_question || '')
    : str(ask.action_question || (!stepList.length && !stepInstructions && question && question !== title && question !== situation ? question : '')).trim()

  const rawCtx = ask.context && typeof ask.context === 'object' ? ask.context : {}
  const rawCardHolds = Array.isArray(ask.card?.active_holds)
    ? ask.card.active_holds
    : Array.isArray(ask.card?.holds)
      ? ask.card.holds
      : []
  const holdCreators = rawCardHolds.map(h => str(h?.created_by || '').trim().toLowerCase()).filter(Boolean)
  const explicitSource = str(ask.ask_source || rawCtx.ask_source || '').trim().toLowerCase()
  const escCat = str(rawCtx.escalation_category || '').trim().toLowerCase()
  const askSource = ['vetter', 'system', 'worker'].includes(explicitSource)
    ? explicitSource
    : (
        str(rawCtx.vetter_rationale || '').trim()
        || ['vetter_fallback', 'vetter_recalled', 'loop_escalation', 'spend_over_threshold'].includes(escCat)
        || holdCreators.some(c => c.startsWith('vetter') || c.startsWith('system:vetter'))
      )
      ? 'vetter'
      : (
          Boolean(rawCtx.materialized)
          || str(ask.ask_kind || '').trim().toLowerCase() === 'turn_failed'
          || str(askId).startsWith('turn_failed:')
          || str(askId).startsWith('stuck:')
          || holdCreators.some(c => c.startsWith('system:') || c.startsWith('control-plane:'))
        )
        ? 'system'
        : 'worker'

  return {
    ...baseEntry,
    category: isHandsOn ? 'handson' : 'decisions',
    archetypeLabel: str(ask.archetype_label || ask.type_label || (isHandsOn ? 'Hands-On Step' : cardId && !askId ? 'Card Hold' : 'Decision')).trim(),
    askSource,
    title,
    question,
    origin: str(ask.origin || (cardId ? `${lane} · ${cardId}` : sessionId || lane)),
    impact: str(ask.impact || (unblocksCount > 0 ? `Unblocks ${unblocksCount} card${unblocksCount === 1 ? '' : 's'}` : 'Waiting on you')),
    unblocksCount,
    choices,
    recommended,
    isExtensionRecommended: Boolean(ask.is_extension_recommended),
    whatChanges: str(ask.what_changes ?? ask.context?.what_changes ?? '').trim(),
    whyExtendOverAlternatives: str(ask.why_extend_over_alternatives ?? ask.context?.why_extend_over_alternatives ?? '').trim(),
    command: str(ask.command ?? ask.step_command ?? ask.context?.command ?? '').trim(),
    stepInstructions,
    stepList,
    actionQuestion,
    situation,
    tried: str(ask.tried || '').trim(),
    ifSkipped: str(ask.if_skipped || ask.archive_effect || 'Card remains parked waiting on your input.').trim()
  }
}

function normalizeSocialSessionEntry(s) {
  const gw = str(s.gateway || LOCAL)
  const profile = str(s.profile || 'default')
  const sid = str(s.session_id || s.id).trim()
  const drafting = !!s.drafting
  const archetypeLabel = drafting ? 'Tweet Session · Drafting…' : 'Tweet Session'
  const recommended = ensureRecommended(s.recommended, {
    id: 'discuss',
    choice_id: 'discuss',
    action: 'open_discuss',
    label: 'Discuss & steer draft inline',
    why: 'Active social drafting session in your pr workspace.'
  })
  const origin = str(s.origin || (s.handle ? `pr · ${s.handle}` : '') || s.project || 'pr').trim()
  const latest = str(s.latest_assistant_text || '')
  const situation = str(s.situation || s.summary || firstLine(latest) || s.title || 'Active social drafting session in your pr workspace.').trim()
  const tried = str(s.tried || 'Hermes started drafting options in your social workspace.').trim()
  const ifSkipped = str(s.if_skipped || 'Draft remains unpublished in your pr session.').trim()
  const updatedAt = toUnixSec(s.updated_at ?? s.last_active ?? s.created_at)
  const createdAt = toUnixSec(s.created_at ?? s.updated_at ?? s.last_active)

  return {
    uid: `social:${gw}:${sid}`,
    kind: 'social_session',
    category: 'tweets',
    archetypeLabel,
    gateway: gw,
    profile,
    session_id: sid,
    title: str(s.title || firstLine(latest) || 'Active tweet draft').trim(),
    origin,
    impact: drafting ? 'Drafting in progress' : 'Active draft session',
    recommended,
    situation,
    tried,
    ifSkipped,
    evidence: Array.isArray(s.evidence) ? s.evidence : [],
    peekMessages: Array.isArray(s.peek_messages) ? s.peek_messages : [],
    latestAssistantText: latest,
    drafting,
    riffCount: Number(s.riff_count) || 0,
    lastRiffPrompt: str(s.last_riff_prompt || ''),
    workerSessionId: null,
    peekSessionId: str(s.peek_session_id || sid).trim(),
    unread: !!s.unread,
    urgent: !!s.unread,
    updated_at: updatedAt,
    created_at: createdAt,
    raw: s
  }
}

/** Normalize Inbox cards, Aurora asks, and active `pr` social sessions into one sorted Attention Inbox list. */
export function buildAttentionItems({ items = [], asks = [], socialSessions = [] } = {}) {
  const out = []
  const inboxSessionIds = new Set()
  const seenItemKeys = new Set()

  for (const item of Array.isArray(items) ? items : []) {
    if (!item || typeof item !== 'object') continue
    const sid = str(item.session_id).trim()
    if (!sid) continue
    const itemKey = str(item.key).trim() || sid
    if (seenItemKeys.has(itemKey)) continue
    seenItemKeys.add(itemKey)
    inboxSessionIds.add(sid)
    out.push(normalizeInboxEntry(item))
  }

  const seenAsks = new Set()
  for (const ask of Array.isArray(asks) ? asks : []) {
    if (!ask || typeof ask !== 'object') continue
    const key = askDedupeKey(ask) || `${str(ask.gateway || LOCAL)}:${str(ask.session_id)}`
    if (!key || seenAsks.has(key)) continue
    seenAsks.add(key)
    out.push(normalizeAskEntry(ask))
  }

  const seenSocial = new Set()
  for (const s of Array.isArray(socialSessions) ? socialSessions : []) {
    if (!s || typeof s !== 'object') continue
    const sid = str(s.session_id || s.id).trim()
    if (!sid || inboxSessionIds.has(sid) || seenSocial.has(sid)) continue
    seenSocial.add(sid)
    out.push(normalizeSocialSessionEntry(s))
  }

  return out.sort((a, b) => {
    const urgA = a.kind === 'ask' || a.unread ? 1 : 0
    const urgB = b.kind === 'ask' || b.unread ? 1 : 0
    if (urgB !== urgA) return urgB - urgA
    const timeA = a.updated_at || a.created_at || 0
    const timeB = b.updated_at || b.created_at || 0
    return timeB - timeA
  })
}

export function categoryCounts(attention) {
  const counts = { all: 0, tweets: 0, decisions: 0, handson: 0, proposals: 0 }
  for (const e of Array.isArray(attention) ? attention : []) {
    counts.all++
    if (counts[e.category] != null) counts[e.category]++
  }
  return counts
}
