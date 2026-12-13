import { atom } from '@hermes/plugin-sdk'

const KEY = 'sidebarLaneOrganization.v1'
const validId = value => typeof value === 'string' && value.length > 0 && value.length <= 256 && !/[\u0000-\u001f]/.test(value)
const title = value => typeof value === 'string' ? value.replace(/[\u0000-\u001f]/g, '').trim().slice(0, 80) : ''
const compare = (a, b) => a < b ? -1 : a > b ? 1 : 0

// Keep absent lanes: empty/partial reads and temporary API failures are not deletes.
// SDK storage supplies the same plugin/profile preference scope as lanesHeight.
export function normalizeLaneOrganization(raw) {
  const seen = new Set()
  const ids = new Set()
  const lanes = values => (Array.isArray(values) ? values : []).filter(id => {
    if (!validId(id) || seen.has(id)) return false
    seen.add(id)
    return true
  })
  const sections = []
  if (raw?.version === 1 && Array.isArray(raw.sections)) {
    for (const section of raw.sections) {
      if (!validId(section?.id) || ids.has(section.id) || !title(section.name)) continue
      ids.add(section.id)
      sections.push({ id: section.id, name: title(section.name), collapsed: section.collapsed === true, lanes: lanes(section.lanes) })
    }
  }
  return { version: 1, sections, lanes: lanes(raw?.version === 1 ? raw.lanes : []) }
}

export function reconcileLaneOrganization(raw, names) {
  const state = normalizeLaneOrganization(raw)
  const known = new Set([...state.lanes, ...state.sections.flatMap(s => s.lanes)])
  const added = [...new Set(names.filter(validId))].filter(id => !known.has(id)).sort(compare)
  state.lanes.push(...added)
  return state
}

export function createLaneOrganization(ctx) {
  const $laneOrganization = atom(normalizeLaneOrganization(ctx.storage?.get?.(KEY, null)))
  const save = next => {
    next = normalizeLaneOrganization(next)
    if (JSON.stringify(next) === JSON.stringify($laneOrganization.get())) return
    ctx.storage?.set?.(KEY, next)
    $laneOrganization.set(next)
  }
  const reconcileSidebarLanes = names => save(reconcileLaneOrganization($laneOrganization.get(), names))
  const moveSidebarLane = (lane, sectionId = '', before = null) => {
    const state = normalizeLaneOrganization($laneOrganization.get())
    const target = sectionId ? state.sections.find(s => s.id === sectionId)?.lanes : state.lanes
    if (!target || lane === before || ![state.lanes, ...state.sections.map(s => s.lanes)].some(ls => ls.includes(lane))) return
    if (before !== null && !target.includes(before)) return
    for (const list of [state.lanes, ...state.sections.map(s => s.lanes)]) {
      const i = list.indexOf(lane)
      if (i >= 0) list.splice(i, 1)
    }
    target.splice(before === null ? target.length : target.indexOf(before), 0, lane)
    save(state)
  }
  const addSidebarSection = name => {
    name = title(name)
    if (!name) return
    const state = normalizeLaneOrganization($laneOrganization.get())
    let n = 1
    while (state.sections.some(s => s.id === `section-${n}`)) n++
    state.sections.push({ id: `section-${n}`, name, collapsed: false, lanes: [] })
    save(state)
  }
  const updateSidebarSection = (id, patch) => {
    const state = normalizeLaneOrganization($laneOrganization.get())
    const section = state.sections.find(s => s.id === id)
    if (!section) return
    if (typeof patch.name === 'string' && title(patch.name)) section.name = title(patch.name)
    if (typeof patch.collapsed === 'boolean') section.collapsed = patch.collapsed
    save(state)
  }
  const removeSidebarSection = id => {
    const state = normalizeLaneOrganization($laneOrganization.get())
    const section = state.sections.find(s => s.id === id)
    if (!section) return
    state.lanes.push(...section.lanes)
    state.sections = state.sections.filter(s => s.id !== id)
    save(state)
  }
  const moveSidebarSection = (id, before = null) => {
    const state = normalizeLaneOrganization($laneOrganization.get())
    const section = state.sections.find(s => s.id === id)
    if (!section || id === before || (before !== null && !state.sections.some(s => s.id === before))) return
    state.sections = state.sections.filter(s => s.id !== id)
    state.sections.splice(before === null ? state.sections.length : state.sections.findIndex(s => s.id === before), 0, section)
    save(state)
  }
  return { $laneOrganization, reconcileSidebarLanes, moveSidebarLane, addSidebarSection, updateSidebarSection, removeSidebarSection, moveSidebarSection }
}
