# Lanes / Projects divider

The Workspace contribution owns the Lanes list above Projects. Drag its small
horizontal handle down to show more lanes. The handle has a row-resize cursor;
keyboard focus supports Up/Down (16 px), Shift+Up/Down (64 px), Home and End.

`lanesHeight` in the existing plugin storage persists the desired list height.
Window resizing clamps the visible height without overwriting the preference.
The normal list minimum is 80 px; 128 px is reserved below the handle for Projects.
In very small windows the Lanes minimum yields to available space. Collapsing
Lanes removes the handle and its listeners. Pointer capture ends on pointer-up,
cancel, capture loss, window blur or component unmount.

## Verification

- `node --test desktop-plugins/workspace/inbox/test/lanes-resize.test.mjs`
  checks accessible markup, preference restoration and collapsed rendering.
- `HERMES_DESKTOP_PACKAGE=/path/to/deps/package.json node --test desktop-plugins/workspace/inbox/test/*.test.mjs`
  runs the existing inbox contract suite (including real React/jsdom).
- `HERMES_DESKTOP_DIR=/path/to/deps node --test desktop-plugins/workspace/inbox/lanes-resize.browser.test.mjs`
  runs isolated Chromium pointer dragging outside the sidebar, storage reload,
  viewport clamp/recovery, keyboard sizing and cleanup. Dependencies: React,
  react-dom, esbuild and Playwright; set `CHROMIUM_PATH` for a nondefault Chrome.
  This fixture renders the actual Lanes component, but uses a minimal sidebar
  shell and SDK adapter. It does not prove activation in the packaged Desktop.
