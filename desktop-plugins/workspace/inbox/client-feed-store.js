import { host } from '@hermes/plugin-sdk'
import { itemFor } from './client-card-actions.js'
import {
  askDedupeKey,
  gatewayIds,
  isAuroraAsk,
  isHidden,
  mergeAsks,
  mergeItems,
  mergeSocialSessions,
  patchSessionFenced,
  routedGateway
} from './client-feeds.js'
import { log, str } from './client-shared.js'

const COALESCE_MS = 400

export function createFeedStore({
  $items,
  $asks,
  $socialSessions,
  $asksHealthy,
  ctx,
  $asksMeta,
  $discussionsByGw
}) {
  let inflight = null

  let again = false

  let readGen = 0
  const getReadGeneration = () => readGen

  const shownGen = new Map()

  // Track optimistically dismissed asks (dedupeKey -> { minPass, gateway }) so in-flight or stale
  // background polls cannot resurrect a card while POST /decide or /card-action is still committing.
  const pendingAskDismissals = new Map()

  const filterPendingAsks = (asks, pass, { prune = false, failedGateways = null, gateway = null } = {}) => {
    if (!pendingAskDismissals.size) return asks
    const filtered = asks.filter(a => {
      const entry = pendingAskDismissals.get(askDedupeKey(a))
      return !entry || pass >= entry.minPass
    })
    if (prune) {
      for (const [key, entry] of pendingAskDismissals) {
        if (pass < entry.minPass) continue
        if (gateway && entry.gateway && entry.gateway !== gateway) continue
        if (failedGateways && entry.gateway && failedGateways.has(entry.gateway)) continue
        pendingAskDismissals.delete(key)
      }
    }
    return filtered
  }

  const feeds = new Map()

  const noteFeed = (gateway, feed) => {
    if (typeof feed !== 'string' || !feed) return
    for (const [f, ids] of feeds) if (f !== feed) ids.delete(gateway)
    if (!feeds.has(feed)) feeds.set(feed, new Set())
    feeds.get(feed).add(gateway)
  }

  const restWithTimeout = (promise, ms = 8500) =>
    new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(`Inbox request timed out after ${ms}ms`)), ms)
      Promise.resolve(promise).then(
        val => { clearTimeout(timer); resolve(val) },
        err => { clearTimeout(timer); reject(err) }
      )
    })

  // Aurora CP is one global ask store: its asks come only from the routed gateway (the single
  // authoritative source). Secondary gateways contribute items/social sessions and non-Aurora asks.
  const snapshotAsks = (gateway, routed) =>
    $asks.get().filter(x => (isAuroraAsk(x) ? gateway === routed : x.gateway === gateway))

  const snapshotAnswer = (gateway, routed) => {
    const cur = $items.get()
    const curSocial = $socialSessions.get()
    return {
      gateway,
      items: cur.filter(i => i.gateway === gateway),
      asks: snapshotAsks(gateway, routed),
      asks_ok: !!$asksHealthy.get()[gateway],
      social_sessions: curSocial.filter(s => s.gateway === gateway),
      failed: false
    }
  }

  const asksOk = ans => !!ans && !ans.failed && ans.asks_ok !== false

  // Only the routed gateway serves Aurora asks; every other gateway is never asks-healthy.
  const healthFor = (gws, routed, ok) => Object.fromEntries(gws.map(g => [g, g === routed && ok]))

  const refresh = ({ force = false, afterInflight = false, signal = null } = {}) => {
    if (signal?.aborted) return
    if (afterInflight && inflight) {
      return inflight.then(() => refresh({ force, afterInflight, signal }))
    }
    if (inflight) return inflight
    const routed = routedGateway()
    const gws = gatewayIds()
    const pass = ++readGen
    const resolvedByGw = new Map()
    const timeoutMs = Number(ctx.refreshTimeoutMs ?? 8500)

    const commitPartial = () => {
      if (signal?.aborted) return
      const partial = gws.map(gw =>
        (shownGen.get(gw) || 0) > pass || !resolvedByGw.has(gw) ? snapshotAnswer(gw, routed) : resolvedByGw.get(gw)
      )
      const primary = partial.find(a => a.gateway === routed)
      if (primary && resolvedByGw.has(routed) && !primary.failed) $asksHealthy.set(healthFor(gws, routed, asksOk(primary)))
      $asks.set(filterPendingAsks(mergeAsks(partial), pass))
      $socialSessions.set(mergeSocialSessions(partial))
      $items.set(mergeItems(partial))
    }

    inflight = Promise.all(
      gws.map(gateway => {
        const isPrimary = gateway === routed
        const itemsPath = isPrimary
          ? (force ? '/items?refresh=1' : '/items')
          : (force ? '/items?include_asks=0&refresh=1' : '/items?include_asks=0')
        return restWithTimeout(
          ctx.rest(itemsPath, isPrimary ? { timeoutMs: 8000 } : { connectionId: gateway, timeoutMs: 8000 }),
          timeoutMs
        )
          .then(r => {
            noteFeed(gateway, r && r.feed)
            const rawAsks = Array.isArray(r && r.asks) ? r.asks : []
            const ok = !isPrimary || !(r && r.asks_ok === false)
            const ans = {
              gateway,
              profile: r && r.profile,
              items: r && r.items,
              // An unhealthy authoritative read keeps the last known Aurora asks instead of wiping them.
              asks: isPrimary ? (ok ? rawAsks : snapshotAsks(gateway, routed)) : rawAsks.filter(x => !isAuroraAsk(x)),
              asks_ok: ok,
              asks_configured: isPrimary && r && typeof r.asks_configured === 'boolean' ? r.asks_configured : undefined,
              social_sessions: Array.isArray(r && r.social_sessions) ? r.social_sessions : [],
              discussions: r && typeof r.discussions === 'object' && r.discussions ? r.discussions : null,
              failed: false
            }
            if ((shownGen.get(gateway) || 0) <= pass) {
              shownGen.set(gateway, pass)
              resolvedByGw.set(gateway, ans)
              if (gws.length > 1 && resolvedByGw.size < gws.length) commitPartial()
            }
            return ans
          })
          .catch(() => {
            const ans = { ...snapshotAnswer(gateway, routed), asks_ok: false, failed: true }
            resolvedByGw.set(gateway, ans)
            return ans
          })
      })
    )
      .then(answers => {
        if (signal?.aborted) return
        answers = answers.map(a => {
          if ((shownGen.get(a.gateway) || 0) > pass) return snapshotAnswer(a.gateway, routed)
          if (!a.failed) shownGen.set(a.gateway, pass)
          return a
        })
        const nextDiscByGw = { ...($discussionsByGw.get() || {}) }
        let discChanged = false
        for (const a of answers) {
          if (!a.failed && a.discussions) {
            nextDiscByGw[a.gateway] = a.discussions
            discChanged = true
          }
        }
        if (discChanged) $discussionsByGw.set(nextDiscByGw)
        const primary = answers.find(a => a.gateway === routed)
        const ok = asksOk(primary)
        const prevMeta = $asksMeta.get() || {}
        if (!ok) {
          $asksMeta.set({ ...prevMeta, stale: true, reason: 'Control plane unreachable' })
        } else if (primary.asks_configured === false) {
          $asksMeta.set({ stale: false, lastSyncedAt: 0, gateway: '', reason: '' })
        } else {
          $asksMeta.set({ stale: false, lastSyncedAt: Date.now(), gateway: routed, reason: '' })
        }
        $asksHealthy.set(healthFor(gws, routed, ok))
        $asks.set(filterPendingAsks(mergeAsks(answers), pass, { prune: true, failedGateways: new Set(answers.filter(a => a.failed).map(a => a.gateway)) }))
        $socialSessions.set(mergeSocialSessions(answers))
        $items.set(mergeItems(answers))
        markRead(itemFor($items.get(), host.state.focusedStoredSessionId?.get?.()), { poll: true })
      })
      .finally(() => {
        inflight = null
        if (again) {
          again = false
          void refresh()
        }
      })
    return inflight
  }

  const refreshGateway = gateway => {
    if (inflight) {
      again = true
      return inflight
    }
    const routed = routedGateway()
    const isAsksOwner = gateway === routed
    const itemsPath = isAsksOwner ? '/items' : '/items?include_asks=0'
    const mine = ++readGen
    return Promise.resolve()
      .then(() => ctx.rest(itemsPath, isAsksOwner ? { timeoutMs: 8000 } : { connectionId: gateway, timeoutMs: 8000 }))
      .then(r => {
        if (!r || !Array.isArray(r.items)) return refresh()
        noteFeed(gateway, r.feed)
        if ((shownGen.get(gateway) || 0) > mine) return
        shownGen.set(gateway, mine)
        const others = $items.get().filter(i => i.gateway !== gateway)
        const live = mergeItems([{ gateway, profile: r.profile, items: r.items }, ...others.map(i => ({ gateway: i.gateway, profile: i.profile, items: [i] }))])

        if (isAsksOwner) {
          const ok = r.asks_ok !== false
          if (ok) {
            const otherAsks = $asks.get().filter(a => a.gateway !== gateway && !isAuroraAsk(a))
            const nextAsks = mergeAsks([
              { gateway, profile: r.profile, asks: Array.isArray(r.asks) ? r.asks : [] },
              ...otherAsks.map(a => ({ gateway: a.gateway, profile: a.profile, asks: [a] }))
            ])
            $asksMeta.set(r.asks_configured === false
              ? { stale: false, lastSyncedAt: 0, gateway: '', reason: '' }
              : { stale: false, lastSyncedAt: Date.now(), gateway, reason: '' })
            $asks.set(filterPendingAsks(nextAsks, mine, { prune: true, gateway }))
          } else {
            $asksMeta.set({ ...(($asksMeta.get()) || {}), stale: true, reason: 'Aurora asks unavailable' })
          }
          $asksHealthy.set({ ...$asksHealthy.get(), [gateway]: ok })
        }
        const otherSocial = $socialSessions.get().filter(s => s.gateway !== gateway)
        const nextSocial = mergeSocialSessions([
          { gateway, profile: r.profile, social_sessions: Array.isArray(r.social_sessions) ? r.social_sessions : [] },
          ...otherSocial.map(s => ({ gateway: s.gateway, profile: s.profile, social_sessions: [s] }))
        ])
        if (r.discussions && typeof r.discussions === 'object') {
          $discussionsByGw.set({ ...($discussionsByGw.get() || {}), [gateway]: r.discussions })
        }
        $socialSessions.set(nextSocial)
        $items.set(live)
        markRead(itemFor($items.get(), host.state.focusedStoredSessionId?.get?.()), { poll: true })
      })
      .catch(() => refresh())
  }

  const dirty = new Set()

  let dirtyAll = false

  let flushTimer = null

  const flush = () => {
    flushTimer = null
    if (isHidden()) return
    const all = dirtyAll
    const ids = [...dirty]
    dirtyAll = false
    dirty.clear()
    if (all) return void refreshCommitted()
    for (const id of ids) void refreshGateway(id)
  }

  const onChanged = ev => {
    const feed = ev && ev.payload && ev.payload.feed
    const ids = typeof feed === 'string' ? feeds.get(feed) : null
    if (ids && ids.size) for (const id of ids) dirty.add(id)
    else dirtyAll = true
    if (!flushTimer && !isHidden()) flushTimer = setTimeout(flush, COALESCE_MS)
  }

  const onPanelChanged = ev => {
    if (ev && ev.payload && ev.payload.heartbeat) return
    onChanged(ev)
  }

  const onShow = () => {
    dirty.clear()
    dirtyAll = false
    return refresh()
  }

  const polledRead = new Set()

  const markRead = (item, { poll = false } = {}) => {
    if (!item || !item.unread) return
    const key = `${item.gateway}:${item.profile || 'default'}:${item.session_id}:${item.updated_at ?? ''}`
    if (poll && polledRead.has(key)) return
    polledRead.add(key)
    $items.set($items.get().map(i => (i === item ? { ...i, unread: false } : i)))
    const api = typeof window !== 'undefined' ? window.hermesDesktop?.api : null
    if (!api) return
    const via = item.gateway && item.gateway !== routedGateway() ? { connectionId: item.gateway } : {}
    void patchSessionFenced(api, item, via, { unread: false }).catch(e => log('mark read failed', item.session_id, str(e && e.message ? e.message : e)))
  }

  const clearFeedTimer = () => {
    if (flushTimer) {
      clearTimeout(flushTimer)
      flushTimer = null
    }
  }

  const refreshCommitted = async () => {
    while (inflight) await inflight
    return refresh()
  }

  return {
    clearFeedTimer,
    getReadGeneration,
    markRead,
    onChanged,
    onPanelChanged,
    onShow,
    pendingAskDismissals,
    refresh,
    // Canonical cross-consumer writes require a read started after any old pass.
    // Ordinary readers join ingestion; writes/events require a newer pass.
    refreshCommitted,
    refreshGateway
  }
}
