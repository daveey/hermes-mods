import { C, str } from './aurora-client.js'

const LOOP_STATUS_COLOR = {
  done: '#22c55e',
  settled: '#22c55e',
  completed: '#22c55e',
  running: '#3b82f6',
  in_progress: '#3b82f6',
  ready: '#06b6d4',
  scheduled: '#a855f7',
  ci: '#a855f7',
  ci_waiting: '#a855f7',
  review: '#a855f7',
  merge_queue: '#a855f7',
  blocked: '#f59e0b',
  triage: '#f59e0b',
  dep_gated: '#71717a',
  waiting: '#71717a',
  failed: '#ef4444',
  pass: '#22c55e',
  warn: '#f59e0b',
  fail: '#ef4444'
}

export function loopToneColor(status) {
  return LOOP_STATUS_COLOR[str(status).toLowerCase()] || C.muted
}

export const extractPrNum = obj => {
  const p = obj?.pr ?? obj?.pr_number ?? null
  if (p == null) return null
  if (typeof p === 'object') return p.number ?? p.pr_number ?? p.id ?? null
  return p
}
