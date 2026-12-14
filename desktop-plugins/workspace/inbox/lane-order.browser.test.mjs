// Run with HERMES_DESKTOP_DIR pointing to isolated React/esbuild/Playwright deps.
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { createServer } from 'node:http'
import { test } from 'node:test'
const require = createRequire(join(process.env.HERMES_DESKTOP_DIR, 'package.json'))
const { build } = require('esbuild')
const { chromium } = require('playwright')

test('lane organizer real drag, keyboard sections, persistence and refresh stability', async () => {
  const root = fileURLToPath(new URL('./', import.meta.url))
  const temp = await mkdtemp(join(tmpdir(), 'lanes-resize-'))
  const output = await build({
    stdin: { contents: `
      import React from 'react'; import {createRoot} from 'react-dom/client';
      import {LanesSidebarSection} from './lanes-sidebar.js';
      import {createStore} from './aurora-client.js';
      const store = createStore({rest:async()=>({}), storage:{get:(k,d)=>JSON.parse(localStorage.getItem(k)??JSON.stringify(d)),set:(k,v)=>localStorage.setItem(k,JSON.stringify(v))}});
      store.$loopsData.set({loops:['alpha','beta','gamma'].map(lane=>({lane,title:lane}))});
      window.store=store;window.opened=[];store.selectSidebarLane=lane=>window.opened.push(lane);
      const app=createRoot(document.getElementById('lanes'));
      const paint=()=>app.render(React.createElement(LanesSidebarSection,{store}));
      window.toggle=()=>{store.$lanesOpen.set(!store.$lanesOpen.get());paint()};
      window.unmount=()=>app.unmount(); paint();
    `, resolveDir: root, sourcefile: 'harness.js' },
    bundle: true, write: false, format: 'iife', nodePaths: [join(process.env.HERMES_DESKTOP_DIR, 'node_modules')],
    plugins: [{ name: 'fixture-sdk', setup(b) {
      b.onResolve({ filter: /^@hermes\/plugin-sdk$/ }, () => ({ path: 'sdk', namespace: 'fixture' }))
      b.onLoad({ filter: /.*/, namespace: 'fixture' }, () => ({ contents: `
        import {useSyncExternalStore} from 'react';
        export const atom=v=>{let x=v;const ls=new Set();return {get:()=>x,set:n=>{x=n;ls.forEach(f=>f())},listen:f=>{ls.add(f);return()=>ls.delete(f)}}};
        export const useValue=a=>useSyncExternalStore(a.listen,a.get,a.get);
        export const SIDEBAR_SECTIONS_AREA='sidebar.sections', ROUTES_AREA='routes', TITLEBAR_AREAS={}, PANES_AREA='panes', PALETTE_AREA='palette', KEYBINDS_AREA='keybinds';
        export const host={state:{},activeConnectionId:()=> 'local',profile:()=> 'default'};
      `, resolveDir: root }))
    } }]
  })
  const html = `<!doctype html><style>
    *{box-sizing:border-box}body{margin:0;background:#18181b;color:#ddd;font:13px sans-serif;--muted-foreground:#aaa}
    [data-slot=sidebar-content]{height:100vh;width:300px;display:flex;flex-direction:column;padding:30px 10px 0;overflow:hidden}
    #lanes{flex-shrink:0}#projects{flex:1;min-height:0;overflow:auto;border-top:1px solid #333}
    [data-slot=lanes-section-list]{display:flex;flex-direction:column;overflow:auto}
    button{font:inherit;color:inherit;background:transparent}button:disabled{opacity:.4}
    [data-slot=sidebar-lanes-section]>div:first-child{display:flex;justify-content:space-between;align-items:center}
    [data-slot=lane-table-row]{flex-shrink:0;min-height:26px;color:#ddd;border-radius:6px;padding:0 8px;width:100%}
    [data-slot=lane-col-name]>span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    [data-slot=lanes-section-resize]{display:flex;align-items:center;justify-content:center}
  </style><div data-slot=sidebar-content><div id=pins style="height:30px;flex-shrink:0">Pinned</div><div id=lanes></div><div id=projects>Projects<br>Example project</div></div><script src=/app.js></script>`
  const server = createServer((req, res) => { res.setHeader('Content-Type', req.url === '/app.js' ? 'text/javascript' : 'text/html'); res.end(req.url === '/app.js' ? output.outputFiles[0].text : html) })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  let browser
  try {
  browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || '/opt/google/chrome/chrome', headless: true, args: ['--no-sandbox'] })
    const page = await browser.newPage({ viewport: { width: 800, height: 900 } })
    const errors = []; page.on('pageerror', error => errors.push(error.message))
    await page.goto(`http://127.0.0.1:${server.address().port}`)
    const handle = page.locator('[data-slot=lanes-section-resize]')

    await handle.waitFor()
    const order = () => page.locator('[data-slot=lane-table-row]').evaluateAll(els => els.map(el => el.dataset.lane))
    const laneHandle = id => page.getByRole('button', {name:`Move lane ${id}`,exact:true})
    const group = id => page.locator(`[data-slot=${id ? 'lane-group' : 'lane-list'}][data-section-id="${id}"]`)
    await page.waitForFunction(() => localStorage.getItem('sidebarLaneOrganization.v1'))
    assert.deepEqual(await order(), ['alpha','beta','gamma'])
    await page.screenshot({path:process.env.LANE_BASELINE_SHOT || join(temp, 'sidebar-lanes-before.png')})
    await laneHandle('gamma').dragTo(page.locator('[data-slot=organized-lane][data-lane-id=alpha]'))
    assert.deepEqual(await order(), ['gamma','alpha','beta'])
    assert.deepEqual(await page.evaluate(() => window.opened), [], 'drag does not navigate')
    await page.getByRole('button',{name:'Create lane section',exact:true}).click()
    await page.getByRole('textbox',{name:'Section name',exact:true}).fill('Focus')
    await page.getByRole('button',{name:'Create section',exact:true}).click()
    await laneHandle('alpha').dragTo(group('section-1').locator('[data-slot=lane-group-drop]'))
    assert.deepEqual(await group('section-1').locator('[data-slot=lane-table-row]').evaluateAll(els=>els.map(el=>el.dataset.lane)),['alpha'])
    const geometry = await page.evaluate(() => {
      const normal = document.querySelector('[data-section-id=""]')
      const section = document.querySelector('[data-slot=lane-group][data-section-id="section-1"]')
      const header = section.querySelector('[data-slot=lane-group-header]')
      const title = section.querySelector('[data-slot=lane-group-title]')
      const laneName = section.querySelector('[data-slot=lane-col-name]>span:nth-child(2)')
      return { normalHeader: normal?.querySelector('[data-slot=lane-group-header]') !== null,
        gap: header.getBoundingClientRect().top - [...normal.querySelectorAll('[data-slot=organized-lane]')].at(-1).getBoundingClientRect().bottom,
        titleLeft: (title || header.querySelector('[aria-expanded]')).getBoundingClientRect().left, laneLeft: laneName.getBoundingClientRect().left,
        background: getComputedStyle(section).backgroundColor, normalBackground: getComputedStyle(normal).backgroundColor }
    })
    assert.equal(geometry.normalHeader, false, 'normal lanes have no pseudo-section header')
    assert.ok(geometry.gap <= 8, JSON.stringify(geometry))
    assert.ok(geometry.titleLeft < geometry.laneLeft, JSON.stringify(geometry))
    assert.notEqual(geometry.background, 'rgba(0, 0, 0, 0)')
    assert.equal(geometry.normalBackground, 'rgba(0, 0, 0, 0)')
    assert.doesNotMatch(await page.locator('#lanes').innerText(), /Ungrouped|Unfiled/)
    console.log(JSON.stringify({geometry}))
    for (const width of [240, 360, 480]) {
      for (const light of [false, true]) {
        await page.evaluate(({width, light}) => {
          document.querySelector('[data-slot=sidebar-content]').style.width = `${width}px`
          document.body.style.color = light ? '#222' : '#ddd'
          document.body.style.background = light ? '#fafafa' : '#18181b'
        }, {width, light})
        const bounds = await group('section-1').evaluate(section => {
          const header = section.querySelector('[data-slot=lane-group-header]')
          const title = section.querySelector('[data-slot=lane-group-title]')
          const row = section.querySelector('[data-slot=lane-col-name]>span:nth-child(2)')
          return {left: title.getBoundingClientRect().left, lane: row.getBoundingClientRect().left,
            height: header.getBoundingClientRect().height, overflow: section.scrollWidth - section.clientWidth,
            background: getComputedStyle(section).backgroundColor}
        })
        assert.ok(bounds.left < bounds.lane && bounds.height <= 26 && bounds.overflow <= 1, JSON.stringify({width, light, bounds}))
        assert.notEqual(bounds.background, 'rgba(0, 0, 0, 0)')
      }
    }
    await page.evaluate(() => {
      document.querySelector('[data-slot=sidebar-content]').style.width = '300px'
      document.body.style.color = '#ddd'; document.body.style.background = '#18181b'
    })
    await group('section-1').getByRole('button',{name:'▾ Focus',exact:true}).click()
    await laneHandle('beta').dragTo(group('section-1').locator('[data-slot=lane-group-header]'))
    assert.deepEqual(await order(), ['gamma'])
    await page.reload();await handle.waitFor()
    assert.deepEqual(await order(), ['gamma'])
    await group('section-1').getByRole('button',{name:'▸ Focus',exact:true}).click()
    assert.deepEqual(await order(), ['gamma','alpha','beta'])
    await laneHandle('beta').focus();await page.keyboard.press('Enter')
    await page.getByRole('button',{name:'Move up',exact:true}).focus();await page.keyboard.press('Enter')
    assert.deepEqual(await order(), ['gamma','beta','alpha'])
    await page.getByRole('combobox',{name:'Section for beta'}).selectOption('')
    assert.deepEqual(await order(), ['gamma','beta','alpha'])
    await page.waitForFunction(() => document.activeElement?.getAttribute('aria-label') === 'Move lane beta')
    await laneHandle('beta').click()
    await page.getByRole('button',{name:'Done',exact:true}).click()
    await page.waitForFunction(() => document.activeElement?.getAttribute('aria-label') === 'Move lane beta')
    await page.getByRole('button',{name:'Edit section Focus',exact:true}).click()
    await page.getByRole('button',{name:'Rename',exact:true}).click()
    await page.getByRole('textbox',{name:'Rename section',exact:true}).fill('Later')
    await page.getByRole('button',{name:'Save',exact:true}).click()
    await page.getByRole('button',{name:'Create lane section',exact:true}).click()
    await page.getByRole('textbox',{name:'Section name',exact:true}).fill('Work')
    await page.getByRole('button',{name:'Create section',exact:true}).click()
    await page.getByRole('button',{name:'Move section Work',exact:true}).dragTo(group('section-1').locator('[data-slot=lane-group-header]'))
    assert.deepEqual(await page.locator('[data-slot=lane-group]').evaluateAll(els=>els.map(el=>el.dataset.sectionId)),['section-2','section-1'])
    const saved = await page.evaluate(() => localStorage.getItem('sidebarLaneOrganization.v1'))
    await page.evaluate(() => window.store.$loopsData.set({loops:[]}))
    await page.waitForTimeout(50)
    assert.equal(await page.evaluate(() => localStorage.getItem('sidebarLaneOrganization.v1')),saved)
    await page.evaluate(() => window.store.$loopsData.set({loops:[{lane:'beta',running:100,tokens_per_min:90000},{lane:'alpha',needs_you:9},{lane:'gamma',blocked:20}]}))
    await handle.waitFor()
    assert.deepEqual(await order(),['gamma','beta','alpha'])
    await page.reload();await handle.waitFor()
    assert.deepEqual(await order(),['gamma','beta','alpha'])
    assert.equal(await page.evaluate(() => localStorage.getItem('sidebarLaneOrganization.v1')),saved)
    await page.screenshot({path:process.env.LANE_AFTER_SHOT || join(temp, 'sidebar-lanes-after.png')})
    await page.getByRole('button',{name:'Edit section Later',exact:true}).click()
    await page.getByRole('button',{name:'Remove section',exact:true}).click()
    assert.deepEqual(await order(),['gamma','beta','alpha'])
    assert.deepEqual(await group('').locator('[data-slot=lane-table-row]').evaluateAll(els=>els.map(el=>el.dataset.lane)),['gamma','beta','alpha'])
    await page.locator('[data-slot=lane-table-row][data-lane=gamma]').click()
    assert.deepEqual(await page.evaluate(() => window.opened),['gamma'])
    assert.deepEqual(errors,[])
    console.log(JSON.stringify({realDrag:true,emptyAndCollapsedDrop:true,sectionDrag:true,keyboardMove:true,reload:true,metricRefresh:true,transientEmpty:true,removePreservesLanes:true,navigation:true}))
  } finally { await browser?.close(); await new Promise(resolve => server.close(resolve)); await rm(temp, { recursive: true, force: true }) }
})