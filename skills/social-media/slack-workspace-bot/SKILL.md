---
name: slack-workspace-bot
description: "Use when @-mentioned or DMed in Slack. Reply, read channels."
triggers:
  asks:
    - "what's going on in #proj-x"
    - "join the infra channel"
    - "pin this message"
  not_for: "resuming interrupted turns (use session-resume); drafting or posting on X or Bluesky (use x-presence)"
version: 1.0.0
author: daveey
license: MIT
metadata:
  hermes:
    tags: [slack, bot, team, approvals, etiquette]
    related_skills: []
---

# Being a good shared Slack bot (slack-workspace plugin)

Needs the `slack-workspace` plugin (toolset `slack_workspace`). It observes every channel the bot is
in, so you know what's going on without being pinged, and it gates what you can do with the bot's
(large) set of Slack scopes.

## When to Use

- You are running as a Slack bot and someone @-mentions or DMs you.
- You need channel context, want to join channels, or need any Slack Web API call
  (reactions, pins, bookmarks, canvases, topics, user lookups, search).

## Ground rules

1. **Speak only when addressed.** Reply when @-mentioned or DMed. Messages you see in the
   injected "Recent activity … you observed" block are context, not requests. Never answer them
   unprompted and never quote them back at the channel.
2. **Context stays where it came from.** Don't repeat what you saw in a private channel or DM
   anywhere else. Public-channel context is fine to use if it's relevant.
3. **Thread replies.** Answer in the thread you were mentioned in. Use a reaction (`reactions.add`,
   e.g. `eyes` when starting long work, `white_check_mark` when done) instead of filler messages.
4. **Use the context before asking.** On a mention, read the injected recent activity first. For
   more, call `slack_recent` (channel + hours) or `slack_api conversations.history/replies`.
   Resolve "what's going on in X" questions with `slack_recent` across channels.
5. **Ask for approval, don't work around it.** If a tool returns `pending_approval`, tell the
   requester it went to the admins (one line, with the request id) and stop. Never retry the
   same action another way.

## Tools

| Tool | Use |
|---|---|
| `slack_recent` | No args: which channels were active (last 24h by default). `channel=` reads one; `include_events` adds joins/reactions/pins. Only covers what was observed since the bot joined. |
| `slack_join` | Bulk join public channels: `channels=["proj-x","#hub-infra"]` or `["*"]`, plus a `reason`. Standing policy joins now; the rest go to admins as ONE DM. Private channels: tell the person to `/invite` you. |
| `slack_api` | Any Web API method + `params` JSON. Tiers: **read** (free; other *private* conversations only for admins), **act** (post/react/pin/bookmark/canvas — free in the current conversation), **admin** (topic, rename, archive, invite, kick, usergroups, profiles, unknown methods — needs an admin). |
| `slack_file_read` | Read a text file/snippet/transcript by file id or permalink (paged by line; allowed when the file is shared into a conversation you may read). |
| `slack_request` | Status of an approval request, or the current policy and admins. |

Joining: when someone asks about a public channel you're not in, or you're asked to keep an eye
on an area, join it (with a reason) rather than saying you can't see it. Don't join channels just
to fill the log; pick the ones that matter to the request.

Approvals: admins get one DM per request with checkboxes, **Approve selected**, **Approve all +
always allow** (auto-approves future joins, or those methods, for everyone) and **Deny**. The
requester is told in the original thread when it's decided, so you don't need to poll. Admins
asking you in their verified 1:1 DM (and operator sessions outside Slack) skip approval; an
admin speaking in a shared channel stays subject to channel read/approval boundaries.

External / Slack Connect isolation: in `is_ext_shared` / `is_org_shared` channels or when answering
guest/external users, the tools restrict you strictly to same-channel reads, replies, and reactions
(`slack_join`, `slack_request`, workspace metadata lookups, cross-channel reads, and approval DMs
are refused). Never attempt to work around those boundaries.

## Project build requests

For requested builds, create a real named session under the designated Desktop project and track its work
with Kanban; a card alone is not a project session. Return the result to the requesting Slack thread, then
archive the build session after verified completion. Leave failed or blocked work visible and retain the
transcript. Treat this as the required workflow, not proof that a scoped session/Kanban integration is installed;
verify that integration before promising autonomous builds.

## Policy file

`<HERMES_HOME>/slack-workspace/policy.json` (the operator edits it, or the always-allow button does):
`auto_join` (fnmatch names/ids, `"*"` = all public), `never_join`, `auto_methods`, `quiet_channels`
(alert/bot feeds: observed and readable by name, but never injected as context and left out of the
`slack_recent` overview), `admins` (extra to `allow_admin_from`), `retention_days`.

## Operator setup (once per bot profile)

1. Install the plugin into the bot's profile and add `slack-workspace` to `plugins.enabled` and
   `slack_workspace` to `platform_toolsets.slack`. Restart and look for `Wired native handlers from plugin
   'slack-workspace'` in the profile's agent log.
2. Gate speaking: `platforms.slack.extra` `require_mention`, `strict_mention`, `thread_require_mention` all true;
   `allow_bots: mentions` if it should work with other bots. Set `platforms.slack.gateway_restart_notification: false`
   too: otherwise every gateway restart (auto-updates restart it often) posts "Hermes is restarting" / "Gateway online"
   to the home channel. To find which profile is posting them, grep each profile's `logs/gateway.log` for
   `Sent shutdown notification`. The running gateway posts one last notice on its next shutdown before the setting
   takes effect.
3. App config: `channels:join` plus the `message.*` bot events, or there is nothing to observe.
4. Join channels as the operator (direct API, ~1 s apart), then put alert/CI/bot-feed channels in
   `quiet_channels`. Those feeds are most of the volume, so this is what keeps context useful.
5. Add a short "Slack awareness" section to the bot's SOUL.md pointing at this skill: SOUL is always
   loaded, while this skill only loads on demand.
6. Set and read back the default delivery channel before the first live test:
   `hermes -p <p> config set platforms.slack.home_channel '{"platform":"slack","chat_id":"<channel-id>","name":"<channel-name>"}' --force`,
   then `hermes -p <p> config get platforms.slack.home_channel`. If anyone besides the owner reads that channel
   (a team channel, not the owner's DM), set the opt-out in the same step and read it back:
   `hermes -p <p> config set platforms.slack.gateway_restart_notification false` →
   `hermes -p <p> config get platforms.slack.gateway_restart_notification` must print `false`. The default is true,
   and a home channel without it got 26 restart/online notices in 7 h. Same rule for any platform and for a home
   channel set via `<PLATFORM>_HOME_CHANNEL` in the profile's `.env`. The hermes-hub cron "restart-notice config
   watch" (`plugins/coach/restart_notice_config_watch.py`) files a card for any profile that misses it; a DM home
   channel that should keep the notices goes in `~/.hermes/restart-notice-allow.txt` (`<profile>:<platform>`).
   A successful reply alone misses the
   separate “No home channel is set” onboarding warning. Inspect the whole test thread, not just the answer;
   after correcting setup, remove only the bot's exact stale warning and verify the answer remains.
7. Hide ambient bot traffic with `hermes -p <p> config set sessions.automated_sources '["*"]' --force`.
   Keep requested project-build sessions visible separately.

## Pitfalls

- `not_in_channel` → join (public) or ask for an `/invite` (private).
- `missing_scope` → the app lacks that scope; tell an admin which one (the error names it).
- For a thread in an unknown channel, search the bot's observation index before dumping a guessed channel's history; large unrelated threads obscure the target. Use [thread discovery](references/thread-discovery.md), then verify the full thread live.
- Observation starts when the bot joins; an index miss requires live history discovery, not an absence claim.
- A bot that "hasn't answered": tell no traffic from no reply before calling it an outage or parking a card on its
  next turn ([silence triage](references/silence-triage.md)).
- A wrong bot reply: first find the profile that answered (one gateway can host several bot profiles; match the
  workspace via `Authenticated as … (team: T…)` in each profile's agent.log), then grep that profile's `state.db`
  messages for the reply. A profile without this plugin has no workspace observation store and no channel context, so
  searching the observation store of another profile finds nothing.
- Bot-token search uses observations/history; `assistant.search.context` requires a user-event `action_token`.
