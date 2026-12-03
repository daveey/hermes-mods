// Validate backend-produced canonical v2 ActionRequest views (retained after desktop-plugins/user-steps retirement).
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const requestKey = r => r?.owner?.gatewayId && r?.owner?.profile && r?.requestId
  ? JSON.stringify([r.owner.gatewayId, r.owner.profile, r.requestId]) : null
const sourceKey = r => r?.gatewayId && r?.profile && r?.id && ['message', 'user_step', 'kanban'].includes(r.type) && (r.type !== 'kanban' || r.board)
  ? JSON.stringify([r.gatewayId, r.profile, r.type, r.type === 'kanban' ? r.board : '', r.id]) : null
const validPermission = p => p === undefined || typeof p === 'boolean' || (typeof p === 'string' && !!p.trim())

function validRequest(r) {
  const text = s => typeof s === 'string' && !!s.trim()
  return !!requestKey(r) && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(r.requestId) &&
    r.schemaVersion === 2 && Number.isInteger(r.revision) && r.revision >= 1 && text(r.owner.storedSessionId) &&
    ['approval', 'choice', 'input', 'external_step'].includes(r.kind) && text(r.title) &&
    ['needs_context', 'open', 'resolved', 'superseded', 'cancelled', 'withdrawn'].includes(r.state) &&
    typeof r.scope?.markdown === 'string' && typeof r.scope.complete === 'boolean' &&
    Array.isArray(r.scope.sourceRefs) && r.scope.sourceRefs.every(sourceKey) &&
    Array.isArray(r.aliases) && r.aliases.every(sourceKey) &&
    Array.isArray(r.limits) && r.limits.every(l => text(l?.key) && text(l.value) && validPermission(l.permissionRequired)) &&
    Array.isArray(r.exclusions) && r.exclusions.every(text) &&
    (text(r.outcomes?.revise) || (['choice', 'input', 'external_step'].includes(r.kind) && text(r.outcomes?.answer))) &&
    Array.isArray(r.choices) && r.choices.length > 0 && new Set(r.choices.map(c => c?.id)).size === r.choices.length &&
    r.choices.every(c => text(c?.id) && text(c.label) && ['approve', 'revise', 'decline', 'answer'].includes(c.effect) &&
      (c.explain === undefined || text(c.explain)) && (c.recommended === undefined || c.recommended === true)) &&
    r.choices.filter(c => c.recommended === true).length <= 1
}

function projectRequests(requests) {
  const byId = new Map()
  for (const r of Array.isArray(requests) ? requests : []) {
    const key = requestKey(r)
    if (!key || !validRequest(r)) continue
    if (!byId.has(key) || byId.get(key).revision < r.revision) byId.set(key, r)
  }
  return [...byId.values()]
}

const requests = JSON.parse(readFileSync(0, 'utf8'))
assert.ok(requests.length > 0, 'contract corpus must not be empty')
const rejected = requests.filter(request => !validRequest(request))
assert.deepEqual(rejected.map(r => r.title), [], 'Desktop rejected backend-produced views')
assert.deepEqual(projectRequests(requests), requests, 'projection must not silently drop backend views')
console.log(JSON.stringify({ validated: requests.length }))
