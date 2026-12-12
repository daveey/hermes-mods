// Desktop Workspace: Inbox/Lanes, Session Panel, Runners/CI, Merge queues, Hub status, Auto-Vetter and Throughput
// as sub-views of ONE Desktop plugin sharing one gateway-event tap (and, through it, Aurora's SSE-driven invalidations).
import { registerViews } from './shared/register.js'
import inbox from './inbox/view.js'
import sessionPanel from './session-panel/view.js'
import runners from './runners/view.js'
import mergeQueues from './merge-queues/view.js'
import hubStatus from './hub-status/view.js'
import vetter from './vetter/view.js'
import throughput from './throughput/view.js'

export const VIEWS = [
  ['inbox', inbox], ['session-panel', sessionPanel], ['runners', runners], ['merge-queues', mergeQueues],
  ['hub-status', hubStatus], ['vetter', vetter], ['throughput', throughput]
]

export default {
  id: 'workspace',
  name: 'Workspace',
  description: 'Inbox and lanes, session panel, runners and CI, merge queues, hub status, auto-vetter and throughput on one shared event stream.',
  register(ctx) { registerViews(ctx, VIEWS) }
}
