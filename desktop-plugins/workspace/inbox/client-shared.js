import { SIDEBAR_SECTIONS_AREA, atom } from '@hermes/plugin-sdk'
import * as sdk from '@hermes/plugin-sdk'

export const ID = 'inbox'

// Safety net only: pushes (`plugin.inbox.changed`) drive refreshes.
export const POLL_MS = 5 * 60_000

export const LOOPS_POLL_MS = 20_000

export const CHANGED_EVENT = 'plugin.inbox.changed'

export const SESSION_PANEL_CHANGED_EVENT = 'plugin.session-panel.changed'

export const ROUTES_AREA = sdk.ROUTES_AREA || 'routes'

export const TITLEBAR_CENTER_AREA = sdk.TITLEBAR_AREAS?.center || 'titleBar.center'

export const SIDEBAR_SECTIONS = SIDEBAR_SECTIONS_AREA || sdk.SIDEBAR_SECTIONS_AREA || 'sidebar.sections'

export const PANES_AREA = sdk.PANES_AREA || 'panes'

export const PALETTE_AREA = sdk.PALETTE_AREA || 'palette'

export const KEYBINDS_AREA = sdk.KEYBINDS_AREA || 'keybinds'

export const ATTENTION_PATH = '/attention'

export const LOOPS_PATH = '/loops'

export const ROLE_LOG_PATH = '/role-log'

export const NEEDS_YOU_DRAWER_PANE_ID = 'inbox:needs-you-drawer'

export const LANE_DECK_PANE_ID = 'inbox:lane-deck'

export const SESSIONS_PANE_ID = 'sessions'

export const BOTS_PANE_ID = 'hermes-bots:pane'

export const SINGLE_LEFT_PANEL_KEY = 'hermes.inbox.singleLeftPanel.v1'

export const THREE_COL_LAYOUT_HEALED_KEY = 'hermes.inbox.threeColLayoutHealed.v3'

export const LANE_DECK_CHANGED_EVENT = 'hermes-lane-deck-change'

export const FALLBACK_BOOL_ATOM = atom(false)

export const EMPTY_LOOPS_ATOM = atom({ loops: [] })

export const LOCAL = 'local'

export const CATEGORIES = [
  { id: 'all', label: 'All Needs You' },
  { id: 'tweets', label: 'Tweets & Social' },
  { id: 'decisions', label: 'Decisions & PRs' },
  { id: 'handson', label: 'Hands-On / Auth' },
  { id: 'proposals', label: 'Proposals' }
]

export const INBOX_STYLE_ATTR = 'data-hermes-inbox-style'

export const INBOX_REFRESH_EVENT = 'hermes-inbox-refresh'

export const str = v => (typeof v === 'string' ? v : v == null ? '' : String(v))

export const firstLine = v => str(v).split('\n').map(s => s.trim()).find(Boolean) || ''

export const log = (...a) => console.info(`[${ID}]`, ...a)

// ── pure helpers (exported for tests) ───────────────────────────────────────

export function toUnixSec(v) {
  if (typeof v === 'number' && Number.isFinite(v)) return v > 1e11 ? Math.floor(v / 1000) : v
  const s = str(v).trim()
  if (!s) return 0
  if (/^\d+(\.\d+)?$/.test(s)) {
    const n = Number(s)
    return n > 1e11 ? Math.floor(n / 1000) : n
  }
  const ms = Date.parse(s)
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : 0
}

export function ago(sec, nowMs = Date.now()) {
  const t = toUnixSec(sec)
  if (!t) return ''
  const s = Math.max(0, Math.floor(nowMs / 1000 - t))
  if (s < 60) return 'now'
  if (s < 3600) return `${Math.floor(s / 60)}m`
  if (s < 86400) return `${Math.floor(s / 3600)}h`
  return `${Math.floor(s / 86400)}d`
}

/** Short poster label: "cron · Vast idle audit" → "cron". */
export function posterShort(poster) {
  return str(poster).split('·')[0].trim()
}

export const BTN =
  'inline-flex h-6 shrink-0 items-center gap-1 whitespace-nowrap rounded-md border border-(--border) px-2 text-[0.75rem] transition-colors hover:bg-(--chrome-action-hover) disabled:opacity-50'

export const ACCENT = { background: 'var(--accent)', color: 'var(--accent-foreground, white)', borderColor: 'var(--accent)' }

// ── Social Card Thread View ─────────────────────────────────────────────────

export const C = {
  muted: 'var(--ui-text-tertiary, var(--muted-foreground))',
  border: 'var(--border)',
  accent: 'var(--accent)',
  target: '#f0b429'
}
