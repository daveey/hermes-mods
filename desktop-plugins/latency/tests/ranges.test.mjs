import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const source = await readFile(new URL('../plugin.js', import.meta.url), 'utf8')

test('latency panel exposes 10m and 1h ranges and defaults to 1h', () => {
  assert.match(source, /export const RANGES = \['10m', '1h', '24h', '7d', '30d', '90d'\]/)
  assert.match(source, /export const DEFAULT_RANGE = '1h'/)
  assert.match(source, /const \[range, setRange\] = useState\(DEFAULT_RANGE\)/)
})
