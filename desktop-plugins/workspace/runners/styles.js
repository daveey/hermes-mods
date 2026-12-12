// Split from runners/view.js: styles


export const CSS = `
.hermes-fleet-scaler-group{display:flex;gap:16px;flex-wrap:wrap}
.hermes-fleet-cap{position:relative}
.hermes-fleet-cap>button{background:none;border:0;color:inherit;cursor:pointer;font:inherit;padding:0}
.hermes-fleet-cap>button:hover::after,.hermes-fleet-cap>button:focus-visible::after{content:attr(data-tip);position:absolute;right:0;bottom:100%;padding:5px 8px;background:var(--ui-bg-primary,#222);border:1px solid var(--ui-border,#555);border-radius:4px;white-space:nowrap;z-index:11;font-size:11px}
.hermes-fleet-cap-editor{position:absolute;right:0;top:100%;z-index:10;display:flex;gap:6px;padding:8px;background:var(--ui-bg-primary,#222);border:1px solid var(--ui-border,#555);border-radius:6px;white-space:nowrap}
.hermes-fleet-cap-editor input{width:52px}
.hermes-fleet-scaler{display:flex;align-items:center;gap:16px;flex-wrap:wrap;font-size:11px;color:var(--ui-text-secondary);margin:6px 0 10px}
.hermes-fleet-scaler label{display:flex;align-items:center;gap:6px;white-space:nowrap}
.hermes-fleet-scaler input{width:110px;accent-color:var(--ui-text-secondary)}
.hermes-fleet-scaler output{min-width:1ch;font-variant-numeric:tabular-nums}
.hermes-ci-chip{display:inline-flex;align-items:center;gap:6px;color:var(--ui-text-tertiary,#8b8b94);font-size:10px;line-height:1;white-space:nowrap}
.hermes-ci-chip.is-stale{opacity:.45}
.hermes-ci-label{font-size:10px;font-weight:600;color:#a9a9b2;letter-spacing:.03em;margin-right:1px}
.hermes-ci-dot{width:6px;height:6px;border-radius:50%;background:#d08a1e}
.hermes-ci-dot.is-bad{background:#d64545}
.hermes-ci-section{display:inline-flex;align-items:center;gap:3px}
.hermes-ci-grid{display:inline-grid;grid-auto-flow:column;grid-template-rows:repeat(2,4px);grid-auto-columns:4px;gap:1px;flex:none}
.hermes-ci-pip{width:4px;height:4px;border-radius:50%;background:rgba(255,255,255,.14)}
.hermes-ci-pip.is-busy{background:#2ea043}
.hermes-ci-pip.is-full,.hermes-ci-pip.is-busy-warn{background:#d64545}
.hermes-ci-pip.is-offline{background:transparent;box-shadow:inset 0 0 0 1px rgba(255,255,255,.34)}
.hermes-ci-pip.is-warn{background:transparent;box-shadow:inset 0 0 0 1px #d64545}
.hermes-ci-pip.is-warn.is-busy-warn{background:#d64545}
.hermes-ci-number{font-variant-numeric:tabular-nums;color:#2ea043;font-size:10px}
.hermes-ci-divider{width:1px;height:9px;background:rgba(255,255,255,.16)}
.hermes-ci-panel{font-size:12px;padding:12px 14px;color:var(--ui-text-primary,#e6e6ea)}
.hermes-ci-head{display:flex;justify-content:space-between;font-weight:600;margin-bottom:8px}
.hermes-ci-head>span:last-child{font-weight:400;color:var(--ui-text-tertiary,#8b8b94)}
.hermes-ci-panel section{margin-top:10px}
.hermes-ci-section-head{display:flex;align-items:center;gap:8px;padding:4px 0;border-bottom:1px solid rgba(255,255,255,.08);margin-bottom:4px}
.hermes-ci-section-head b{font-size:12px;width:44px}
.hermes-ci-section-head>.hermes-ci-grid{zoom:1.5}
.hermes-ci-section-head>span:last-child{margin-left:auto;color:var(--ui-text-tertiary,#8b8b94)}
.hermes-ci-row{display:grid;grid-template-columns:180px minmax(0,1fr) 44px;align-items:center;gap:8px;padding:3px 0}
.hermes-ci-name,.hermes-ci-labels{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hermes-ci-row-detail{display:flex;gap:6px;align-items:center;min-width:0}
.hermes-ci-slot-action{display:inline-flex;flex:none;align-items:center;justify-content:center;width:12px;height:12px;padding:0;border:0;background:none;color:inherit}
button.hermes-ci-slot-action{cursor:pointer}
.hermes-ci-slot-action .hermes-ci-grid{zoom:1.5}
.hermes-ci-slot-action:focus-visible{outline:1px solid #d08a1e;outline-offset:2px}
.hermes-ci-labels{color:#6f6f78;font-size:11px}
.hermes-ci-count{text-align:right;font-variant-numeric:tabular-nums;color:var(--ui-text-tertiary,#8b8b94)}
.hermes-ci-elastic-strip{display:inline-grid;grid-auto-flow:column;grid-template-rows:repeat(3,4px);grid-auto-columns:4px;gap:1px;flex:none;max-width:45%;overflow:hidden}
.hermes-ci-elastic-strip i{display:block;width:4px;height:4px;border-radius:1px;background:#2ea043}
.hermes-ci-offline-name{font:inherit;color:inherit;padding:0;border:0;background:none}
button.hermes-ci-offline-name{cursor:pointer}
button.hermes-ci-offline-name:hover{text-decoration:underline}
.hermes-ci-note{color:#7b7b84;font-size:11px;padding:3px 0;overflow-wrap:anywhere}
.hermes-ci-panel>.hermes-ci-note{margin-top:10px}
[data-slot="runners-chip"]{white-space:nowrap}
.hermes-workers-chip{display:inline-flex;align-items:center;gap:5px;line-height:1}
.hermes-workers-chip-label{font-size:10px;font-weight:600;color:var(--ui-text-secondary,#a9a9b2);letter-spacing:.02em}
.hermes-workers-spark{display:block;flex:none;overflow:visible}
.hermes-workers-spark-bar.is-zero{fill:rgba(63,185,80,.45)}
.hermes-workers-spark-bar.is-warn{fill:#d08a1e}
.hermes-workers-spark-bar.is-bad{fill:#f85149}
.hermes-workers-chip-count{font-size:10px;font-variant-numeric:tabular-nums;font-weight:600}
.hermes-workers-chip-count.is-zero{color:var(--ui-text-tertiary,#8b8b94)}
.hermes-workers-chip-count.is-warn{color:#e3a008}
.hermes-workers-chip-count.is-bad{color:#f85149}
.hermes-fleet-chipgroups{display:inline-flex;align-items:center;gap:15px}
.hermes-fleet-chippool{display:inline-flex;align-items:center;gap:4px}
.hermes-fleet-chippool:empty{display:none}
.hermes-fleet-chipgroup{display:inline-grid;grid-auto-flow:column;grid-template-rows:repeat(2,4px);grid-auto-columns:4px;gap:1px;padding:1px;border-radius:2px}
.hermes-fleet-chipgroup.is-hub{box-shadow:0 0 0 1px rgba(255,255,255,.32)}
.hermes-fleet-chipgroup.is-lost{box-shadow:0 0 0 1px #d64545}
.hermes-fleet-chipgroup.is-trouble-bad{box-shadow:0 0 0 1px #d64545;background:rgba(214,69,69,.18)}
.hermes-fleet-chipgroup.is-trouble-warn{box-shadow:0 0 0 1px #d08a1e;background:rgba(208,138,30,.14)}
.hermes-fleet-pip{width:4px;height:4px;border-radius:1px;background:rgba(255,255,255,.14)}
.hermes-fleet-pip.is-busy{background:#2ea043}
.hermes-fleet-pip.is-lost{background:#d64545}
.hermes-fleet-pip.is-thr{background:repeating-linear-gradient(45deg,transparent 0 1px,#d08a1e 1px 2.2px)}
.hermes-fleet-pip.is-drain{background:#388bfd}
.hermes-fleet-pip.is-gone{background:transparent;box-shadow:inset 0 0 0 1px rgba(56,139,253,.35)}
.hermes-fleet-pip.is-boot{background:transparent;box-shadow:inset 0 0 0 1px #d4a72c}
.hermes-fleet-pip.is-booted{background:#d4a72c}
@keyframes hermes-fleet-launch-pulse{50%{opacity:.35}}
.hermes-fleet-chipgroup.is-launching{animation:hermes-fleet-launch-pulse 1.4s ease-in-out infinite}
@media (prefers-reduced-motion:reduce){.hermes-fleet-chipgroup.is-launching{animation:none}}
.hermes-fleet{display:flex;flex-direction:column;gap:3px;font-size:12px;padding:4px}
.hermes-fleet>:not(.hermes-fleet-gw){contain:inline-size}
.hermes-fleet-head{display:flex;justify-content:space-between;margin-top:8px;font-weight:600;text-transform:uppercase;font-size:11px;color:var(--ui-text-secondary)}
.hermes-fleet-head:first-child{margin-top:0}
.hermes-fleet-refreshing{font-weight:400;text-transform:none;color:var(--ui-text-tertiary)}
.hermes-fleet-stale-banner{display:flex;align-items:center;justify-content:space-between;gap:8px;margin:4px 0;padding:4px 8px;border:1px solid rgba(208,138,30,.45);border-radius:4px;background:rgba(208,138,30,.12);color:#e3b341;font-size:11px}
.hermes-fleet-unmatched{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0}
.hermes-fleet-unmatched:empty{display:none}
.hermes-fleet-trouble{font-size:11px;padding:1px 6px;border-radius:3px;background:rgba(127,127,127,.14);color:var(--ui-text-secondary);font-variant-numeric:tabular-nums;cursor:help}
.hermes-fleet-retry{flex-shrink:0;padding:1px 7px;border:1px solid rgba(208,138,30,.6);border-radius:3px;background:transparent;color:inherit;font:inherit;font-weight:600;cursor:pointer}
.hermes-fleet-retry:hover:not(:disabled){background:rgba(208,138,30,.2)}
.hermes-fleet-retry:disabled{opacity:.55;cursor:default}
.hermes-fleet-gw.is-snapshot-stale{opacity:.65}
.hermes-fleet-row{display:grid;grid-template-columns:150px minmax(0,1fr) 44px;column-gap:8px;align-items:center;min-height:20px}
.hermes-fleet-name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-fleet-slots{display:flex;flex-wrap:wrap;align-items:center;gap:2px}
.hermes-fleet-waiting{margin-left:6px;font-size:11px;white-space:nowrap;font-variant-numeric:tabular-nums;color:var(--ui-text-secondary)}
.hermes-fleet-count{text-align:right;font-variant-numeric:tabular-nums;color:var(--ui-text-secondary)}
.hermes-fleet-meta,.hermes-fleet-warning{grid-column:2/4;font-size:11px;color:var(--ui-text-tertiary)}
.hermes-fleet-meta:empty{display:none}
.hermes-fleet-load{grid-column:2/4;display:flex;flex-wrap:wrap;gap:10px;font-size:11px;color:var(--ui-text-secondary);font-variant-numeric:tabular-nums}
.hermes-fleet-load.is-none,.hermes-fleet-load.is-stale{color:var(--ui-text-tertiary)}
.hermes-fleet-meter{display:inline-flex;align-items:center;gap:3px;white-space:nowrap}
.hermes-fleet-bar{display:inline-block;width:36px;height:5px;border-radius:3px;background:var(--ui-stroke-secondary);overflow:hidden}
.hermes-fleet-bar>span{display:block;height:100%;background:var(--ui-text-secondary)}
.hermes-fleet-bar.is-high>span{background:#d9822b}
.hermes-fleet-bar.is-bad>span{background:#d64545}
.hermes-fleet-bar.is-warn>span{background:#d08a1e}
.hermes-fleet-warning{color:var(--ui-text-secondary)}
.hermes-fleet-group-head{display:grid;grid-template-columns:12px 10px minmax(0,1fr) auto 44px;column-gap:6px;align-items:center;width:100%;min-height:22px;padding:0;border:0;background:transparent;color:inherit;font:inherit;text-align:left;cursor:pointer}
.hermes-fleet-group-head:hover{background:var(--chrome-action-hover)}
.hermes-fleet-group-name{font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-fleet-group-meta{font-size:11px;color:var(--ui-text-tertiary);white-space:nowrap}
.hermes-fleet-chev{color:var(--ui-text-tertiary);font-size:10px}
.hermes-fleet-group>.hermes-fleet-row{padding-left:18px}
.hermes-fleet-gw{display:grid;grid-template-columns:repeat(8,max-content) minmax(max-content,1fr) max-content;row-gap:3px}
.hermes-fleet-gw>.hermes-fleet-row,.hermes-fleet-cols{display:grid;grid-column:1/-1;grid-template-columns:subgrid;column-gap:16px;align-items:center;white-space:nowrap}
.hermes-fleet-gw>.hermes-fleet-row>*{grid-row:1}
.hermes-fleet-cols{font-size:10px;text-transform:uppercase;letter-spacing:.04em;color:var(--ui-text-tertiary)}
.hermes-fleet-cols>[data-col=waiting],.hermes-fleet-cols>[data-col=ineligible],.hermes-fleet-cols>[data-col=count],.hermes-fleet-cols>[data-col=tok]{text-align:right}
.hermes-fleet-gw .hermes-fleet-name{grid-column:1;max-width:260px;display:flex;align-items:center;gap:6px}
.hermes-fleet-machine-name{min-width:0;overflow:hidden;text-overflow:ellipsis}
.hermes-fleet-drain-label{flex-shrink:0;font-size:10px;opacity:.75}
.hermes-fleet-row.is-trouble-bad{background:rgba(214,69,69,.09);border-radius:4px}
.hermes-fleet-row.is-trouble-bad .hermes-fleet-machine-name{color:#f85149;font-weight:600}
.hermes-fleet-row.is-trouble-warn .hermes-fleet-machine-name{color:#e3a008}
.hermes-fleet-trouble-dot{flex-shrink:0;width:6px;height:6px;border-radius:50%}
.hermes-fleet-trouble-dot.is-bad{background:#d64545}
.hermes-fleet-trouble-dot.is-warn{background:#d08a1e}
.hermes-fleet-trouble-badge{flex-shrink:0;font-size:9px;font-weight:700;letter-spacing:.03em;padding:1px 5px;border-radius:3px;line-height:1.3;cursor:help}
.hermes-fleet-trouble-badge.is-bad{background:rgba(214,69,69,.22);color:#ff7b72;border:1px solid rgba(214,69,69,.55)}
.hermes-fleet-trouble-badge.is-warn{background:rgba(208,138,30,.2);color:#e3b341;border:1px solid rgba(208,138,30,.5)}
.hermes-fleet-gw .hermes-fleet-slots{grid-column:2;flex-wrap:nowrap}
.hermes-fleet-gw .hermes-fleet-cell{font-size:11px;font-variant-numeric:tabular-nums;color:var(--ui-text-secondary)}
.hermes-fleet-gw .hermes-fleet-waiting{grid-column:3;margin:0;text-align:right}
.hermes-fleet-gw .hermes-fleet-ineligible{grid-column:4;margin:0;text-align:right}
.hermes-fleet-gw .hermes-fleet-meter{display:flex;gap:6px}
.hermes-fleet-gw .hermes-fleet-meter[data-meter=cpu]{grid-column:5}
.hermes-fleet-gw .hermes-fleet-meter[data-meter=ram]{grid-column:6}
.hermes-fleet-gw .hermes-fleet-meter[data-meter=disk]{grid-column:7}
.hermes-fleet-gw .hermes-fleet-meter.is-stale,.hermes-fleet-gw .hermes-fleet-meter.is-none{color:var(--ui-text-tertiary)}
.hermes-fleet-gw .hermes-fleet-meter.is-trouble{color:#f85149}
.hermes-fleet-gw .hermes-fleet-meter.is-disk-bad{color:#ff7b72;font-weight:600}
.hermes-fleet-gw .hermes-fleet-meter.is-disk-warn{color:#e3b341}
.hermes-fleet-gw .hermes-fleet-num{flex:1;text-align:right}
.hermes-fleet-gw .hermes-fleet-info{grid-column:10;margin-left:-8px;position:relative;box-sizing:border-box;width:13px;height:13px;border:1px solid var(--ui-text-tertiary);border-radius:50%;display:inline-flex;align-items:center;justify-content:center;font:italic 600 9px/1 Georgia,serif;color:var(--ui-text-secondary);cursor:help}
.hermes-fleet-gw .hermes-fleet-info.is-empty{visibility:hidden}
.hermes-fleet-gw .hermes-fleet-info:hover::after,.hermes-fleet-gw .hermes-fleet-info:focus-visible::after{content:attr(data-tip);position:absolute;right:-2px;top:calc(100% + 5px);z-index:5;padding:3px 7px;border:1px solid var(--ui-stroke-secondary);border-radius:5px;background:var(--ui-bg,#1b1b1f);color:var(--ui-text-primary,inherit);font:normal 400 11px/1.4 system-ui,sans-serif;white-space:normal;width:max-content;max-width:min(480px,calc(100vw - 32px));overflow-wrap:anywhere;box-shadow:0 2px 8px rgba(0,0,0,.35);pointer-events:none}
.hermes-fleet-gw .hermes-fleet-info:hover,.hermes-fleet-gw .hermes-fleet-info:focus-visible{border-color:var(--ui-text-secondary);color:inherit;outline:none}
.hermes-fleet-gw .hermes-fleet-count{grid-column:9}
.hermes-fleet-gw .hermes-fleet-tok{grid-column:8;margin:0;text-align:right}
.hermes-fleet-gw .hermes-fleet-tok.is-none{color:var(--ui-text-tertiary)}
.hermes-fleet-note,.hermes-fleet-foot{font-size:11px;color:var(--ui-text-tertiary)}
.hermes-fleet-foot{margin-top:8px}
.hermes-fleet-pop{grid-column:1/-1;display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin:2px 0 4px;padding:6px;border:1px solid var(--ui-stroke-secondary);border-radius:6px;background:var(--ui-bg)}
.hermes-fleet-pop-title{font-weight:600}
.hermes-fleet-pop button{font-size:11px}
.hermes-fleet-pop button:disabled{opacity:.55}
.hermes-fleet-slot{display:inline-block;width:10px;height:10px;border-radius:2px;border:1px solid var(--ui-text-tertiary);padding:0;background:transparent}
button.hermes-fleet-slot{cursor:pointer}
.hermes-fleet-slot.is-throttled{position:relative;border-color:#d08a1e;background-image:linear-gradient(45deg,transparent calc(50% - .6px),#d08a1e calc(50% - .6px),#d08a1e calc(50% + .6px),transparent calc(50% + .6px)),linear-gradient(-45deg,transparent calc(50% - .6px),#d08a1e calc(50% - .6px),#d08a1e calc(50% + .6px),transparent calc(50% + .6px))}
.hermes-fleet-slot.is-busy.is-throttled{background-color:var(--ui-accent);border-color:var(--ui-accent);background-image:linear-gradient(45deg,transparent calc(50% - .6px),var(--ui-bg,#fff) calc(50% - .6px),var(--ui-bg,#fff) calc(50% + .6px),transparent calc(50% + .6px)),linear-gradient(-45deg,transparent calc(50% - .6px),var(--ui-bg,#fff) calc(50% - .6px),var(--ui-bg,#fff) calc(50% + .6px),transparent calc(50% + .6px))}
.hermes-fleet-throttle{display:flex;align-items:center;gap:8px;font-size:11px;color:var(--ui-text-secondary);margin:2px 0 4px}
.hermes-fleet-throttle input[type=range]{width:120px;flex-shrink:0}
.hermes-fleet-chipbar{position:relative}
.hermes-fleet-chipcut{position:absolute;right:0;top:0;height:100%;background:repeating-linear-gradient(45deg,transparent 0 2px,#d08a1e 2px 3px)}
.hermes-fleet-slot.is-busy{background:var(--ui-accent);border-color:var(--ui-accent)}
.hermes-fleet-slot.is-offline,.hermes-fleet-slot.is-unknown{border-style:dotted;opacity:.6}
.hermes-fleet-slot.is-draining{background:repeating-linear-gradient(45deg,transparent 0 2px,var(--ui-text-tertiary) 2px 3px)}
.hermes-fleet-slot.is-lost{background:#d64545;border-color:#d64545}
.hermes-fleet-row.is-asleep .hermes-fleet-name,.hermes-fleet-row.is-unknown .hermes-fleet-name{color:var(--ui-text-tertiary)}
.hermes-fleet-timeline{margin-top:6px;font-size:10px;color:var(--ui-text-tertiary)}
.hermes-fleet-tl-track{position:relative;margin:0 2px;border-bottom:1px solid var(--ui-stroke-secondary)}
.hermes-fleet-tl-grid{position:absolute;top:0;bottom:0;border-left:1px dotted var(--ui-stroke-secondary)}
.hermes-fleet-tl-tick{position:absolute;width:4px;height:8px;margin-left:-2px;border-radius:1px;cursor:help}
.hermes-fleet-tl-tick:hover{z-index:1;outline:1px solid var(--ui-text-primary,currentColor);outline-offset:1px}
.hermes-fleet-timeline .is-launched{background:#d4a72c}
.hermes-fleet-timeline .is-ready{background:#2ea043}
.hermes-fleet-timeline .is-draining{background:#388bfd}
.hermes-fleet-timeline .is-removed{background:#d64545}
.hermes-fleet-tl-axis{position:relative;height:13px;margin:1px 2px 0;font-variant-numeric:tabular-nums}
.hermes-fleet-tl-axis>span{position:absolute;top:0;white-space:nowrap}
.hermes-fleet-tl-legend{display:flex;justify-content:flex-end;flex-wrap:wrap;gap:2px 10px}
.hermes-fleet-tl-legend>span{display:inline-flex;align-items:center;gap:4px;white-space:nowrap}
.hermes-fleet-tl-key{display:inline-block;width:4px;height:8px;border-radius:1px}
`
