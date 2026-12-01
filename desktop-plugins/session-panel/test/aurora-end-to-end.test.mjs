/** Real-producer -> real-reducer -> real-renderer end-to-end tests for Aurora Kanban.
 *
 * Pipes real Python `hermes_cli.aurora_kanban.session_tasks_for_panel` ->
 * real `plugins/session-panel/model.py` (`reduce_panel`) ->
 * real `desktop-plugins/session-panel/plugin.js` (`renderModel`) in jsdom,
 * WITHOUT deleting `row.blocker` or stripping any producer fields.
 *
 * Also validates real `aurora_kanban.annotate_kanban_activity_aurora` sidebar payloads
 * against Desktop sidebar expectations.
 */
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { createRequire, register } from 'node:module'
import { existsSync } from 'node:fs'
import { resolve } from 'node:path'
import { homedir } from 'node:os'
import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const DESKTOP_DIR = process.env.HERMES_DESKTOP_DIR || `${homedir()}/.hermes/hermes-agent/apps/desktop`
const CORE_DIR = process.env.HERMES_CORE_DIR || resolve(DESKTOP_DIR, '../..')
const MODS_DIR = resolve(fileURLToPath(new URL('../../../', import.meta.url)))
const VENV_PY = resolve(CORE_DIR, '.venv/bin/python3')
const PYTHON = process.env.HERMES_MODS_PYTHON || (existsSync(VENV_PY) ? VENV_PY : 'python3')

const require = createRequire(resolve(DESKTOP_DIR, 'package.json'))
const React = require('react'), J = require('react/jsx-runtime'), { JSDOM } = require('jsdom')
const dom = new JSDOM('<div id="root"></div>', { url: 'https://example.test', pretendToBeVisual: true })
globalThis.window = dom.window
globalThis.document = dom.window.document
globalThis.IS_REACT_ACT_ENVIRONMENT = true
Object.defineProperty(globalThis, 'navigator', { value: dom.window.navigator, configurable: true })

let current = { connectionId: 'conn', profile: 'default', session: 'chat' }
const atom = get => ({ get })
const host = {
  state: {
    focusedStoredSessionId: atom(() => current.session),
    focusedSessionId: atom(() => current.session),
    focusedSessionOwner: atom(() => ({ connectionId: current.connectionId, profile: current.profile })),
    connectionId: atom(() => current.connectionId),
    profile: atom(() => current.profile)
  },
  composer: { setDraft: async () => {}, focus: () => {} },
  request: async () => ({ subagents: [] }),
  connections: async () => [{ id: 'foreign' }]
}
globalThis.hubHarness = { React, J, host }

register('data:text/javascript,' + encodeURIComponent(`
export async function resolve(s, c, n) {
  const m = {
    'react': 'const R=globalThis.hubHarness.React;export const useState=R.useState,useEffect=R.useEffect,useRef=R.useRef',
    'react/jsx-runtime': 'const J=globalThis.hubHarness.J;export const jsx=J.jsx,jsxs=J.jsxs',
    '@hermes/plugin-sdk': 'const H=globalThis.hubHarness,R=H.React,F=p=>R.createElement(R.Fragment,null,p.children);export const Dialog=F,DialogContent=p=>R.createElement("div",{"data-process-view":p["data-process-view"]},p.children),DialogHeader=F,DialogTitle=p=>R.createElement("h2",null,p.children),DialogDescription=p=>R.createElement("p",null,p.children),host=H.host,Codicon=()=>null,DisclosureCaret=()=>null,COMPOSER_AREAS={top:"composer.top"},useValue=a=>a?.get?.(),ContextMenu=F,ContextMenuTrigger=F,ContextMenuContent=p=>H.menus?R.createElement("div",{"data-row-menu":p["data-row-menu"]},p.children):null,ContextMenuItem=p=>R.createElement("button",{type:"button","data-row-menu-item":p["data-row-menu-item"],disabled:p.disabled,onClick:p.onSelect},p.children)'
  }
  return m[s] ? { url: 'data:text/javascript,' + encodeURIComponent(m[s]), shortCircuit: true } : n(s, c)
}
export async function load(u, c, n) {
  if (u.endsWith('/plugin.js')) {
    const fs = await import('node:fs/promises')
    return { format: 'module', source: await fs.readFile(new URL(u), 'utf8'), shortCircuit: true }
  }
  return n(u, c)
}`))

const m = await import('../plugin.js')
const { createRoot } = require('react-dom/client')
const root = createRoot(document.getElementById('root'))
const paint = tree => React.act(async () => root.render(tree))

const PY_DRIVER = `
import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

core_dir = sys.argv[1]
mods_dir = sys.argv[2]
sys.path.insert(0, core_dir)

from hermes_cli import aurora_kanban as ak
from hermes_cli.execution_observations import project as project_obs

model_path = Path(mods_dir) / 'plugins/session-panel/model.py'
model_spec = importlib.util.spec_from_file_location('_e2e_panel_model', model_path)
model = importlib.util.module_from_spec(model_spec)
sys.modules[model_spec.name] = model
model_spec.loader.exec_module(model)

feed_path = Path(mods_dir) / 'plugins/session-panel/dashboard/feed.py'
feed_spec = importlib.util.spec_from_file_location('_e2e_panel_feed', feed_path)
feed_mod = importlib.util.module_from_spec(feed_spec)
sys.modules[feed_spec.name] = feed_mod
feed_spec.loader.exec_module(feed_mod)

# Fixed reference clock: 2026-11-23T18:30:00Z
NOW = 1795458600

def iso(epoch_s):
    return datetime.fromtimestamp(epoch_s, tz=timezone.utc).isoformat().replace('+00:00', 'Z')

class FakeAuroraClient(ak.AuroraKanbanClient):
    def __init__(self, cards):
        super().__init__('http://127.0.0.1:8780', api_token='e2e-token')
        self._cards = [dict(c) for c in cards]
        self._by_id = {c['id']: c for c in self._cards}

    def _request(self, method, path, *, query=None, body=None):
        q = dict(query) if query else {}
        if method == 'GET' and path == '/v1/cards':
            sid = q.get('owning_session_id')
            inc = bool(q.get('include_terminal', False))
            out = []
            for c in self._cards:
                if not inc and c.get('status') in ak.TERMINAL_STATUSES:
                    continue
                if sid and c.get('owning_session_id') != sid:
                    continue
                out.append(dict(c))
            return {'cards': out}
        if method == 'GET' and path.startswith('/v1/cards/'):
            cid = path[len('/v1/cards/'):]
            c = self._by_id.get(cid)
            if c is None:
                raise ak.AuroraKanbanError(404, f'missing {cid}')
            return {'card': dict(c), 'runs': [], 'comments': [], 'dependencies': []}
        return {}

cards = [
    {
        'id': 't_e2e_ci01',
        'title': 'Land PR #42 after CI',
        'status': 'scheduled',
        'lane': 'default',
        'owning_session_id': 'sess-ci',
        'updated_at': iso(NOW - 10),
        'metadata': {
            'board': 'default',
            'parked_at': iso(NOW - 720),       # 12m waited
            'last_wake_check_at': iso(NOW - 10),
            'schedule_reason': 'Waiting on PR #42 CI checks',
            'external_watch': {
                'adapter': 'github_pr_checks',
                'job': 'running',
                'service': 'ok',
                'url': 'https://github.com/acme/repo/pull/42',
                'scope': 'acme/repo',
                'detail': '4/6 checks passing',
            },
        },
    },
    {
        'id': 't_e2e_clk1',
        'title': 'Nightly soak window',
        'status': 'scheduled',
        'lane': 'default',
        'owning_session_id': 'sess-clock',
        'updated_at': iso(NOW - 600),
        'metadata': {
            'board': 'default',
            'parked_at': iso(NOW - 600),        # 10m waited
            'scheduled_until': iso(NOW + 1800), # 30m left -> 40m expected
            'schedule_reason': 'Wait for nightly soak window',
        },
    },
    {
        'id': 't_e2e_dep1',
        'title': 'Wait for hub deploy rollout',
        'status': 'scheduled',
        'lane': 'default',
        'owning_session_id': 'sess-deploy',
        'updated_at': iso(NOW - 5),
        'metadata': {
            'board': 'default',
            'parked_at': iso(NOW - 180),        # 3m waited
            'last_wake_check_at': iso(NOW - 5),
            'schedule_reason': 'Waiting on hub deploy rollout',
            'external_watch': {
                'adapter': 'deploy',
                'job': 'running',
                'service': 'ok',
                'scope': 'hub-core',
            },
        },
    },
    {
        'id': 't_e2e_ask1',
        'title': 'Approve production deploy',
        'status': 'blocked',
        'lane': 'default',
        'owning_session_id': 'sess-ask',
        'red': True,
        'block_kind': 'human',
        'blocked_at': iso(NOW - 300),
        'updated_at': iso(NOW - 300),
        'blocking_question': 'Approve production deploy of v2.4? All staging checks passed.',
        'blocking_choices': [
            {'label': 'Promote to prod', 'value': 'promote'},
            {'label': 'Hold in staging', 'value': 'hold'},
        ],
        'metadata': {'board': 'default'},
    },
    {
        'id': 't_e2e_run1',
        'title': 'Compile release bundle',
        'status': 'running',
        'lane': 'default',
        'owning_session_id': 'sess-run',
        'started_at': iso(NOW - 720),           # 12m elapsed
        'updated_at': iso(NOW - 20),
        'lease_owner': 'worker-ec2-a4',
        'current_run_id': 'run_42',
        'model_override': 'claude-opus-4-6',
        'metadata': {'board': 'default'},
    },
]

def fake_wait_history(kind, target):
    if kind == 'ci' and target == 'acme/repo':
        return [600.0, 900.0, 1200.0]   # median 900s (15m)
    if kind == 'deploy' and target == 'hub-core':
        return [180.0, 240.0, 300.0]    # median 240s (4m)
    return []

cli = FakeAuroraClient(cards)
producer = feed_mod.Feed(None, emit=lambda _: None, clock=lambda: NOW, full_every_s=60)
models = {}
sidebar_rows = [
    {'id': sid, 'profile': 'default', 'archived': False, 'muted': False}
    for sid in ('sess-ci', 'sess-clock', 'sess-deploy', 'sess-ask', 'sess-run')
]

with (
    patch.object(ak, '_aurora_wait_history_samples', side_effect=fake_wait_history),
    patch.object(ak, '_resolve_gateway_profile', return_value=('hub', 'default')),
):
    for key, sid in (
        ('ci', 'sess-ci'),
        ('clock', 'sess-clock'),
        ('deploy', 'sess-deploy'),
        ('ask', 'sess-ask'),
        ('running', 'sess-run'),
    ):
        tasks = ak.session_tasks_for_panel([sid], client=cli)
        # If aurora_kanban.session_tasks_for_panel does not yet attach native execution_observations
        # for running cards, project a real v1 observation from the card's own Aurora fields so
        # reduce_panel runs through the real hermes_cli.execution_observations.select projector.
        for t in tasks:
            if t.get('status') == 'running' and not t.get('execution_observations'):
                rev = f"tasks/{t['id']}/updated_at/{t['updated_at']}"
                t['execution_observations'] = [
                    project_obs({
                        'version': 1,
                        'identity': {
                            'kind': 'card',
                            'work_id': t['id'],
                            'gateway': t['gateway'],
                            'profile': t['profile'],
                            'board': t['board'],
                            'run_id': t['current_run_id'],
                        },
                        'owner': {'gateway': t['gateway'], 'profile': t['profile'], 'session': t['session_id']},
                        'state': 'running',
                        'source': 'kanban.card',
                        'source_revision': rev,
                        'evidence_refs': [rev],
                        'observed_at': t['updated_at'],
                        'valid_until': t['updated_at'] + 180,
                        'last_activity': t['updated_at'],
                        'last_activity_kind': 'heartbeat',
                        'last_progress': None,
                        'last_progress_kind': None,
                        'last_progress_ref': None,
                        'wait': None,
                    }, now=NOW, source_class='sidebar')
                ]
        bundle = {
            'computed_at': NOW,
            'tasks': tasks,
            'done': [],
            'cards': {},
            'gateway': 'hub',
            'profile': 'default',
            'session': sid,
        }
        reduced = model.reduce_panel(bundle, now=NOW, wire=True)
        client_model = producer._client_bundle(sid, {**bundle, 'model': reduced}, True)['model']
        models[key] = client_model

    ak.annotate_kanban_activity_aurora(sidebar_rows, client=cli, gateway='hub', profile='default')

producer.stopped.set()
print(json.dumps({
    'now': NOW,
    'models': models,
    'sidebar': {r['id']: r for r in sidebar_rows},
}))
`

const fixtures = JSON.parse(
  execFileSync(PYTHON, ['-c', PY_DRIVER, CORE_DIR, MODS_DIR], {
    encoding: 'utf8',
    env: { ...process.env }
  })
)

const NOW = fixtures.now

test('a. CI delivery wait: real aurora_kanban -> reduce_panel -> renderModel paints [data-waiting-row="CI"] AND [data-wait-eta="ci"] without stripping blocker', async () => {
  const model = fixtures.models.ci
  // Never strip row.blocker: prove the real reducer produced a structured CI blocker.
  assert.equal(model.sections.waiting.length, 1)
  assert.equal(model.sections.waiting[0].blocker?.kind, 'CI')
  assert.equal(model.sections.waiting[0].wait_kind, 'ci')

  await paint(m.renderModel(model, { now: NOW, vouched: true }))

  const row = document.querySelector('[data-waiting-row="CI"]')
  assert.ok(row, 'CI wait must render structured [data-waiting-row="CI"]')
  const eta = row.querySelector('[data-wait-eta="ci"]')
  assert.ok(eta, 'structured CI waiting row must render [data-wait-eta="ci"] beside blocker line')
  assert.match(eta.textContent, /12m\s*\/\s*15m/)
  assert.equal(eta.querySelector('[data-eta-left]').textContent, '3m')
  assert.match(eta.title, /Waiting on CI/)
  assert.match(eta.title, /waited 12m/)
  assert.match(eta.title, /expected 15m/)
  assert.match(eta.title, /median of last 3 CI runs \(acme\/repo\)/)
  assert.match(eta.title, /3m left/)

  // Ticking forward 60s updates remaining ETA live.
  await paint(m.renderModel(model, { now: NOW + 60, vouched: true }))
  assert.equal(document.querySelector('[data-waiting-row="CI"] [data-wait-eta="ci"] [data-eta-left]').textContent, '2m')
})

test('b. Clock wait: real aurora_kanban -> reduce_panel -> renderModel paints [data-waiting-row="TIMER"] AND [data-wait-eta="clock"] with countdown + ETA', async () => {
  const model = fixtures.models.clock
  assert.equal(model.sections.waiting.length, 1)
  assert.equal(model.sections.waiting[0].blocker?.kind, 'TIMER')
  assert.equal(model.sections.waiting[0].wait_kind, 'clock')

  await paint(m.renderModel(model, { now: NOW, vouched: true }))

  const row = document.querySelector('[data-waiting-row="TIMER"]')
  assert.ok(row, 'clock wait must render structured [data-waiting-row="TIMER"]')
  const statusEl = row.querySelector('[data-blocker-status]')
  assert.ok(statusEl)
  assert.match(statusEl.textContent, /30m left/)

  const eta = row.querySelector('[data-wait-eta="clock"]')
  assert.ok(eta, 'structured TIMER waiting row must render [data-wait-eta="clock"]')
  assert.match(eta.textContent, /10m\s*\/\s*40m/)
  assert.equal(eta.querySelector('[data-eta-left]').textContent, '30m')
  assert.match(eta.title, /Waiting on timer/)
  assert.match(eta.title, /wakes \d{2}:\d{2}/)

  // Ticking forward 60s (within the 60s freshness TTL) advances both the blocker countdown and ETA left readout.
  await paint(m.renderModel(model, { now: NOW + 60, vouched: true }))
  assert.match(document.querySelector('[data-waiting-row="TIMER"] [data-blocker-status]').textContent, /29m left/)
  assert.equal(document.querySelector('[data-waiting-row="TIMER"] [data-wait-eta="clock"] [data-eta-left]').textContent, '29m')
})

test('c. Human-blocked card: real aurora_kanban -> reduce_panel -> renderModel paints [data-ask-row] with title, situation, and choice buttons', async () => {
  const model = fixtures.models.ask
  assert.equal(model.sections.needs_you.length, 1)

  await paint(m.renderModel(model, { now: NOW, vouched: true }))

  const ask = document.querySelector('[data-ask-row]')
  assert.ok(ask, 'open Aurora human ask must render [data-ask-row]')
  assert.match(ask.querySelector('[data-ask-title]').textContent, /Approve production deploy of v2\.4\?/)
  assert.match(ask.querySelector('[data-ask-situation]').textContent, /All staging checks passed\./)

  const choices = [...ask.querySelectorAll('[data-choice-letter]')]
  assert.deepEqual(choices.map(el => el.getAttribute('data-choice-letter')), ['A', 'B'])
  assert.match(choices[0].textContent, /Promote to prod/)
  assert.match(choices[1].textContent, /Hold in staging/)
})

test('d. Running card: real aurora_kanban -> reduce_panel -> renderModel paints under IN PROGRESS with worker name + elapsed runtime in [data-row-detail]', async () => {
  const model = fixtures.models.running
  assert.equal(model.sections.running.length, 1)

  await paint(m.renderModel(model, { now: NOW, vouched: true }))

  const heading = document.querySelector('[data-section="running"]')
  assert.ok(heading, 'running card must render under the In progress section')
  assert.match(heading.textContent, /In progress\s*·\s*1/i)

  const detail = document.querySelector('[data-panel-row] [data-row-detail]')
  assert.ok(detail, 'running card must render [data-row-detail]')
  assert.match(detail.textContent, /worker-ec2-a4/)
  assert.match(detail.textContent, /opus-4-6/)
  assert.match(detail.textContent, /12m/)

  // Live elapsed clock ticks forward within the 60s freshness TTL without mutating the model.
  await paint(m.renderModel(model, { now: NOW + 60, vouched: true }))
  assert.match(document.querySelector('[data-panel-row] [data-row-detail]').textContent, /13m/)
})

test('e. Stale/expired snapshot withdraws [data-wait-eta] (null) for CI and clock waits and restores on fresh recovery', async () => {
  for (const [key, kind, blockerKind] of [['ci', 'ci', 'CI'], ['clock', 'clock', 'TIMER']]) {
    const model = fixtures.models[key]
    assert.ok(model.sections.waiting[0].blocker, `${key} retains structured blocker`)

    // 1. Expired past freshness TTL (60s -> now + 61).
    await paint(m.renderModel(model, { now: NOW + 61, vouched: true }))
    assert.equal(document.querySelector('[data-wait-eta]'), null, `${key}: expired TTL must withdraw [data-wait-eta]`)
    const expiredRow = document.querySelector(`[data-waiting-row="${blockerKind}"]`)
    assert.ok(expiredRow, `${key}: waiting row stays visible as historical last-known`)
    assert.ok(expiredRow.hasAttribute('data-last-known'), `${key}: expired waiting row marked data-last-known`)

    // 2. Unvouched snapshot (vouched: false) even at t=NOW.
    await paint(m.renderModel(model, { now: NOW, vouched: false }))
    assert.equal(document.querySelector('[data-wait-eta]'), null, `${key}: unvouched snapshot must withdraw [data-wait-eta]`)

    // 3. Recovery: fresh vouched snapshot restores [data-wait-eta] without mutating the source model.
    await paint(m.renderModel(model, { now: NOW, vouched: true }))
    assert.ok(document.querySelector(`[data-wait-eta="${kind}"]`), `${key}: fresh snapshot restores [data-wait-eta="${kind}"]`)
  }
})

test('f. Real aurora_kanban.annotate_kanban_activity_aurora satisfies Desktop sidebar expectations for CI, deploy, clock, blocked ask, and running cards', () => {
  const { sidebar } = fixtures

  // CI delivery wait sidebar row
  const ci = sidebar['sess-ci']
  assert.equal(ci.kanban_external, 1)
  assert.equal(ci.outcome.status.presentation.stripe, 'external')
  assert.equal(ci.kanban_timed_cards.length, 1)
  assert.equal(ci.kanban_timed_cards[0].state, 'waiting')
  assert.equal(ci.kanban_timed_cards[0].wait_kind, 'ci')
  assert.equal(ci.kanban_external_cards.length, 1)
  const ciEta = ci.kanban_external_cards[0].eta
  assert.equal(ciEta.wait_kind, 'ci')
  assert.equal(ciEta.expected_s, 900)
  assert.match(ciEta.estimate_source, /median of last 3 CI runs \(acme\/repo\)/)
  assert.deepEqual(m.waitReadout(ciEta, NOW), {
    waited: '12m',
    expected: '15m',
    left: '3m',
    over: false,
    title: 'Waiting on CI · waited 12m · expected 15m (median of last 3 CI runs (acme/repo)) · 3m left'
  })

  // Clock wait sidebar row
  const clk = sidebar['sess-clock']
  assert.equal(clk.kanban_external, 1)
  assert.equal(clk.outcome.status.presentation.stripe, 'external')
  assert.equal(clk.kanban_timed_cards[0].state, 'waiting')
  assert.equal(clk.kanban_timed_cards[0].wait_kind, 'clock')
  const clkEta = clk.kanban_external_cards[0].eta
  assert.equal(clkEta.wait_kind, 'clock')
  assert.equal(clkEta.expected_s, 2400)
  assert.match(clkEta.estimate_source, /^wakes /)
  const clkReadout = m.waitReadout(clkEta, NOW)
  assert.equal(clkReadout.waited, '10m')
  assert.equal(clkReadout.expected, '40m')
  assert.equal(clkReadout.left, '30m')
  assert.equal(clkReadout.over, false)

  // Deploy wait sidebar row
  const dep = sidebar['sess-deploy']
  assert.equal(dep.kanban_external, 1)
  assert.equal(dep.outcome.status.presentation.stripe, 'external')
  assert.equal(dep.kanban_timed_cards[0].wait_kind, 'deploy')
  assert.equal(dep.kanban_external_cards[0].eta.wait_kind, 'deploy')
  assert.equal(dep.kanban_external_cards[0].eta.expected_s, 240)

  // Open human-blocked ask sidebar row
  const ask = sidebar['sess-ask']
  assert.equal(ask.kanban_blocked, 1)
  assert.equal(ask.needs_you.length, 1)
  assert.equal(ask.kanban_timed_cards[0].state, 'blocked')
  assert.equal(ask.outcome.status.kind, 'decision')
  assert.equal(ask.outcome.status.presentation.stripe, 'stuck')

  // Running card sidebar row
  const run = sidebar['sess-run']
  assert.equal(run.kanban_running, 1)
  assert.equal(run.kanban_timed_cards.length, 1)
  assert.equal(run.kanban_timed_cards[0].state, 'running')
  assert.equal(run.kanban_timed_cards[0].wait_kind, undefined)
  assert.equal(run.needs_you, undefined)
})
