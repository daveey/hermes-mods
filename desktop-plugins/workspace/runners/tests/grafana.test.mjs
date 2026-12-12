import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'

const source = await readFile(new URL('../grafana.js', import.meta.url), 'utf8')
// Disk plugins cannot share relative imports: exercise the exact embedded helper
// in each plugin, with hook state and the real click handler (no browser launch).
const helper = source.slice(source.indexOf('// Desktop disk plugins'), source.indexOf('// End Grafana link'))
const expectedUid = 'hermes-worker-capacity'
function harness(config, open = async () => true) {
  let states = [], cursor = 0, effects = [], reads = [], opens = []
  const context = vm.createContext({ URL, Promise,
    useState: value => { const i = cursor++; if (!(i in states)) states[i] = value; return [states[i], v => { states[i] = v }] },
    useEffect: fn => { if (!effects.length) effects.push(fn()) },
    grafanaElement: (type, props, ...children) => ({ type, props, children }),
    window: { hermesDesktop: { api: async args => { reads.push(args); if (config instanceof Error) throw config; return config } } },
    os: { openExternal: async url => { opens.push(url); return open(url) } }
  })
  vm.runInContext(helper.replaceAll('export ', '') + '\ngrafanaOs = os; globalThis.render = GrafanaLink; globalThis.urlFor = grafanaDashboardUrl', context)
  return { context, reads, opens, render: () => { cursor = 0; return context.render() }, dispose: () => effects.forEach(f => f?.()) }
}
const flush = async () => { await new Promise(r => setImmediate(r)) }
test('Grafana: shared local config, correct UID, no launch before click, external target and failure feedback', async () => {
  let fail = false
  const h = harness({ telemetry: { grafana_url: 'https://grafana.example.test/' } }, async () => !fail)
  assert.equal(h.render(), null)
  await flush()
  const tree = h.render(), link = tree.children[0]
  assert.equal(link.type, 'a')
  assert.equal(link.children[0], 'Explore in Grafana ↗')
  assert.equal(link.props['data-grafana-dashboard'], expectedUid)
  assert.equal(link.props.href, `https://grafana.example.test/d/${expectedUid}?from=now-24h`)
  assert.equal(h.reads[0].connectionId, 'local')
  assert.equal(h.reads[0].path, '/api/config')
  assert.equal(h.opens.length, 0)
  let prevented = 0, stopped = 0
  const event = { preventDefault: () => prevented++, stopPropagation: () => stopped++ }
  await link.props.onClick(event)
  assert.deepEqual(h.opens, [link.props.href])
  assert.equal(prevented, 1); assert.equal(stopped, 1)
  fail = true; await link.props.onClick(event)
  assert.equal(h.render().children[1].props.role, 'alert')
  fail = false; await link.props.onClick(event)
  assert.equal(h.render().children[1], null)
  assert.match(await readFile(new URL('../view.js', import.meta.url), 'utf8'), /setGrafanaOs\(ctx.os\)/)
  assert.match(await readFile(new URL('../controls.js', import.meta.url), 'utf8'), /(?:h\(GrafanaLink|jsx\(GrafanaLink)/)
  h.dispose()
})
test('Grafana: absent, failed and credential-bearing configs never produce a link', async () => {
  for (const config of [{}, new Error('offline'), { telemetry: { grafana_url: 'javascript:alert(1)' } }]) {
    const h = harness(config); h.render(); await flush(); assert.equal(h.render(), null); assert.equal(h.opens.length, 0); h.dispose()
  }
  const { context: c } = harness({})
  for (const value of [null, 4, '', 'bad', 'ftp://example.test', 'https://user:pass@example.test', 'https://example.test/?token=secret', 'https://example.test/#x']) assert.equal(c.urlFor(value), null)
  assert.equal(c.urlFor(' https://example.test/grafana/// '), `https://example.test/grafana/d/${expectedUid}?from=now-24h`)
})
test('Grafana: late config result after unmount is ignored', async () => {
  const h = harness({ telemetry: { grafana_url: 'https://example.test' } })
  h.render(); h.dispose(); await flush(); assert.equal(h.render(), null)
})
