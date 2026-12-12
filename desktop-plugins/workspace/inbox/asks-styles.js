// Focused Inbox styles implementation.
import { C, str } from "./aurora-client.js"

export const WRAP_BTN_STYLE = {
  height: 'auto',
  minHeight: 24,
  maxWidth: '100%',
  flexShrink: 1,
  whiteSpace: 'normal',
  textAlign: 'left',
  lineHeight: 1.3,
  padding: '3px 9px',
  overflowWrap: 'anywhere'
}

export const hintAria = h => h.replace('⌥', 'Alt+').replace('⌘⇧', 'Meta+Shift+').replace('Ctrl+', 'Control+').replace('⏎', 'Enter')

export const SC = {
  card: { maxWidth: 680, margin: '4px 0 8px', fontSize: '0.875rem', lineHeight: 1.45, userSelect: 'text', WebkitUserSelect: 'text' },
  head: { display: 'flex', gap: 6, alignItems: 'baseline', fontSize: '0.75rem', color: C.muted, marginBottom: 8 },
  kind: { color: 'var(--foreground)', fontWeight: 600 },
  summary: { margin: '0 0 10px' },
  label: { fontSize: '0.6875rem', textTransform: 'uppercase', letterSpacing: '0.07em', color: C.muted, marginRight: 8 },
  chat: { display: 'flex', flexDirection: 'column', gap: 8, padding: 12, border: `1px solid ${C.border}`, borderRadius: 12 },
  fold: { alignSelf: 'center', font: 'inherit', fontSize: '0.75rem', color: C.muted, background: 'none', border: `1px dashed ${C.border}`, borderRadius: 12, padding: '2px 12px', cursor: 'pointer' },
  row: me => ({ display: 'flex', gap: 8, maxWidth: '84%', alignSelf: me ? 'flex-end' : 'flex-start' }),
  av: me => ({ flex: 'none', width: 24, height: 24, borderRadius: '50%', display: 'grid', placeItems: 'center', fontSize: '0.6875rem', fontWeight: 700, background: me ? C.accent : 'color-mix(in srgb, var(--foreground) 14%, transparent)', color: me ? 'var(--accent-foreground, white)' : 'var(--foreground)' }),
  bubble: (me, target, draft) => ({
    padding: '6px 11px',
    borderRadius: me ? '14px 14px 4px 14px' : '14px 14px 14px 4px',
    border: draft ? `1px dashed ${C.accent}` : `1px solid ${target ? C.target : me ? 'color-mix(in srgb, var(--accent) 45%, transparent)' : C.border}`,
    boxShadow: target ? `inset 0 0 0 1px ${C.target}` : undefined,
    background: draft ? 'transparent' : me ? 'color-mix(in srgb, var(--accent) 16%, transparent)' : 'color-mix(in srgb, var(--foreground) 5%, transparent)',
    whiteSpace: 'pre-wrap',
    overflowWrap: 'anywhere'
  }),
  bh: { display: 'flex', gap: 8, alignItems: 'center', fontSize: '0.6875rem', color: C.muted, marginBottom: 2 },
  link: { marginLeft: 'auto', color: C.muted, textDecoration: 'none' },
  sec: { margin: '14px 0 6px', fontSize: '0.6875rem', letterSpacing: '0.07em', textTransform: 'uppercase', color: C.muted },
  opt: on => ({ display: 'flex', width: '100%', gap: 10, alignItems: 'flex-start', textAlign: 'left', font: 'inherit', color: 'inherit', border: `1px solid ${on ? C.accent : C.border}`, background: on ? 'color-mix(in srgb, var(--accent) 8%, transparent)' : 'transparent', borderRadius: 10, padding: '8px 12px', cursor: 'pointer', marginBottom: 6, userSelect: 'text', WebkitUserSelect: 'text' }),
  num: on => ({ flex: 'none', width: 20, height: 20, borderRadius: '50%', display: 'grid', placeItems: 'center', fontSize: '0.6875rem', border: `1px solid ${on ? C.accent : C.muted}`, background: on ? C.accent : 'transparent', color: on ? 'var(--accent-foreground, white)' : C.muted }),
  angle: on => ({ display: 'block', fontSize: '0.75rem', fontWeight: 600, color: on ? C.accent : C.muted }),
  count: { flex: 'none', fontSize: '0.6875rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
  why: { marginTop: 12, borderTop: `1px solid ${C.border}`, paddingTop: 8, fontSize: '0.75rem', color: C.muted }
}

export const initial = a => (str(a).replace(/^@/, '')[0] || '?').toUpperCase()

export const shortHandle = a => str(a).replace(/\.bsky\.social$/, '')

export const CAT_ACCENT = {
  tweets: '#0ea5e9',
  decisions: '#8b5cf6',
  handson: '#f59e0b',
  proposals: '#10b981'
}

export const AI_STYLES = {
  page: {
    display: 'flex',
    flexDirection: 'column',
    height: '100%',
    minHeight: 0,
    width: '100%',
    color: 'var(--foreground)',
    background: 'var(--background, transparent)',
    fontSize: '0.8125rem',
    lineHeight: 1.45,
    outline: 'none'
  },
  topBar: {
    display: 'flex',
    flexWrap: 'wrap',
    alignItems: 'center',
    gap: 8,
    padding: '8px 16px',
    borderBottom: `1px solid ${C.border}`
  },
  filterBar: {
    display: 'inline-flex',
    flexWrap: 'wrap',
    alignItems: 'center',
    gap: 5
  },
  pillBtn: active => ({
    display: 'inline-flex',
    alignItems: 'center',
    gap: 5,
    height: 24,
    padding: '0 9px',
    borderRadius: 999,
    fontSize: '0.75rem',
    fontWeight: active ? 600 : 500,
    cursor: 'pointer',
    border: `1px solid ${active ? C.accent : C.border}`,
    background: active ? 'color-mix(in srgb, var(--accent) 14%, transparent)' : 'transparent',
    color: active ? 'var(--foreground)' : C.muted
  }),
  splitWrap: {
    display: 'grid',
    gridTemplateColumns: 'clamp(230px, 32%, 340px) minmax(0, 1fr)',
    flex: 1,
    minHeight: 0,
    overflow: 'hidden'
  },
  queueCol: {
    borderRight: `1px solid ${C.border}`,
    overflowY: 'auto',
    minHeight: 0,
    display: 'flex',
    flexDirection: 'column'
  },
  stageCol: {
    overflowY: 'auto',
    minHeight: 0,
    padding: '20px 24px'
  },
  card: {
    width: '100%',
    maxWidth: 780,
    border: `1px solid ${C.border}`,
    borderRadius: 12,
    padding: '16px 18px',
    background: 'color-mix(in srgb, var(--foreground) 2%, transparent)',
    display: 'flex',
    flexDirection: 'column',
    gap: 12,
    overflowWrap: 'anywhere',
    userSelect: 'text',
    WebkitUserSelect: 'text'
  },
  recommended: {
    padding: '10px 12px',
    borderRadius: 10,
    border: `1px solid color-mix(in srgb, var(--accent) 55%, ${C.border})`,
    background: 'color-mix(in srgb, var(--accent) 9%, transparent)',
    display: 'flex',
    flexDirection: 'column',
    gap: 4
  },
  brief: {
    display: 'grid',
    gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))',
    gap: 12,
    padding: 0
  },
  briefCol: {
    minWidth: 0,
    overflowWrap: 'anywhere'
  },
  briefLabel: {
    fontSize: '0.6875rem',
    fontWeight: 600,
    textTransform: 'uppercase',
    letterSpacing: '0.06em',
    color: C.muted,
    marginBottom: 3
  }
}

export const VET_TONE_COLOR = {
  green: '#22c55e',
  blue: '#3b82f6',
  purple: '#a855f7',
  amber: '#f59e0b',
  red: '#ef4444',
  muted: 'var(--ui-text-secondary, #71717a)'
}

export const DRAWER_CAT_LABELS = {
  all: 'All',
  decisions: 'Decisions & PRs',
  proposals: 'Proposals',
  handson: 'Hands-On',
  tweets: 'Tweets'
}
