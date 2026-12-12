// Split from session-panel/view.js: render
import { routeKey, validModel } from './aurora-projection.js'
import { jsx, jsxs } from 'react/jsx-runtime'
import * as sdk from '@hermes/plugin-sdk'
import { ACCENT_FILL, ACCENT_TEXT, ALERT_TEXT, AskReplyDisclosure, CountSquare, DELIVERY_COLOR, DEPLOY_COLOR, DirectiveComposer, LaneControl, MODEL_SECTIONS, PANEL_CSS, ResolveNoteBox, SECTION_COLOR, STATE_LABEL, aiDiamondSvg, askLinkBtn, bodyStyle, boundAsk, box, clamp, clockRow, companionFrame, deliveryWait, detectSessionLane, expireDiagnostics, expireNativeWaits, formatClockText, formatEventClock, formatWaitSummary, frameStyle, ghostBtn, isDeferredWait, isDirectlyDeferred, keepTextSelectable, modelAsks, modelFreshness, modelSmall, muted, pill, pipCategory, plain, renderWaitEta, rowAnomaly, rowMenuItems, str, waitCategory, waitColor } from './base.js'
import { isAuroraAction } from './decisions.js'

export function renderModel(model, { onChoose, onReply, onRetry, onAction, onResolve, onResolveBatch, onOpenLoop = null, onAddIdea = null, operatorRoute = null, panelHealth = null, expandedKeys = null, onToggleExpand = null, resolvingKeys = null, filterMode = 'all', onFilterChange = null, decisionStatus = () => null, onCheck, collapsed = false, onToggle, now = Date.now() / 1000, vouched = null, currentSession = null, companion = null } = {}) {
  if (!validModel(model)) return companionFrame(companion)
  model = expireNativeWaits(expireDiagnostics(model, now), now, vouched)
  // Spec: hidden when there is neither open work nor finished history.
  if (!MODEL_SECTIONS.some(([section]) => model.sections[section].length)) return companionFrame(companion)
  // Asks this render actually draws with their options (exact owner/request/revision), for the companion.
  const drawn = {}
  const freshness = modelFreshness(model, { now, vouched })
  const status = freshness.stale ? null : model.header.status
  const hasHeader = status || model.header.source === 'derived'
  const state = !freshness.stale && hasHeader ? str(model.header.state) : 'unknown'
  // Vouch exclusion/TTL expiry remove current trust, not the last backend-authored state.
  // This is historical display only: effective state/stripe stay unknown/neutral. Never
  // describe a missing or future source clock as a successful sync (including "0s ago").
  const dated = Number.isFinite(freshness.age) && freshness.age >= 0 && model.freshness?.computed_at > 0
  const lastSeen = freshness.stale && dated && model.header.source && str(model.header.state) && model.header.state !== 'unknown'
  const ageText = dated ? formatClockText([{ timestamp: model.freshness.computed_at, format: 'elapsed' }], now) : null
  const structuredWaiting = model.sections.waiting.some(row => row.blocker)
  const label = freshness.stale
    ? structuredWaiting ? lastSeen ? str(model.header.label) || model.header.state : 'status unknown (stale)' : lastSeen ? `${str(model.header.label) || model.header.state} · synced ${ageText} ago` : `status unknown (stale${ageText === null ? '' : ` · ${ageText} old`})`
    : hasHeader ? str(model.header.label) || state : 'unknown'
  const stripe = freshness.stale ? 'none' : model.header.attention === 'triage_overdue' ? 'stuck' : status?.presentation?.stripe || 'attention'
  // Presentation palette only: no local activity/count/kind classification.
  const statusColor = { done: 'var(--color-emerald-500)', stuck: 'var(--color-red-500)', attention: 'var(--color-amber-500)',
    blocked: 'var(--color-zinc-400)', waiting: hasHeader && model.header.wait_kind ? waitColor(model.header) : 'var(--color-zinc-400)', none: 'var(--muted-foreground)' }[stripe]
  const details = row => row.details?.length > 0 && jsxs('details', { 'data-ask-details': '', style: { ...modelSmall, ...muted, flex: 1, minWidth: 0 }, children: [
    jsx('summary', { style: { fontSize: 11.5 }, children: 'Details' }),
    ...row.details.map((text, i) => jsx('div', { style: { whiteSpace: 'pre-wrap', marginTop: 4, fontSize: 11.5 }, children: text }, i))
  ] })
  // A line row's own card opens by double-clicking its state square, so its links skip that action.
  const ownCard = row => row.actions.find(action => action.kind === 'open_card' && str(action.target?.id) === str(row.id))
  // Card/dependency/session opens live in the row's right-click menu (rowMenuItems); only an ask row keeps its own
  // Open card button, and web links (CI, PR) stay buttons.
  const openLinks = (row, ...skip) => row.actions.filter(action => !skip.includes(action) && ((action.kind === 'open_card' && action === ownCard(row)) || (action.kind === 'open_working_session' && str(action.target?.id)) || (action.kind === 'open_url' && /^https?:\/\//.test(str(action.url))))).map((action, i) => jsx('button', { type: 'button', 'data-open-card': action.kind === 'open_card' ? '' : undefined, 'data-open-working-session': action.kind === 'open_working_session' ? '' : undefined, 'data-open-url': action.kind === 'open_url' ? '' : undefined,
    style: { ...askLinkBtn, fontSize: 11.5, whiteSpace: 'nowrap', cursor: onAction ? 'pointer' : 'default' }, disabled: !onAction, onClick: () => onAction?.(row, action), children: action.label }, `open${i}`))
  // Right-click menu: Open session / Open card / Open dependency. Absent SDK menu (older host) = no menu.
  const withMenu = (row, element) => {
    const { ContextMenu, ContextMenuTrigger, ContextMenuContent, ContextMenuItem } = sdk
    if (!onAction || !ContextMenu || !ContextMenuTrigger || !ContextMenuContent || !ContextMenuItem) return element
    const items = rowMenuItems(row, currentSession)
    if (!items.some(item => item.action)) return element
    return jsxs(ContextMenu, { children: [
      jsx(ContextMenuTrigger, { asChild: true, children: element }),
      jsx(ContextMenuContent, { 'data-row-menu': row.key, children: items.map(item => jsx(ContextMenuItem, {
        'data-row-menu-item': item.key, disabled: !item.action, onSelect: () => item.action && onAction(row, item.action), children: item.label }, item.key)) })
    ] }, row.key)
  }
  // Non-terminal blocked / red / stopped cards always expose direct Release & Archive overrides.
  const isBlockedOrStoppedCard = (row, section) => {
    if (section === 'done' || !str(row?.id)) return false
    const st = str(row.status)
    return (row.source === 'card' || row.kind === 'card' || row.kind === 'overdue') && (
      section === 'stuck' || section === 'needs_you' || st === 'blocked' || st === 'triage' || st === 'scheduled'
      || row.attention === 'triage_overdue' || row.kind === 'overdue'
    )
  }
  const isFinishedOutcomeCard = row => str(row?.status) === 'done' || row?.reason === 'unsuccessful_outcome'
  const cardTarget = row => ownCard(row)?.target || row.actions?.find(a => a.target?.id)?.target || { id: row.id, gateway: row.gateway, profile: row.profile, board: row.board }
  const operatorButtons = (row, section) => {
    if (!onAction || !isBlockedOrStoppedCard(row, section)) return []
    const target = cardTarget(row)
    if (isFinishedOutcomeCard(row)) {
      return [
        jsx('button', { type: 'button', 'data-operator-dismiss': row.id,
          title: 'Mark this completed card outcome as resolved/acknowledged',
          style: { ...ghostBtn, fontSize: 11.5, padding: '2px 8px', whiteSpace: 'nowrap', cursor: 'pointer' },
          onClick: () => onAction(row, { kind: 'operator_dismiss_outcome', target }), children: 'Dismiss' }, 'op-dismiss'),
        jsx('button', { type: 'button', 'data-operator-archive': row.id,
          style: { ...ghostBtn, fontSize: 11.5, padding: '2px 8px', whiteSpace: 'nowrap', cursor: 'pointer' },
          onClick: () => onAction(row, { kind: 'operator_archive', target }), children: 'Archive' }, 'op-archive'),
      ]
    }
    return [
      jsx('button', { type: 'button', 'data-operator-release': row.id,
        style: { ...ghostBtn, fontSize: 11.5, padding: '2px 8px', whiteSpace: 'nowrap', cursor: 'pointer' },
        onClick: () => onAction(row, { kind: 'operator_release', target }), children: 'Release' }, 'op-release'),
      jsx('button', { type: 'button', 'data-operator-archive': row.id,
        style: { ...ghostBtn, fontSize: 11.5, padding: '2px 8px', whiteSpace: 'nowrap', cursor: 'pointer' },
        onClick: () => onAction(row, { kind: 'operator_archive', target }), children: 'Archive' }, 'op-archive'),
    ]
  }
  const rowHealthFor = row => panelHealth?.rows?.[row?.key] || null
  const isExpanded = key => !!(expandedKeys && (typeof expandedKeys.has === 'function' ? expandedKeys.has(key) : expandedKeys.includes?.(key)))
  const isResolving = key => !!(resolvingKeys && (typeof resolvingKeys.has === 'function' ? resolvingKeys.has(key) : resolvingKeys.includes?.(key)))

  const handleRowToggle = key => {
    if (!onToggleExpand) return
    if (typeof window !== 'undefined' && window.getSelection?.()?.toString()) return
    onToggleExpand(key)
  }

  const resolveDiamondBtn = (row, section, anom) => {
    if (section === 'done' || !onResolve) return null
    const resolving = isResolving(row.key)
    const urgent = anom.state !== 'ok' || section === 'stuck' || section === 'needs_you'
    return jsx('button', {
      type: 'button',
      'data-resolve-in-session': row.id || row.key,
      ...(resolving ? { 'data-resolving': '' } : {}),
      disabled: resolving,
      title: resolving ? 'Resolving in session…' : 'Resolve in session — ask this session to inspect this card and do what it thinks is best',
      'aria-label': resolving ? 'Resolving in session' : 'Resolve in session',
      onClick: e => { e.stopPropagation(); onResolve(row, { section, note: '' }) },
      style: {
        width: 22, height: 22, padding: 0, borderRadius: 5, border: 0, flex: 'none',
        display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
        background: resolving || urgent ? `color-mix(in srgb, ${ACCENT_FILL} 12%, transparent)` : 'transparent',
        color: resolving || urgent ? ACCENT_TEXT : 'var(--muted-foreground)',
        cursor: resolving ? 'default' : 'pointer', transition: 'background 120ms, color 120ms'
      },
      children: aiDiamondSvg()
    })
  }

  const healthBadges = (row, anom) => {
    const resolving = isResolving(row.key)
    const badges = []
    if (resolving) {
      badges.push(jsx('span', {
        'data-resolving-badge': '',
        style: { fontSize: 10, fontWeight: 600, color: ACCENT_TEXT, border: `1px solid color-mix(in srgb, ${ACCENT_FILL} 45%, transparent)`, background: `color-mix(in srgb, ${ACCENT_FILL} 10%, transparent)`, borderRadius: 3, padding: '0 5px', whiteSpace: 'nowrap' },
        children: 'Resolving in session…'
      }, 'resolving'))
    } else if (anom.label && anom.state !== 'ok') {
      const col = anom.severity === 'error' ? ALERT_TEXT : SECTION_COLOR.waiting
      const glyph = anom.state === 'looping' ? '↻ ' : '⚠ '
      badges.push(jsx('span', {
        'data-health-badge': anom.state,
        style: { fontSize: 10, fontWeight: 600, color: col, border: `1px solid color-mix(in srgb, ${col} 50%, transparent)`, background: `color-mix(in srgb, ${col} 10%, transparent)`, borderRadius: 3, padding: '0 5px', whiteSpace: 'nowrap' },
        children: `${glyph}${anom.label}`
      }, 'health'))
    }
    if (row.transitively_stuck === true && anom.state === 'warn') {
      for (const root of Array.isArray(row.stuck_roots) ? row.stuck_roots : []) {
        if (!root?.id || !Number.isInteger(root.waiting_count) || root.waiting_count < 1) continue
        badges.push(jsx('span', {
          'data-stuck-root': root.id,
          title: 'Distinct waiting cards in this panel snapshot; not a global total',
          style: { color: SECTION_COLOR.waiting, fontSize: 10, whiteSpace: 'normal' },
          children: `${root.waiting_count} waiting behind ${root.id} (this panel)`
        }, `root:${root.gateway}:${root.profile}:${root.board}:${root.id}`))
      }
    }
    if (anom.attempts.length > 1) {
      badges.push(jsx('span', {
        'data-attempt-sparkline': '',
        title: `Recent attempts (${anom.attempts.length}): ${anom.attempts.join(', ')}`,
        style: { display: 'inline-flex', alignItems: 'center', gap: 2, padding: '2px 4px', borderRadius: 3, border: '1px solid var(--border)', flex: 'none' },
        children: anom.attempts.map((a, i) => jsx('span', {
          'aria-hidden': true,
          style: { width: 4, height: 8, borderRadius: 1, background: a === 'fail' ? ALERT_TEXT : a === 'warn' ? SECTION_COLOR.waiting : a === 'ok' ? SECTION_COLOR.ready : DELIVERY_COLOR }
        }, i))
      }, 'spark'))
    }
    return badges
  }

  const askRow = (row, hidden = false) => {
    const bound = boundAsk(row)
    if (bound && !hidden) drawn[bound] = row.request_revision
    const status = decisionStatus(row)
    const auroraAction = (row.actions || []).find(isAuroraAction)
    const enabled = option => !!onChoose && !!option.choice_id && !status?.locked && (
      (!!auroraAction && !!(auroraAction.ask_id || auroraAction.card_id || row.ask_id || row.card_id || row.request_id))
      || (!!row.request_id && row.actions.some(a => a.kind === 'decide' && a.owner && a.request_id === row.request_id && a.revision === row.request_revision))
    )
    const decision = row.options.length > 0
    const canReply = !!onReply && !!auroraAction && !status?.locked && !!(auroraAction.ask_id || auroraAction.card_id || row.ask_id || row.card_id || row.request_id)
    const fallbackOps = !decision ? operatorButtons(row, 'needs_you') : []
    const links = openLinks(row)
    const askSection = row.kind === 'overdue' ? 'stuck' : 'needs_you'
    const askAnom = rowAnomaly(row, askSection, now, false, rowHealthFor(row))
    const askDiamond = resolveDiamondBtn(row, 'needs_you', askAnom)
    const askBadges = healthBadges(row, askAnom)
    const rawAskKind = str(row.ask_kind).toLowerCase()
    const askBadgeLabel = row.kind === 'overdue'
      ? 'Parked too long · decide'
      : ['approval', 'pr_approval'].includes(rawAskKind)
        ? 'APPROVAL'
        : (rawAskKind === 'decision' || (decision && !['action', 'physical_step', 'user_terminal'].includes(rawAskKind)))
          ? 'DECISION'
          : 'ACTION NEEDED'
    const showOnlyYou = !!row.only_you && plain(row.only_you) !== plain(row.situation)
    const hasFooter = !!(row.details?.length > 0 || canReply || fallbackOps.length > 0 || links.length > 0)
    return withMenu(row, jsxs('article', { 'data-panel-row': row.key, 'data-ask-row': row.source, 'data-ask-binding': bound || undefined,
      style: { border: '1px solid var(--border)', borderLeft: `3px solid ${SECTION_COLOR.needs_you}`, borderRadius: 8, padding: '8px 10px', marginBottom: 6, minWidth: 0, display: 'grid', gap: 6, background: 'color-mix(in srgb, var(--card, transparent) 50%, transparent)' }, children: [
      jsxs('div', { style: { display: 'flex', alignItems: 'center', gap: 6, minWidth: 0, flexWrap: 'wrap' }, children: [
        jsx('span', { 'data-ask-kind': '', style: { fontSize: 10, fontWeight: 700, letterSpacing: 0.45, textTransform: 'uppercase', color: ALERT_TEXT, border: `1px solid color-mix(in srgb, ${ALERT_TEXT} 45%, transparent)`, background: `color-mix(in srgb, ${ALERT_TEXT} 10%, transparent)`, borderRadius: 999, padding: '1px 7px', whiteSpace: 'nowrap' }, children: askBadgeLabel }),
        ...askBadges,
        jsxs('span', { style: { marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 6, minWidth: 0 }, children: [
          row.id && (row.source === 'card' && ownCard(row) && onAction
            ? jsx('button', { type: 'button', 'data-ask-card': '', 'data-card-link': '', title: 'Open card', onClick: () => onAction(row, ownCard(row)), style: { ...askLinkBtn, fontSize: 10.5, fontFamily: 'var(--font-mono, ui-monospace, monospace)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', minWidth: 0 }, children: row.id })
            : jsx('span', { 'data-ask-card': '', style: { ...muted, fontSize: 10.5, fontFamily: 'var(--font-mono, ui-monospace, monospace)', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', minWidth: 0 }, children: row.source === 'card' ? row.id : 'question' })),
          askDiamond
        ] })
      ] }),
      jsx('strong', { 'data-ask-title': '', style: { fontWeight: 600, fontSize: 13.5, lineHeight: 1.35, overflowWrap: 'anywhere' }, children: plain(row.title) || row.id }),
      row.detail && jsx('div', { style: { ...modelSmall, ...muted }, children: row.detail }),
      row.decision?.text && jsx('div', { 'data-decision-status': row.decision.request_id || '', role: 'status', style: { ...muted, overflowWrap: 'anywhere' }, children: row.decision.text }),
      row.situation && jsx('div', { 'data-ask-situation': '', title: row.situation, style: { ...modelSmall, fontSize: 12, lineHeight: 1.45, ...clamp(3) }, children: row.situation }),
      showOnlyYou && jsx('div', { 'data-ask-only-you': '', style: { fontSize: 11.5, lineHeight: 1.4, color: 'var(--muted-foreground)', padding: '3px 7px', borderRadius: 5, background: 'color-mix(in srgb, var(--foreground) 4%, transparent)', overflowWrap: 'anywhere' }, children: row.only_you }),
      decision && jsx('div', { 'data-ask-options': '', style: { display: 'grid', gap: 5 }, children: row.options.map(option => {
        const rec = !!option.recommended, on = enabled(option)
        return jsxs('button', { type: 'button', 'data-choice-letter': option.letter, ...(rec ? { 'data-recommended-row': '' } : {}), disabled: !on,
          'aria-label': `Choose option ${option.letter}: ${option.name}`, onClick: () => onChoose?.(row, option),
          style: { textAlign: 'left', font: 'inherit', color: 'inherit', border: `1px solid ${rec ? ACCENT_FILL : 'var(--border)'}`, borderRadius: 6, padding: '6px 9px',
            background: rec ? `color-mix(in srgb, ${ACCENT_FILL} 9%, transparent)` : 'transparent', display: 'grid', gridTemplateColumns: '20px minmax(0,1fr) auto', columnGap: 8, alignItems: 'center', cursor: on ? 'pointer' : 'default', minWidth: 0 }, children: [
          jsx('span', { 'data-option-badge': '', 'aria-hidden': true, style: { width: 20, height: 20, borderRadius: 999, display: 'grid', placeItems: 'center', fontSize: 11, fontWeight: 700, background: rec ? ACCENT_FILL : 'color-mix(in srgb, var(--foreground) 12%, transparent)', color: rec ? '#fff' : 'var(--foreground)' }, children: option.letter }),
          jsxs('span', { style: { minWidth: 0 }, children: [
            jsxs('span', { style: { display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }, children: [
              jsx('strong', { 'data-option-label': '', style: { fontWeight: 600, fontSize: 12.5 }, children: option.name }),
              option.cost_estimate && jsx('span', { 'data-option-cost': '', style: pill('var(--muted-foreground)'), children: option.cost_estimate }),
              rec && jsx('span', { style: pill(ACCENT_TEXT), children: 'Recommended' })
            ] }),
            jsx('span', { 'data-option-detail': '', title: option.detail || undefined, style: { display: option.detail ? 'block' : 'none', fontSize: 11.5, lineHeight: 1.4, marginTop: 1, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', color: 'var(--muted-foreground)' }, children: option.detail }),
            rec && option.reason && jsx('span', { 'data-option-reason': '', style: { display: 'block', fontSize: 11.5, lineHeight: 1.4, marginTop: 2, color: ACCENT_TEXT }, children: `Why: ${option.reason}` })
          ] }),
          jsx('span', { 'aria-hidden': true, style: { ...ghostBtn, minHeight: 23, padding: '1px 8px', fontSize: 11.5, alignSelf: 'center', display: 'inline-flex', alignItems: 'center', ...(rec ? { background: ACCENT_FILL, borderColor: ACCENT_FILL, color: '#fff', fontWeight: 600 } : {}) }, children: `Choose ${option.letter}` })
        ] }, option.letter)
      }) }),
      row.source === 'card' && !row.request_id && !auroraAction && decision && jsx('div', { role: 'status', style: { ...muted, fontSize: 11 }, children: 'Answer unavailable until the exact owner ask is mirrored. Open the card for details.' }),
      status?.text && jsx('div', { role: 'status', style: { ...modelSmall, color: status.locked ? 'var(--foreground)' : ALERT_TEXT }, children: status.text }),
      status?.locked && (onCheck || (status.auroraRetry && onRetry)) && jsxs('div', { style: { display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }, children: [
        status.auroraRetry && onRetry && jsx('button', { type: 'button', 'data-retry-aurora': '', style: { ...ghostBtn, cursor: 'pointer' }, onClick: () => onRetry(row), children: 'Retry safely' }),
        onCheck && jsx('button', { type: 'button', style: { ...ghostBtn, cursor: 'pointer' }, onClick: () => onCheck(row), children: status.retry ? 'Retry decision' : 'Check status' })
      ] }),
      hasFooter && jsxs('div', { 'data-ask-footer': '', style: { display: 'flex', alignItems: 'center', gap: 10, minWidth: 0, flexWrap: 'wrap', paddingTop: 1 }, children: [
        details(row),
        canReply && jsx(AskReplyDisclosure, { disabled: !!status?.locked, onSubmit: text => onReply(row, text) }),
        ...fallbackOps,
        ...links
      ] })
    ] }, row.key))
  }

  const rowDrawer = (row, section, anom) => {
    if (!isExpanded(row.key) || section === 'done') return null
    const own = ownCard(row)
    const b = row.blocker
    const url = /^https?:\/\//.test(str(b?.url)) ? b.url : (row.actions || []).find(a => a.kind === 'open_url' && /^https?:\/\//.test(str(a.url)))?.url || null
    const directlyDeferred = section === 'waiting' && isDirectlyDeferred(row, now)
    const canActCard = !!onAction && !!str(row?.id) && (row.source === 'card' || row.kind === 'card' || row.kind === 'overdue' || !!own)
    const target = cardTarget(row)
    return jsxs('div', {
      'data-row-drawer': row.key,
      onClick: e => e.stopPropagation(),
      style: {
        margin: '2px 4px 6px 20px', padding: '8px 10px', borderRadius: 6,
        border: '1px solid var(--border)', background: 'color-mix(in srgb, var(--foreground) 3%, transparent)',
        fontSize: 11.5, display: 'grid', gap: 6
      },
      children: [
        anom.recentEvents.length > 0 && jsxs('div', { style: { display: 'grid', gap: 3 }, children: [
          jsx('div', { style: { fontSize: 10.5, fontWeight: 600, textTransform: 'uppercase', letterSpacing: 0.4, ...muted }, children: 'Recent events' }),
          ...anom.recentEvents.map((ev, i) => jsxs('div', { style: { display: 'flex', alignItems: 'baseline', gap: 6, minWidth: 0 }, children: [
            ev.at && jsx('span', { style: { fontFamily: 'var(--font-mono, ui-monospace, monospace)', fontSize: 10.5, ...muted, flex: 'none' }, children: formatEventClock(ev.at) }),
            jsx('span', { 'aria-hidden': true, style: { width: 5, height: 5, borderRadius: '50%', flex: 'none', alignSelf: 'center', background: ev.kind === 'warn' ? SECTION_COLOR.waiting : ev.kind === 'ok' ? SECTION_COLOR.ready : 'var(--muted-foreground)' } }),
            jsx('span', { style: { minWidth: 0, overflowWrap: 'anywhere' }, children: ev.summary })
          ] }, i))
        ] }),
        onResolve && jsx(ResolveNoteBox, {
          resolving: isResolving(row.key),
          onResolve: note => onResolve(row, { section, note })
        }),
        jsxs('div', { style: { display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center', paddingTop: 2 }, children: [
          canActCard && isFinishedOutcomeCard(row) && jsx('button', { type: 'button', 'data-drawer-dismiss': row.id,
            title: 'Mark this completed card outcome as resolved/acknowledged',
            style: { ...ghostBtn, minHeight: 22, fontSize: 11, padding: '1px 8px', cursor: 'pointer' },
            onClick: () => onAction(row, { kind: 'operator_dismiss_outcome', target }), children: 'Dismiss' }),
          canActCard && !isFinishedOutcomeCard(row) && directlyDeferred && jsx('button', { type: 'button', 'data-drawer-undefer': row.id,
            style: { ...ghostBtn, minHeight: 22, fontSize: 11, padding: '1px 8px', cursor: 'pointer', borderColor: SECTION_COLOR.waiting, color: SECTION_COLOR.waiting },
            onClick: () => onAction(row, { kind: 'operator_undefer', target }), children: 'Undefer' }),
          canActCard && !isFinishedOutcomeCard(row) && !directlyDeferred && jsx('button', { type: 'button', 'data-drawer-release': row.id,
            style: { ...ghostBtn, minHeight: 22, fontSize: 11, padding: '1px 8px', cursor: 'pointer' },
            onClick: () => onAction(row, { kind: 'operator_release', target }), children: 'Release to ready' }),
          url && onAction && jsx('button', { type: 'button', 'data-drawer-open-url': '',
            style: { ...ghostBtn, minHeight: 22, fontSize: 11, padding: '1px 8px', cursor: 'pointer', color: askLinkBtn.color },
            onClick: () => onAction(row, { kind: 'open_url', url, label: 'Open blocker' }), children: `Open ${b?.kind || 'link'} ↗` }),
          own && onAction && jsx('button', { type: 'button', 'data-drawer-open-card': row.id,
            style: { ...ghostBtn, minHeight: 22, fontSize: 11, padding: '1px 8px', cursor: 'pointer' },
            onClick: () => onAction(row, own), children: 'Open card' }),
          canActCard && jsx('button', { type: 'button', 'data-drawer-archive': row.id,
            style: { ...ghostBtn, minHeight: 22, fontSize: 11, padding: '1px 8px', cursor: 'pointer', marginLeft: 'auto', borderColor: `color-mix(in srgb, ${ALERT_TEXT} 45%, transparent)`, color: ALERT_TEXT },
            onClick: () => onAction(row, { kind: 'operator_archive', target }), children: 'Archive' })
        ] })
      ]
    })
  }

  // Structured waits never parse the compatibility prose; it remains available in the tooltip.
  const waitingRow = (row, isNestedChild = false) => {
    const b = row.blocker, own = ownCard(row), title = plain(row.title) || row.id
    const historical = !!b.last_known
    const displayNow = historical && Number.isFinite(model.freshness?.computed_at) && model.freshness.computed_at <= now ? model.freshness.computed_at : now
    // Producer-unknown/expired execution evidence (structured last_known from the reducer) is not a live run; client
    // feed-lag expiry alone (client_stale) keeps the running facts (t_ac5b75b41785415c).
    const runUnknown = b.kind === 'RUNNING' && !!b.last_known && !b.client_stale
    const deferred = !runUnknown && isDeferredWait(row, displayNow)
    const anom = rowAnomaly(row, 'waiting', displayNow, deferred, rowHealthFor(row))
    const compactNestedCard = isNestedChild && b.kind === 'CARD' && !historical && !deferred && anom.state === 'ok'
    const color = historical ? 'var(--muted-foreground)' : deferred ? SECTION_COLOR.waiting : b.kind === 'YOU' ? ALERT_TEXT : b.kind === 'DEPLOY' ? DEPLOY_COLOR
      : ['AGENT', 'RUNNING'].includes(b.kind) ? SECTION_COLOR.running : ['CI', 'PR', 'TIMER', 'CARD'].includes(b.kind) ? DELIVERY_COLOR : SECTION_COLOR.waiting
    const statusColor = historical ? color : ({failed: ALERT_TEXT, overdue: ALERT_TEXT, passed: SECTION_COLOR.ready, succeeded: SECTION_COLOR.ready, merged: SECTION_COLOR.ready, approved: SECTION_COLOR.ready}[b.status?.word] || color)
    const age = timestamp => Number.isFinite(timestamp) && timestamp > 0 && timestamp <= now
      ? formatClockText([{ timestamp, format: 'elapsed' }], displayNow) : '—'
    const ageColor = historical ? 'var(--muted-foreground)' : anom.severity === 'error' ? ALERT_TEXT : anom.severity === 'warning' ? SECTION_COLOR.waiting : 'var(--foreground)'
    const status = b.status || {}, statusText = status.clock_text?.text
      ? formatClockText(status.clock_text.text, displayNow) : status.text || null
    const hover = [title, row.detail, ...(row.details || [])].filter(Boolean).join('\n')
    const url = /^https?:\/\//.test(str(b.url)) ? b.url : null
    const action = url && ((row.actions || []).find(a => a.kind === 'open_url' && a.url === url) || {kind: 'open_url', url, label: 'Open blocker'})
    const token = { minWidth: 0, overflowWrap: 'anywhere' }
    const checks = b.checks
    const canUndefer = !runUnknown && isDirectlyDeferred(row, displayNow) && !!onAction && !!str(row?.id) && (row.source === 'card' || row.kind === 'card' || !!own)
    const diamond = resolveDiamondBtn(row, 'waiting', anom)
    const badges = healthBadges(row, anom)
    const accentBorder = !historical && anom.state !== 'ok' ? `2px solid ${anom.severity === 'error' ? ALERT_TEXT : SECTION_COLOR.waiting}` : undefined
    return withMenu(row, jsxs('article', { 'data-panel-row': row.key, 'data-line-row': '', 'data-waiting-row': b.kind,
      'data-deferred': deferred ? '' : undefined,
      'data-last-known': historical ? '' : undefined, title: hover,
      onClick: onToggleExpand ? () => handleRowToggle(row.key) : undefined,
      style: { display: 'grid', gridTemplateColumns: diamond ? '12px minmax(0,1fr) 64px 22px' : '12px minmax(0,1fr) 64px', columnGap: 8, rowGap: 2, alignItems: 'start', padding: accentBorder ? '3px 4px 3px 6px' : '3px 4px', borderLeft: accentBorder, fontSize: 13, minWidth: 0, cursor: onToggleExpand ? 'pointer' : undefined }, children: [
      jsx('span', { 'aria-hidden': true, 'data-row-pip': 'waiting', 'data-wait-kind': row.wait_kind || undefined, 'data-wait-category': waitCategory(row) || undefined,
        ...(own ? { 'data-open-own-card': '', title: 'Double-click to open card', onDoubleClick: e => { e.stopPropagation(); onAction?.(row, own) } } : {}),
        style: { ...box('waiting', row), ...(historical ? { border: `1.5px dashed ${waitColor(row)}` } : {}), justifySelf: 'center', marginTop: 5, ...(own && onAction ? {cursor: 'pointer'} : {}) } }),
      jsxs('div', { style: { minWidth: 0, display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '2px 6px' }, children: [
        jsx('strong', { 'data-ask-title': '', title: hover, style: { minWidth: 0, fontWeight: 400, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: '100%' }, children: title }),
        ...badges
      ] }),
      jsxs('span', { 'data-wait-age': '', style: { gridColumn: 3, gridRow: '1 / 3', textAlign: 'right', color: ageColor, fontWeight: anom.state !== 'ok' && !historical ? 600 : 400, fontVariantNumeric: 'tabular-nums', fontSize: 13, minWidth: 0 }, children: [
        jsx('span', { style: {display: 'block'}, children: age(b.kind === 'RUNNING' ? status.since : row.waiting_since) }),
        jsx('span', { style: {display: 'block', fontSize: 10.5, ...muted}, children: b.kind === 'RUNNING' ? (runUnknown ? 'last known' : 'running') : deferred ? 'deferred' : compactNestedCard ? 'queued' : 'waiting' })] }),
      diamond && jsx('span', { style: { gridColumn: 4, gridRow: '1 / 3', display: 'inline-flex', alignItems: 'flex-start', justifyContent: 'center', paddingTop: 1 }, children: diamond }),
      jsxs('div', { 'data-row-detail': '', 'data-blocker-line': '', style: { ...muted, gridColumn: 2, gridRow: 2, display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '3px 7px', minWidth: 0, fontVariantNumeric: 'tabular-nums' }, children: [
        jsx('span', { 'data-blocker-kind': '', 'data-deferred-badge': deferred ? '' : undefined, style: {fontSize: 10, fontWeight: 600, color, border: '1px solid currentColor', borderRadius: 3, padding: '0 4px', ...(deferred && !historical ? { background: 'color-mix(in srgb, #d29922 14%, transparent)' } : {})}, children: runUnknown ? 'UNKNOWN' : deferred ? 'DEFERRED' : b.kind }),
        ...(compactNestedCard ? [jsx('span', { 'data-blocker-target': '', style: token, children: 'queued behind parent' })] : [
        jsx('span', { 'data-blocker-target': '', style: token, children: b.target?.label }),
        jsxs('span', { 'data-blocker-status': '', style: {...token, display: 'inline-flex', alignItems: 'baseline', flexWrap: 'wrap', gap: 4}, children: [
          jsx('span', { 'data-blocker-dot': historical ? 'hollow' : 'solid', 'aria-hidden': true, style: {display: 'inline-block', width: 6, height: 6, borderRadius: '50%', border: `1px solid ${statusColor}`, background: historical ? 'transparent' : statusColor, flex: 'none'}, children: null }),
          jsx('span', { children: statusText || (runUnknown && status.word ? `status unknown · last known: ${status.word}` : status.word) || 'unknown' }),
          !statusText && Number.isFinite(status.since) && jsx('span', { 'data-blocker-age': '', style: {color}, children: age(status.since) })] }),
        checks && jsxs('span', { 'data-blocker-checks': '', style: {...token, display: 'inline-flex', flexWrap: 'wrap', alignItems: 'center', gap: 4}, children: [
          jsx('span', { 'data-check-meter': '', role: 'img', 'aria-label': `${checks.passed} passed, ${checks.failed} failed, ${checks.running} running of ${checks.total} checks`, style: {display: 'inline-flex', flexWrap: 'wrap', gap: 2, maxWidth: '100%'}, children: Array.from({length: Math.min(40, Math.max(0, checks.total))}, (_, i) => {
            const n = i * Math.max(1, checks.total) / Math.min(40, Math.max(1, checks.total))
            return jsx('span', { 'aria-hidden': true, style: {width: 5, height: 8, borderRadius: 1, background: n < checks.passed ? SECTION_COLOR.ready : n < checks.passed + checks.failed ? ALERT_TEXT : n < checks.passed + checks.failed + checks.running ? DELIVERY_COLOR : 'var(--border, #30363d)'} }, i)
          }) }),
          jsx('span', {children: `${checks.passed}/${checks.total}`}),
          checks.failed > 0 && jsx('span', {style: {color: ALERT_TEXT}, children: `· ${checks.failed} failed`})] }),
        b.then && jsxs('span', { 'data-blocker-then': '', style: {...token, display: 'inline-flex', flexWrap: 'wrap', gap: 5}, children: [
          jsx('span', {children: '→'}),
          jsx('span', {style: {fontSize: 10, fontWeight: 600, border: '1px solid currentColor', borderRadius: 3, padding: '0 4px'}, children: b.then.kind}),
          jsx('span', {style: token, children: b.then.label}),
          b.then.status?.word && jsx('span', { 'data-blocker-leaf-status': '', children: b.then.status.clock_text?.text ? formatClockText(b.then.status.clock_text.text, displayNow) : b.then.status.word })] }),
        canUndefer && jsx('button', { type: 'button', 'data-operator-undefer': row.id, title: 'Undefer and release card to ready',
          style: { ...ghostBtn, minHeight: 20, fontSize: 11, padding: '0 7px', cursor: 'pointer', borderColor: SECTION_COLOR.waiting, color: SECTION_COLOR.waiting },
          onClick: e => { e.stopPropagation(); onAction(row, { kind: 'operator_undefer', target: cardTarget(row) }) }, children: 'Undefer' }),
        action && jsx('button', { type: 'button', 'data-open-url': '', 'data-blocker-link': '', title: url, 'aria-label': 'Open blocker', disabled: !onAction,
          style: {...askLinkBtn, fontSize: 12}, onClick: e => { e.stopPropagation(); onAction?.(row, action) }, children: '↗' })])] }),
      row.decision?.text && jsx('div', { 'data-decision-status': row.decision.request_id || '', role: 'status', style: { ...muted, gridColumn: '2 / 4', overflowWrap: 'anywhere' }, children: row.decision.text })
    ] }, row.key))
  }
  // Every other section: one compact line per row — state box, title, short detail; details/open on the right.
  // In progress keeps the old one-line shape: title, then where · model · how long right-aligned beside it.
  const lineRow = (row, section, isNestedChild = false) => {
    if (section === 'waiting' && row.blocker) return waitingRow(row, isNestedChild)
    // A finished row is already under "Done": its own `done`/`archived` label says nothing.
    const detail = section === 'done' && /^(done|archived)$/i.test(str(row.detail).trim()) ? '' : str(row.detail)
    // One line per row: title left, detail right. Only Stuck keeps its (orange) reason on a line of its own.
    const inline = (section !== 'stuck' || row.attention === 'triage_overdue') && !!detail
    const compact = section === 'waiting' || section === 'ready'
    const title = plain(row.title) || row.id
    const own = ownCard(row)
    const anom = rowAnomaly(row, section, now, false, rowHealthFor(row))
    const diamond = resolveDiamondBtn(row, section, anom)
    const badges = section === 'done' ? [] : healthBadges(row, anom)
    const eta = section === 'waiting' && deliveryWait(row) && renderWaitEta({ ...row.wait_eta, wait_kind: row.wait_kind }, now,
      own ? { 'data-open-own-card': '', onDoubleClick: e => { e.stopPropagation(); onAction?.(row, own) } } : {})
    // The backend names the word of the detail that opens a link (`inline: "CI"`): that word is the link, no button.
    const word = action => {
      const w = str(action.inline).replace(/[^A-Za-z0-9 ]/g, '')
      const m = w && new RegExp(`(^|[^A-Za-z0-9_])(${w})(?![A-Za-z0-9_])`).exec(detail)
      return m ? { index: m.index + m[1].length, text: m[2] } : null
    }
    const linked = row.actions.find(action => action.kind === 'open_url' && /^https?:\/\//.test(str(action.url)) && word(action))
    const hit = linked && word(linked)
    const detailText = hit ? [detail.slice(0, hit.index),
      jsx('button', { type: 'button', 'data-open-url': '', 'data-inline-link': '', title: linked.label, disabled: !onAction, onClick: e => { e.stopPropagation(); onAction?.(row, linked) },
        style: { ...askLinkBtn, fontSize: 'inherit', padding: 0, cursor: onAction ? 'pointer' : 'default' }, children: hit.text }, 'inline'),
      detail.slice(hit.index + hit.text.length)] : detail
    const hover = [title, ...(row.details || [])].join('\n')
    return withMenu(row, jsxs('article', { 'data-panel-row': row.key, 'data-line-row': '',
      onClick: onToggleExpand && section !== 'done' ? () => handleRowToggle(row.key) : undefined,
      style: { display: 'grid', gridTemplateColumns: '12px minmax(0,1fr) auto', columnGap: 8, alignItems: 'start', padding: '3px 4px', fontSize: 13, minWidth: 0, cursor: onToggleExpand && section !== 'done' ? 'pointer' : undefined }, children: [
      // The state box always draws (light blue for CI/clock, purple for deploy): the ETA readout sits at the far
      // right of a wide panel, so dropping the box left a delivery wait with no colour at all.
      jsx('span', { 'aria-hidden': true, 'data-row-pip': section, 'data-wait-kind': row.wait_kind || undefined, 'data-wait-category': (section === 'waiting' && waitCategory(row)) || undefined, ...(own ? { 'data-open-own-card': '', title: 'Double-click to open card', onDoubleClick: e => { e.stopPropagation(); onAction?.(row, own) } } : {}),
        style: { ...box(section, row), justifySelf: 'center', marginTop: 5, ...(own && onAction ? { cursor: 'pointer' } : {}) } }),
      jsxs('div', { style: { minWidth: 0 }, children: [
        jsxs('div', { style: { display: 'flex', alignItems: 'baseline', gap: 10, minWidth: 0, flexWrap: 'wrap', rowGap: 1 }, children: [
          jsx('strong', { 'data-ask-title': '', title: hover, style: { flex: 1, minWidth: 0, fontWeight: 400, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }, children: title }),
          ...badges,
          section === 'running' && Number.isSafeInteger(row.unacked_directive_count) && row.unacked_directive_count > 0 && jsx('span', {
            'data-unacked-directives': row.unacked_directive_count, style: pill(SECTION_COLOR.waiting),
            title: 'Directives awaiting worker acknowledgement', children: `${row.unacked_directive_count} unacked directive${row.unacked_directive_count === 1 ? '' : 's'}` }),
          inline && jsx('span', { 'data-row-detail': '', 'data-run-meta': '', title: row.details?.join('\n') || detail,
            // Runtime ends in an elapsed clock. An unshrinkable metadata line
            // can extend past the clipped panel even though its DOM text exists.
            // Wrap the entire detail when necessary; never ellipsize its clock.
            style: { ...muted, flex: '0 1 auto', ...(compact ? { maxWidth: '60%', overflow: 'hidden', textOverflow: 'ellipsis' } : { maxWidth: '100%', overflowWrap: 'anywhere' }), whiteSpace: compact ? 'nowrap' : 'normal', ...(section === 'waiting' || row.attention === 'triage_overdue' ? { flex: '0 0 100%', maxWidth: '100%', overflow: 'visible', whiteSpace: 'normal', overflowWrap: 'anywhere' } : {}), fontVariantNumeric: 'tabular-nums', ...(row.quiet ? { color: SECTION_COLOR.stuck } : {}) }, children: detailText })
        ] }),
        !inline && detail && jsx('div', { 'data-row-detail': '', style: { ...muted, overflowWrap: 'anywhere', ...(section === 'stuck' ? { color: SECTION_COLOR.stuck } : {}) }, children: detail }),
        // An answered ask: one status line on its own card ("Done · delivers when this turn ends"); gone once delivered.
        row.decision?.text && jsx('div', { 'data-decision-status': row.decision.request_id || '', role: 'status', style: { ...muted, overflowWrap: 'anywhere' }, children: row.decision.text }),
        section === 'running' && operatorRoute && (row.source === 'card' || row.kind === 'card') && jsx(DirectiveComposer, { row, panel: operatorRoute }, `${routeKey(operatorRoute)}:${row.id}`)
      ] }),
      jsxs('span', { onClick: e => e.stopPropagation(), style: { display: 'flex', gap: 6, paddingTop: 1, alignItems: 'center' }, children: [eta, ...operatorButtons(row, section), ...openLinks(row, own, hit ? linked : null), diamond] })
    ] }, row.key))
  }
  // The backend owns parent/depth. Keep classification/counts on the original
  // section while drawing each row only once, beneath its published parent.
  const entries = MODEL_SECTIONS.flatMap(([section]) => model.sections[section].map(row => ({ row, section })))
  const nodes = new Map(entries.map(entry => [entry.row.key, entry]))
  for (const row of model.groups || []) nodes.set(row.key, { row, section: row.section || 'waiting' })
  const children = new Map()
  for (const entry of entries) {
    const parent = entry.row.parent
    if (parent && nodes.has(parent)) children.set(parent, [...(children.get(parent) || []), entry])
  }
  // Rows under the closed "done" disclosure are not visibly drawn: they never count as presented asks.
  const drawTree = ({ row: raw, section }, visited = new Set(), hidden = section === 'done') => {
    if (visited.has(raw.key)) return null
    const row = clockRow(raw, now)
    const isNestedChild = !!(raw.parent && nodes.has(raw.parent))
    if (isNestedChild && typeof row.nested_detail === 'string') row.detail = row.nested_detail
    const next = new Set([...visited, raw.key])
    const deferred = section === 'waiting' && isDeferredWait(row, now)
    const anom = rowAnomaly(row, section, now, deferred, rowHealthFor(row))
    const isAsk = (section === 'needs_you' && row.kind !== 'blocker') || row.kind === 'overdue'
    return jsxs('div', { 'data-tree-node': row.key, 'data-tree-depth': row.depth || 0,
      'data-tree-parent': row.parent || undefined, children: [
      isAsk ? askRow(row, hidden) : lineRow(row, section, isNestedChild),
      !isAsk && !hidden && rowDrawer(row, section, anom),
      children.has(row.key) && jsx('div', { 'data-tree-guide': '', style: {
        // Desktop publishes --dt-border, not the legacy --border alias. Keep
        // geometry independent of color resolution so missing tokens cannot erase guides.
        marginLeft: 9, paddingLeft: 15, borderLeftWidth: 1, borderLeftStyle: 'solid',
        borderLeftColor: 'var(--dt-border, var(--border, #768390))', minWidth: 0
      }, children: children.get(row.key).map(child => drawTree(child, next, hidden)) })
    ] }, row.key)
  }
  const roots = new Map(MODEL_SECTIONS.map(([section]) => [section, []]))
  const placedGroups = new Set()
  for (const entry of entries) {
    if (!entry.row.parent || !nodes.has(entry.row.parent)) roots.get(entry.section).push(entry)
    else {
      const parent = nodes.get(entry.row.parent)
      if (parent.row.kind === 'blocker' && !placedGroups.has(parent.row.key)) {
        roots.get(entry.section).push(parent)
        placedGroups.add(parent.row.key)
      }
    }
  }
  // Live session momentum & anomaly rollup using mutually exclusive buckets so chip counts
  // and segmented progress bar widths never double-count or exceed 100%.
  const openEntries = entries.filter(e => e.section !== 'done')
  let needsYouCount = 0, liveLooping = 0, liveStalled = 0, healthyRunning = 0, healthyWaiting = 0
  for (const e of openEntries) {
    if (e.section === 'needs_you') { needsYouCount++; continue }
    const a = rowAnomaly(e.row, e.section, now, e.section === 'waiting' && isDeferredWait(e.row, now), rowHealthFor(e.row))
    if (a.state === 'looping') liveLooping++
    else if (a.state !== 'ok' || e.section === 'stuck') liveStalled++
    else if (e.section === 'running') healthyRunning++
    else healthyWaiting++
  }
  const mom = model.header.momentum || panelHealth?.momentum || {}
  const doneTotal = Number.isFinite(mom.done) ? mom.done : model.sections.done.length
  const openTotal = openEntries.length
  const allTotal = doneTotal + openTotal
  const lastProgressAt = Number.isFinite(mom.last_progress_at) && mom.last_progress_at > 0 && mom.last_progress_at <= now ? mom.last_progress_at : null
  const lastProgressText = lastProgressAt ? formatClockText([{ timestamp: lastProgressAt, format: 'ago' }], now) : null
  const attentionTotal = needsYouCount + liveLooping + liveStalled
  const healthyTotal = healthyRunning + healthyWaiting
  const activeFilter = openTotal >= 4 ? filterMode : 'all'
  const entryNeedsAttention = entry => {
    const a = rowAnomaly(entry.row, entry.section, now, entry.section === 'waiting' && isDeferredWait(entry.row, now), rowHealthFor(entry.row))
    return entry.section === 'needs_you' || entry.section === 'stuck' || a.state !== 'ok'
  }
  const subtreeNeedsAttention = (entry, visited = new Set()) => {
    if (visited.has(entry.row.key)) return false
    if (entryNeedsAttention(entry)) return true
    const next = new Set([...visited, entry.row.key])
    return (children.get(entry.row.key) || []).some(child => subtreeNeedsAttention(child, next))
  }
  const matchesFilter = entry => {
    if (activeFilter === 'all' || entry.section === 'done') return true
    const hasAttn = subtreeNeedsAttention(entry)
    return activeFilter === 'attention' ? hasAttn : !hasAttn
  }
  const headerDecisionPending = openTotal > 0 && !needsYouCount && !freshness.stale && str(model.header?.label) !== 'Decision recorded' && (state === 'decision' || state === 'needs-you')
  const momentumStrip = !collapsed && allTotal > 0 && (openTotal > 0 || state === 'done' || state === 'idle') && (() => {
    const pct = n => `${Math.max(0, Math.min(100, (n / allTotal) * 100)).toFixed(1)}%`
    const verdictParts = []
    if (needsYouCount) verdictParts.push(`${needsYouCount} needs you`)
    else if (headerDecisionPending) verdictParts.push('Decision pending')
    if (liveLooping) verdictParts.push(`↻ ${liveLooping} looping`)
    if (liveStalled) verdictParts.push(`⚠ ${liveStalled} stalled`)
    const verdictColor = (needsYouCount || headerDecisionPending || liveLooping) ? ALERT_TEXT
      : liveStalled ? SECTION_COLOR.waiting
      : healthyRunning ? SECTION_COLOR.ready
      : DELIVERY_COLOR
    const verdictText = verdictParts.length ? verdictParts.join(' · ')
      : healthyRunning ? `Making progress · ${healthyRunning} running`
      : openTotal ? 'Waiting cleanly' : 'All done'
    const filterChip = (id, text, count) => jsx('button', {
      type: 'button', 'data-filter-chip': id,
      onClick: () => onFilterChange(id),
      style: {
        border: 0, borderRadius: 4, padding: '1px 6px', fontSize: 10.5, font: 'inherit', cursor: 'pointer',
        background: activeFilter === id ? 'color-mix(in srgb, var(--foreground) 12%, transparent)' : 'transparent',
        color: activeFilter === id ? 'var(--foreground)' : 'var(--muted-foreground)', fontWeight: activeFilter === id ? 600 : 400
      },
      children: `${text} ${count}`
    }, id)
    return jsxs('div', { 'data-momentum-bar': '', style: { marginTop: 4, display: 'grid', gap: 4, flexShrink: 0 }, children: [
      jsxs('div', { style: { display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 11, fontVariantNumeric: 'tabular-nums' }, children: [
        jsx('span', { 'data-momentum-verdict': '', style: { color: verdictColor, fontWeight: 600 }, children: verdictText }),
        jsx('span', { style: { ...muted }, children: `${doneTotal}/${allTotal} done${lastProgressText ? ` · last progress ${lastProgressText}` : ''}` }),
        openTotal >= 4 && onFilterChange && jsxs('span', { style: { marginLeft: 'auto', display: 'inline-flex', gap: 2, border: '1px solid var(--border)', borderRadius: 5, padding: 1 }, children: [
          filterChip('all', 'All', openTotal),
          filterChip('attention', 'Attention', attentionTotal),
          filterChip('healthy', 'Healthy', healthyTotal)
        ] })
      ] }),
      jsxs('div', { 'aria-hidden': true, style: { height: 3, width: '100%', borderRadius: 99, overflow: 'hidden', display: 'flex', background: 'color-mix(in srgb, var(--foreground) 10%, transparent)' }, children: [
        doneTotal > 0 && jsx('span', { style: { width: pct(doneTotal), background: SECTION_COLOR.ready } }),
        healthyRunning > 0 && jsx('span', { style: { width: pct(healthyRunning), background: `color-mix(in srgb, ${SECTION_COLOR.ready} 55%, transparent)` } }),
        healthyWaiting > 0 && jsx('span', { style: { width: pct(healthyWaiting), background: DELIVERY_COLOR } }),
        liveStalled > 0 && jsx('span', { style: { width: pct(liveStalled), background: SECTION_COLOR.waiting } }),
        (liveLooping + needsYouCount) > 0 && jsx('span', { style: { width: pct(liveLooping + needsYouCount), background: ALERT_TEXT } })
      ] })
    ] })
  })()
  return jsxs('section', { 'data-session-panel': '', 'data-hub-model': model.revision, 'data-selectable-text': 'true', 'aria-label': 'Session status', onMouseDown: keepTextSelectable,
    'data-collapsed': collapsed ? '' : undefined,
    // The frame never scrolls; only its body does, so the header (and its collapse control) stays reachable however
    // many rows and companion decisions the body holds.
    style: { ...frameStyle, padding: collapsed ? '6px 12px 4px' : '6px 12px 8px' }, children: [
    jsx('style', { 'data-panel-css': '', children: PANEL_CSS }),
    jsxs('header', { 'data-panel-header': '', style: { display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap', fontSize: 12, lineHeight: '18px', minWidth: 0, flexShrink: 0 }, children: [
      // The caret minimizes the panel to this header line; a new ask or stuck item reopens it.
      jsxs(onToggle ? 'button' : 'span', { ...(onToggle ? { type: 'button', 'data-panel-toggle': '', 'aria-expanded': !collapsed,
          'aria-label': collapsed ? 'Expand session status' : 'Collapse session status',
          title: collapsed ? 'Expand' : 'Collapse (reopens when something new needs you or gets stuck)', onClick: onToggle } : {}),
        style: { display: 'inline-flex', alignItems: 'center', gap: 6, color: 'var(--muted-foreground)', background: 'transparent', border: 0, padding: 0, font: 'inherit', cursor: onToggle ? 'pointer' : 'default' }, children: [
        onToggle && jsx('span', { 'aria-hidden': true, 'data-panel-caret': '', style: { display: 'inline-block', width: 10, fontSize: 10, transform: collapsed ? 'rotate(-90deg)' : 'none', transition: 'transform 120ms' }, children: '\u25be' }),
        jsx('span', { 'aria-hidden': true, 'data-panel-status-stripe': stripe, 'data-panel-status-revision': status?.revision,
          style: { width: 7, height: 7, borderRadius: '50%', background: statusColor } }),
        jsx('span', { children: 'This session' })
      ] }),
      jsx('span', { 'data-session-status': '', title: STATE_LABEL[state] || state, style: { color: statusColor }, children: label }),
      operatorRoute && detectSessionLane(model, currentSession) && jsx(LaneControl, {
        lane: detectSessionLane(model, currentSession), panel: operatorRoute
      }, `${routeKey(operatorRoute)}:${detectSessionLane(model, currentSession)}`),
      (() => {
        const ws = !freshness.stale && !headerDecisionPending && (state === 'waiting' || (model.sections.needs_you.length === 0 && model.sections.running.length === 0 && (model.sections.waiting.length > 0 || model.sections.ready.length > 0)))
          ? formatWaitSummary(panelHealth?.wait_summary, now)
          : null
        if (!ws) return null
        const timeColor = ws.overdue ? ALERT_TEXT : ws.slow ? SECTION_COLOR.waiting : ws.kind === 'DEPLOY' ? DEPLOY_COLOR : DELIVERY_COLOR
        const targetEl = ws.url && onAction
          ? jsx('button', {
              type: 'button', 'data-wait-summary-link': '', title: ws.url,
              onClick: e => { e.stopPropagation(); onAction({ key: 'wait-summary', actions: [] }, { kind: 'open_url', url: ws.url, label: ws.target }) },
              style: { ...askLinkBtn, fontSize: 12, fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: 260 },
              children: ws.target
            })
          : jsx('span', { 'data-wait-summary-target': '', style: { color: 'var(--foreground)', fontWeight: 500, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: 260 }, children: ws.target })
        return jsxs('span', { 'data-wait-summary': ws.kind, style: { display: 'inline-flex', alignItems: 'center', gap: 5, minWidth: 0, maxWidth: '100%', fontVariantNumeric: 'tabular-nums' }, children: [
          jsx('span', { style: { ...muted }, children: `· ${ws.prefix}` }),
          targetEl,
          ws.timeText && jsx('span', { 'data-wait-summary-time': '', style: { color: timeColor, fontWeight: ws.overdue || ws.slow ? 600 : 500, whiteSpace: 'nowrap' }, children: `· ${ws.timeText}` }),
          ws.moreCount > 0 && jsx('span', { 'data-wait-summary-more': '', title: ws.moreTitle, style: { ...muted, fontSize: 10.5, border: '1px solid var(--border)', borderRadius: 4, padding: '0 4px', whiteSpace: 'nowrap' }, children: `+${ws.moreCount} more` })
        ] })
      })(),
      (() => {
        const lane = detectSessionLane(model, currentSession)
        if (!lane && !onAddIdea) return null
        return jsxs('span', {
          'data-session-loop-controls': '',
          style: { display: 'inline-flex', alignItems: 'center', gap: 5 },
          children: [
            lane && onOpenLoop
              ? jsx('button', {
                  type: 'button',
                  'data-action': 'open-loop-from-panel',
                  'data-lane': lane,
                  title: `Inspect ${lane} Repo Loop`,
                  onClick: e => { e.stopPropagation(); onOpenLoop(lane) },
                  style: { ...ghostBtn, fontSize: 11, padding: '1px 6px', height: 18, borderRadius: 999, cursor: 'pointer', color: ACCENT_TEXT },
                  children: `↻ ${lane}`
                })
              : null,
            onAddIdea
              ? jsx('button', {
                  type: 'button',
                  'data-action': 'add-loop-idea',
                  title: lane ? `Add idea to ${lane} loop` : 'Add idea to repo loop',
                  onClick: e => { e.stopPropagation(); onAddIdea(lane) },
                  style: { ...ghostBtn, fontSize: 11, padding: '1px 6px', height: 18, borderRadius: 999, cursor: 'pointer' },
                  children: '+ Idea'
                })
              : null
          ]
        })
      })(),
      jsx('span', { 'data-panel-freshness': '', title: dated ? `Source snapshot ${ageText} old` : 'Source snapshot age unavailable', style: { ...muted, marginLeft: 'auto', fontSize: 11, opacity: dated && freshness.age < 60 && !freshness.stale ? 0.45 : 1, color: freshness.stale ? SECTION_COLOR.waiting : muted.color }, children: dated ? `data ${Math.floor(freshness.age / 60)}m old` : 'data age unknown' }),
      // Header counts are numbered card squares (the Desktop's shared look); the section words are the tooltip.
      ...model.header.pips.map((pip, i) => jsx('span', { 'data-model-pip': pip.section, 'data-pip-category': pipCategory(pip), title: `${pip.count} ${pip.label}`, 'aria-label': `${pip.count} ${pip.label}`,
        style: { display: 'inline-flex' }, children: jsx(CountSquare, { category: pipCategory(pip), count: pip.count }) }, i)),
      // Counts are the hub's values, not row lengths, even if a test deliberately makes them disagree.
      ...MODEL_SECTIONS.map(([section]) => jsx('span', { 'data-model-count': section, hidden: true, children: model.header.counts[section] }, section))
    ] }),
    momentumStrip,
    // Collapsing removes the rows and every ask the header still counts. The body itself stays visible: what the
    // header does not count (delivery Check status / Retry, an ask the model omits, a queue error) is drawn by the
    // companion and must not disappear behind a quiet header.
    jsxs('div', { 'data-panel-body': '', 'data-body-collapsed': collapsed ? '' : undefined, style: bodyStyle, children: [
    ...MODEL_SECTIONS.map(([section, label]) => {
      const visibleRoots = roots.get(section).filter(matchesFilter)
      if (collapsed || !visibleRoots.length) return false
      const tally = new Map()
      if (section === 'waiting') for (const row of model.sections.waiting) if (row.blocker?.kind) {
        const displayNow = row.blocker.last_known && Number.isFinite(model.freshness?.computed_at) && model.freshness.computed_at <= now ? model.freshness.computed_at : now
        const kind = isDeferredWait(row, displayNow) ? 'DEFERRED' : row.blocker.kind
        tally.set(kind, (tally.get(kind) || 0) + 1)
      }
      const tallyText = [...tally].map(([kind, count]) => `${count} ${{CARD: 'card', AGENT: 'agent decision', RUNNING: 'running', DEFERRED: 'deferred'}[kind] || kind}`).join(' · ')
      const heading = jsx('h3', { 'data-section': section.replaceAll('_', '-'), style: { display: 'inline', fontSize: 11, fontWeight: 700, letterSpacing: 0.4, textTransform: 'uppercase', margin: 0, color: section === 'needs_you' ? ALERT_TEXT : section === 'stuck' ? SECTION_COLOR.stuck : 'var(--muted-foreground)' }, children: `${label} · ${model.header.counts[section]}${tallyText ? ` · ${tallyText}` : ''}` })
      if (section === 'stuck') {
        const activeStuckRoots = visibleRoots.filter(e => !isFinishedOutcomeCard(e.row))
        const finishedOutcomeRoots = visibleRoots.filter(e => isFinishedOutcomeCard(e.row))
        const blocks = []
        if (activeStuckRoots.length) {
          const activeHeading = jsx('h3', { 'data-section': 'stuck', style: { display: 'inline', fontSize: 11, fontWeight: 700, letterSpacing: 0.4, textTransform: 'uppercase', margin: 0, color: SECTION_COLOR.stuck }, children: `${label} · ${activeStuckRoots.length}` })
          const stalledActive = activeStuckRoots.filter(e => !isResolving(e.row.key))
          const activeBatchBtn = onResolveBatch && stalledActive.length > 1 && jsxs('button', {
            type: 'button', 'data-resolve-all-stalled': 'stuck',
            title: `Ask this session to inspect all ${stalledActive.length} stalled/looping cards and resolve them`,
            onClick: () => onResolveBatch(stalledActive),
            style: {
              marginLeft: 'auto', border: 0, background: 'transparent', color: ACCENT_TEXT,
              display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11, fontWeight: 600,
              padding: '1px 6px', borderRadius: 4, cursor: 'pointer', font: 'inherit'
            },
            children: [aiDiamondSvg(), jsx('span', { children: `Resolve all (${stalledActive.length})` })]
          })
          blocks.push(jsxs('div', { 'data-model-section': 'stuck', children: [
            jsxs('div', { style: { margin: '12px 0 6px', display: 'flex', alignItems: 'center', gap: 8 }, children: [activeHeading, activeBatchBtn] }),
            ...activeStuckRoots.map(entry => drawTree(entry))
          ] }, 'stuck'))
        }
        if (finishedOutcomeRoots.length) {
          const outHeading = jsx('h3', { 'data-section': 'failed-outcomes', style: { display: 'inline', fontSize: 11, fontWeight: 700, letterSpacing: 0.4, textTransform: 'uppercase', margin: 0, color: ALERT_TEXT }, children: `Failed outcomes · ${finishedOutcomeRoots.length}` })
          blocks.push(jsxs('div', { 'data-model-section': 'failed_outcomes', children: [
            jsxs('div', { style: { margin: '12px 0 6px', display: 'flex', alignItems: 'center', gap: 8 }, children: [outHeading] }),
            ...finishedOutcomeRoots.map(entry => drawTree(entry))
          ] }, 'failed_outcomes'))
        }
        return blocks
      }
      const stalledInSection = (section === 'waiting')
        ? visibleRoots.filter(e => !isResolving(e.row.key) && rowAnomaly(e.row, section, now, isDeferredWait(e.row, now), rowHealthFor(e.row)).state !== 'ok')
        : []
      const batchBtn = onResolveBatch && stalledInSection.length > 1 && jsxs('button', {
        type: 'button', 'data-resolve-all-stalled': section,
        title: `Ask this session to inspect all ${stalledInSection.length} stalled/looping cards and resolve them`,
        onClick: () => onResolveBatch(stalledInSection),
        style: {
          marginLeft: 'auto', border: 0, background: 'transparent', color: ACCENT_TEXT,
          display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 11, fontWeight: 600,
          padding: '1px 6px', borderRadius: 4, cursor: 'pointer', font: 'inherit'
        },
        children: [aiDiamondSvg(), jsx('span', { children: `Resolve all (${stalledInSection.length})` })]
      })
      const rows = visibleRoots.map(entry => drawTree(entry))
      // Finished history stays one click away (closed by default), as before the cutover.
      if (section === 'done') return jsxs('details', { 'data-model-section': section, style: { marginTop: 12 }, children: [
        jsx('summary', { style: { margin: '0 0 6px', listStylePosition: 'inside', color: 'var(--muted-foreground)' }, children: heading }), ...rows
      ] }, section)
      return jsxs('div', { 'data-model-section': section, children: [jsxs('div', { style: { margin: '12px 0 6px', display: 'flex', alignItems: 'center', gap: 8 }, children: [heading, batchBtn] }), ...rows] }, section)
    }),
    // Evaluated after the sections above (array order), so `drawn` holds exactly the asks this render drew.
    companion?.({ state: 'presented', collapsed: !!collapsed, drawn: collapsed ? {} : { ...drawn }, counted: modelAsks(model) }) || null
    ] })
  ] })
}
