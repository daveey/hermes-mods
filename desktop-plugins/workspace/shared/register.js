// Registers every view against one shared event hub; one broken view never takes the others down.
import { createEventHub, createViewContext } from './view-context.js'

export function registerViews(ctx, views) {
  const hub = createEventHub(ctx)
  const failed = []
  for (const [name, view] of views) {
    try {
      view.register(createViewContext(ctx, name, hub))
    } catch (error) {
      failed.push(name)
      console.error(`[workspace] view ${name} failed to register`, error)
    }
  }
  return { hub, failed }
}
