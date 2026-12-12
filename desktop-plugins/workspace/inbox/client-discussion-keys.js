import { LOCAL, str } from './client-shared.js'

export function discussTargetKey(entry) {
  if (!entry || typeof entry !== 'object') return ''
  if (entry.kind === 'ask') {
    const cid = str(entry.card_id).trim()
    if (cid) return `card:${cid}`
    const aid = str(entry.ask_id || entry.requestId || entry.session_id).trim()
    return aid ? `ask:${aid}` : ''
  }
  const sid = str(entry.session_id).trim()
  if (!sid) return ''
  if (entry.kind === 'social_session') return `social:${sid}`
  return `inbox:${sid}`
}

export function discussScopeKey(entry) {
  const tkey = discussTargetKey(entry)
  if (!tkey) return ''
  return `${str(entry.gateway || LOCAL)}:${str(entry.profile || 'default')}:${tkey}`
}
