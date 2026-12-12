// Token honesty: a busy gateway with no token sample makes the chip's token rate unknown (`—`) or a lower bound
// (`≥`), never a confident `0 tok/m` (EC2 workers whose usage never reached the series, 2026-12-01).
import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin } from './sdk-mock.mjs'

const P = await loadPlugin()
const V = (o = {}) => ({ unit: 'm', range: '1h', cache: false, ...o })
const rec = (f) => Array.from({ length: 15 }, (_, i) => f(i))

function frame({ hubTok, workerTok, workerDone }) {
  return {
    now: 1_800_000_000, since: 1_800_000_000 - 3600, bucket_s: 60, range: '1h', local: 'hub', recent_minutes: 15,
    gateways: ['hub', 'worker-a3'],
    series: {},
    recent: {
      tokens_io: { hub: hubTok, 'worker-a3': workerTok },
      cards_out: { hub: rec(() => 0), 'worker-a3': rec((i) => (workerDone && i === 13 ? 3 : 0)) }
    }
  }
}

test('busy workers with null tokens and no other tokens: the rate is unknown, not 0', () => {
  const n = P.chipNumbers(frame({ hubTok: rec(() => 0), workerTok: null, workerDone: true }), V())
  assert.equal(n.tok, 0)
  assert.deepEqual(n.tokUnknown, ['worker-a3'])
  assert.equal(P.fmtTok(n), '\u2014')
})

test('nothing sampled at all is unknown too', () => {
  const n = P.chipNumbers(frame({ hubTok: rec(() => null), workerTok: rec(() => null), workerDone: true }), V())
  assert.equal(n.tok, null)
  assert.equal(P.fmtTok(n), '\u2014')
})

test('some tokens but an unreported busy worker: a lower bound', () => {
  const n = P.chipNumbers(frame({ hubTok: rec(() => 6000), workerTok: null, workerDone: true }), V())
  assert.equal(P.fmtTok(n), '\u22656.0k')
})

test('every busy gateway reports: the plain rate, 0 included', () => {
  let n = P.chipNumbers(frame({ hubTok: rec(() => 6000), workerTok: rec(() => 600), workerDone: true }), V())
  assert.deepEqual(n.tokUnknown, [])
  assert.equal(P.fmtTok(n), '6.6k')
  n = P.chipNumbers(frame({ hubTok: rec(() => 0), workerTok: null, workerDone: false }), V())
  assert.deepEqual(n.tokUnknown, [], 'an idle gateway without tokens is not a busy one')
  assert.equal(P.fmtTok(n), '0')
})

test('a worker that completed cards only before the rate window is not counted as busy now', () => {
  const f = frame({ hubTok: rec(() => 0), workerTok: null, workerDone: false })
  f.recent.cards_out['worker-a3'] = rec((i) => (i === 0 ? 4 : 0)) // minute 0 of 15: outside the 1h range's 5-min window
  assert.deepEqual(P.unreportedBusy(f, f.gateways, V()), [])
  assert.deepEqual(P.unreportedBusy(f, f.gateways, V({ range: '6h' })), ['worker-a3'])
})
