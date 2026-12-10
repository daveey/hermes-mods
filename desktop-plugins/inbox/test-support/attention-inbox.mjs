// Shared SDK/React stubs, host defaults, and render helpers for Attention Inbox tests.
import { beforeEach, afterEach } from 'node:test'
import { register } from 'node:module'

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(spec, ctx, next) {
  if (spec === '@hermes/plugin-sdk') return { url: 'data:text/javascript,' + encodeURIComponent(
    'export const host = globalThis.__host = { state: {} };' +
    'export const atom = v => { let x = v; const ls = new Set(); return { get: () => x, set: n => { x = n; for (const fn of [...ls]) fn(n) }, listen: fn => { ls.add(fn); return () => ls.delete(fn) } } };' +
    'export const COMPOSER_AREAS = { top: "composer.top" }; export const SIDEBAR_SECTIONS_AREA = "sidebar.sections";' +
    'export const ROUTES_AREA = "routes";' +
    'export const PALETTE_AREA = "palette"; export const KEYBINDS_AREA = "keybinds";' +
    'export const TRANSCRIPT_DIRECTIVE_AREA = "transcript.directives";' +
    'export const SidebarSection = props => ({ type: "SidebarSection", props });' +
    'export const SidebarSectionRow = props => ({ type: "SidebarSectionRow", props });' +
    'export const useValue = a => a.get();'), shortCircuit: true }
  if (spec === 'react' || spec === 'react/jsx-runtime') return { url: 'data:text/javascript,export const useState=v=>[v,()=>{}];export const useEffect=fn=>{globalThis.__onUseEffect?.(fn)};export const jsx=(type,props,key)=>({type,props,key});export const jsxs=(type,props,key)=>({type,props,key})', shortCircuit: true }
  return next(spec, ctx)
}`))

const m = await import('../plugin.js')
const host = globalThis.__host
const sleep = ms => new Promise(r => setTimeout(r, ms))

function render(node) {
  if (node == null || node === false || typeof node === 'string' || typeof node === 'number') return node
  if (Array.isArray(node)) return node.map(render)
  if (typeof node.type === 'function') return render(node.type(node.props || {}))
  const kids = node.props && node.props.children
  return { type: node.type, props: { ...node.props, children: Array.isArray(kids) ? kids.map(render) : render(kids) } }
}

function all(tree, pred, out = []) {
  if (tree == null || typeof tree !== 'object') return out
  if (Array.isArray(tree)) { for (const t of tree) all(t, pred, out); return out }
  if (pred(tree)) out.push(tree)
  all(tree.props && tree.props.children, pred, out)
  return out
}

function text(tree) {
  if (tree == null || tree === false) return ''
  if (typeof tree === 'string' || typeof tree === 'number') return String(tree)
  if (Array.isArray(tree)) return tree.map(text).join('')
  return text(tree.props && tree.props.children)
}

const slot = (tree, s) => all(tree, n => n.props && n.props['data-slot'] === s)


// Each test gets the desktop's local/default routing rather than inheriting a
// previous test's host mutations. Keep the host identity captured by the SDK.
let keepAlive
beforeEach(() => {
  for (const key of Object.keys(host)) delete host[key]
  host.state = { gateways: { get: () => [{ id: 'local', kind: 'local' }] } }
  host.activeConnectionId = () => 'local'
  host.profile = () => 'default'
  // Production retry timers are unref'd; the desktop keeps its event loop alive.
  // Model that lifetime here so awaiting a retry cannot cancel the test process.
  keepAlive = setInterval(() => {}, 1000)
})
afterEach(() => clearInterval(keepAlive))

export { m, host, sleep, render, all, text, slot }
