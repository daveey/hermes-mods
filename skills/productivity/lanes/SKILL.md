---
name: lanes
description: Use when viewing or changing lane policy. Read CP first.
---

# Lane policy

Use the configured control plane's lanes tools. The control plane owns the schema,
validation, revisions, expiry and effective policy; do not duplicate its value lists.

1. Call lanes_describe to discover the current switches and supported values.
2. Call lanes_view for the exact lane. Read its revision, effective values,
   attribution, expiry and overridden_by before proposing a change.
3. Explain the intended effect and use lanes_set with a reason, dry_run first,
   and expected_revision from that read. Apply only the requested changes.
4. Read lanes_view again to verify effective policy. On a revision conflict,
   re-read and reconsider; never blindly replay a stale update. If a request
   times out, read before deciding whether to retry.

Lanes never cap concurrency: max_concurrent_runs must remain null. Use pause and
resume for lifecycle control, role_policy/preset for role behavior, or
clear_concurrency to remove a stray legacy cap. Do not expose or use numeric caps,
cap modes, CI overrides, target-share controls or concurrency throttling. Red main
holds merges, not builder concurrency; the worker pool scales horizontally.

Use the dedicated pause/resume operations when the schema/tool exposes them;
preserve the pause epoch when resuming. Never emulate pause with a zero cap.
Prefer the narrowest role-policy change. Check effective policy rather than
assuming a preset won over an existing override. Let CP own TTL expiry and manager
cadence; never rewrite local manager cron schedules to mirror a dial.

If lanes tools are absent, report the missing capability. Do not fall back to
legacy lane PUT writes, fabricate tool arguments, or claim a successful update.
