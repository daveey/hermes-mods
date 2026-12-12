// Shared view, polling, event and presentation constants.

// End Grafana link


export const POLL_MS = 30000
// Push (plugins/throughput dashboard): POST /v1/watch registers the views this window shows (5 min of interest on the
// gateway) and answers the current snapshot with the gateway's `feed` id; the gateway then pushes
// `plugin.throughput.snapshot` once a minute (after its sampler minute) with the throttle and those series. While its
// pushes arrive (the last within PUSH_TRUST_MS) nothing polls; the watch is renewed and the views re-read every
// SAFETY_MS. When pushes stop (or the gateway has no /v1/watch) the POLL_MS reads resume. Nothing runs while hidden.
export const SNAPSHOT_EVENT = 'plugin.throughput.snapshot'
export const PUSH_TRUST_MS = 120000
export const SAFETY_MS = 240000
export const REWATCH_MS = 30000
export const REQUEST_TIMEOUT_MS = 20000 // the hub answers in 0.3-10 s under load
export const STORE_KEY = 'hermes-throughput-view'
export const RANGES = ['1h', '6h', '24h', '7d']
export const UNITS = ['s', 'm', 'h']
const UNIT_S = { s: 1, m: 60, h: 3600 }
export const GROUPS = ['gateway', 'model']
export const DEFAULT_VIEW = { unit: 'm', range: '6h', cache: false, by: 'gateway' }
const PALETTE = ['#7aa2ff', '#3ddc97', '#f0a43a', '#d982f0', '#5fd4e6', '#ef7b7b', '#c9d36a', '#e8a0c8', '#a0e8c8', '#8fb0ff']
const FIXED = { ephemeral: '#9aa0aa', unattributed: '#6b7280' }
const NOREP = 'These gateways don\u2019t report this metric yet (their Board counters arrive with the core token/session counters), so they show \u201c\u2013\u201d, never 0'
const BAR = 'inline-flex h-full items-center gap-1.5 px-1.5 text-[0.6875rem] text-(--ui-text-tertiary) hover:bg-(--chrome-action-hover) hover:text-foreground'
const TB_CHIP = 'hermes-tp-tbchip'
export const TITLEBAR_SPAN = 8 // titlebar cells (8 x 24 px; the core's span cap), left of llm-split (order 50)
export const TOGGLE_EVENT = 'hermes-toggle-throughput'
export const SHOW_EVENT = 'hermes-show-throughput'

// Value Throughput: mirrored captured (+) / lost (-) flow by gateway, rolling net velocity line,
// zero-axis event tick line (hover = rationale, click = human score override), plus cumulative equity curve mode.
const VALUE_GREEN = '#3ddc97'
const VALUE_RED = '#ef4444'
const VALUE_AMBER = '#f59e0b'

export { BAR, FIXED, NOREP, PALETTE, TB_CHIP, UNIT_S, VALUE_AMBER, VALUE_GREEN, VALUE_RED }