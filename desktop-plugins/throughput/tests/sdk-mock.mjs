// Loads plugin.js against React + jsdom + react-query + radix (the Desktop SDK's own building blocks).
// Dependencies: HERMES_DESKTOP_PACKAGE (CI installs them), else ./package.json (npm ci here).
import { createRequire } from 'node:module'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { readModuleGraph } from './module-graph.mjs'
const require = createRequire(process.env.HERMES_DESKTOP_PACKAGE || new URL('./package.json', import.meta.url))
export const React = require('react')
const { JSDOM } = require('jsdom')
const dom = new JSDOM('<html><body></body></html>', { url: 'http://localhost/', pretendToBeVisual: true })
if (typeof dom.window.PointerEvent !== 'function') {
  dom.window.PointerEvent = class PointerEvent extends dom.window.MouseEvent {
    constructor(type, init = {}) {
      super(type, init)
      this.pointerType = init.pointerType ?? 'mouse'
    }
  }
}
for (const key of ['window', 'document', 'HTMLElement', 'Element', 'Node', 'MutationObserver', 'getComputedStyle',
  'CustomEvent', 'NodeFilter', 'HTMLInputElement', 'HTMLButtonElement', 'MouseEvent', 'PointerEvent', 'KeyboardEvent', 'DOMRect'])
  globalThis[key] = dom.window[key]
globalThis.localStorage = dom.window.localStorage
Object.defineProperty(globalThis, 'navigator', { value: dom.window.navigator, configurable: true })
globalThis.IS_REACT_ACT_ENVIRONMENT = true
globalThis.requestAnimationFrame = (callback) => setTimeout(callback, 0)
globalThis.cancelAnimationFrame = clearTimeout
const { createRoot } = require('react-dom/client')
const query = require('@tanstack/react-query')
const { Popover: P, ContextMenu: C, Tooltip } = require('radix-ui')
export { Tooltip }
const sdk = {
  useQuery: query.useQuery,
  useQueryClient: query.useQueryClient,
  STATUSBAR_AREAS: { right: 'statusBar.right' },
  COMPOSER_AREAS: { underside: 'composer.underside' },
  PALETTE_AREA: 'palette',
  host: { state: {} },
  atom: (v) => {
    let cur = v
    return { get: () => cur, set: (next) => { cur = next } }
  },
  cn: (...a) => a.filter(Boolean).join(' '),
  StatusDot: () => null,
  Codicon: () => null,
  DisclosureCaret: () => null,
  Dialog: () => null,
  DialogContent: () => null,
  DialogHeader: () => null,
  DialogTitle: () => null,
  DialogDescription: () => null,
  useValue: (atom) => (atom && typeof atom.get === 'function' ? atom.get() : null),
  Popover: P.Root,
  PopoverTrigger: P.Trigger,
  PopoverContent: React.forwardRef((props, ref) => React.createElement(P.Portal, null, React.createElement(P.Content, { ...props, ref }))),
  ContextMenu: C.Root,
  ContextMenuTrigger: C.Trigger,
  ContextMenuContent: React.forwardRef((props, ref) => React.createElement(C.Portal, null, React.createElement(C.Content, { ...props, ref }))),
  ContextMenuItem: C.Item,
  ContextMenuCheckboxItem: C.CheckboxItem,
  ContextMenuSeparator: C.Separator
}
globalThis.__throughputSdk = sdk
const sdkURL = `data:text/javascript;base64,${Buffer.from(
  Object.keys(sdk).map((k) => `export const ${k}=globalThis.__throughputSdk.${k}`).join(';')
).toString('base64')}`
// Cache by canonical file identity, not source text: diamond imports and later
// loadPlugin calls must observe the same atoms, module state and component types.
const moduleURLs = new Map()
const pluginLoads = new Map()
export function loadPlugin(file = new URL('../plugin.js', import.meta.url)) {
  const key = file instanceof URL ? file.href : pathToFileURL(resolve(file)).href
  if (!pluginLoads.has(key)) pluginLoads.set(key, (async () => {
    const graph = await readModuleGraph(file)
    for (const module of graph.values()) {
      if (moduleURLs.has(module.file)) continue
      let source = module.source
      // Rewrite back-to-front so offsets still refer to the original source.
      for (const dependency of [...module.imports].sort((a, b) => b.start - a.start)) {
        const url = dependency.file ? moduleURLs.get(dependency.file)
          : dependency.specifier === '@hermes/plugin-sdk' ? sdkURL
          : pathToFileURL(require.resolve(dependency.specifier)).href
        if (!url) throw Error(`Missing module URL for ${dependency.specifier}`)
        source = source.slice(0, dependency.start) + JSON.stringify(url) + source.slice(dependency.end)
      }
      source += `\n//# sourceURL=${module.url.href}\n`
      moduleURLs.set(module.file, `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)
    }
    const entry = [...graph.values()].at(-1)
    return import(moduleURLs.get(entry.file))
  })())
  return pluginLoads.get(key)
}
export async function mount(component, { gcTime = 0 } = {}) {
  const container = document.createElement('div')
  document.body.append(container)
  const root = createRoot(container)
  const client = new query.QueryClient({ defaultOptions: { queries: { retry: false, gcTime } } })
  const flush = async () => React.act(async () => { await new Promise((r) => setTimeout(r, 35)) })
  await React.act(async () => root.render(React.createElement(query.QueryClientProvider, { client }, component)))
  await flush()
  return {
    container,
    client,
    flush,
    async click(el, init = {}) {
      if (!el) throw Error('Missing element')
      await React.act(async () => el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, ...init })))
      await flush()
    },
    async event(el, type, init = {}) {
      await React.act(async () => el.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, ...init })))
      await flush()
    },
    async close() {
      await React.act(async () => root.unmount())
      client.clear()
      container.remove()
    }
  }
}
export const button = (label) =>
  [...document.querySelectorAll('button')].find((e) => e.textContent === label || e.getAttribute('aria-label')?.startsWith(label))
