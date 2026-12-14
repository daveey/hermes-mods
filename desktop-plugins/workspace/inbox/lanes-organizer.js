import { useEffect, useState } from 'react'
import { useValue } from '@hermes/plugin-sdk'
import { jsx, jsxs } from 'react/jsx-runtime'
import { reconcileLaneOrganization } from './client-lane-order.js'

const control = { border: 0, background: 'transparent', color: 'var(--ui-text-tertiary, currentColor)', cursor: 'pointer', borderRadius: 3, padding: '2px 4px', font: 'inherit' }
const accent = 'var(--theme-primary, var(--accent, #888))'

function restoreFocus(lane, section = '') {
  requestAnimationFrame(() => {
    const root = document.querySelector('[data-slot=organized-lanes]')
    const grip = lane === null ? null : [...(root?.querySelectorAll('[data-slot=lane-drag-handle]') || [])].find(el => el.getAttribute('aria-label') === `Move lane ${lane}`)
    const header = [...(root?.querySelectorAll('[data-section-id]') || [])].find(el => el.dataset.sectionId === section)?.querySelector('[data-slot=lane-group-header] [aria-expanded]:not(:disabled)')
    ;(grip || header || document.querySelector('[aria-label="Create lane section"]'))?.focus()
  })
}

export function NewLaneSection({ store }) {
  const [editing, setEditing] = useState(false)
  const [name, setName] = useState('')
  return editing ? jsxs('form', {
    style: { display: 'flex', gap: 3, minWidth: 0 },
    onSubmit: e => { e.preventDefault(); if (!name.trim()) return; store.addSidebarSection(name); setName(''); setEditing(false) },
    children: [jsx('input', { autoFocus: true, 'aria-label': 'Section name', maxLength: 80, value: name,
      style: { width: 100, minWidth: 0, color: 'inherit', background: 'transparent', border: `1px solid ${accent}` },
      onChange: e => setName(e.target.value), onKeyDown: e => { e.stopPropagation(); if (e.key === 'Escape') setEditing(false) } }),
      jsx('button', { type: 'submit', style: control, 'aria-label': 'Create section', children: 'Add' }),
      jsx('button', { type: 'button', style: control, 'aria-label': 'Cancel section', onClick: () => setEditing(false), children: '×' })]
  }) : jsx('button', { type: 'button', style: control, title: 'Create lane section', 'aria-label': 'Create lane section', onClick: () => setEditing(true), children: '+' })
}

// Drag payload is local to this mounted organizer. Never accept foreign text or
// lane identities from another window. A dedicated grip cannot navigate a lane.
export function OrganizedLanes({ store, children }) {
  const saved = useValue(store.$laneOrganization)
  const nodes = new Map(children.map(node => [node.props['data-lane'], node]))
  const namesKey = JSON.stringify([...nodes.keys()].sort())
  useEffect(() => { store.reconcileSidebarLanes(JSON.parse(namesKey)) }, [store, namesKey])
  const organization = reconcileLaneOrganization(saved, [...nodes.keys()])
  const placed = new Set([...organization.lanes, ...organization.sections.flatMap(s => s.lanes)])
  organization.lanes.push(...[...nodes.keys()].filter(id => !placed.has(id)).sort())
  const [drag] = useState({ current: null })
  const [over, setOver] = useState('')
  const [dragKind, setDragKind] = useState('')
  const [menu, setMenu] = useState('')
  const [editing, setEditing] = useState('')
  const [name, setName] = useState('')
  const [message, setMessage] = useState('')
  const clearDrag = () => { drag.current = null; setOver(''); setDragKind('') }
  useEffect(() => { window.addEventListener('blur', clearDrag); return () => window.removeEventListener('blur', clearDrag) }, [])
  const start = (e, kind, id) => {
    e.stopPropagation(); drag.current = { kind, id }; setMenu(''); setDragKind(kind)
    e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', kind === 'lane' ? 'Lane' : 'Section')
  }
  const target = (key, kind, action) => ({
    onDragOver: e => { if (drag.current?.kind !== kind) return; e.preventDefault(); e.stopPropagation(); e.dataTransfer.dropEffect = 'move'; setOver(key) },
    onDragLeave: e => { if (!e.currentTarget.contains(e.relatedTarget)) setOver('') },
    onDrop: e => { if (drag.current?.kind !== kind) return; e.preventDefault(); e.stopPropagation(); action(drag.current.id); setMessage('Order saved'); clearDrag() },
    style: { boxShadow: over === key ? `inset 0 2px 0 ${accent}` : undefined, background: over === key ? 'var(--chrome-action-hover, #ffffff12)' : undefined }
  })
  const groups = [{ id: '', name: 'No section', lanes: organization.lanes, collapsed: false }, ...organization.sections]
  const lane = (id, group) => {
    const node = nodes.get(id)
    if (!node) return null
    const visible = group.lanes.filter(n => nodes.has(n))
    const i = visible.indexOf(id)
    const move = before => { store.moveSidebarLane(id, group.id, before); setMessage(`${id} moved`); restoreFocus(id, group.id); }
    return jsxs('div', { 'data-slot': 'organized-lane', 'data-lane-id': id, ...target(`lane:${id}`, 'lane', moved => store.moveSidebarLane(moved, group.id, id)), children: [
      jsxs('div', { style: { display: 'flex', alignItems: 'center' }, children: [
        jsx('button', { type: 'button', draggable: true, 'data-slot': 'lane-drag-handle', 'aria-label': `Move lane ${id}`,
          'aria-expanded': menu === `lane:${id}`, title: 'Drag to reorder · Click for move controls', style: { ...control, cursor: 'grab', padding: '2px 0', width: 14, flexShrink: 0 },
          onDragStart: e => start(e, 'lane', id), onDragEnd: clearDrag,
          onClick: e => { e.stopPropagation(); setMenu(menu === `lane:${id}` ? '' : `lane:${id}`) }, children: '⠿' }), node
      ] }),
      menu === `lane:${id}` ? jsxs('div', { 'data-slot': 'lane-move-controls', style: { display: 'flex', gap: 4, padding: '3px 6px', flexWrap: 'wrap' },
        onKeyDown: e => { e.stopPropagation(); if (e.key === 'Escape') { setMenu(''); restoreFocus(menu.startsWith('lane:') ? menu.slice(5) : null, group.id) } }, children: [
          jsx('button', { type: 'button', style: control, disabled: i === 0, onClick: () => move(visible[i - 1]), children: 'Move up' }),
          jsx('button', { type: 'button', style: control, disabled: i === visible.length - 1, onClick: () => move(visible[i + 2] ?? null), children: 'Move down' }),
          jsx('select', { 'aria-label': `Section for ${id}`, value: group.id, style: { maxWidth: '100%', color: 'inherit', background: 'var(--ui-background, #222)' },
            onChange: e => { store.moveSidebarLane(id, e.target.value); setMessage(`${id} moved`); setMenu(''); restoreFocus(id, e.target.value) },
            children: groups.map(s => jsx('option', { value: s.id, children: s.name }, s.id)) }),
          jsx('button', { type: 'button', style: control, onClick: () => { setMenu(''); restoreFocus(id, group.id) }, children: 'Done' })]
      }) : null
    ] }, id)
  }
  const section = group => {
    const index = organization.sections.findIndex(s => s.id === group.id)
    const drop = target(`group:${group.id}`, 'lane', id => store.moveSidebarLane(id, group.id))
    return jsxs('div', { 'data-slot': group.id ? 'lane-group' : 'lane-list', 'data-section-id': group.id,
      style: group.id ? { marginTop: 4, borderRadius: 5, background: 'color-mix(in srgb, var(--foreground, currentColor) 5%, transparent)', boxShadow: 'inset 0 0 0 1px color-mix(in srgb, var(--foreground, currentColor) 6%, transparent)' } : undefined, children: [
      group.id ? jsxs('div', {
        ...drop, 'data-slot': 'lane-group-header', style: { ...drop.style, display: 'flex', alignItems: 'center', gap: 0, minHeight: 24, padding: '0 4px 0 0', fontSize: '0.68rem' },
        children: [
          group.id ? jsx('button', { type: 'button', draggable: true, style: { ...control, cursor: 'grab', order: 1 }, 'aria-label': `Move section ${group.name}`,
            onDragStart: e => start(e, 'section', group.id), onDragEnd: clearDrag,
            onClick: () => setMenu(menu === `section:${group.id}` ? '' : `section:${group.id}`), children: '⠿' }) : null,
          jsx('button', { type: 'button', style: { ...control, display: 'flex', alignItems: 'center', gap: 0, padding: '2px 0', textAlign: 'left', flex: 1, minWidth: 0, overflowWrap: 'anywhere' }, disabled: !group.id,
            'aria-expanded': !group.collapsed, onClick: () => store.updateSidebarSection(group.id, { collapsed: !group.collapsed }),
            children: [jsx('span', { style: { width: 14, flexShrink: 0, textAlign: 'center' }, children: group.collapsed ? '▸ ' : '▾ ' }), jsx('span', { 'data-slot': 'lane-group-title', children: group.name })] }),
          group.id ? jsx('button', { type: 'button', style: { ...control, order: 2 }, 'aria-label': `Edit section ${group.name}`, onClick: () => setMenu(menu === `section:${group.id}` ? '' : `section:${group.id}`), children: '···' }) : null
        ]
      }) : null,
      menu === `section:${group.id}` ? jsxs('div', { style: { display: 'flex', flexWrap: 'wrap', gap: 3 }, onKeyDown: e => { e.stopPropagation(); if (e.key === 'Escape') { setMenu(''); restoreFocus(menu.startsWith('lane:') ? menu.slice(5) : null, group.id) } }, children: [
        jsx('button', { type: 'button', style: control, disabled: index === 0, onClick: () => { store.moveSidebarSection(group.id, organization.sections[index - 1].id); restoreFocus(null, group.id) }, children: 'Move up' }),
        jsx('button', { type: 'button', style: control, disabled: index === organization.sections.length - 1, onClick: () => { store.moveSidebarSection(group.id, organization.sections[index + 2]?.id ?? null); restoreFocus(null, group.id) }, children: 'Move down' }),
        jsx('button', { type: 'button', style: control, onClick: () => { setEditing(group.id); setName(group.name); setMenu('') }, children: 'Rename' }),
        jsx('button', { type: 'button', style: control, title: 'Lanes return to the main list', onClick: () => { store.removeSidebarSection(group.id); setMenu(''); setMessage('Section removed; lanes returned to the main list'); restoreFocus(null) }, children: 'Remove section' })
      ] }) : null,
      editing === group.id && group.id ? jsxs('form', { onSubmit: e => { e.preventDefault(); if (!name.trim()) return; store.updateSidebarSection(group.id, { name }); setEditing(''); restoreFocus(null, group.id) }, children: [
        jsx('input', { autoFocus: true, 'aria-label': 'Rename section', maxLength: 80, value: name, style: { width: '65%' }, onChange: e => setName(e.target.value), onKeyDown: e => { e.stopPropagation(); if (e.key === 'Escape') { setEditing(''); restoreFocus(null, group.id) } } }),
        jsx('button', { type: 'submit', style: control, children: 'Save' }), jsx('button', { type: 'button', style: control, onClick: () => { setEditing(''); restoreFocus(null, group.id) }, children: 'Cancel' })
      ] }) : null,
      !group.collapsed ? group.lanes.map(id => lane(id, group)) : null,
      // Keep append targets compact and stable during dragging so headers never move
      // under the pointer. Only an empty named section needs a full-row hint.
      !group.collapsed ? jsx('div', { ...target(`end:${group.id}`, 'lane', id => store.moveSidebarLane(id, group.id)), 'data-slot': 'lane-group-drop',
        style: { ...target(`end:${group.id}`, 'lane', () => {}).style, minHeight: group.id && !group.lanes.some(id => nodes.has(id)) ? 24 : 4, fontSize: '0.65rem', paddingLeft: 18, color: 'var(--ui-text-tertiary, currentColor)' },
        children: group.id && !group.lanes.some(id => nodes.has(id)) ? 'Drop lanes here' : null }) : null
    ] }, group.id)
  }
  return jsxs('div', { 'data-slot': 'organized-lanes', 'data-drag-kind': dragKind, onKeyDown: e => { if (e.key === 'Escape') { clearDrag(); setMenu('') } }, children: [
    ...groups.map(group => group.id ? jsx('div', { ...target(`section:${group.id}`, 'section', id => store.moveSidebarSection(id, group.id)), children: section(group) }, group.id) : section(group)),
    jsx('div', { ...target('sections-end', 'section', id => store.moveSidebarSection(id)), 'data-slot': 'sections-end-drop', style: { ...target('sections-end', 'section', () => {}).style, minHeight: dragKind === 'section' ? 24 : 0 } }),
    jsx('span', { role: 'status', 'aria-live': 'polite', style: { position: 'absolute', width: 1, height: 1, overflow: 'hidden', clipPath: 'inset(50%)' }, children: message })
  ] })
}
