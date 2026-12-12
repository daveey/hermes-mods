import { host } from '@hermes/plugin-sdk'
import { buildAttentionItems } from './client-attention-model.js'
import { discussScopeKey } from './client-discussion-keys.js'
import { routedGateway } from './client-feeds.js'
import {
  ATTENTION_PATH,
  NEEDS_YOU_DRAWER_PANE_ID,
  str,
  toUnixSec
} from './client-shared.js'

function hookAtom(a, afterSet) {
  try {
    const orig = a.set.bind(a)
    a.set = v => {
      orig(v)
      afterSet()
    }
  } catch {}
  return a
}

export function createAttentionState({
  localRiffs,
  $items,
  $asks,
  $socialSessions,
  $attention,
  $selectedUid,
  $asksHealthy,
  $discussThreads,
  $resolvedInDiscuss,
  $drawerCollapsed,
  hiddenUndoUids,
  $category
}) {
  let userCollapsedDrawer = false

  const manualDismissUids = new Set()

  const applyLocalRiff = item => {
    const ov = item && localRiffs.get(item.session_id)
    if (!ov) return item
    const curStamp = toUnixSec(item.updated_at)
    if (curStamp > ov.baseUpdatedAt && item.drafting === false) {
      localRiffs.delete(item.session_id)
      return item
    }
    if (curStamp > ov.baseUpdatedAt && item.drafting == null && str(item.fields?.option_1 || item.fields?.text)) {
      localRiffs.delete(item.session_id)
      return item
    }
    return {
      ...item,
      drafting: item.drafting ?? ov.drafting,
      riff_count: Math.max(Number(item.riff_count) || 0, ov.riff_count),
      last_riff_prompt: item.last_riff_prompt || ov.last_riff_prompt
    }
  }

  let prevAttentionByUid = new Map()

  const syncAttention = () => {
    const items = ($items.get() || []).map(applyLocalRiff)
    const asks = $asks.get() || []
    const socialSessions = ($socialSessions.get() || []).map(applyLocalRiff)
    const liveAll = buildAttentionItems({ items, asks, socialSessions }).filter(e => !hiddenUndoUids.has(e.uid))
    const liveUids = new Set(liveAll.map(e => e.uid))
    const curSel = $selectedUid.get()

    // Keep an active inline-discussed card pinned in place if the agent resolved it mid-conversation,
    // until the user navigates to another item.
    const curPinned = { ...($resolvedInDiscuss.get() || {}) }
    let pinnedChanged = false
    for (const uid of Object.keys(curPinned)) {
      if (liveUids.has(uid) || uid !== curSel || manualDismissUids.has(uid)) {
        delete curPinned[uid]
        pinnedChanged = true
      }
    }
    if (curSel && !liveUids.has(curSel) && !manualDismissUids.has(curSel) && !hiddenUndoUids.has(curSel) && !curPinned[curSel]) {
      const prevEntry = prevAttentionByUid.get(curSel)
      if (prevEntry) {
        const sk = discussScopeKey(prevEntry)
        const thread = sk ? $discussThreads.get()?.[sk] : null
        const gwOk = prevEntry.kind !== 'ask' || $asksHealthy.get()?.[prevEntry.gateway || routedGateway()] === true
        if (gwOk && thread && (thread.running || (Array.isArray(thread.messages) && thread.messages.length > 0))) {
          curPinned[curSel] = { ...prevEntry, resolvedByAgent: true, impact: '✓ Resolved' }
          pinnedChanged = true
        }
      }
    }
    if (pinnedChanged) $resolvedInDiscuss.set(curPinned)

    const all = curSel && curPinned[curSel] && !liveUids.has(curSel)
      ? [curPinned[curSel], ...liveAll]
      : liveAll
    const prevCount = ($attention.get() || []).length
    prevAttentionByUid = new Map(liveAll.map(e => [e.uid, e]))
    if (prevCount === 0 && all.length > 0 && !userCollapsedDrawer) {
      $drawerCollapsed.set(false)
      $attention.set(all)
    } else if (all.length === 0 && !$drawerCollapsed.get()) {
      $attention.set(all)
      $drawerCollapsed.set(true)
    } else {
      $attention.set(all)
    }
    if (all.length && (!curSel || !all.some(e => e.uid === curSel))) {
      $selectedUid.set(all[0].uid)
    } else if (!all.length && curSel) {
      $selectedUid.set(null)
    }
  }

  hookAtom($items, syncAttention)
  hookAtom($asks, syncAttention)
  hookAtom($socialSessions, syncAttention)
  hookAtom($selectedUid, () => {
    const curSel = $selectedUid.get()
    const curPinned = $resolvedInDiscuss.get() || {}
    const stale = Object.keys(curPinned).filter(uid => uid !== curSel)
    if (stale.length) {
      const next = { ...curPinned }
      for (const uid of stale) delete next[uid]
      $resolvedInDiscuss.set(next)
      syncAttention()
    }
  })

  const advanceSelectionFrom = uid => {
    const cur = $attention.get()
    const cat = $category.get()
    const visible = cat === 'all' ? cur : cur.filter(e => e.category === cat)
    const idx = visible.findIndex(e => e.uid === uid)
    const next = (idx >= 0 && visible[idx + 1]) || visible.find(e => e.uid !== uid) || cur.find(e => e.uid !== uid) || null
    $selectedUid.set(next ? next.uid : null)
  }

  const setDrawerCollapsed = val => {
    const next = Boolean(val)
    if (next) {
      userCollapsedDrawer = true
      $drawerCollapsed.set(true)
      return
    }
    userCollapsedDrawer = false
    $drawerCollapsed.set(false)
    host.undismissPane?.(NEEDS_YOU_DRAWER_PANE_ID)
    host.revealPane?.(NEEDS_YOU_DRAWER_PANE_ID)
  }

  const selectFromDrawer = uid => {
    if (uid) {
      const cat = $category.get()
      const found = $attention.get().find(e => e.uid === uid)
      if (found && cat !== 'all' && found.category !== cat) $category.set('all')
      $selectedUid.set(uid)
    }
    host.navigate?.(ATTENTION_PATH)
  }

  const openInAttention = uid => {
    if (uid) {
      const cat = $category.get()
      const found = $attention.get().find(e => e.uid === uid)
      if (found && cat !== 'all' && found.category !== cat) $category.set('all')
      $selectedUid.set(uid)
    }
    host.navigate?.(ATTENTION_PATH)
  }

  const setCategory = cat => {
    $category.set(cat || 'all')
  }

  const dismissResolvedEntry = entry => {
    if (!entry) return
    manualDismissUids.add(entry.uid)
    const cur = { ...($resolvedInDiscuss.get() || {}) }
    delete cur[entry.uid]
    $resolvedInDiscuss.set(cur)
    advanceSelectionFrom(entry.uid)
    syncAttention()
  }

  return {
    advanceSelectionFrom,
    dismissResolvedEntry,
    openInAttention,
    selectFromDrawer,
    setCategory,
    setDrawerCollapsed,
    syncAttention
  }
}
