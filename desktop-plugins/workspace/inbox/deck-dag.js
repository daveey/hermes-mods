import { useValue } from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'
import {
  ACCENT,
  BTN,
  C,
  FALLBACK_BOOL_ATOM,
  str
} from './aurora-client.js'
import { loopToneColor } from './deck-status.js'

const DONE_STACK_KEY = '__done_stack__'
const DONE_STACK_TEXT_COLOR = 'color-mix(in srgb, #16a34a 76%, var(--foreground))'

const CORE_DAG_LEGEND = [
  ['#3b82f6', 'Running'],
  ['#06b6d4', 'Ready'],
  ['#a855f7', 'Scheduled / CI'],
  ['#f59e0b', 'Blocked'],
  ['#71717a', 'Dep-gated'],
  ['#22c55e', 'Done']
]

function isDagDoneStatus(status) {
  return ['done', 'settled', 'completed'].includes(str(status).trim().toLowerCase())
}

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
  const unstackedDagLanes = useValue(store.$unstackedDagLanes || FALLBACK_BOOL_ATOM) || {}
  const nodes = Array.isArray(view?.telemetry?.dagNodes) ? view.telemetry.dagNodes : []
  const cardById = buildDagCardMap(view)
  if (!nodes.length) {
    return jsx('div', {
      'data-slot': 'loops-tab-dag',
      style: { padding: 16, textAlign: 'center', color: C.muted, fontSize: '0.78rem', border: `1px dashed ${C.border}`, borderRadius: 8 },
      children: 'No DAG dependency nodes reported for this loop yet.'
    })
  }
  const byKey = new Map(nodes.map(n => [str(n.key || n.id || n.card_id), n]))
  const statusByKey = new Map()
  const doneKeys = new Set()
  let hasFailedNode = false
  for (const n of nodes) {
    const k = str(n.key || n.id || n.card_id)
    const st = resolveDagNodeStatus(n, cardById)
    statusByKey.set(k, st)
    if (isDagDoneStatus(st)) doneKeys.add(k)
    if (['failed', 'fail'].includes(st.toLowerCase())) hasFailedNode = true
  }

  const fullEdges = []
  const parentsOf = new Map()
  const childrenOf = new Map()
  for (const n of nodes) {
    const k = str(n.key || n.id || n.card_id)
    const deps = Array.isArray(n.deps) ? n.deps : (Array.isArray(n.depends_on) ? n.depends_on : [])
    for (const d of deps) {
      const dk = str(d)
      if (!byKey.has(dk) || dk === k) continue
      fullEdges.push({ from: dk, to: k })
      if (!parentsOf.has(k)) parentsOf.set(k, new Set())
      parentsOf.get(k).add(dk)
      if (!childrenOf.has(dk)) childrenOf.set(dk, new Set())
      childrenOf.get(dk).add(k)
    }
  }

  const laneStackKey = str(lane || view?.lane || 'default').trim() || 'default'
  const canStackDone = doneKeys.size >= 2
  const selectedIsDone = Boolean(selectedKey && doneKeys.has(selectedKey))
  const isUnstacked = Boolean(unstackedDagLanes[laneStackKey]) || selectedIsDone
  const isDoneStacked = canStackDone && !isUnstacked

  const hasDoneAncestorMemo = new Map()
  const hasDoneAncestor = (key, visiting = new Set()) => {
    if (hasDoneAncestorMemo.has(key)) return hasDoneAncestorMemo.get(key)
    if (visiting.has(key)) return false
    visiting.add(key)
    let found = false
    for (const pk of (parentsOf.get(key) || [])) {
      if (doneKeys.has(pk) || hasDoneAncestor(pk, visiting)) {
        found = true
        break
      }
    }
    visiting.delete(key)
    hasDoneAncestorMemo.set(key, found)
    return found
  }

  const colMap = new Map()
  const pushColItem = (col, item) => {
    if (!colMap.has(col)) colMap.set(col, [])
    colMap.get(col).push(item)
  }
  if (isDoneStacked) {
    pushColItem(0, { isStack: true, key: DONE_STACK_KEY, count: doneKeys.size })
  }
  for (const n of nodes) {
    const k = str(n.key || n.id || n.card_id)
    if (isDoneStacked && doneKeys.has(k)) continue
    const rawCol = Number.isFinite(Number(n.depth ?? n.col)) ? Number(n.depth ?? n.col) : 0
    const col = (isDoneStacked && hasDoneAncestor(k)) ? Math.max(1, rawCol) : Math.max(0, rawCol)
    pushColItem(col, { isStack: false, key: k, node: n })
  }

  const cols = [...colMap.keys()].sort((a, b) => a - b)
  const nodeW = 156
  const nodeH = 26
  const colGap = 186
  const rowGap = 34
  const padX = 12
  const padY = 12
  const pos = new Map()
  const renderItems = []
  let maxRows = 1
  cols.forEach((col, ci) => {
    const list = colMap.get(col) || []
    maxRows = Math.max(maxRows, list.length)
    list.forEach((item, ri) => {
      pos.set(item.key, { x: padX + ci * colGap, y: padY + ri * rowGap })
      renderItems.push(item)
    })
  })
  const svgW = Math.max(420, padX * 2 + Math.max(0, cols.length - 1) * colGap + nodeW + 8)
  const svgH = Math.max(96, padY * 2 + Math.max(0, maxRows - 1) * rowGap + nodeH + 8)

  const displayEdges = []
  if (isDoneStacked) {
    const seenDisplayEdges = new Set()
    for (const e of fullEdges) {
      const fromDone = doneKeys.has(e.from)
      const toDone = doneKeys.has(e.to)
      if (fromDone && toDone) continue
      const from = fromDone ? DONE_STACK_KEY : e.from
      const to = toDone ? DONE_STACK_KEY : e.to
      const edgeId = `${from}->${to}`
      if (seenDisplayEdges.has(edgeId)) continue
      seenDisplayEdges.add(edgeId)
      displayEdges.push({ from, to })
    }
  } else {
    displayEdges.push(...fullEdges)
  }

  const upstream = new Set()
  const downstream = new Set()
  if (selectedKey && byKey.has(selectedKey)) {
    const walk = (start, map, out) => {
      const q = [start]
      while (q.length) {
        const cur = q.shift()
        for (const nxt of (map.get(cur) || [])) {
          if (nxt !== start && !out.has(nxt)) { out.add(nxt); q.push(nxt) }
        }
      }
    }
    walk(selectedKey, parentsOf, upstream)
    walk(selectedKey, childrenOf, downstream)
  }
  const stackIsUpstream = isDoneStacked && [...doneKeys].some(dk => upstream.has(dk))
  const stackIsDownstream = isDoneStacked && [...doneKeys].some(dk => downstream.has(dk))
  const isEndpointInBlast = key => {
    if (key === DONE_STACK_KEY) return stackIsUpstream || stackIsDownstream
    return key === selectedKey || upstream.has(key) || downstream.has(key)
  }

  const selectedNode = selectedKey ? byKey.get(selectedKey) || null : null
  const selectedCard = resolveDagNodeCard(selectedNode, cardById)
  const selectedStatus = selectedNode ? (statusByKey.get(selectedKey) || resolveDagNodeStatus(selectedNode, cardById, 'unknown')) : 'unknown'
  const matchingAsk = selectedNode
    ? attention.find(e => e.card_id && str(e.card_id) === str(selectedNode.card_id || selectedNode.cardIds?.[0] || selectedNode.id || selectedNode.key))
    : null
  const legendItems = hasFailedNode ? [...CORE_DAG_LEGEND, ['#ef4444', 'Failed']] : CORE_DAG_LEGEND
  const handleToggleDoneStack = () => {
    if (isDoneStacked) {
      store.toggleDagDoneStack?.(laneStackKey, true)
    } else {
      if (selectedIsDone) store.$selectedDagKey?.set(null)
      store.toggleDagDoneStack?.(laneStackKey, false)
    }
  }

  return jsxs('div', {
    'data-slot': 'loops-tab-dag',
    style: { display: 'flex', flexDirection: 'column', gap: 8 },
    children: [
      jsxs('div', {
        'data-slot': 'loops-dag-toolbar',
        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '5px 10px', fontSize: '0.68rem', color: C.muted },
        children: [
          jsx('span', {
            style: { fontVariantNumeric: 'tabular-nums', whiteSpace: 'nowrap' },
            title: 'Click any node to highlight upstream & downstream blast radius',
            children: `${nodes.length} nodes · ${fullEdges.length} edges`
          }),
          jsx('div', {
            'data-slot': 'loops-dag-legend',
            style: { display: 'inline-flex', flexWrap: 'wrap', alignItems: 'center', gap: '4px 9px' },
            children: legendItems.map(([color, lbl]) => jsxs('span', {
              'data-legend-item': lbl.toLowerCase(),
              style: { display: 'inline-flex', alignItems: 'center', gap: 4, whiteSpace: 'nowrap' },
              children: [
                jsx('span', {
                  style: {
                    width: 8,
                    height: 8,
                    borderRadius: 2.5,
                    border: `1.3px solid ${color}`,
                    background: `color-mix(in srgb, ${color} 20%, transparent)`,
                    flexShrink: 0
                  }
                }),
                jsx('span', { children: lbl })
              ]
            }, lbl))
          }),
          jsxs('div', {
            style: { marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 6 },
            children: [
              canStackDone
                ? jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'dag-toggle-done-stack',
                    'aria-expanded': isDoneStacked ? 'false' : 'true',
                    style: { height: 20, padding: '0 7px', fontSize: '0.67rem' },
                    onClick: handleToggleDoneStack,
                    children: isDoneStacked ? `Unstack ${doneKeys.size} done` : `Stack ${doneKeys.size} done`
                  })
                : null,
              selectedNode
                ? jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'dag-reset',
                    style: { height: 20, padding: '0 7px', fontSize: '0.67rem' },
                    onClick: () => store.$selectedDagKey.set(null),
                    children: 'Reset Selection'
                  })
                : null
            ]
          })
        ]
      }),
      jsx('div', {
        style: { overflow: 'auto', border: `1px solid ${C.border}`, borderRadius: 8, background: 'color-mix(in srgb, var(--foreground) 2%, transparent)' },
        children: jsxs('svg', {
          'data-slot': 'loops-dag-svg',
          viewBox: `0 0 ${svgW} ${svgH}`,
          style: { width: svgW, height: svgH, display: 'block' },
          children: [
            ...displayEdges.map((e, idx) => {
              const p1 = pos.get(e.from)
              const p2 = pos.get(e.to)
              if (!p1 || !p2) return null
              const x1 = p1.x + nodeW + (e.from === DONE_STACK_KEY ? 4 : 0)
              const y1 = p1.y + nodeH / 2 + (e.from === DONE_STACK_KEY ? 2 : 0)
              const x2 = p2.x
              const y2 = p2.y + nodeH / 2
              const cx = (x1 + x2) / 2
              const lit = !selectedNode || (isEndpointInBlast(e.from) && isEndpointInBlast(e.to))
              return jsx('path', {
                d: `M ${x1} ${y1} C ${cx} ${y1}, ${cx} ${y2}, ${x2} ${y2}`,
                fill: 'none',
                stroke: lit ? (selectedNode ? '#3b82f6' : 'currentColor') : 'currentColor',
                strokeOpacity: lit ? 0.65 : 0.14,
                strokeWidth: lit && selectedNode ? 2 : 1.25
              }, `edge-${idx}`)
            }),
            ...renderItems.map(item => {
              const p = pos.get(item.key)
              if (!p) return null
              if (item.isStack) {
                const dimmed = Boolean(selectedNode && !stackIsUpstream && !stackIsDownstream)
                return jsxs('g', {
                  'data-slot': 'dag-done-stack',
                  'data-action': 'dag-unstack-done',
                  'data-done-count': item.count,
                  'data-blast': stackIsUpstream ? 'upstream' : stackIsDownstream ? 'downstream' : 'none',
                  'aria-label': `${item.count} completed tasks — click to unstack`,
                  transform: `translate(${p.x}, ${p.y})`,
                  style: { cursor: 'pointer', opacity: dimmed ? 0.28 : 1 },
                  onClick: () => store.toggleDagDoneStack?.(laneStackKey, true),
                  children: [
                    jsx('rect', {
                      x: 4,
                      y: 4,
                      width: nodeW,
                      height: nodeH,
                      rx: 5,
                      fill: 'var(--background, #18181b)',
                      stroke: '#22c55e',
                      strokeOpacity: 0.35,
                      strokeWidth: 1.1
                    }),
                    jsx('rect', {
                      x: 2,
                      y: 2,
                      width: nodeW,
                      height: nodeH,
                      rx: 5,
                      fill: 'var(--background, #18181b)',
                      stroke: '#22c55e',
                      strokeOpacity: 0.58,
                      strokeWidth: 1.1
                    }),
                    jsx('rect', {
                      width: nodeW,
                      height: nodeH,
                      rx: 5,
                      fill: 'color-mix(in srgb, #22c55e 14%, var(--background, #18181b))',
                      stroke: '#22c55e',
                      strokeWidth: 1.5
                    }),
                    jsx('rect', {
                      x: 3,
                      y: 4,
                      width: 3,
                      height: nodeH - 8,
                      rx: 1.5,
                      fill: '#22c55e'
                    }),
                    jsx('text', {
                      x: 10,
                      y: 16.5,
                      fill: DONE_STACK_TEXT_COLOR,
                      fontSize: 10.5,
                      fontWeight: 700,
                      children: `✓ ${item.count} done`
                    }),
                    jsx('text', {
                      x: nodeW - 7,
                      y: 16.5,
                      textAnchor: 'end',
                      fill: DONE_STACK_TEXT_COLOR,
                      fontSize: 9,
                      fontWeight: 650,
                      children: 'unstack ▾'
                    })
                  ]
                }, DONE_STACK_KEY)
              }

              const n = item.node
              const k = item.key
              const isSel = k === selectedKey
              const isUp = upstream.has(k)
              const isDown = downstream.has(k)
              const dimmed = Boolean(selectedNode && !isSel && !isUp && !isDown)
              const nodeStatus = statusByKey.get(k) || resolveDagNodeStatus(n, cardById)
              const unblocksCount = Number(n.unblocks) || (childrenOf.get(k)?.size || 0)
              const tone = loopToneColor(nodeStatus)
              const rawTitle = str(n.title || k)
              const maxChars = unblocksCount > 0 ? 19 : 23
              const clippedTitle = rawTitle.length > maxChars ? `${rawTitle.slice(0, maxChars - 1)}…` : rawTitle
              return jsxs('g', {
                'data-slot': 'dag-node',
                'data-node-key': k,
                'data-node-status': nodeStatus,
                'data-unblocks': unblocksCount,
                'data-blast': isSel ? 'selected' : isUp ? 'upstream' : isDown ? 'downstream' : 'none',
                'aria-label': `${rawTitle} (${nodeStatus}${unblocksCount ? ` · unblocks ${unblocksCount}` : ''})`,
                transform: `translate(${p.x}, ${p.y})`,
                style: { cursor: 'pointer', opacity: dimmed ? 0.28 : 1 },
                onClick: () => {
                  if (!isSel && canStackDone && selectedIsDone && !unstackedDagLanes[laneStackKey]) {
                    store.toggleDagDoneStack?.(laneStackKey, true)
                  }
                  store.$selectedDagKey.set(isSel ? null : k)
                },
                children: [
                  jsx('rect', {
                    width: nodeW,
                    height: nodeH,
                    rx: 5,
                    fill: isSel
                      ? 'color-mix(in srgb, #3b82f6 22%, var(--background, #18181b))'
                      : `color-mix(in srgb, ${tone} 11%, var(--background, #18181b))`,
                    stroke: isSel ? '#3b82f6' : isDown ? '#f59e0b' : tone,
                    strokeWidth: isSel ? 2.1 : 1.25
                  }),
                  jsx('rect', {
                    x: 3,
                    y: 4,
                    width: 3,
                    height: nodeH - 8,
                    rx: 1.5,
                    fill: tone
                  }),
                  jsx('text', {
                    x: 10,
                    y: 16.5,
                    fill: 'currentColor',
                    fontSize: 10.5,
                    fontWeight: 600,
                    children: clippedTitle
                  }),
                  unblocksCount > 0
                    ? jsx('text', {
                        x: nodeW - 7,
                        y: 16.5,
                        textAnchor: 'end',
                        fill: tone,
                        fontSize: 9,
                        fontWeight: 700,
                        children: `→${unblocksCount}`
                      })
                    : null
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
