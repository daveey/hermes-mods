import { useValue } from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'
import {
  ACCENT,
  BTN,
  C,
  str
} from './aurora-client.js'
import { loopToneColor } from './deck-status.js'

// Display-only waiting evidence: never turn a blocked status into a stuck graph.
export function waitingGraphBadge(card, view = {}) {
  if (card?.panel_bucket ? card.panel_bucket !== 'waiting' : !['blocked', 'waiting', 'scheduled', 'todo', 'ready'].includes(str(card?.st ?? card?.status))) return null
  if (card?.effectively_deferred === true || card?.is_deferred === true) return null
  if (card?.transitively_stuck === false) return { state: 'active', label: 'Waiting · active graph' }
  if (card?.transitively_stuck !== true) return null
  const id = str(card.id || card.card_id)
  const nodes = Array.isArray(view.telemetry?.dagNodes) ? view.telemetry.dagNodes : []
  const byKey = new Map(nodes.map(n => [str(n.key || n.id || n.card_id), n]))
  const roots = Array.isArray(view.telemetry?.rootBlockers) ? view.telemetry.rootBlockers : []
  const rootKeys = new Map(roots.map(r => [str(r.nodeKey ?? r.cardId ?? r.id ?? r.key ?? r.card_id), r]))
  const start = nodes.find(n => str(n.card_id || n.id || n.key) === id || n.cardIds?.includes(id))
  const pending = start ? [...(start.deps || start.depends_on || [])] : []
  const seen = new Set(), labels = []
  for (let i = 0; pending.length && i < 80; i++) {
    const k = str(pending.shift())
    if (seen.has(k)) continue
    seen.add(k)
    if (rootKeys.has(k)) {
      const root = rootKeys.get(k)
      const rootId = str(root.cardId ?? root.card_id ?? root.id ?? k)
      const count = root.transitiveUnblocks ?? root.fanout ?? root.downstreamCount ?? root.unblocks
      labels.push(`${rootId}${Number.isInteger(count) && count >= 0 ? ` · blast radius ${count}` : ''}`)
    } else {
      const node = byKey.get(k)
      pending.push(...(node?.deps || node?.depends_on || []))
    }
  }
  return { state: 'stuck', label: `Waiting · behind stuck root${labels.length ? ': ' + labels.join('; ') : ' (root unavailable)'}` }
}

export function WaitingGraphBadge({ card, view }) {
  const badge = waitingGraphBadge(card, view)
  return badge ? jsx('span', {
    'data-slot': 'waiting-graph-badge', 'data-waiting-state': badge.state,
    style: { color: badge.state === 'stuck' ? '#f59e0b' : C.muted, fontSize: '0.7rem', whiteSpace: 'normal' },
    children: badge.label
  }) : null
}

export function buildDagCardMap(view) {
  const map = new Map()
  const cards = Array.isArray(view?.telemetry?.cards) ? view.telemetry.cards : []
  for (const c of cards) {
    const cid = str(c?.id || c?.card_id)
    if (cid) map.set(cid, c)
  }
  return map
}

function resolveDagNodeCard(node, cardById) {
  if (!node || !cardById) return null
  const candidates = [
    ...(Array.isArray(node.cardIds) ? node.cardIds : []),
    node.card_id,
    node.id,
    node.key
  ]
  for (const raw of candidates) {
    const cid = str(raw)
    if (cid && cardById.has(cid)) return cardById.get(cid)
  }
  return null
}

export function resolveDagNodeStatus(node, cardById, fallback = 'queued') {
  const direct = str(node?.status || node?.st).trim()
  if (direct) return direct
  const card = resolveDagNodeCard(node, cardById)
  const fromCard = str(card?.st || card?.status).trim()
  return fromCard || fallback
}

export function LoopsDagView({ store, view, lane }) {
  const selectedKey = useValue(store.$selectedDagKey)
  const attention = useValue(store.$attention)
  const nodes = Array.isArray(view?.telemetry?.dagNodes) ? view.telemetry.dagNodes : []
  const cardById = buildDagCardMap(view)
  if (!nodes.length) {
    return jsx('div', {
      'data-slot': 'loops-tab-dag',
      style: { padding: 24, textAlign: 'center', color: C.muted, fontSize: '0.8125rem', border: `1px dashed ${C.border}`, borderRadius: 10 },
      children: 'No DAG dependency nodes reported for this loop yet.'
    })
  }
  const byKey = new Map(nodes.map(n => [str(n.key || n.id || n.card_id), n]))
  const colMap = new Map()
  for (const n of nodes) {
    const col = Number.isFinite(Number(n.depth ?? n.col)) ? Number(n.depth ?? n.col) : 0
    if (!colMap.has(col)) colMap.set(col, [])
    colMap.get(col).push(n)
  }
  const cols = [...colMap.keys()].sort((a, b) => a - b)
  const nodeW = 164
  const nodeH = 44
  const colGap = 216
  const rowGap = 62
  const pos = new Map()
  let maxRows = 1
  cols.forEach((col, ci) => {
    const list = colMap.get(col) || []
    maxRows = Math.max(maxRows, list.length)
    list.forEach((n, ri) => {
      const k = str(n.key || n.id || n.card_id)
      pos.set(k, { x: 20 + ci * colGap, y: 20 + ri * rowGap })
    })
  })
  const svgW = Math.max(540, cols.length * colGap + 40)
  const svgH = Math.max(200, maxRows * rowGap + 40)
  const edges = []
  const parentsOf = new Map()
  const childrenOf = new Map()
  for (const n of nodes) {
    const k = str(n.key || n.id || n.card_id)
    const deps = Array.isArray(n.deps) ? n.deps : (Array.isArray(n.depends_on) ? n.depends_on : [])
    for (const d of deps) {
      const dk = str(d)
      if (!byKey.has(dk)) continue
      edges.push({ from: dk, to: k })
      if (!parentsOf.has(k)) parentsOf.set(k, new Set())
      parentsOf.get(k).add(dk)
      if (!childrenOf.has(dk)) childrenOf.set(dk, new Set())
      childrenOf.get(dk).add(k)
    }
  }
  const upstream = new Set()
  const downstream = new Set()
  if (selectedKey && byKey.has(selectedKey)) {
    const walk = (start, map, out) => {
      const q = [start]
      while (q.length) {
        const cur = q.shift()
        for (const nxt of (map.get(cur) || [])) {
          if (!out.has(nxt)) { out.add(nxt); q.push(nxt) }
        }
      }
    }
    walk(selectedKey, parentsOf, upstream)
    walk(selectedKey, childrenOf, downstream)
  }
  const selectedNode = selectedKey ? byKey.get(selectedKey) || null : null
  const selectedCard = resolveDagNodeCard(selectedNode, cardById)
  const selectedStatus = selectedNode ? resolveDagNodeStatus(selectedNode, cardById, 'unknown') : 'unknown'
  const matchingAsk = selectedNode
    ? attention.find(e => e.card_id && str(e.card_id) === str(selectedNode.card_id || selectedNode.cardIds?.[0] || selectedNode.id || selectedNode.key))
    : null
  return jsxs('div', {
    'data-slot': 'loops-tab-dag',
    style: { display: 'flex', flexDirection: 'column', gap: 12 },
    children: [
      jsxs('div', {
        style: { display: 'flex', alignItems: 'center', gap: 8, fontSize: '0.75rem', color: C.muted },
        children: [
          jsx('span', { children: `${nodes.length} nodes · ${edges.length} edges — click a node to highlight upstream & downstream blast radius` }),
          selectedNode
            ? jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'dag-reset',
                style: { marginLeft: 'auto', height: 22, padding: '0 8px', fontSize: '0.7rem' },
                onClick: () => store.$selectedDagKey.set(null),
                children: 'Reset Selection'
              })
            : null
        ]
      }),
      jsx('div', {
        style: { overflow: 'auto', border: `1px solid ${C.border}`, borderRadius: 10, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)' },
        children: jsxs('svg', {
          'data-slot': 'loops-dag-svg',
          viewBox: `0 0 ${svgW} ${svgH}`,
          style: { width: svgW, height: svgH, display: 'block' },
          children: [
            ...edges.map((e, idx) => {
              const p1 = pos.get(e.from)
              const p2 = pos.get(e.to)
              if (!p1 || !p2) return null
              const x1 = p1.x + nodeW
              const y1 = p1.y + nodeH / 2
              const x2 = p2.x
              const y2 = p2.y + nodeH / 2
              const cx = (x1 + x2) / 2
              const lit = !selectedNode || ((e.from === selectedKey || upstream.has(e.from) || downstream.has(e.from)) && (e.to === selectedKey || upstream.has(e.to) || downstream.has(e.to)))
              return jsx('path', {
                d: `M ${x1} ${y1} C ${cx} ${y1}, ${cx} ${y2}, ${x2} ${y2}`,
                fill: 'none',
                stroke: lit ? (selectedNode ? '#3b82f6' : 'currentColor') : 'currentColor',
                strokeOpacity: lit ? 0.65 : 0.14,
                strokeWidth: lit && selectedNode ? 2.2 : 1.4
              }, `edge-${idx}`)
            }),
            ...nodes.map(n => {
              const k = str(n.key || n.id || n.card_id)
              const p = pos.get(k)
              if (!p) return null
              const isSel = k === selectedKey
              const isUp = upstream.has(k)
              const isDown = downstream.has(k)
              const dimmed = Boolean(selectedNode && !isSel && !isUp && !isDown)
              const nodeStatus = resolveDagNodeStatus(n, cardById)
              const unblocksCount = Number(n.unblocks) || (childrenOf.get(k)?.size || 0)
              const tone = loopToneColor(nodeStatus)
              return jsxs('g', {
                'data-slot': 'dag-node',
                'data-node-key': k,
                'data-node-status': nodeStatus,
                'data-blast': isSel ? 'selected' : isUp ? 'upstream' : isDown ? 'downstream' : 'none',
                transform: `translate(${p.x}, ${p.y})`,
                style: { cursor: 'pointer', opacity: dimmed ? 0.28 : 1 },
                onClick: () => store.$selectedDagKey.set(isSel ? null : k),
                children: [
                  jsx('rect', {
                    width: nodeW,
                    height: nodeH,
                    rx: 7,
                    fill: isSel ? 'color-mix(in srgb, var(--accent) 18%, var(--background, #18181b))' : 'var(--background, #18181b)',
                    stroke: isSel ? '#3b82f6' : isDown ? '#f59e0b' : tone,
                    strokeWidth: isSel ? 2.2 : 1.2
                  }),
                  jsx('text', {
                    x: 10,
                    y: 18,
                    fill: 'currentColor',
                    fontSize: 11,
                    fontWeight: 600,
                    children: str(n.title || k).slice(0, 22)
                  }),
                  jsx('text', {
                    x: 10,
                    y: 34,
                    fill: tone,
                    fontSize: 9.5,
                    children: `${nodeStatus}${unblocksCount ? ` · unblocks ${unblocksCount}` : ''}`
                  })
                ]
              }, k)
            })
          ]
        })
      }),
      selectedNode
        ? jsxs('div', {
            'data-slot': 'loops-dag-inspector',
            style: {
              display: 'flex',
              flexWrap: 'wrap',
              alignItems: 'center',
              gap: 10,
              padding: '10px 12px',
              borderRadius: 10,
              border: `1px solid ${C.border}`,
              background: 'color-mix(in srgb, var(--foreground) 3%, transparent)',
              fontSize: '0.8rem'
            },
            children: [
              jsxs('div', {
                style: { flex: 1, minWidth: 200 },
                children: [
                  jsx('div', { style: { fontWeight: 650 }, children: str(selectedNode.title || selectedKey) }),
                  jsx('div', {
                    style: { fontSize: '0.72rem', color: C.muted, marginTop: 2 },
                    children: `Status: ${selectedStatus} · Upstream: ${upstream.size} · Downstream blast radius: ${downstream.size}`
                  })
                ]
              }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'dag-open-worker',
                onClick: () => void store.openCardWorkingSession?.({
                  cardId: selectedNode.card_id || selectedNode.cardIds?.[0] || selectedNode.id || selectedKey,
                  workerSessionId: selectedNode.worker_session_id || selectedCard?.worker_session_id || ''
                }),
                children: 'Worker Session ↗'
              }),
              jsx('button', {
                type: 'button', className: BTN,
                'data-action': 'dag-discuss-in-lane-chat',
                onClick: () => void store.discussInLaneChat?.({ ...selectedNode, lane, card_id: selectedNode.card_id || selectedNode.id || selectedKey }),
                children: 'Discuss in Lane Chat'
              }),
              matchingAsk
                ? jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'dag-open-inbox',
                    style: ACCENT,
                    onClick: () => store.openInAttention?.(matchingAsk.uid),
                    children: 'Inbox →'
                  })
                : null
            ]
          })
        : null
    ]
  })
}
