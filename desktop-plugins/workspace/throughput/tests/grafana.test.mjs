import test from 'node:test'
import assert from 'node:assert/strict'
import { loadPlugin, mount, React } from './sdk-mock.mjs'

const P = await loadPlugin()
const expectedUid = 'hermes-fleet-throughput'

async function harness(config, open = async () => true) {
  const previous = window.hermesDesktop, disposers = [], reads = [], opens = []
  window.hermesDesktop = { api: async args => {
    reads.push(args)
    if (config instanceof Error) throw config
    return config
  } }
  // Use registration, not source-text surgery, to prove that the UI module sees
  // the host OS supplied to plugin.js even after those become separate modules.
  P.default.register({
    os: { openExternal: async url => { opens.push(url); return open(url) } },
    register() {}, onDispose: fn => disposers.push(fn)
  })
  let ui
  try { ui = await mount(React.createElement(P.GrafanaLink)) }
  catch (error) {
    for (const dispose of disposers.reverse()) dispose()
    window.hermesDesktop = previous
    throw error
  }
  return {
    ui, reads, opens,
    async close() {
      try { await ui.close() }
      finally {
        for (const dispose of disposers.reverse()) dispose()
        window.hermesDesktop = previous
      }
    }
  }
}

test('Grafana: shared local config, correct UID, no launch before click, external target and failure feedback', async t => {
  let fail = false
  const h = await harness({ telemetry: { grafana_url: 'https://grafana.example.test/' } }, async () => !fail)
  try {
    const link = h.ui.container.querySelector('a')
    assert.ok(link)
    assert.equal(link.textContent, 'Explore in Grafana ↗')
    assert.equal(link.getAttribute('data-grafana-dashboard'), expectedUid)
    assert.equal(link.href, `https://grafana.example.test/d/${expectedUid}?from=now-24h`)
    assert.deepEqual(h.reads, [{ connectionId: 'local', method: 'GET', path: '/api/config' }])
    assert.equal(h.opens.length, 0)
    let bubbled = 0
    const onClick = () => { bubbled++ }
    document.body.addEventListener('click', onClick)
    t.after(() => document.body.removeEventListener('click', onClick))
    const event = new MouseEvent('click', { bubbles: true, cancelable: true })
    await React.act(async () => link.dispatchEvent(event))
    assert.deepEqual(h.opens, [link.href])
    assert.equal(event.defaultPrevented, true)
    assert.equal(bubbled, 0)
    fail = true
    await h.ui.click(link)
    assert.equal(h.ui.container.querySelector('[role="alert"]').textContent, 'Could not open browser')
    fail = false
    await h.ui.click(link)
    assert.equal(h.ui.container.querySelector('[role="alert"]'), null)

  } finally { await h.close() }
})

test('Grafana: absent, failed and credential-bearing configs never produce a link', async () => {
  for (const config of [{}, new Error('offline'), { telemetry: { grafana_url: 'javascript:alert(1)' } }]) {
    const h = await harness(config)
    try { assert.equal(h.ui.container.querySelector('a'), null); assert.equal(h.opens.length, 0) }
    finally { await h.close() }
  }
  for (const value of [null, 4, '', 'bad', 'ftp://example.test', 'https://user:pass@example.test', 'https://example.test/?token=secret', 'https://example.test/#x']) {
    assert.equal(P.grafanaDashboardUrl(value), null)
  }
  assert.equal(P.grafanaDashboardUrl(' https://example.test/grafana/// '), `https://example.test/grafana/d/${expectedUid}?from=now-24h`)
})

test('Grafana: late config result after unmount is ignored', async () => {
  let resolveConfig
  const response = new Promise(resolve => { resolveConfig = resolve })
  const h = await harness(response)
  assert.equal(h.reads.length, 1)
  assert.equal(h.ui.container.querySelector('a'), null)
  await h.close()
  await React.act(async () => {
    resolveConfig({ telemetry: { grafana_url: 'https://example.test' } })
    await response
  })
  assert.equal(h.ui.container.textContent, '')
  assert.equal(h.opens.length, 0)
})
