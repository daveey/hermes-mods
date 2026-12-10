import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, readFile, readdir, rm, symlink, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join, relative } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { loadPlugin, React } from './sdk-mock.mjs'
import { moduleSpecifiers, readModuleGraph } from './module-graph.mjs'

const entry = new URL('../plugin.js', import.meta.url)
const pluginDir = fileURLToPath(new URL('../', import.meta.url))
const P = await loadPlugin()
// Frozen from the original 3469-line module, before the production split.
const publicExports = JSON.parse(await readFile(new URL('./public-exports.json', import.meta.url), 'utf8'))

async function fixture(t, files) {
  const dir = await mkdtemp(join(tmpdir(), 'throughput-modules-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  for (const [name, source] of Object.entries(files)) {
    const file = join(dir, name)
    await mkdir(dirname(file), { recursive: true })
    await writeFile(file, source)
  }
  return { dir, entry: pathToFileURL(join(dir, 'plugin.js')) }
}

async function productionModules(dir = pluginDir) {
  const files = []
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    if (entry.name === 'tests' || entry.name === 'node_modules' || entry.name.startsWith('.')) continue
    const file = join(dir, entry.name)
    if (entry.isDirectory()) files.push(...await productionModules(file))
    else if (/\.m?js$/.test(entry.name)) files.push(file)
  }
  return files.sort()
}

test('modularization preserves exactly the original public exports and default plugin contract', async () => {
  assert.deepEqual(Object.keys(P).sort(), publicExports)
  assert.deepEqual(Object.keys(P.default).sort(), ['description', 'id', 'name', 'register'])
  assert.equal(P.default.id, 'throughput')
  assert.equal(P.default.name, 'Throughput')
  assert.equal(P.default.description, 'Titlebar chip + panel: tokens, sessions and cards per gateway over time.')
  assert.equal(typeof P.default.register, 'function')
  assert.strictEqual(await loadPlugin(entry), P)
  assert.strictEqual(await loadPlugin(fileURLToPath(entry)), P)
})

test('every production JS module stays within 800 physical lines', async () => {
  const files = await productionModules()
  assert.ok(files.length > 0)
  for (const file of files) {
    const source = await readFile(file, 'utf8')
    const lines = source === '' ? 0 : source.split('\n').length - Number(source.endsWith('\n'))
    assert.ok(lines <= 800, `${relative(pluginDir, file)} has ${lines} lines (maximum 800)`)
  }
})

test('all production modules belong to one confined, acyclic static sibling graph', async () => {
  const graph = await readModuleGraph(entry)
  assert.ok(graph.size > 1, 'plugin.js must delegate to sibling modules, not remain a monolith')
  assert.deepEqual([...graph.keys()].sort(), await productionModules(), 'no untested/orphan production JS modules')
})

test('register owns its stylesheet and preserves all contributions across repeated setup/cleanup', () => {
  const stylesBefore = [...document.head.querySelectorAll('style')]
  const registrations = [], cleanups = []
  function register() {
    const regs = [], dispose = []
    P.default.register({ os: {}, register: item => regs.push(item), onDispose: fn => dispose.push(fn) })
    registrations.push(regs); cleanups.push(dispose)
  }
  try {
    register(); register()
    for (const regs of registrations) {
      assert.deepEqual(regs.map(({ id, area, order }) => [id, area, order]), [
        ['titlebar-chip', 'titleBar.tools.right', 40], ['chip', 'statusBar.right', 7],
        ['session-value', 'composer.underside', 20], ['show-throughput', 'palette', undefined]
      ])
      assert.strictEqual(regs[0].data.icon.type, P.TitlebarHost)
      assert.strictEqual(regs[1].render().type, P.ChipPlacement)
      assert.strictEqual(regs[2].render().type, P.SessionValuePill)
    }
    const styles = [...document.head.querySelectorAll('style')].filter(style => !stylesBefore.includes(style))
    assert.equal(styles.length, 2)
    assert.ok(styles.every(style => style.textContent.includes(P.CSS)))
    for (const dispose of cleanups[0]) dispose()
    assert.equal(styles[0].isConnected, false)
    assert.equal(styles[1].isConnected, true, 'disposing an old registration must not remove the new stylesheet')
    let shows = 0
    const onShow = () => { shows++ }
    window.addEventListener(P.SHOW_EVENT, onShow)
    try { registrations[1][3].data.run(); assert.equal(shows, 1) }
    finally { window.removeEventListener(P.SHOW_EVENT, onShow) }
  } finally {
    for (const dispose of cleanups.flat().reverse()) dispose()
  }
  assert.deepEqual([...document.head.querySelectorAll('style')], stylesBefore)
})

test('mock loader rewrites nested imports, named/star re-exports and side effects while retaining SDK/React identity', async t => {
  const f = await fixture(t, {
    'plugin.js': `import './effect.mjs'
      import { atom } from '@hermes/plugin-sdk'
      import * as React from 'react'
      import { jsx } from 'react/jsx-runtime'
      export { state, increment } from './left.js'
      export * from './right.mjs'
      export { default as nested } from './parts/nested.js'
      export const sdkAtom = atom
      export const createElement = React.createElement
      export const element = jsx('span', { children: 'ready' })`,
    'effect.mjs': `import { increment } from './shared.js'; increment()`,
    'left.js': `export { state, increment } from './shared.js'`,
    'right.mjs': `export { state as sameState } from './shared.js'`,
    'parts/nested.js': `export default { ready: true }`,
    'shared.js': `export const state = { count: 0 }; export const increment = () => ++state.count`,
    'other.js': `export { state } from './shared.js'`
  })
  const [a, b] = await Promise.all([loadPlugin(f.entry), loadPlugin(f.entry)])
  assert.strictEqual(a, b)
  assert.strictEqual(a.state, a.sameState, 'diamond graph must not duplicate its shared dependency')
  assert.equal(a.state.count, 1, 'side effect executes exactly once')
  assert.strictEqual(a.sdkAtom, globalThis.__throughputSdk.atom)
  assert.strictEqual(a.createElement, React.createElement)
  assert.equal(React.isValidElement(a.element), true)
  assert.equal(a.element.props.children, 'ready')
  assert.deepEqual(a.nested, { ready: true })
  a.increment()
  const other = await loadPlugin(pathToFileURL(join(f.dir, 'other.js')))
  assert.strictEqual(other.state, a.state, 'later entry loads must reuse an already loaded sibling')
  assert.equal(other.state.count, 2)
  await writeFile(join(f.dir, 'plugin.js'), 'throw Error("must not re-evaluate cached module")')
  assert.strictEqual(await loadPlugin(f.entry), a)
})

test('mock loader does not collapse identical source files into one module identity', async t => {
  const f = await fixture(t, {
    'plugin.js': `export { state as a } from './a.js'; export { state as b } from './b.js'`,
    'a.js': 'export const state = {}',
    'b.js': 'export const state = {}'
  })
  const mod = await loadPlugin(f.entry)
  assert.notStrictEqual(mod.a, mod.b)
})

test('module scanning includes compact/commented static syntax but ignores strings, comments and regex text', () => {
  const source = `// import 'bad-comment'
    const quoted = "export * from 'bad-string'";
    const template = \`import 'bad-template'\`;
    const pattern = /import\\s+'bad-regexp'/;
    import/*comment*/{ atom }from/*comment*/'@hermes/plugin-sdk';
    export{atom}from'./one.js';
    export*from'./two.mjs';
    export*as ns from'./three.js';
    import'./effect.js';`
  assert.deepEqual(moduleSpecifiers(source).map(x => x.specifier), [
    '@hermes/plugin-sdk', './one.js', './two.mjs', './three.js', './effect.js'
  ])
  for (const item of moduleSpecifiers(source)) {
    assert.equal(source.slice(item.start + 1, item.end - 1), item.specifier)
  }
})

test('static graph rejects arbitrary packages and unsafe sibling paths even behind re-exports or side effects', async t => {
  const invalid = ['node:fs', 'lodash', '../outside.js', '/absolute.js', 'https://example.test/x.js',
    'data:text/javascript,export default 1', './a/../outside.js', './a.js?version=1', './a.js#fragment',
    './%2e%2e/outside.js', './a.json', './a\\b.js', '']
  for (const [index, specifier] of invalid.entries()) {
    const f = await fixture(t, {
      'plugin.js': `export*from'./child.mjs'`,
      'child.mjs': index % 2 ? `import ${JSON.stringify(specifier)}` : `export*from${JSON.stringify(specifier)}`
    })
    await assert.rejects(readModuleGraph(f.entry), /Unsupported module import|Escaped module specifiers/)
    await assert.rejects(loadPlugin(f.entry), /Unsupported module import|Escaped module specifiers/)
  }
})

test('static graph rejects dynamic imports (including template expressions), cycles, missing files and symlink escapes', async t => {
  for (const source of [
    `export const later = () => import('./child.js')`,
    'export const later = () => `${import("./child.js")}`',
    `export const later = () => import/*comment*/('./child.js')`,
    'export const url = import.meta.url'
  ]) {
    const f = await fixture(t, { 'plugin.js': source, 'child.js': 'export const x = 1' })
    await assert.rejects(readModuleGraph(f.entry), /Dynamic imports|import.meta/)
    await assert.rejects(loadPlugin(f.entry), /Dynamic imports|import.meta/)
  }
  const cycle = await fixture(t, {
    'plugin.js': `export*from'./a.js'`, 'a.js': `export*from'./b.mjs'`, 'b.mjs': `import './a.js'`
  })
  await assert.rejects(readModuleGraph(cycle.entry), /Cyclic module graph/)
  await assert.rejects(loadPlugin(cycle.entry), /Cyclic module graph/)
  const missing = await fixture(t, { 'plugin.js': `import './missing.js'` })
  await assert.rejects(readModuleGraph(missing.entry), /ENOENT/)
  const escaped = await fixture(t, { 'plugin.js': `export*from'./outside.js'` })
  const outside = await fixture(t, { 'outside.js': 'export const x = 1' })
  await symlink(join(outside.dir, 'outside.js'), join(escaped.dir, 'outside.js'))
  await assert.rejects(readModuleGraph(escaped.entry), /escapes plugin directory/)
  await assert.rejects(loadPlugin(escaped.entry), /escapes plugin directory/)
  const linkedEntry = await fixture(t, {})
  await symlink(join(outside.dir, 'outside.js'), join(linkedEntry.dir, 'plugin.js'))
  await assert.rejects(readModuleGraph(linkedEntry.entry), /escapes plugin directory/)
  await assert.rejects(loadPlugin(linkedEntry.entry), /escapes plugin directory/)
})
