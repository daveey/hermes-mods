import { host } from '@hermes/plugin-sdk'
import { itemFor } from './client-card-actions.js'
import {
  askDedupeKey,
  gatewayIds,
  isAuroraAsk,
  isAuthoritativeAuroraAnswer,
  isHidden,
  mergeAsks,
  mergeItems,
  mergeSocialSessions,
  patchSessionFenced,
  pruneStaleAuroraAsks,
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

  const snapshotAnswer = gateway => {
    const cur = $items.get()
    const curAsks = $asks.get()
    const curSocial = $socialSessions.get()
    const curHealth = $asksHealthy.get()
    return {
      gateway,
      items: cur.filter(i => i.gateway === gateway),
      asks: curAsks.filter(x => x.gateway === gateway),
      asks_ok: !!curHealth[gateway],
      social_sessions: curSocial.filter(s => s.gateway === gateway),
      failed: false
    }
  }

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
      const partial = []
      const nextHealth = { ...$asksHealthy.get() }
      for (const gw of gws) {
        if ((shownGen.get(gw) || 0) > pass) {
          const snap = snapshotAnswer(gw)
          partial.push(snap)
          nextHealth[gw] = !!snap.asks_ok
        } else if (resolvedByGw.has(gw)) {
          const a = resolvedByGw.get(gw)
          partial.push(a)
          if (!a.failed) nextHealth[gw] = a.asks_ok !== false
        } else {
          partial.push(snapshotAnswer(gw))
        }
      }
      const askAnswers = pruneStaleAuroraAsks(partial, { routed, liveGateways: resolvedByGw })
      $asksHealthy.set(nextHealth)
      $asks.set(filterPendingAsks(mergeAsks(askAnswers), pass))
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
            const asks = isPrimary ? rawAsks : rawAsks.filter(x => !isAuroraAsk(x))
            const ans = {
              gateway,
              profile: r && r.profile,
              items: r && r.items,
              asks,
              asks_ok: isPrimary ? !!(r && r.asks_ok !== false) : false,
              asks_configured: isPrimary
                ? (r && typeof r.asks_configured === 'boolean' ? r.asks_configured : undefined)
                : false,
              asks_skipped: !isPrimary,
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
            const snap = snapshotAnswer(gateway)
            const ans = { ...snap, asks_ok: false, failed: true }
            resolvedByGw.set(gateway, ans)
            return ans
          })
      })
    )
      .then(answers => {
        if (signal?.aborted) return
        const curHealth = $asksHealthy.get()
        answers = answers.map(a => {
          if ((shownGen.get(a.gateway) || 0) > pass) return snapshotAnswer(a.gateway)
          if (!a.failed) shownGen.set(a.gateway, pass)
          return a
        })
        const finalize = (finalAnswers, authAns, fallbackFailed = false) => {
          if (signal?.aborted) return
          const nextHealth = { ...curHealth }
          const nextDiscByGw = { ...($discussionsByGw.get() || {}) }
          let discChanged = false
          for (const a of finalAnswers) {
            nextHealth[a.gateway] = !a.failed && !a.asks_skipped && a.asks_ok !== false
            if (!a.failed && a.discussions) {
              nextDiscByGw[a.gateway] = a.discussions
              discChanged = true
            }
          }
          if (discChanged) $discussionsByGw.set(nextDiscByGw)
          const failedGateways = new Set(finalAnswers.filter(a => a.failed).map(a => a.gateway))
          const askAnswers = authAns
            ? pruneStaleAuroraAsks(finalAnswers, { routed: authAns.gateway })
            : finalAnswers
          const prevMeta = $asksMeta.get() || {}
          const hadAsksFailure = fallbackFailed || finalAnswers.some(a => a.failed || (!a.asks_skipped && a.asks_ok === false))
          if (authAns) {
            $asksMeta.set({ stale: false, lastSyncedAt: Date.now(), gateway: authAns.gateway, reason: '' })
          } else if (hadAsksFailure || prevMeta.lastSyncedAt > 0 || $asks.get().some(isAuroraAsk)) {
            $asksMeta.set({ ...prevMeta, stale: true, reason: 'Control plane unreachable' })
          } else {
            $asksMeta.set({ stale: false, lastSyncedAt: 0, gateway: '', reason: '' })
          }
          $asksHealthy.set(nextHealth)
          $asks.set(filterPendingAsks(mergeAsks(askAnswers), pass, { prune: true, failedGateways }))
          $socialSessions.set(mergeSocialSessions(finalAnswers))
          $items.set(mergeItems(finalAnswers))
          markRead(itemFor($items.get(), host.state.focusedStoredSessionId?.get?.()), { poll: true })
        }

        const primaryAuth = answers.find(a => isAuthoritativeAuroraAnswer(a, routed)) || null
        if (primaryAuth || gws.length <= 1) {
          finalize(answers, primaryAuth, false)
          return
        }
        // Single-source fallback: only probe reachable secondary gateways for Aurora asks if primary failed or isn't configured.
        return (async () => {
          let authAns = null
          let fallbackFailed = false
          for (const a of answers) {
            if (a.gateway === routed || a.failed) continue
            const idx = answers.findIndex(x => x.gateway === a.gateway)
            try {
              const fb = await restWithTimeout(
                ctx.rest(force ? '/items?refresh=1' : '/items', { connectionId: a.gateway, timeoutMs: 8000 }),
                timeoutMs
              )
              noteFeed(a.gateway, fb && fb.feed)
              const fbAns = {
                ...a,
                asks: Array.isArray(fb && fb.asks) ? fb.asks : [],
                asks_ok: !!(fb && fb.asks_ok !== false),
                asks_configured: fb && typeof fb.asks_configured === 'boolean' ? fb.asks_configured : undefined,
                asks_skipped: false,
                failed: false
              }
              if (idx >= 0) answers[idx] = fbAns
              if (!fbAns.asks_ok) fallbackFailed = true
              if (fbAns.asks_ok && fbAns.asks_configured !== false) {
                authAns = fbAns
                break
              }
            } catch {
              fallbackFailed = true
              if (idx >= 0) answers[idx] = { ...answers[idx], asks_ok: false, asks_skipped: false }
            }
          }
          finalize(answers, authAns, fallbackFailed)
        })()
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
    const curMeta = $asksMeta.get() || {}
    const isAsksOwner = gateway === routed || (curMeta.gateway && curMeta.gateway === gateway) || !curMeta.gateway
    const itemsPath = isAsksOwner ? '/items' : '/items?include_asks=0'
    const mine = ++readGen
    return Promise.resolve()
      .then(() => ctx.rest(itemsPath, gateway === routed ? { timeoutMs: 8000 } : { connectionId: gateway, timeoutMs: 8000 }))
      .then(r => {
        if (!r || !Array.isArray(r.items)) return refresh()
        noteFeed(gateway, r.feed)
        if ((shownGen.get(gateway) || 0) > mine) return
        shownGen.set(gateway, mine)
        const others = $items.get().filter(i => i.gateway !== gateway)
        const live = mergeItems([{ gateway, profile: r.profile, items: r.items }, ...others.map(i => ({ gateway: i.gateway, profile: i.profile, items: [i] }))])

        if (isAsksOwner) {
          const liveAns = {
            gateway,
            profile: r.profile,
            asks: Array.isArray(r.asks) ? r.asks : [],
            asks_ok: r.asks_ok !== false,
            asks_configured: typeof r.asks_configured === 'boolean' ? r.asks_configured : undefined,
            failed: false
          }
          const isAuth = isAuthoritativeAuroraAnswer(liveAns, routed)
            || (Boolean(curMeta.gateway) && curMeta.gateway === gateway && liveAns.asks_ok && liveAns.asks_configured !== false)
          if (isAuth) {
            const otherAsks = $asks.get().filter(a => a.gateway !== gateway && !isAuroraAsk(a))
            const nextAsks = mergeAsks([
              liveAns,
              ...otherAsks.map(a => ({ gateway: a.gateway, profile: a.profile, asks: [a] }))
            ])
            $asksMeta.set({ stale: false, lastSyncedAt: Date.now(), gateway, reason: '' })
            $asks.set(filterPendingAsks(nextAsks, mine, { prune: true, gateway }))
          } else if (r.asks_ok === false) {
            $asksMeta.set({ ...curMeta, stale: true, reason: 'Aurora asks unavailable' })
          }
          $asksHealthy.set({ ...$asksHealthy.get(), [gateway]: r.asks_ok !== false })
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
