# Motion, voice sync and real-browser audio tests

Depth for steps 4 and 7 of the workflow. The shell already implements cover/autoplay/pause/mute; this is about
writing scenes that move well and proving the sync works.

## Drawing the subject
- Draw the main character as a JS function returning an SVG string in a fixed local box with feet on a known
  baseline (e.g. `kd({sex, nymph, pads, wingCls})`, 300×140, feet at y=140). Place it with an outer
  `<g transform="translate() scale()">` and animate an inner `<g class="...">`. Reuse it for every variant
  (male/female, juvenile stages, flipped with `scale(-s s)`), so all chapters stay on-model.
- Scenery from small helpers (`leaf(x,y,len,angle,fill)`) plus a seeded RNG reset inside `svg()`, so a scene
  renders identically every time (cover and chapter, screenshots).
- Kids: bigger eye with a highlight, small smile, cheek blush; on-stage counters/labels ("Nom nom: 3",
  "There it is!"); simple words with the real term once ("feelers (antennae)", "egg sword" for ovipositor).

## CSS motion rules
- `transform-box: fill-box` + a `%` `transform-origin` (e.g. `100% 100%` for an antenna base) instead of
  hand-computed pivots inside scaled groups.
- A CSS `transform` overrides the SVG `transform` attribute: never animate the element that carries the placement
  transform; nest a `<g>` for the animation.
- JS-moved actors: `el.style.transform = 'translate(Xpx,Ypx) scale(s)'` + a CSS `transition` (px = user units
  inside the SVG). Retrigger a one-shot class: remove it, `void el.getBBox()`, add it again.
- Ripple/sound rings: animate `transform: scale()` with `vector-effect: non-scaling-stroke`, not `r`.
- Every infinite loop has a purpose (calling, hopping, searching). The shell stops animation under
  `prefers-reduced-motion` and freezes it on pause.

## Capture and numeric motion defaults

Open the built HTML with `?render`: audio and wall-clock progression stay frozen. `window.DURATION`
is the sum of chapter cue durations plus the existing 1.2 s interchapter holds (including the final hold).
`window.seek(t)` synchronously clamps finite seconds to `[0, DURATION]`, rebuilds the selected chapter,
replays scene-owned `ctx.every`/`ctx.later` callbacks and samples CSS animations at local chapter time.
Capture frame i by calling `seek(i / fps)` before a screenshot. Seek backwards and repeat the same time;
the pixels must match after a wall-clock wait. Launch headless Chromium with `--disable-lcd-text`
and `--disable-partial-raster` for byte-exact capture: LCD text can retain old glyph fringes
after replacement even in a static heading, and partial raster reuse can retain fractional
progress-edge pixels. Keep browser version, viewport and device scale fixed; these flags select
fresh grayscale rasterization, not a tolerance or masked comparison. The capture tests also
exercise repeated end-to-start seeks and same-task chapter changes with strict screenshot equality.
Raw `setTimeout`, `Date`, unseeded random, network side effects,
CSS transitions and external state in scene code are outside this contract. Use pure `scene.render(t, ctx)`
for continuous poses; it must derive the whole pose from local time, not integrate deltas. `ctx.clock()`
is the cue clock. Timer replay has a 100,000 callback bound and throws rather than silently dropping work.

Review a contact sheet at every declared beat and 0.2 s transition scrubs; make a final sheet from the
encoded video too. Watch the actual published video for motion quality. Do not substitute a sheet for playback.

- Entrances: `cubic-bezier(0.16, 1, 0.3, 1)`; exits: `cubic-bezier(0.6, 0, 0.9, 0.35)` at half
  the entrance duration; state-to-state: `cubic-bezier(0.65, 0, 0.35, 1)`. Linear for continuous motion only.
- Subject fills 60–70% of its viewport; labels at least 34 px on a 1080-pixel canvas (scale proportionally).
- Hold readable states for 1 s plus 0.25 s per word beyond three.
- Fetch one real reference image/diagram; use a single `MODEL` to drive parts, labels and gauges.
  Cite every numeric input and show one independently tool-computed dimensional hand check in the report.

Adapted from [elvarofficial/teardown](https://github.com/elvarofficial/teardown) at a91262a (MIT),
whose motion/review rules credit [whaleyxbt/claude-motion](https://github.com/whaleyxbt/claude-motion).
These are bounded explainer defaults, not an adoption of its three.js runtime.

## Syncing visuals to the narration
- `ctx.cue(phrase)` = `indexOf(phrase) / text length × clip duration`: character-proportional, accurate to ~1 s
  because tts.py trims leading silence. Pick phrases that start sentences.
- In `enter(ctx)`: `ctx.every(render, 150)`, where `render` derives a state key from `ctx.clock()` vs the cue marks
  and only touches the DOM when the key changes. Spread N steps evenly inside one sentence span.
- CSS loop with a timed reveal at 50 % of the loop: set `animationDuration = 2 × ctx.cue('There it is')`.
- An interactive scene (tap hotspots) stops following the voice once the child taps (`auto = false`).

## Testing audio without sound (chrome-devtools MCP)
1. Before starting playback: `evaluate_script` that wraps `HTMLMediaElement.prototype.play` to set
   `this.muted = true` and stash `window.__a = this`, plus an `error` collector. Without it the narration plays out
   loud on the user's machine.
2. Start with a real click (`click` on the cover's snapshot uid, or `#cover` click inside the same script). A
   reload drops the wrapper: re-install it after every `navigate_page`.
3. Seek `__a.currentTime` to cue times and read `#title`, `#cap .on`, stage labels; seek to `duration - 0.3` to
   check auto-advance and the last-chapter replay state.
4. A tab opened in the background has throttled timers: `select_page bringToFront:true` and check
   `document.visibilityState` before judging timer-driven behaviour.

## Narration QA
- Transcribe each mp3 (inline `audio/mpeg`) with a current Gemini flash text model in parallel; ask for verbatim
  text plus skipped/mispronounced words and any preamble. Model names rotate: if one 404s, list
  `GET /v1beta/models?key=…` and pick the newest flash.
