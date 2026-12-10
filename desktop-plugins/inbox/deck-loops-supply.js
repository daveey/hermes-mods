import { jsx, jsxs } from 'react/jsx-runtime'
import {
  ACCENT,
  BTN,
  C,
  str
} from './aurora-client.js'
import { WaitingGraphBadge } from './deck-dag.js'
import { loopToneColor } from './deck-status.js'

export function renderSupplyTab({
  waterfall,
  specs,
  probes,
  ideas,
  actionBusy,
  store,
  selectedLane,
  header,
  decidedSpecs
}) {
  return jsxs('div', {
    'data-slot': 'loops-tab-kaizen',
    style: { display: 'flex', flexDirection: 'column', gap: 14 },
    children: [
      // 4-Tier Waterfall Summary
      jsxs('div', {
        'data-slot': 'loops-waterfall',
        style: { display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 8 },
        children: (waterfall.length ? waterfall : [{ tier: 'T1', label: 'Active Bugs', count: 0 }, { tier: 'T2', label: 'Specs', count: specs.length }, { tier: 'T3', label: 'Probes', count: probes.length }, { tier: 'T4', label: 'Ideas', count: ideas.length }]).map((w, idx) =>
          jsxs('div', {
            style: { padding: 10, borderRadius: 8, border: `1px solid ${C.border}` },
            children: [
              jsx('div', { style: { fontSize: '0.68rem', color: C.muted, fontWeight: 700 }, children: `${str(w.tier || `T${idx + 1}`)} · ${str(w.label || '')}` }),
              jsx('div', { style: { fontSize: '1.1rem', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }, children: String(w.count ?? 0) })
            ]
          }, idx)
        )
      }),
      // Probes + Run Probes
      jsxs('div', {
        'data-slot': 'loops-probes',
        style: { display: 'flex', flexDirection: 'column', gap: 8, padding: 12, borderRadius: 10, border: `1px solid ${C.border}` },
        children: [
          jsxs('div', {
            style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between' },
            children: [
              jsx('strong', { style: { fontSize: '0.82rem' }, children: `Probes (${probes.length})` }),
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'run-probes',
                disabled: actionBusy === 'doctor',
                onClick: () => void store.runLoopDoctor?.({ lane: selectedLane, repo_path: header.repo_path || '', run_probes: true }),
                children: actionBusy === 'doctor' ? 'Running…' : '▶ Run Probes'
              })
            ]
          }),
          !probes.length
            ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: 'No probes configured yet.' })
            : probes.map((pr, idx) =>
                jsxs('div', {
                  style: { display: 'flex', alignItems: 'center', gap: 8, fontSize: '0.78rem' },
                  children: [
                    jsx('span', { style: { width: 7, height: 7, borderRadius: '50%', background: loopToneColor(pr.status) } }),
                    jsx('span', { style: { fontWeight: 600 }, children: str(pr.name || pr.id) }),
                    jsx('span', { style: { color: C.muted, flex: 1 }, children: str(pr.message || pr.summary || '') })
                  ]
                }, idx)
              )
        ]
      }),
      // 3-Stage docs/specs/ Pipeline
      jsxs('div', {
        'data-slot': 'loops-specs-pipeline',
        style: { display: 'flex', flexDirection: 'column', gap: 8, padding: 12, borderRadius: 10, border: `1px solid ${C.border}` },
        children: [
          jsx('strong', { style: { fontSize: '0.82rem' }, children: `docs/specs/ Pipeline (${specs.length})` }),
          !specs.length
            ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: 'No specs in pipeline.' })
            : specs.map((sp, idx) => {
                const rawRef = str(sp.file || sp.path || sp.spec_file || sp.basename || sp.id || '').trim().replace(/^\/+/, '')
                const sf = str(sp.basename || rawRef.split('/').pop())
                const stage = str(sp.stage || sp.status || 'proposed')
                const optDec = decidedSpecs[`${selectedLane}:${rawRef}`] || decidedSpecs[`${selectedLane}:${sf}`]
                const effectiveStage = optDec
                  ? (optDec === 'approve' ? 'active' : (optDec === 'defer' || optDec === 'backlog' ? 'backlog' : 'rejected'))
                  : stage
                return jsxs('div', {
                  'data-slot': 'spec-row',
                  style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8, padding: '6px 8px', borderRadius: 7, border: `1px solid ${C.border}`, fontSize: '0.78rem' },
                  children: [
                    jsx('span', { style: { padding: '1px 6px', borderRadius: 999, border: `1px solid ${C.border}`, fontSize: '0.65rem', textTransform: 'uppercase' }, children: effectiveStage }),
                    jsx('span', { style: { fontWeight: 600, flex: 1 }, children: str(sp.title || sf) }),
                    effectiveStage.toLowerCase() === 'proposed'
                      ? jsxs('div', {
                          style: { display: 'inline-flex', gap: 6 },
                          children: [
                            jsx('button', { type: 'button', className: BTN, 'data-action': 'spec-approve', style: ACCENT, onClick: () => void store.submitSpecDecision?.({ lane: selectedLane, repo_path: header.repo_path || '', spec_file: sf, decision: 'approve' }), children: 'Approve' }),
                            jsx('button', { type: 'button', className: BTN, 'data-action': 'spec-reject', onClick: () => void store.submitSpecDecision?.({ lane: selectedLane, repo_path: header.repo_path || '', spec_file: sf, decision: 'reject' }), children: 'Reject' })
                          ]
                        })
                      : null
                  ]
                }, idx)
              })
        ]
      }),
      // docs/ideas/ Funnel (highlighting preserved rejected / weak-evidence dead ends)
      jsxs('div', {
        'data-slot': 'loops-ideas-funnel',
        style: { display: 'flex', flexDirection: 'column', gap: 6, padding: 12, borderRadius: 10, border: `1px solid ${C.border}` },
        children: [
          jsx('strong', { style: { fontSize: '0.82rem' }, children: `docs/ideas/ Funnel (${ideas.length})` }),
          !ideas.length
            ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: 'No ideas recorded yet.' })
            : ideas.map((idItem, idx) => {
                const st = str(idItem.status || 'open').toLowerCase()
                const isDeadEnd = st === 'rejected' || st === 'weak-evidence'
                return jsxs('div', {
                  'data-slot': 'idea-row',
                  'data-dead-end': isDeadEnd ? 'true' : 'false',
                  style: { display: 'flex', alignItems: 'center', gap: 8, fontSize: '0.78rem', opacity: isDeadEnd ? 0.85 : 1 },
                  children: [
                    jsx('span', {
                      style: {
                        padding: '1px 6px',
                        borderRadius: 999,
                        border: `1px solid ${isDeadEnd ? '#f59e0b' : C.border}`,
                        color: isDeadEnd ? '#f59e0b' : C.muted,
                        fontSize: '0.65rem',
                        fontWeight: isDeadEnd ? 650 : 500
                      },
                      children: isDeadEnd ? `Preserved · ${st}` : st
                    }),
                    jsx('span', { style: { fontWeight: 550, flex: 1 }, children: str(idItem.title || idItem.file) }),
                    idItem.priority ? jsx('span', { style: { fontSize: '0.68rem', color: C.muted }, children: str(idItem.priority) }) : null
                  ]
                }, idx)
              })
        ]
      })
    ]
  })
}

export function renderCardExplorer({
  explorerStatus,
  setExplorerStatus,
  groupFilter,
  store,
  groups,
  explorerQuery,
  setExplorerQuery,
  filteredExplorerCards,
  cardSt,
  cardMs,
  cardRc,
  cardMr,
  view
}) {
  return jsxs('div', {
    'data-slot': 'loops-tab-explorer',
    style: { display: 'flex', flexDirection: 'column', gap: 10 },
    children: [
      jsxs('div', {
        style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
        children: [
          ...[
            { id: 'all', label: 'All' },
            { id: 'running', label: 'Running' },
            { id: 'ci', label: 'CI / Merge Queue' },
            { id: 'dep_gated', label: 'Dep-Gated' },
            { id: 'done', label: 'Done' }
          ].map(f =>
            jsx('button', {
              type: 'button',
              className: BTN,
              'data-explorer-status': f.id,
              'aria-pressed': explorerStatus === f.id ? 'true' : 'false',
              style: explorerStatus === f.id ? ACCENT : undefined,
              onClick: () => setExplorerStatus(f.id),
              children: f.label
            }, f.id)
          ),
          jsxs('select', {
            'data-slot': 'explorer-group-select',
            value: groupFilter || 'all',
            onChange: e => store.$explorerGroupFilter.set(e.target.value),
            style: { height: 26, borderRadius: 6, border: `1px solid ${C.border}`, background: 'var(--background, #18181b)', color: 'var(--foreground)', fontSize: '0.75rem' },
            children: [
              jsx('option', { value: 'all', children: 'All Milestones' }),
              ...groups.map(g => jsx('option', { value: str(g.id ?? g.name), children: str(g.name || g.label || g.id) }, str(g.id ?? g.name)))
            ]
          }),
          jsx('input', {
            type: 'search',
            'data-slot': 'explorer-search',
            value: explorerQuery,
            placeholder: 'Filter cards…',
            onChange: e => setExplorerQuery(e.target.value),
            style: { marginLeft: 'auto', width: 190, height: 26, padding: '0 8px', borderRadius: 6, border: `1px solid ${C.border}`, background: 'transparent', color: 'var(--foreground)', fontSize: '0.75rem' }
          })
        ]
      }),
      jsx('div', {
        'data-slot': 'explorer-card-list',
        style: { display: 'flex', flexDirection: 'column', gap: 6 },
        children: !filteredExplorerCards.length
          ? jsx('div', { style: { fontSize: '0.78rem', color: C.muted, padding: 12 }, children: 'No cards match the current filter.' })
          : filteredExplorerCards.map((c, idx) => {
              const cid = str(c.id || c.card_id || idx)
              const st = cardSt(c)
              const grp = cardMs(c)
              const rc = cardRc(c)
              const mr = cardMr(c)
              const rpct = Math.min(100, Math.round((rc / mr) * 100))
              return jsxs('div', {
                'data-slot': 'explorer-card-row',
                style: { display: 'flex', alignItems: 'center', gap: 10, padding: '7px 10px', borderRadius: 8, border: `1px solid ${C.border}`, fontSize: '0.78rem' },
                children: [
                  jsx('span', { style: { width: 7, height: 7, borderRadius: '50%', background: loopToneColor(st) } }),
                  jsx('span', { style: { flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', fontWeight: 550 }, children: str(c.title || cid) }),
                  jsx(WaitingGraphBadge, { card: c, view }),
                  grp ? jsx('span', { style: { fontSize: '0.7rem', color: C.muted }, children: grp }) : null,
                  jsxs('div', {
                    'data-slot': 'card-runs-bar',
                    style: { display: 'inline-flex', alignItems: 'center', gap: 5, fontSize: '0.7rem', color: C.muted, fontVariantNumeric: 'tabular-nums' },
                    children: [
                      jsx('span', { children: `Runs ${rc}/${mr}` }),
                      jsx('div', {
                        style: { width: 42, height: 5, borderRadius: 999, background: 'color-mix(in srgb, var(--foreground) 12%, transparent)', overflow: 'hidden' },
                        children: jsx('div', { style: { width: `${rpct}%`, height: '100%', background: rpct >= 80 ? '#f59e0b' : '#3b82f6' } })
                      })
                    ]
                  }),
                  jsx('button', {
                    type: 'button',
                    className: BTN,
                    onClick: () => void store.openCardWorkingSession?.({ cardId: cid, workerSessionId: c.worker_session_id || '' }),
                    children: '↗'
                  })
                ]
              }, cid)
            })
      })
    ]
  })
}
