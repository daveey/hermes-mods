// Throughput styles, shared by titlebar, panel and composer surfaces.

export const CSS = `
.hermes-tp-spark{color:var(--ui-green,#3ddc97);flex-shrink:0}
.hermes-tp-spark-cards{color:var(--ui-blue,#7aa2ff)}
.hermes-tp-spark-val{color:var(--ui-amber,#f59e0b)}
.hermes-tp-spark-val.is-neg{color:var(--ui-red,#ef4444)}
/* Titlebar buttons size descendant SVGs as icons; this SVG is a 34px-wide chart. */
.hermes-tp-tool .hermes-tp-spark{width:34px!important;height:14px!important}
.hermes-tp-chiptext{white-space:nowrap;font-variant-numeric:tabular-nums}
.hermes-tp-chipsep{color:var(--ui-text-quaternary,currentColor);opacity:.6;flex-shrink:0}
.hermes-tp-tool{padding:0!important}
.hermes-tp-tbchip{display:inline-flex;align-items:center;justify-content:flex-end;gap:5px;width:100%;height:100%;padding:0 6px;font-size:11px;color:var(--ui-text-tertiary);overflow:hidden}
.hermes-tp-tbchip .hermes-tp-chiptext{overflow:hidden;text-overflow:ellipsis;flex-shrink:0}
.hermes-tp-tool:hover .hermes-tp-tbchip{color:var(--foreground)}
.hermes-tp{display:flex;flex-direction:column;gap:6px;padding:6px 4px;font-size:12px;color:var(--ui-text-primary,inherit)}
.hermes-tp-top{display:flex;align-items:center;gap:8px}
.hermes-tp-top h2{font-size:13px;font-weight:600;margin:0}
.hermes-tp-ctl{margin-left:auto;display:flex;gap:8px}
.hermes-tp-seg{display:inline-flex;border:1px solid var(--ui-stroke-secondary);border-radius:5px;overflow:hidden}
.hermes-tp-seg button{padding:1px 7px;font:inherit;font-size:11px;background:transparent;border:0;color:var(--ui-text-secondary);cursor:pointer}
.hermes-tp-seg button:hover{background:var(--chrome-action-hover)}
.hermes-tp-seg button.is-on{background:var(--ui-stroke-secondary);color:var(--ui-text-primary,inherit)}
.hermes-tp-legend{display:flex;flex-wrap:wrap;align-items:center;gap:2px 10px;font-size:11px}
.hermes-tp-legend button{display:inline-flex;align-items:center;gap:4px;padding:0;border:0;background:transparent;font:inherit;color:var(--ui-text-secondary);cursor:pointer}
.hermes-tp-legend button:hover,.hermes-tp-legend button.is-solo{color:var(--ui-text-primary,inherit)}
.hermes-tp-legend button.is-off{opacity:.35}
.hermes-tp-hint{margin-left:auto;color:var(--ui-text-tertiary)}
.hermes-tp-sw{display:inline-block;width:8px;height:8px;border-radius:2px;flex-shrink:0}
.hermes-tp-chart{margin-top:8px}
.hermes-tp-chead{display:flex;align-items:baseline;gap:14px}
.hermes-tp-chead h3{font-size:12.5px;font-weight:600;margin:0;min-width:64px}
.hermes-tp-now{display:inline-flex;align-items:baseline;gap:4px}
.hermes-tp-big{font-size:17px;font-weight:600;font-variant-numeric:tabular-nums}
.hermes-tp-big.is-down{color:var(--ui-text-secondary)}
.hermes-tp-pending{padding:24px 0;text-align:center}
.hermes-tp-lbl,.hermes-tp-foot,.hermes-tp-note{font-size:11px;color:var(--ui-text-tertiary)}
.hermes-tp-info{margin-left:auto;position:relative;box-sizing:border-box;width:13px;height:13px;border:1px solid var(--ui-text-tertiary);border-radius:50%;display:inline-flex;align-items:center;justify-content:center;font:italic 600 9px/1 Georgia,serif;color:var(--ui-text-secondary);cursor:help;align-self:center}
.hermes-tp-info:hover::after,.hermes-tp-info:focus-visible::after{content:attr(data-tip);position:absolute;right:-2px;top:calc(100% + 5px);z-index:5;padding:4px 8px;border:1px solid var(--ui-stroke-secondary);border-radius:5px;background:var(--ui-bg,#1b1b1f);color:var(--ui-text-primary,inherit);font:normal 400 11px/1.4 system-ui,sans-serif;white-space:normal;width:max-content;max-width:min(360px,calc(100vw - 32px));box-shadow:0 2px 8px rgba(0,0,0,.35);pointer-events:none}
.hermes-tp-info:hover,.hermes-tp-info:focus-visible{border-color:var(--ui-text-secondary);color:inherit;outline:none}
.hermes-tp-plot{position:relative;margin-top:2px}
.hermes-tp-plot svg{display:block;width:100%}
.hermes-tp-axis{fill:var(--ui-text-tertiary);font-size:10px}
.hermes-tp-ticks{display:flex;justify-content:space-between;font-size:10px;color:var(--ui-text-tertiary);font-variant-numeric:tabular-nums;margin-top:-12px;pointer-events:none}
.hermes-tp-tip{position:absolute;z-index:4;pointer-events:none;min-width:150px;max-width:240px;padding:6px 8px;border:1px solid var(--ui-stroke-secondary);border-radius:5px;background:var(--ui-bg,#1b1b1f);font-size:11.5px;line-height:1.45;box-shadow:0 2px 8px rgba(0,0,0,.35)}
.hermes-tp-tiptime{color:var(--ui-text-tertiary);font-variant-numeric:tabular-nums}
.hermes-tp-tiphead{font-weight:600}
.hermes-tp-tiphead.is-down{margin-top:4px}
.hermes-tp-tiprow{display:flex;align-items:center;gap:5px}
.hermes-tp-tiprow.is-missing{color:var(--ui-text-tertiary);align-items:flex-start}
.hermes-tp-num{margin-left:auto;padding-left:12px;font-variant-numeric:tabular-nums}
.hermes-tp-capl{fill:#ef4444}
.hermes-tp-trow{display:flex;align-items:center;gap:8px}
.hermes-tp-ttext{font-variant-numeric:tabular-nums}
.hermes-tp-tiles-wrap{display:flex;flex-direction:column;gap:12px;margin:4px 0 14px}
.hermes-tp-tiles{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px}
.hermes-tp-tile{background:var(--ui-surface-secondary,rgba(127,127,127,.08));border-radius:10px;padding:12px 14px;min-width:0}
.hermes-tp-tiles-wrap[data-state=at] [data-tile=limit]{box-shadow:inset 0 0 0 1px var(--ui-orange,#d9822b)}
.hermes-tp-tiles-wrap[data-state=holding] [data-tile=limit]{box-shadow:inset 0 0 0 1px var(--ui-red,#dc3545)}
.hermes-tp-tlabel{font-size:11px;color:var(--ui-text-secondary)}
.hermes-tp-tbig{font-size:24px;font-weight:600;margin-top:4px;font-variant-numeric:tabular-nums;line-height:1.15}
.hermes-tp-tiles-wrap[data-state=at] [data-tile=limit] .hermes-tp-tbig{color:var(--ui-orange,#d9822b)}
.hermes-tp-tof{font-size:14px;font-weight:500;color:var(--ui-text-secondary)}
.hermes-tp-tnote{font-size:11px;color:var(--ui-text-secondary)}
.hermes-tp-ctlrow{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.hermes-tp-limitctl{display:flex;align-items:center;gap:8px}
.hermes-tp-limit{display:inline-flex;align-items:center;gap:5px}
.hermes-tp-limit input{width:64px;font:inherit;font-size:12px;padding:3px 6px;border:1px solid var(--ui-stroke-secondary);border-radius:6px;background:transparent;color:inherit}
.hermes-tp-limit input[aria-invalid=true]{border-color:var(--ui-red,#dc3545)}
.hermes-tp-burst{display:flex;flex-direction:column;align-items:flex-end;gap:4px;margin-left:auto}
.hermes-tp-brow{display:flex;align-items:center;gap:6px;white-space:nowrap}
.hermes-tp-btn.is-quiet{border-color:transparent}
.hermes-tp-wline{font-size:11px}
.hermes-tp-accts{display:flex;flex-direction:column;gap:7px}
.hermes-tp-acct{display:grid;grid-template-columns:56px minmax(0,1fr) 108px;align-items:center;gap:12px;font-size:12px}
.hermes-tp-aname{font-weight:600}
.hermes-tp-blocks{display:flex;gap:3px}
.hermes-tp-blocks>span{flex:1;height:9px;border-radius:2px;background:var(--ui-stroke-secondary,#2f3440)}
.hermes-tp-blocks>span.is-on{background:var(--ui-blue,#7aa2ff)}
.hermes-tp-acct.is-tight .hermes-tp-blocks>span.is-on,.hermes-tp-acct.is-paced .hermes-tp-blocks>span.is-on{background:var(--ui-orange,#d9822b)}
.hermes-tp-aleft{text-align:right;color:var(--ui-text-secondary);font-variant-numeric:tabular-nums}
.hermes-tp-acct.is-tight .hermes-tp-aleft,.hermes-tp-acct.is-paced .hermes-tp-aleft{color:var(--ui-orange,#d9822b)}
.hermes-tp-acct.is-used .hermes-tp-aleft,.hermes-tp-acct.is-held .hermes-tp-aleft{color:var(--ui-red,#dc3545)}
.hermes-tp-budget>summary{display:flex;align-items:center;gap:8px;cursor:pointer;list-style:none}
.hermes-tp-budget>summary::before{content:'▸';font-size:10px;color:var(--ui-text-tertiary)}
.hermes-tp-budget[open]>summary::before{content:'▾'}
.hermes-tp-budget>summary h3{margin:0}
.hermes-tp-runway{color:var(--ui-text-secondary);font-variant-numeric:tabular-nums}
.hermes-tp-budget{margin-top:10px;display:flex;flex-direction:column;gap:4px}
.hermes-tp-bchart{margin-top:4px}
.hermes-tp-blegend{margin-left:auto;display:flex;flex-wrap:wrap;gap:2px 10px;font-size:10.5px;color:var(--ui-text-tertiary)}
.hermes-tp-bkey{display:inline-flex;align-items:center;gap:4px}
.hermes-tp-solid,.hermes-tp-dash{display:inline-block;width:12px;height:0;border-top:2px solid}
.hermes-tp-dash{border-top-style:dashed}
.hermes-tp-tick{display:inline-block;width:0;height:8px;border-left:2px solid}
.hermes-tp-burst{display:flex;flex-direction:column;gap:2px;font-size:11px}
.hermes-tp-btn{padding:1px 8px;font:inherit;font-size:11px;border:1px solid var(--ui-stroke-secondary);border-radius:5px;background:transparent;color:var(--ui-text-primary,inherit);cursor:pointer}
.hermes-tp-btn:hover:not(:disabled){background:var(--chrome-action-hover)}
.hermes-tp-btn:disabled{opacity:.5;cursor:default}
.hermes-tp-warn{color:var(--ui-orange,#c2410c)}
.hermes-tp-vchart .is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-vchart .is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-vsplit{font-size:11px;font-variant-numeric:tabular-nums;color:var(--ui-text-secondary)}
.hermes-tp-veff{font-size:10.5px;font-variant-numeric:tabular-nums;padding:1px 6px;border-radius:4px;background:var(--ui-surface-secondary,rgba(127,127,127,.12));color:var(--ui-text-secondary)}
.hermes-tp-veff.is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-veff.is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-ovbadge{font-size:10.5px;font-variant-numeric:tabular-nums;padding:1px 6px;border-radius:4px;background:var(--ui-surface-secondary,rgba(127,127,127,.12));color:var(--ui-text-secondary)}
.hermes-tp-ovbadge.is-warn{color:var(--ui-orange,#f59e0b);background:rgba(245,158,11,.14)}
.hermes-tp-tipov{color:var(--ui-orange,#f59e0b)}
.hermes-tp-chip-valmtok{white-space:nowrap;font-variant-numeric:tabular-nums;font-weight:500}
.hermes-tp-chip-valmtok.is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-chip-valmtok.is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-chip-meta{white-space:nowrap;font-variant-numeric:tabular-nums;color:var(--ui-text-tertiary)}
.hermes-tp-chip-meta.is-warn{color:var(--ui-orange,#f59e0b)}
.hermes-tp-cg{display:flex;flex-direction:column;gap:4px;padding:8px 10px;border-radius:8px;background:var(--ui-surface-secondary,rgba(127,127,127,.08));border:1px solid var(--ui-stroke-secondary,#2a2f39);margin:2px 0 8px}
.hermes-tp-cg.is-pos{border-color:rgba(61,220,151,.35)}
.hermes-tp-cg.is-warn{border-color:rgba(245,158,11,.4)}
.hermes-tp-cg.is-neg{border-color:rgba(239,68,68,.45)}
.hermes-tp-cg-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.hermes-tp-cg-title{font-size:11px;font-weight:600;color:var(--ui-text-secondary)}
.hermes-tp-cg-target{font-size:12.5px;font-weight:600;font-variant-numeric:tabular-nums}
.hermes-tp-cg-pills{margin-left:auto;display:inline-flex;align-items:center;gap:5px}
.hermes-tp-cg-pill{font-size:10px;font-weight:600;padding:1px 6px;border-radius:999px;background:var(--ui-surface-secondary,rgba(127,127,127,.14));color:var(--ui-text-secondary)}
.hermes-tp-cg-pill.is-pos{color:var(--ui-green,#3ddc97);background:rgba(61,220,151,.14)}
.hermes-tp-cg-pill.is-warn{color:var(--ui-orange,#f59e0b);background:rgba(245,158,11,.15)}
.hermes-tp-cg-pill.is-neg{color:var(--ui-red,#ef4444);background:rgba(239,68,68,.15)}
.hermes-tp-cg-signals{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:11px;color:var(--ui-text-secondary);font-variant-numeric:tabular-nums}
.hermes-tp-cg-signals .is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-cg-signals .is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-cg-signals .is-warn{color:var(--ui-orange,#f59e0b)}
.hermes-tp-cg-reason{font-size:10.5px;color:var(--ui-text-tertiary);line-height:1.35}
.hermes-tp-vmode{margin-left:auto}
.hermes-tp-vtip{max-width:300px}
.hermes-tp-vticks{margin-top:4px;display:flex;flex-direction:column;gap:3px;border-top:1px solid var(--ui-stroke-secondary,#2a2f39);padding-top:4px}
.hermes-tp-vtickrow{display:flex;flex-wrap:wrap;align-items:baseline;gap:5px;font-size:11px}
.hermes-tp-vtitle{font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:210px}
.hermes-tp-vwhy{width:100%;font-size:10px;color:var(--ui-text-tertiary);line-height:1.3}
.hermes-tp-vfoot{font-size:10.5px;color:var(--ui-text-tertiary);margin-top:2px;font-variant-numeric:tabular-nums}
.hermes-tp-vover{margin-top:6px;padding:6px 8px;border:1px solid var(--ui-stroke-secondary,#2a2f39);border-radius:6px;background:var(--ui-surface-secondary,rgba(127,127,127,.08));display:flex;flex-direction:column;gap:5px}
.hermes-tp-vover-head{font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-tp-vover-row{display:flex;align-items:center;gap:6px}
.hermes-tp-vscore{width:54px;font:inherit;font-size:11.5px;padding:2px 5px;border:1px solid var(--ui-stroke-secondary);border-radius:4px;background:transparent;color:inherit}
.hermes-tp-vreason{flex:1;min-width:0;font:inherit;font-size:11.5px;padding:2px 6px;border:1px solid var(--ui-stroke-secondary);border-radius:4px;background:transparent;color:inherit}
.hermes-tp-svwrap{display:inline-flex;align-items:center}
.hermes-tp-svpill{display:inline-flex;align-items:center;gap:4px;padding:2px 8px;border-radius:999px;border:1px solid var(--ui-stroke-secondary,#3b4252);background:var(--ui-surface-secondary,rgba(127,127,127,.10));font:inherit;font-size:11px;font-weight:500;font-variant-numeric:tabular-nums;color:var(--ui-text-secondary,#b5bcc9);cursor:pointer;white-space:nowrap}
.hermes-tp-svpill:hover{background:var(--chrome-action-hover);color:var(--ui-text-primary,inherit)}
.hermes-tp-svpill.is-pos{color:var(--ui-green,#3ddc97);border-color:rgba(61,220,151,.35)}
.hermes-tp-svpill.is-neg{color:var(--ui-red,#ef4444);border-color:rgba(239,68,68,.4)}
.hermes-tp-svpill.is-est{color:var(--ui-blue,#7aa2ff);border-color:rgba(122,162,255,.35)}
.hermes-tp-svpop{display:flex;flex-direction:column;gap:7px;padding:10px;border:1px solid var(--ui-stroke-secondary,#2a2f39);border-radius:8px;background:var(--ui-bg,#1b1b1f);color:var(--ui-text-primary,inherit);font-size:12px;box-shadow:0 4px 16px rgba(0,0,0,.35);z-index:50}
.hermes-tp-svhead{display:flex;align-items:center;gap:6px}
.hermes-tp-svhead strong{font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-tp-svtag{margin-left:auto;font-size:10px;padding:1px 5px;border-radius:4px;background:var(--ui-surface-secondary,rgba(127,127,127,.12));color:var(--ui-text-secondary)}
.hermes-tp-svwhy{font-size:11px;color:var(--ui-text-secondary);line-height:1.35}
.hermes-tp-svtargets{display:flex;flex-wrap:wrap;gap:4px;max-height:196px;overflow-y:auto;overscroll-behavior:contain;padding-right:2px}
.hermes-tp-svtargets.is-list{flex-direction:column;flex-wrap:nowrap;gap:3px}
.hermes-tp-svtarget-bar{display:flex;align-items:center;gap:4px;width:100%}
.hermes-tp-svmeta-toggle{margin-left:auto}
.hermes-tp-svtargets button,.hermes-tp-svquick button{padding:1px 6px;border:1px solid var(--ui-stroke-secondary,#2a2f39);border-radius:4px;background:transparent;color:var(--ui-text-secondary);font:inherit;font-size:10.5px;cursor:pointer}
.hermes-tp-svtargets button.is-on,.hermes-tp-svquick button.is-on{background:var(--ui-stroke-secondary,#2a2f39);color:var(--ui-text-primary,inherit);font-weight:600}
.hermes-tp-svtargets.is-list .hermes-tp-svcard{display:flex;align-items:center;gap:6px;width:100%;text-align:left;padding:3px 6px}
.hermes-tp-svcid{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:10px;color:var(--ui-text-tertiary);flex-shrink:0}
.hermes-tp-svctitle{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-tp-svcbadge{margin-left:auto;flex-shrink:0;font-variant-numeric:tabular-nums;font-weight:600}
.hermes-tp-svcbadge.is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-svcbadge.is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-svcbadge.is-est{color:var(--ui-blue,#7aa2ff);font-weight:500}
.hermes-tp-svcbadge.is-muted{color:var(--ui-text-tertiary);font-weight:400}
.hermes-tp-svquick{display:grid;grid-template-columns:repeat(11,minmax(0,1fr));gap:2px}
.hermes-tp-svquick button{padding:2px 0;text-align:center;font-variant-numeric:tabular-nums}
.hermes-tp-svevs{display:flex;flex-direction:column;gap:2px;border-top:1px solid var(--ui-stroke-secondary,#2a2f39);padding-top:5px;font-size:10.5px;color:var(--ui-text-tertiary)}
.hermes-tp-svev{display:flex;gap:6px;align-items:baseline}
.hermes-tp-svev .is-pos{color:var(--ui-green,#3ddc97);font-variant-numeric:tabular-nums}
.hermes-tp-svev .is-neg{color:var(--ui-red,#ef4444);font-variant-numeric:tabular-nums}
.hermes-tp-titlewrap{display:flex;align-items:baseline;gap:10px;min-width:0}
.hermes-tp-grafinline>div{margin-top:0!important;font-size:10.5px!important}
.hermes-tp-tabs{display:flex;align-items:center;gap:2px;border-bottom:1px solid var(--ui-stroke-secondary,#2a2f39);margin:2px 0 4px;padding-bottom:1px}
.hermes-tp-tab{display:inline-flex;align-items:center;gap:5px;padding:5px 10px;margin-bottom:-2px;border:0;border-bottom:2px solid transparent;background:transparent;color:var(--ui-text-secondary);font:inherit;font-size:11.5px;font-weight:500;cursor:pointer;transition:color .12s ease,border-color .12s ease}
.hermes-tp-tab:hover{color:var(--ui-text-primary,inherit)}
.hermes-tp-tab.is-on{color:var(--ui-text-primary,inherit);border-bottom-color:var(--ui-blue,#7aa2ff);font-weight:600}
.hermes-tp-tabbadge{font-size:9.5px;font-weight:600;padding:1px 5px;border-radius:999px;background:var(--ui-surface-secondary,rgba(127,127,127,.14));color:var(--ui-text-secondary)}
.hermes-tp-tabbadge.is-pos{color:var(--ui-green,#3ddc97);background:rgba(61,220,151,.14)}
.hermes-tp-tabbadge.is-warn{color:var(--ui-orange,#f59e0b);background:rgba(245,158,11,.15)}
.hermes-tp-tabbadge.is-neg{color:var(--ui-red,#ef4444);background:rgba(239,68,68,.15)}
.hermes-tp-scorecard{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin:2px 0 4px}
@media (max-width:560px){.hermes-tp-scorecard{grid-template-columns:repeat(2,minmax(0,1fr))}}
.hermes-tp-kpi{display:flex;flex-direction:column;gap:2px;padding:9px 10px;border-radius:8px;background:var(--ui-surface-secondary,rgba(127,127,127,.07));border:1px solid var(--ui-stroke-secondary,rgba(255,255,255,.07));min-width:0}
.hermes-tp-kpi-top{display:flex;align-items:center;justify-content:space-between;gap:4px}
.hermes-tp-kpi-lbl{font-size:10.5px;font-weight:500;color:var(--ui-text-tertiary);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hermes-tp-kpi-val{font-size:18px;font-weight:650;font-variant-numeric:tabular-nums;line-height:1.2;letter-spacing:-.01em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hermes-tp-kpi-val.is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-kpi-val.is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-kpi-unit{font-size:11px;font-weight:400;color:var(--ui-text-tertiary)}
.hermes-tp-kpi-sub{font-size:10.5px;color:var(--ui-text-secondary);font-variant-numeric:tabular-nums;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hermes-tp-kpi-sub.is-warn{color:var(--ui-orange,#f59e0b)}
.hermes-tp-kpi-split{font-size:10px;font-variant-numeric:tabular-nums;color:var(--ui-text-tertiary);white-space:nowrap}
.hermes-tp-kpi-split .is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-kpi-split .is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-trend{font-size:9.5px;font-weight:600;padding:1px 5px;border-radius:4px;font-variant-numeric:tabular-nums;white-space:nowrap}
.hermes-tp-trend.is-pos{color:var(--ui-green,#3ddc97);background:rgba(61,220,151,.12)}
.hermes-tp-trend.is-neg{color:var(--ui-red,#ef4444);background:rgba(239,68,68,.12)}
.hermes-tp-trend.is-neutral{color:var(--ui-text-tertiary);background:var(--ui-surface-secondary,rgba(127,127,127,.1))}
.hermes-tp-card{padding:8px 10px 6px;border-radius:8px;background:var(--ui-surface-secondary,rgba(127,127,127,.045));border:1px solid var(--ui-stroke-secondary,rgba(255,255,255,.06));margin-top:4px}
.hermes-tp-chead-right{margin-left:auto;display:inline-flex;align-items:center;gap:6px}
.hermes-tp-grid{stroke:var(--ui-stroke-secondary,#2a2f39);stroke-opacity:.42;stroke-dasharray:2 3;stroke-width:.75;vector-effect:non-scaling-stroke}
.hermes-tp-effchart .is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-effchart .is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-axis-amber{fill:var(--ui-orange,#f59e0b);opacity:.85}
.hermes-tp-pillbtn{display:inline-flex;align-items:center;gap:4px;padding:1px 7px;border:1px solid var(--ui-stroke-secondary);border-radius:5px;background:transparent;color:var(--ui-text-secondary);font:inherit;font-size:10.5px;cursor:pointer}
.hermes-tp-pillbtn.is-on{background:var(--ui-stroke-secondary);color:var(--ui-text-primary,inherit)}
.hermes-tp-dot{display:inline-block;width:6px;height:6px;border-radius:50%}
.hermes-tp-sublegend{margin-top:4px;padding-top:4px;border-top:1px solid var(--ui-stroke-secondary,rgba(255,255,255,.06))}
.hermes-tp-tiles.is-two{grid-template-columns:repeat(2,minmax(0,1fr))}
.hermes-tp-breakdowns,.hermes-tp-controls-tab{display:flex;flex-direction:column;gap:6px}
.hermes-tp-table-wrap{overflow-x:auto;margin-top:4px}
.hermes-tp-burn-scroll{max-height:260px;overflow:auto}
.hermes-tp-burn-table{table-layout:fixed}
.hermes-tp-burn-table tbody tr{cursor:default}
.hermes-tp-burn-table tbody th{font-size:11.5px;text-transform:none;letter-spacing:normal;font-weight:500}
.hermes-tp-burn-truncate{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-tp-burn-sort{font:inherit;color:inherit;background:none;border:0;padding:0;cursor:pointer}
.hermes-tp-burn-sort:focus-visible{outline:2px solid var(--ui-text-primary);outline-offset:2px}
.hermes-tp-table{width:100%;border-collapse:collapse;font-size:11.5px;font-variant-numeric:tabular-nums}
.hermes-tp-table th{text-align:left;font-size:10px;font-weight:600;text-transform:uppercase;letter-spacing:.03em;color:var(--ui-text-tertiary);padding:4px 6px;border-bottom:1px solid var(--ui-stroke-secondary,#2a2f39)}
.hermes-tp-table td{padding:5px 6px;border-bottom:1px solid rgba(127,127,127,.1);vertical-align:middle}
.hermes-tp-table tbody tr{cursor:pointer;transition:background .1s ease}
.hermes-tp-table tbody tr:hover{background:var(--chrome-action-hover,rgba(255,255,255,.04))}
.hermes-tp-table tbody tr.is-solo{background:rgba(122,162,255,.12)}
.hermes-tp-table tbody tr.is-off{opacity:.38}
.hermes-tp-table .is-num{text-align:right;white-space:nowrap}
.hermes-tp-table .is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-table .is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-table .is-warn{color:var(--ui-orange,#f59e0b)}
.hermes-tp-gwcell{display:inline-flex;align-items:center;gap:6px;font-weight:500}
.hermes-tp-barcell{display:inline-flex;align-items:center;justify-content:flex-end;gap:6px;min-width:92px}
.hermes-tp-bar{display:inline-block;height:6px;max-width:56px;border-radius:2px;opacity:.75}
.hermes-tp-evlist{display:flex;flex-direction:column;gap:2px;margin-top:4px}
.hermes-tp-evrow{display:grid;grid-template-columns:42px minmax(0,1fr) auto;align-items:baseline;gap:8px;padding:4px 6px;border-radius:5px;cursor:pointer;font-size:11.5px}
.hermes-tp-evrow:hover,.hermes-tp-evrow.is-selected{background:var(--chrome-action-hover,rgba(255,255,255,.05))}
.hermes-tp-evdelta{font-weight:600;font-variant-numeric:tabular-nums;text-align:right}
.hermes-tp-evdelta.is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-evdelta.is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-evmain{min-width:0}
.hermes-tp-evtitle{font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-tp-evwhy{font-size:10px;color:var(--ui-text-tertiary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-tp-evmeta{font-size:10px;color:var(--ui-text-tertiary);white-space:nowrap;font-variant-numeric:tabular-nums}
.hermes-tp-swchart .is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-swkpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px;margin:5px 0 4px}
@media (max-width:560px){.hermes-tp-swkpis{grid-template-columns:repeat(2,minmax(0,1fr))}}
.hermes-tp-swkpi{display:flex;flex-direction:column;gap:1px;padding:5px 7px;border-radius:6px;background:var(--ui-surface-secondary,rgba(127,127,127,.06));border:1px solid var(--ui-stroke-secondary,rgba(255,255,255,.05));min-width:0}
.hermes-tp-swkpi-val{font-size:13.5px;font-weight:650;font-variant-numeric:tabular-nums;line-height:1.2;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hermes-tp-swkpi-val.is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-waste{margin:2px 0 4px;border-radius:8px;background:var(--ui-surface-secondary,rgba(127,127,127,.06));border:1px solid var(--ui-stroke-secondary,rgba(255,255,255,.07));font-size:11.5px;font-variant-numeric:tabular-nums}
.hermes-tp-waste.is-unavailable{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 10px;color:var(--ui-text-tertiary)}
.hermes-tp-waste-toggle{display:flex;align-items:center;gap:8px;width:100%;padding:6px 10px;border:0;background:transparent;color:inherit;font:inherit;text-align:left;cursor:pointer}
.hermes-tp-waste-toggle:hover{background:var(--chrome-action-hover,rgba(255,255,255,.04))}
.hermes-tp-waste-lbl{font-weight:600;color:var(--ui-text-secondary);white-space:nowrap}
.hermes-tp-waste-stats{flex:1 1 auto;min-width:0;color:var(--ui-text-secondary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.hermes-tp-waste-pct{font-weight:650}
.hermes-tp-waste-pct.is-pos{color:var(--ui-green,#3ddc97)}
.hermes-tp-waste-pct.is-warn{color:var(--ui-orange,#f59e0b)}
.hermes-tp-waste-pct.is-neg{color:var(--ui-red,#ef4444)}
.hermes-tp-waste-caret{color:var(--ui-text-tertiary);flex-shrink:0}
.hermes-tp-waste-detail{padding:0 10px 8px;display:flex;flex-direction:column;gap:6px;border-top:1px solid var(--ui-stroke-secondary,rgba(255,255,255,.07))}
.hermes-tp-waste-bar{display:flex;height:7px;border-radius:999px;overflow:hidden;margin-top:8px;background:rgba(128,138,156,.2)}
.hermes-tp-waste-bar [data-kind=waste]{background:var(--ui-red,#ef4444)}
.hermes-tp-waste-bar [data-kind=in_flight]{background:var(--ui-orange,#f59e0b)}
.hermes-tp-waste-bar [data-kind=interactive]{background:var(--ui-blue,#7aa2ff)}
.hermes-tp-waste-bar [data-kind=shipped]{background:var(--ui-green,#3ddc97)}
.hermes-tp-waste-legend{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:10.5px;color:var(--ui-text-secondary)}
.hermes-tp-waste-legend [data-kind=waste]{color:var(--ui-red,#ef4444)}
.hermes-tp-waste-legend [data-kind=in_flight]{color:var(--ui-orange,#f59e0b)}
.hermes-tp-waste-legend [data-kind=interactive]{color:var(--ui-blue,#7aa2ff)}
.hermes-tp-waste-legend [data-kind=shipped]{color:var(--ui-green,#3ddc97)}
.hermes-tp-waste-table tbody tr{cursor:default}
.hermes-tp-waste-tax{font-size:10.5px;color:var(--ui-text-tertiary)}
`