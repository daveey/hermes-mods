import { createRequire } from 'node:module'
import { readModuleGraph } from '../../throughput/tests/module-graph.mjs'
import { pathToFileURL } from 'node:url'
const require = createRequire(
  process.env.HERMES_DESKTOP_PACKAGE || new URL('./package.json', import.meta.url)
)
export const React = require('react')
const { JSDOM } = require('jsdom')
const dom = new JSDOM('<html><body></body></html>', {
  url: 'http://localhost/',
  pretendToBeVisual: true
})
for (const key of [
  'window',
  'document',
  'HTMLElement',
  'Element',
  'Node',
  'MutationObserver',
  'getComputedStyle',
  'CustomEvent',
  'NodeFilter',
  'HTMLInputElement',
  'HTMLButtonElement',
  'HTMLSelectElement',
  'HTMLTextAreaElement',
  'MouseEvent',
  'KeyboardEvent',
  'DOMRect'
])
  globalThis[key] = dom.window[key]
globalThis.localStorage = dom.window.localStorage
Object.defineProperty(globalThis, 'navigator', {
  value: dom.window.navigator,
  configurable: true
})
globalThis.IS_REACT_ACT_ENVIRONMENT = true
globalThis.requestAnimationFrame = (callback) => setTimeout(callback, 0)
globalThis.cancelAnimationFrame = clearTimeout
const { createRoot } = require('react-dom/client')
const query = require('@tanstack/react-query')
const { Popover: P, ContextMenu: C } = require('radix-ui')
export const atom = (value) => {
  const listeners = new Set()
  return {
    get: () => value,
    set(v) {
      value = v
      listeners.forEach((f) => f())
    },
    subscribe(f) {
      listeners.add(f)
      return () => listeners.delete(f)
    }
  }
}
export const route = {
  connectionId: 'example',
  mode: 'remote',
  profile: 'alias',
  targetProfile: 'example'
}
export const hubHost = (id = 'example') => ({ state: { gateways: atom([{ id, label: 'Primary hub' }]) } })
export const host = {
  state: {
    gateways: atom([{ id: 'example', label: 'Primary hub' }]),
    connectionId: atom('example'),
    profile: atom('example')
  },
  profileRoutes: async () => [route]
}
const sdk = {
  host,
  useValue: (a) => React.useSyncExternalStore(a.subscribe, a.get, a.get),
  useQuery: query.useQuery,
  useQueryClient: query.useQueryClient,
  STATUSBAR_AREAS: { right: 'statusBar.right' },
  PALETTE_AREA: 'palette',
  StatusDot: ({ tone, ...p }) => React.createElement('span', { 'data-tone': tone, ...p }),
  Popover: P.Root,
  PopoverTrigger: P.Trigger,
  PopoverContent: P.Content,
  ContextMenu: C.Root,
  ContextMenuTrigger: C.Trigger,
  ContextMenuContent: C.Content,
  ContextMenuItem: C.Item,
  ContextMenuSeparator: C.Separator
}
globalThis.__runnersSdk = sdk
const sdkURL = `data:text/javascript;base64,${Buffer.from(
  Object.keys(sdk)
    .map((k) => `export const ${k}=globalThis.__runnersSdk.${k}`)
    .join(';')
).toString('base64')}`
// Cache by canonical file identity: diamond imports and repeated loads share module state.
const moduleURLs = new Map()
export async function loadPlugin(file = new URL('../view.js', import.meta.url)) {
  const graph = await readModuleGraph(file)
  for (const module of graph.values()) {
    if (moduleURLs.has(module.file)) continue
    let source = module.source
    // Rewrite back-to-front so offsets still refer to the original source.
    for (const dependency of [...module.imports].sort((a, b) => b.start - a.start)) {
      const url = dependency.file ? moduleURLs.get(dependency.file)
        : dependency.specifier === '@hermes/plugin-sdk' ? sdkURL
        : pathToFileURL(require.resolve(dependency.specifier)).href
      source = source.slice(0, dependency.start) + JSON.stringify(url) + source.slice(dependency.end)
    }
    source += `\n//# sourceURL=${module.url.href}\n`
    moduleURLs.set(module.file, `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`)
  }
  return import(moduleURLs.get([...graph.values()].at(-1).file))
}
export async function mount(component) {
  const container = document.createElement('div')
  document.body.append(container)
  const root = createRoot(container)
  const client = new query.QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } }
  })
  const flush = async () =>
    React.act(async () => {
      await new Promise((r) => setTimeout(r, 35))
    })
  await React.act(async () =>
    root.render(React.createElement(query.QueryClientProvider, { client }, component))
  )
  await flush()
  return {
    container,
    client,
    flush,
    async click(el) {
      assertElement(el)
      await React.act(async () => el.click())
      await flush()
    },
    async key(el, key, extras = {}) {
      await React.act(async () =>
        el.dispatchEvent(
          new KeyboardEvent('keydown', {
            key,
            bubbles: true,
            cancelable: true,
            ...extras
          })
        )
      )
      await flush()
    },
    async close() {
      await React.act(async () => root.unmount())
      client.clear()
      container.remove()
    }
  }
}
function assertElement(el) {
  if (!el) throw Error('Missing element')
}
