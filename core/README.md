# Core mods archive

This directory previously held the `NousResearch/hermes-agent` fork-patch mirror
(`0001`–`7018`, 50 bridges, mirror policies/replays, verification scripts, and 2,210
feature spec docs) through `2026-11-28` (`667040a6a`).

Those historical patch series and spec files were removed from the working tree after
Hermes realigned to upstream (`realign/upstream-v2`). They remain preserved in full in
git history immediately prior to this cleanup (`3be1f95b9`):

```sh
git show 3be1f95b9:core/README.md
git checkout 3be1f95b9 -- core/
```
