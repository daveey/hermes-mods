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

test('real pointer drag, reload, viewport clamp, keyboard, cancel and unmount', async () => {
  const root = fileURLToPath(new URL('./', import.meta.url))
  const temp = await mkdtemp(join(tmpdir(), 'lanes-resize-'))
  const output = await build({
    stdin: { contents: `
      import React from 'react'; import {createRoot} from 'react-dom/client';
      import {LanesSidebarSection} from './lanes-sidebar.js';
      import {createStore} from './aurora-client.js';
      const store = createStore({rest:async()=>({}), storage:{get:(k,d)=>JSON.parse(localStorage.getItem(k)??JSON.stringify(d)),set:(k,v)=>localStorage.setItem(k,JSON.stringify(v))}});
      store.$loopsData.set({loops:Array.from({length:40},(_,i)=>({lane:'lane-'+i,title:'Lane '+i}))});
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
    [data-slot=lane-table-row]{flex-shrink:0;min-height:26px;color:#ddd}
    [data-slot=lanes-section-resize]{display:flex;align-items:center;justify-content:center}
  </style><div data-slot=sidebar-content><div id=pins style="height:30px;flex-shrink:0">Pinned</div><div id=lanes></div><div id=projects>Projects<br>Example project</div></div><script src=/app.js></script>`
  const server = createServer((req, res) => { res.setHeader('Content-Type', req.url === '/app.js' ? 'text/javascript' : 'text/html'); res.end(req.url === '/app.js' ? output.outputFiles[0].text : html) })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || '/opt/google/chrome/chrome', headless: true, args: ['--no-sandbox'] })
  try {
    const page = await browser.newPage({ viewport: { width: 800, height: 900 } })
    const errors = []; page.on('pageerror', error => errors.push(error.message))
    await page.goto(`http://127.0.0.1:${server.address().port}`)
    const handle = page.locator('[data-slot=lanes-section-resize]')
    const list = page.locator('[data-slot=lanes-section-list]')
    await handle.waitFor()
    // Packaged themes can omit the legacy --muted-foreground variable.
    await page.evaluate(() => document.body.style.setProperty('--muted-foreground', 'initial'))
    const grip = await handle.locator('span').evaluate(el => ({ color: getComputedStyle(el).backgroundColor, width: el.getBoundingClientRect().width }))
    assert.notEqual(grip.color, 'rgba(0, 0, 0, 0)', 'divider grip remains painted without legacy theme token')
    assert.ok(grip.width > 0)
    const before = await list.boundingBox()
    const box = await handle.boundingBox()
    await page.mouse.move(box.x + 140, box.y + 5); await page.mouse.down()
    await page.mouse.move(600, box.y + 155, { steps: 8 }); await page.mouse.up()
    assert.ok((await list.boundingBox()).height >= before.height + 145, 'capture continues outside sidebar')
    const saved = await page.evaluate(() => JSON.parse(localStorage.getItem('lanesHeight')))
    assert.ok(saved > 400)
    await page.reload(); await handle.waitFor()
    assert.equal(Math.round((await list.boundingBox()).height), Math.round(saved))
    await page.setViewportSize({ width: 800, height: 450 })
    await page.waitForFunction(() => document.querySelector('[data-slot=lanes-section-list]').getBoundingClientRect().height < 300)
    assert.ok((await page.locator('#projects').boundingBox()).height >= 128)
    assert.equal(await page.evaluate(() => JSON.parse(localStorage.getItem('lanesHeight'))), saved)
    await page.setViewportSize({ width: 800, height: 900 })
    await page.waitForFunction(h => Math.round(document.querySelector('[data-slot=lanes-section-list]').getBoundingClientRect().height) === Math.round(h), saved)
    await handle.focus(); await page.keyboard.press('Home')
    assert.equal(Math.round((await list.boundingBox()).height), 80)
    await page.keyboard.press('ArrowDown'); assert.equal(Math.round((await list.boundingBox()).height), 96)
    await page.keyboard.press('End'); assert.ok((await page.locator('#projects').boundingBox()).height >= 128)
    const endBox = await handle.boundingBox()
    await page.mouse.move(endBox.x + 100, endBox.y + 5); await page.mouse.down()
    await page.evaluate(() => window.dispatchEvent(new Event('blur')))
    await page.mouse.move(600, 100); await page.mouse.up()
    assert.equal(await handle.getAttribute('data-resizing'), null)
    await page.mouse.move(endBox.x + 100, endBox.y + 5); await page.mouse.down()
    await handle.evaluate(el => el.dispatchEvent(new PointerEvent('pointercancel', { pointerId: 1 })))
    assert.equal(await handle.getAttribute('data-resizing'), null)
    await page.mouse.up()
    assert.equal(await page.evaluate(() => document.body.style.cursor), '')
    await page.evaluate(() => window.toggle()); assert.equal(await handle.count(), 0)
    await page.evaluate(() => window.toggle()); await handle.waitFor()
    const last = await handle.boundingBox()
    await page.mouse.move(last.x + 100, last.y + 5); await page.mouse.down()
    await page.evaluate(() => window.unmount()); await page.mouse.up()
    assert.deepEqual(errors, [])
    console.log(JSON.stringify({ before: before.height, persisted: saved, projectsMinimum: 128, pointerCapture: true, reload: true, keyboard: true, cleanup: true }))
  } finally { await browser.close(); await new Promise(resolve => server.close(resolve)); await rm(temp, { recursive: true, force: true }) }
})
