// Public entry point for the Loops page and lane deck. Registration lives in plugin.js.

export { ROLE_COLOR_MAP, roleColor } from './deck-role-mix.js'
export { ROLE_POLICY_LEVELS, ROLE_POLICY_TTLS, RolePolicyControlBar } from './deck-role-policy.js'
export { saturationTierMeta, parseLaneCapInput } from './deck-saturation.js'
export { summarizeLaneGuardian, LaneGuardianPill, LaneGuardianPanel } from './deck-guardian.js'
export { RoleRoiStrip } from './deck-role-roi.js'
export { filterBurnSeriesByWindow } from './deck-burn-charts.js'
export { waitingGraphBadge, WaitingGraphBadge } from './deck-dag.js'
export { LoopsPage } from './deck-loops-page.js'
export { CANONICAL_DECK_ROLES, RoleLogWidePage } from './deck-role-log.js'
export { buildLaneMilestoneRows, buildLaneInFlightRows, isLoopCardActivelyRunning } from './deck-lane-progress-model.js'
export { LaneDeckRightPane } from './deck-lane-pane.js'
