# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2724`–`B2726` — the Network page, built on with the pointer in the real app.

The owner, 2026-12-25: *"I want users to be able to build an entire network map
for their infrastructure just like they would with automations in N8N.
Drag-And-Drop then Label. Then, I'd like them to "link" vault credentials, not
the actual credentials but Link the vault entry that's saved"*.

Driven in headless Chromium against the real app, booted out of process (the
harness of `test_the_forge_hubs_switch_in_a_browser.py`), and what the server
then holds is read back. The second half draws 300 things and holds a drag, a
pan, a zoom and a hover to what they may cost: the owner had just reported that
hovering anything lagged behind the cursor. Skipped, with the reason, where
node, `playwright` or its Chromium is missing.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from test_the_command_palette_in_a_browser import NODE as BROWSER_NODE, _SKIP  # noqa: E402
from test_the_forge_hubs_switch_in_a_browser import world  # noqa: E402,F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
if BROWSER_NODE is None and os.environ.get("PANTHEON_REQUIRE_BROWSER") == "1":
    raise RuntimeError(f"PANTHEON_REQUIRE_BROWSER is set and {_SKIP}")
SHOTS = os.environ.get("PANTHEON_SHOTS", "")
pytestmark = pytest.mark.skipif(BROWSER_NODE is None, reason=_SKIP or "")

_HEAD = r"""
const { chromium } = require('playwright');
const [BASE, SETTINGS, SHOTS] = process.argv.slice(2);
const out = { errors: [] };
let browser;
const start = async (size = { width: 1440, height: 900 }) => {
  browser = await chromium.launch({ args: ['--no-sandbox'] });
  const ctx = await browser.newContext({ viewport: size, serviceWorkers: 'block' });
  await ctx.addInitScript(() => {
    try { localStorage.setItem('pantheon-ui-visibility', JSON.stringify({ 'first-run-tours': false })); } catch (_) {}
  });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => out.errors.push(String((e && e.message) || e)));
  const who = { username: 'ada', password: 'ada-pass-1234' };
  await page.request.post(BASE + '/api/auth/setup', { data: who });
  await page.request.post(BASE + '/api/auth/login', { data: { ...who, remember: true } });
  return page;
};
const ready = async (page, hash = '') => {
  await page.goto(BASE + '/' + hash, { waitUntil: 'load' });
  await page.waitForFunction(() => window.__pantheonAppStarted === true, null, { timeout: 90000 });
};
const mid = (b) => ({ x: b.x + b.width / 2, y: b.y + b.height / 2 });
const drag = async (page, from, to) => {
  await page.mouse.move(from.x, from.y);
  await page.mouse.down();
  await page.mouse.move((from.x + to.x) / 2, (from.y + to.y) / 2, { steps: 5 });
  await page.mouse.move(to.x, to.y, { steps: 5 });
  await page.waitForTimeout(60);
  await page.mouse.up();
};
const finish = (run) => run().then(() => { process.stdout.write(JSON.stringify(out)); return browser.close(); })
  .catch(async (e) => {
    const page = browser && browser.contexts()[0] && browser.contexts()[0].pages()[0];
    console.error(e, JSON.stringify(out));
    if (SHOTS && page) await page.screenshot({ path: `${SHOTS}/failed.png` }).catch(() => {});
    process.exit(1);
  });
"""

_BUILD = _HEAD + r"""
finish(async () => {
  const page = await start();
  const call = async (method, path, data) => (await page.request.fetch(BASE + path, { method, data })).json();
  const map = async () => Object.fromEntries((await call('GET', '/api/infrastructure')).entries.map((e) => [e.name, e]));
  const saved = await call('POST', '/api/vault/mine/items', { label: 'Rack login', kind: 'login', username: 'ops', secret: 'Pw-rack-correct-9', addresses: ['https://rack.example.com'] });
  out.vault = !!(saved && !saved.detail);
  await ready(page);

  // In from the sidebar, as `#rail-network` presses it.
  await page.evaluate(() => document.getElementById('rail-network').click());
  await page.waitForSelector('.net-item');
  out.opened = { hash: await page.evaluate(() => window.location.hash), chat: await page.isVisible('#chat-container'),
    hello: await page.isVisible('.net-hello') };
  const item = (sel) => page.locator(`.net-item${sel}`).boundingBox().then(mid);
  const canvas = await page.locator('.net-canvas').boundingBox();
  const node = (name) => page.locator('.infra-node', { has: page.locator(`xpath=./*[contains(@class, "infra-name")][text()="${name}"]`) });
  const box = (name) => node(name).locator('> .infra-card').boundingBox();
  const at = (b) => ({ x: b.x + 60, y: b.y + 24 });
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/empty.png` });

  // Drop, then label.
  await drag(page, await item('[data-kind="server"]'), { x: canvas.x + 260, y: canvas.y + 330 });
  await page.waitForSelector('.net-name');
  out.focused = await page.evaluate(() => document.activeElement.getAttribute('aria-label'));
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/naming.png` });
  await page.keyboard.type('Rack one');
  await page.keyboard.press('Tab');
  await page.keyboard.type('192.168.50.10:9443');
  await page.keyboard.press('Enter');
  await page.waitForSelector('.infra-node');
  await page.waitForTimeout(400);
  const rack = (await map())['Rack one'];
  out.rack = { at: rack.at, port: rack.port, kind: rack.kind, placed: Number.isFinite(rack.x) };

  // Onto a thing is inside it; a name left empty is the kind, and pressing
  // somewhere else keeps it.
  await drag(page, await item('[data-kind="service"]'), at(await box('Rack one')));
  await page.waitForSelector('.net-name');
  await page.mouse.click(canvas.x + 40, canvas.y + 40);
  await page.waitForTimeout(600);
  out.service = (await map()).Service && (await map()).Service.inside_names;

  // The dot on an edge, let go on nothing: a new thing, connected.
  const b = await box('Rack one');
  await page.mouse.move(b.x + 60, b.y + 20);
  const dot = await page.locator(`[data-handle="${rack.id}"]`).boundingBox();
  await drag(page, mid(dot), { x: canvas.x + canvas.width - 240, y: canvas.y + 120 });
  await page.waitForSelector('.net-name select');
  await page.selectOption('.net-name select', 'switch');
  await page.keyboard.type('Core');
  await page.keyboard.press('Enter');
  await page.waitForTimeout(700);
  const core = (await map()).Core;
  out.core = core && { kind: core.kind, links: core.links.map((l) => l.name) };

  // A bad address is said where it was typed, and nothing typed is lost.
  await page.locator('.net-item[data-kind="printer"]').focus();
  await page.keyboard.press('Enter');
  await page.keyboard.type('Label printer');
  await page.keyboard.press('Tab');
  await page.keyboard.type('10.0.0.0/24');
  await page.keyboard.press('Enter');
  await page.waitForSelector('.net-name-why:not([hidden])');
  out.why = await page.textContent('.net-name-why');
  await page.keyboard.press('Escape');
  out.noPrinter = !(await map())['Label printer'];

  // A saved login, dragged onto what it signs in to.
  await drag(page, await item('[data-login]'), at(await box('Rack one')));
  await page.waitForTimeout(700);
  out.login = (await map())['Rack one'].login;
  out.keys = await page.locator('.infra-key').count();
  out.leaked = (await page.content()).includes('Pw-rack-correct-9');
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/linked.png` });

  // Undo by key, then Delete on a chosen thing, and its Undo.
  await node('Core').focus();
  await page.keyboard.press('Control+z');
  await page.waitForTimeout(500);
  out.undone = (await map())['Rack one'].login;
  await node('Core').focus();
  await page.keyboard.press('Delete');
  await page.waitForTimeout(500);
  out.deleted = !(await map()).Core;
  await page.click('[data-net="undo"]');
  await page.waitForTimeout(500);
  out.restored = (await map()).Core && (await map()).Core.links.map((l) => l.name);

  // One map in two seats: renamed in Settings, renamed here.
  await page.evaluate(async (s) => { (await import('/static/js/' + s)).open('my-networks'); }, SETTINGS);
  await page.waitForSelector('#infra-tools:not([hidden])');
  await page.click('#infra-view-list');
  await page.click(`[data-infra-row="${core.id}"]`);
  await page.click('#infra-list .infra-acts button:has-text("Edit")');
  await page.fill('#infra-list .infra-form input >> nth=0', 'Core switch');
  await page.click('#infra-list .infra-form button[type=submit]');
  await page.waitForTimeout(500);
  out.both = await node('Core switch').count();
  await page.click('#infra-page');
  await page.waitForTimeout(300);
  out.settingsShut = !(await page.isVisible('#infra-card'));

  // Back is the chat again.
  await page.evaluate(() => window.history.back());
  await page.waitForTimeout(500);
  out.back = [await page.isVisible('#chat-container'), await page.isVisible('#network-page')];

  if (SHOTS) {
    const ids = Object.fromEntries(Object.values(await map()).map((e) => [e.name, e.id]));
    for (const e of Object.values(await map())) if (!e.inside_names.length) await call('DELETE', `/api/infrastructure/${e.id}`);
    for (const [name, address, port, kind, inside] of [
      ['Fibre line', '', null, 'internet'], ['Edge gateway', '192.168.77.1', 443, 'firewall'], ['Core switch', '192.168.77.2', null, 'switch'],
      ['Upstairs wifi', '192.168.77.3', null, 'wifi'], ['Shelf storage', '192.168.77.40', 5001, 'storage'],
      ['Basement host', '172.16.9.4', 9443, 'hypervisor'], ['Apps machine', '172.16.9.8', null, 'vm', 'Basement host'],
      ['Wiki', '', 8081, 'service', 'Apps machine'], ['Orders database', '', 5432, 'database', 'Apps machine'],
      ['Rented cloud', '', null, 'cloud'], ['Shop front', 'shop.example.com', 443, 'vm', 'Rented cloud']]) {
      ids[name] = (await call('POST', '/api/infrastructure', { name, address, port, kind, inside: ids[inside] || null })).entry;
    }
    for (const [a, z, label] of [['Fibre line', 'Edge gateway', ''], ['Edge gateway', 'Core switch', '10G'], ['Core switch', 'Upstairs wifi', ''],
      ['Core switch', 'Shelf storage', '10G'], ['Core switch', 'Basement host', '10G'], ['Edge gateway', 'Rented cloud', 'VPN']]) {
      await call('PUT', `/api/infrastructure/${ids[a]}/links/${ids[z]}`, { label });
    }
    await call('PUT', `/api/infrastructure/${ids['Basement host']}/login`, { item: saved.id });
    for (const tone of ['light', 'dark']) {
      await page.emulateMedia({ colorScheme: tone });
      await ready(page, `#/network/${ids['Basement host']}`);
      await page.waitForSelector('.infra-node.infra-chosen');
      await page.waitForTimeout(1200);
      await page.screenshot({ path: `${SHOTS}/page-${tone}.png` });
    }
    await page.setViewportSize({ width: 390, height: 844 });
    await ready(page, '#/network');
    await page.waitForSelector('.infra-node');
    await page.waitForTimeout(900);
    await page.screenshot({ path: `${SHOTS}/phone.png` });
    await page.click('.net-tools [data-part="talk"]');
    await page.waitForTimeout(400);
    await page.screenshot({ path: `${SHOTS}/phone-apollo.png` });
  }
});
"""

_BIG = _HEAD + r"""
finish(async () => {
  const page = await start({ width: 1600, height: 950 });
  // 300 things (the most a map holds), with lines, answered here: this
  // measures the page, not the server.
  const kinds = ['internet', 'router', 'switch', 'server', 'storage', 'service'];
  const entries = Array.from({ length: 300 }, (_, i) => {
    const inside = i % 5 === 4 ? `n${i - 1}` : null;
    const links = [i ? i >> 1 : null, i * 2, i * 2 + 1].filter((j) => j !== null && j !== i && j < 300)
      .map((j) => ({ to: `n${j}`, name: `Thing ${j}`, label: Math.max(i, j) % 4 ? '' : '10G' }));
    return { id: `n${i}`, name: `Thing ${i}`, address: '', at: `10.${i % 7}.0.${i % 250}`, port: null, inside, kind: kinds[i % 6],
      inside_names: inside ? [`Thing ${i - 1}`] : [], links, shown_kind: kinds[i % 6], x: null, y: null, login: null, network: null,
      seen: i % 3 ? { state: 'up', said: 'It answers.', at: new Date().toISOString() } : null, notes: '', url: null };
  });
  const whole = { entries, suggestions: [], changes: [], logins: [], vault_locked: false, networks: [], learn: true };
  await page.route('**/api/infrastructure', (r) => r.fulfill({ json: whole }));
  await page.route('**/api/infrastructure/positions', (r) => r.fulfill({ json: { kept: 1 } }));
  await ready(page, '#/network');
  await page.waitForFunction(() => document.querySelectorAll('.infra-node').length === 300, null, { timeout: 30000 });
  await page.waitForTimeout(1500);

  const measure = async (what) => {
    await page.evaluate(() => {
      const m = window.__m = { frames: [], long: [], writes: 0, added: 0, on: true };
      let last = performance.now();
      const tick = (t) => { if (!m.on) return; m.frames.push(t - last); last = t; requestAnimationFrame(tick); };
      requestAnimationFrame(tick);
      m.po = new PerformanceObserver((l) => l.getEntries().forEach((e) => m.long.push(Math.round(e.duration))));
      m.po.observe({ entryTypes: ['longtask'] });
      m.mo = new MutationObserver((ms) => { for (const x of ms) { if (x.type === 'attributes') m.writes += 1; else m.added += x.addedNodes.length; } });
      m.mo.observe(document.querySelector('.infra-svg'), { subtree: true, childList: true, attributes: true });
    });
    await what();
    await page.waitForTimeout(150);
    return page.evaluate(() => {
      const m = window.__m;
      m.on = false; m.po.disconnect(); m.mo.disconnect();
      const f = m.frames.slice(1).sort((a, b) => a - b);
      return { frames: f.length, median: Math.round(f[f.length >> 1]), p95: Math.round(f[Math.floor(f.length * 0.95)]),
        worst: Math.round(f[f.length - 1]), long: m.long, writes: m.writes, added: m.added };
    });
  };
  await page.click('[data-net="fit"]');
  const c = await page.locator('.net-canvas').boundingBox();
  const start0 = await page.locator('[data-id="n1"] > .infra-card').boundingBox();
  const p = { x: start0.x + start0.width / 3, y: start0.y + start0.height / 2 };
  await page.mouse.move(p.x, p.y);
  out.hover = await measure(async () => { for (let i = 0; i < 120; i++) await page.mouse.move(c.x + 60 + i * 8, c.y + 80 + (i % 30) * 18); });
  await page.mouse.move(p.x, p.y);
  await page.mouse.down();
  out.drag = await measure(async () => { for (let i = 0; i < 150; i++) await page.mouse.move(p.x + i * 2, p.y + (i % 50) * 3); });
  await page.mouse.up();
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/big.png` });
  await page.mouse.move(c.x + c.width - 12, c.y + c.height - 12);
  await page.mouse.down();
  out.pan = await measure(async () => { for (let i = 0; i < 120; i++) await page.mouse.move(c.x + c.width - 12 - i * 3, c.y + c.height - 12 - i); });
  await page.mouse.up();
  await page.mouse.move(c.x + c.width / 2, c.y + c.height / 2);
  out.zoom = await measure(async () => { for (let i = 0; i < 60; i++) await page.mouse.wheel(0, i % 40 < 20 ? -60 : 60); });
});
"""

_PLAN = _HEAD + r"""
finish(async () => {
  const page = await start();
  // The page over a plan, answered here: running one for real is
  // `test_apollo_carries_out_a_plan_on_the_infrastructure.py`.
  const thing = (id, name, at, port, kind, x, y, inside = null, over = {}) => ({ id, name, address: at, at, port, kind, shown_kind: kind, inside,
    inside_names: [], links: [], x, y, login: null, network: null, notes: '', url: port ? `https://${at}:${port}` : null,
    seen: { state: 'up', said: 'It answers.', at: new Date().toISOString() }, ...over });
  const join = (a, b, label = '') => { a.links.push({ to: b.id, name: b.name, label }); b.links.push({ to: a.id, name: a.name, label }); };
  const line = thing('n0', 'Fibre line', '', null, 'internet', 0, 60);
  const edge = thing('n1', 'Edge gateway', '192.168.77.1', 443, 'firewall', 240, 60, null, { login: { id: 'v', label: 'Gateway admin', how: 'linked', here: true } });
  const core = thing('n2', 'Core switch', '192.168.77.2', null, 'switch', 490, 60);
  const host = thing('n3', 'Basement host', '172.16.9.4', 9443, 'hypervisor', 240, 200, null, { host: 'basement', host_changes: true });
  const apps = thing('n4', 'Apps machine', '172.16.9.8', null, 'vm', null, null, 'n3', { inside_names: ['Basement host'] });
  const shelf = thing('n5', 'Shelf storage', '192.168.77.40', 5001, 'storage', 560, 200);
  join(line, edge); join(edge, core, '10G'); join(core, host, '10G'); join(core, shelf);
  const step = (on, id, why, command, where, undo, note = '') => ({ on, id, why, command, where, undo, note, tag: 'reversible' });
  const card = { kind: 'infra_plan', title: 'Run a wiki on the basement host, open to the office', approve_label: 'Go', logins: ['Gateway admin'],
    steps: [
      step('Basement host', 'n3', 'Make its machine', 'machinectl clone base wiki', '', 'machinectl remove wiki'),
      step('Basement host', 'n3', 'Start the wiki', 'machinectl start wiki', '', 'machinectl poweroff wiki'),
      step('Edge gateway', 'n1', 'Let the office reach it', 'POST /api/rules {"to": "172.16.9.20:8080", "do": "allow"}', 'to https://192.168.77.1, signed in with “Gateway admin”',
        'DELETE /api/rules/{rule}', "If this cuts Pantheon off from it, it can't be put back from here.")],
    adds: [{ id: 'new:0', name: 'Wiki', inside: 'n3', inside_name: 'Basement host', kind: 'container', port: 8080, at: '172.16.9.20' }],
    checks: ['Wiki is up'], back: 'If a step or a check fails, the steps before it are put back.' };
  const plan = { id: 'p1', title: card.title, state: 'waiting', session_id: 's1', card, results: [], said: '', can_put_back: false, at: new Date().toISOString() };
  let entries = [line, edge, core, host, apps, shelf];
  let plans = [plan];
  const whole = () => ({ entries, plans, suggestions: [], changes: [], logins: [{ id: 'v', label: 'Gateway admin' }], vault_locked: false, networks: [], learn: true });
  await page.route('**/api/infrastructure', (r) => r.fulfill({ json: whole() }));
  await page.route('**/api/infrastructure/plans', (r) => r.fulfill({ json: { plans } }));
  await page.route('**/api/infrastructure/plans/*/back', (r) => { plans = [{ ...plans[0], state: 'put_back', can_put_back: false, said: 'What was done was put back.' }];
    entries = entries.filter((e) => e.id !== 'n9'); r.fulfill({ json: { ...whole(), done: 'What was done was put back.' } }); });
  await page.route('**/api/assistant/session', (r) => r.fulfill({ json: { session_id: 's1' } }));
  await page.route('**/api/history/s1**', (r) => r.fulfill({ json: { history: [
    { role: 'user', content: 'Put a wiki on the basement host and let the office reach it' },
    { role: 'assistant', content: 'Here is the plan. Nothing runs until you say go.', metadata: { tool_events: [{ ask_user: { kind: 'tool_approval', approval_id: 'p1',
      question: card.title, options: [{ label: 'Go', value: 'approve_task' }, { label: 'Dismiss', value: 'deny' }], summary: card, resolved: plans[0].state === 'waiting' ? undefined : 'approve_task' } }] } }] } }));
  let sent = '';
  let finishTurn;
  await page.route('**/api/chat_stream', async (r) => { sent = r.request().postData() || ''; await new Promise((f) => { finishTurn = f; });
    await r.fulfill({ contentType: 'text/event-stream', body: 'data: {"delta": "The wiki is up at 172.16.9.20:8080."}\n\ndata: [DONE]\n\n' }); });
  const shot = async (name) => { if (SHOTS) await page.screenshot({ path: `${SHOTS}/${name}.png` }); };

  await page.emulateMedia({ colorScheme: 'light' });
  await ready(page, '#/network');
  await page.waitForSelector('.net-plan-go');
  await page.waitForTimeout(900);
  out.waiting = { ghosts: await page.locator('.infra-ghost').count(), marks: await page.locator('.infra-step text').allTextContents(),
    steps: await page.locator('.net-plan .infra-plan-step').count(), inChat: await page.locator('.apo-chat .infra-plan').count(),
    undo: await page.locator('.net-plan .infra-plan-line', { hasText: 'Way back' }).count() };
  await shot('plan-light');
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.waitForTimeout(500);
  await shot('plan-dark');

  await page.click('.net-plan-go');
  await page.waitForTimeout(300);
  out.sent = [/name="tool_approval_id"\s+p1/.test(sent), /name="tool_approval_decision"\s+approve_task/.test(sent)];
  const ran = { ...plan, id: 'r1', state: 'running', results: [{ step: 1, ok: true, state: 'done', said: 'done', undo: 'x' }, { step: 2, ok: false, state: 'running' }] };
  plans = [ran];
  await page.waitForSelector('.net-plan-running');
  await page.waitForTimeout(400);
  out.running = { words: await page.locator('.net-plan .infra-plan-state').allTextContents(), touched: await page.locator('.infra-touched-running').count(), ghosts: await page.locator('.infra-ghost').count() };
  await shot('plan-running');

  entries = [...entries, thing('n9', 'Wiki', '172.16.9.20', 8080, 'container', null, null, 'n3', { inside_names: ['Basement host'] })];
  plans = [{ ...ran, state: 'done', can_put_back: true, said: 'Every step ran and every check passed.', results: [
    { step: 1, ok: true, state: 'done', said: 'done', undo: 'x' }, { step: 2, ok: true, state: 'done', said: 'done', undo: 'x' },
    { step: 3, ok: true, state: 'done', said: 'HTTP 201 {"id":"r17"}', undo: 'x' }, { check: 'Wiki', ok: true, state: 'done', said: 'Its page answered HTTP 200, titled “Wiki”.' }] }];
  finishTurn();
  await page.waitForSelector('.net-plan-done');
  await page.waitForTimeout(700);
  out.done = { ghosts: await page.locator('.infra-ghost').count(), wiki: await page.locator('.infra-node', { hasText: 'Wiki' }).count() };
  await shot('plan-done');
  await page.click('.net-plan button:has-text("Put it back")');
  await page.waitForSelector('.net-plan-put_back');
  out.back = await page.locator('.infra-node', { hasText: 'Wiki' }).count();
  await page.click('.net-plan button:has-text("Close")');
  out.closed = !(await page.isVisible('.net-plan'));
  await page.click('.net-changes >> nth=0');
  await page.click('.net-changes button:has-text("Show")');
  out.shown = await page.isVisible('.net-plan');

  plans = [plan];
  await page.setViewportSize({ width: 390, height: 844 });
  await ready(page, '#/network');
  await page.waitForSelector('.net-plan-go');
  await page.waitForTimeout(700);
  await shot('plan-phone');
  const go = await page.locator('.net-plan-go').boundingBox();
  out.phone = go.y + go.height <= 844 && go.x >= 0 && go.x + go.width <= 390;

  // `B2731`. Any command as root on this machine: what the card says of it, and
  // where a person turns it on.
  host.host_root = true;
  const said = 'On “Basement host” you let a plan run any command as root, so what you see here is the only check.';
  plans = [{ ...plan, id: 'p2', card: { ...card, root: said, steps: [{ ...card.steps[0], command: 'sudo -n machinectl clone base wiki', where: 'as root' }, ...card.steps.slice(1)] } }];
  let asked = null;
  await page.route('**/api/infrastructure/n3/way-in/look', (r) => r.fulfill({ json: { keys: [{ key: 'ssh-ed25519 AAAA', fingerprint: 'SHA256:abc' }], elevate: [], any_root: false, root_reads: true } }));
  await page.route('**/api/infrastructure/n3/way-in', (r) => { asked = r.request().postDataJSON(); r.fulfill({ json: { ...whole(), done: 'Apollo is in.' } }); });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.reload();
  await ready(page, '#/network');
  await page.locator('.net-plan .infra-plan-note', { hasText: 'the only check' }).waitFor();
  await page.waitForTimeout(700);
  out.root = { said: await page.locator('.net-plan .infra-plan-note').first().textContent() === said, where: await page.locator('.net-plan .infra-plan-line', { hasText: 'as root' }).count() };
  await shot('plan-root');
  plans = [];
  await ready(page, '#/network');
  await page.waitForTimeout(500);
  const at = await page.locator('.infra-name', { hasText: 'Basement host' }).first().boundingBox();
  await page.mouse.click(at.x + at.width / 2, at.y + at.height / 2);
  await page.click('button:has-text("Set up again")');
  await page.click('.infra-way-in summary:has-text("What it may run as root")');
  const box = page.locator('.infra-way-in .hosts-check', { hasText: 'Any command' }).locator('input');
  // `B2902`. Offered ticked for a machine nobody set up, and in sight.
  const reads = page.locator('.infra-way-in > * .hosts-check, .infra-way-in > .hosts-check', { hasText: 'only root can' }).locator('input');
  out.root.reads = await reads.isVisible() && await reads.isChecked();
  out.root.off = !(await box.isChecked());
  await box.focus();
  await page.keyboard.press('Space');
  await shot('way-in-root');
  await page.click('.infra-way-in button:has-text("This is my machine")');
  for (let i = 0; i < 40 && !asked; i += 1) await page.waitForTimeout(50);
  out.root.asked = asked && asked.any_root === true && asked.root_reads === true && asked.elevate.length === 0;
});
"""


_ZONES = _HEAD + r"""
finish(async () => {
  const page = await start();
  const call = async (method, path, data) => (await page.request.fetch(BASE + path, { method, data })).json();
  const map = () => call('GET', '/api/infrastructure');
  const net = async (name) => (await map()).networks.find((n) => n.name === name);
  await call('POST', '/api/infrastructure/zones', { name: 'House', range: '10.61.0.0/24', kept: 'open' });
  for (const [name, address, kind] of [['Edge', '10.61.0.1', 'firewall'], ['Old server', '10.61.0.9', 'server'], ['Desk', '10.61.0.12', 'computer']]) {
    await call('POST', '/api/infrastructure', { name, address, kind });
  }
  await ready(page, '#/network');
  await page.waitForSelector('.infra-zone');
  const zone = (name) => page.locator(`.infra-zone[data-zone="n:${name}"]`);
  const box = (name) => page.locator('.infra-node', { has: page.locator(`xpath=./*[contains(@class, "infra-name")][text()="${name}"]`) }).locator('> .infra-card').boundingBox();
  out.quiet = await page.isHidden('.net-drift');          // an ordinary network asks for nothing

  // A box drawn round a thing, then a name: what the name suggests is ticked to see.
  await page.click('.net-item[data-kind=zone]');
  const old = await box('Old server');
  await drag(page, { x: old.x - 6, y: old.y - 6 }, { x: old.x + old.width + 6, y: old.y + old.height + 6 });
  await page.waitForSelector('.net-name-zone');
  await page.keyboard.type('Public DMZ');
  out.ticked = await page.locator('.net-name-zone fieldset').evaluateAll((all) => all.map((f) => [...f.querySelectorAll('label')].filter((l) => l.querySelector('input').checked).map((l) => l.textContent)));
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/zone-naming.png` });
  await page.keyboard.press('Enter');
  await page.waitForSelector('.infra-zone-not_yet');
  await page.waitForTimeout(400);
  const got = await net('Public DMZ');
  const thing = (await map()).entries.find((e) => e.name === 'Old server');
  out.drawn = { to: got.to, from: got.from, apart: got.apart, drawn: thing.drawn, still: thing.network.name };
  out.says = await page.locator('.infra-zone-not_yet .infra-zone-kept').textContent();
  out.drift = await page.locator('.net-drift summary').textContent();
  out.counts = /Start now \(\d+\)/.test(await page.locator('.net-drift button >> nth=0').textContent());
  await page.click('.net-drift button:has-text("Wait")');
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/zone-drawn.png` });

  // An empty one, dropped, and a line pulled from one zone to the other.
  const canvas = await page.locator('.net-canvas').boundingBox();
  await drag(page, mid(await page.locator('.net-item[data-kind=zone]').boundingBox()), { x: canvas.x + canvas.width - 320, y: canvas.y + 90 });
  await page.waitForSelector('.net-name-zone');
  await page.keyboard.type('Bench');
  await page.keyboard.press('Enter');
  await zone('Bench').waitFor();
  await page.click('.net-tools [data-net=fit]');
  await page.waitForTimeout(300);
  await drag(page, mid(await page.locator('[data-zone-handle="House"]').boundingBox()), mid(await zone('Bench').locator('> rect').boundingBox()));
  await page.waitForTimeout(500);
  out.line = [(await net('House')).to.includes('Bench'), await page.locator('.infra-zone-line').count()];

  // A thing dropped in it, and the toast's Undo is the way out of a slip.
  const desk = await box('Desk');
  const bench = await zone('Bench').locator('> rect').boundingBox();
  await drag(page, mid(desk), { x: bench.x + bench.width / 2, y: bench.y + bench.height - 14 });
  await page.waitForTimeout(500);
  out.dropped = (await map()).entries.find((e) => e.name === 'Desk').drawn;

  // Without the pointer: the zone's details take a line off, and say it is so.
  await zone('Bench').focus();
  await page.keyboard.press('Enter');
  await page.waitForSelector('.infra-zone-details');
  await page.click('[aria-label="Take off the line with House"]');
  await page.waitForTimeout(400);
  out.off = (await net('House')).to.includes('Bench');
  await page.click('.infra-zone-details button:has-text("Check it")');
  await page.waitForSelector('.infra-zone-details button:has-text("Check it"):enabled');
  out.found = await page.locator('.infra-zone-found p >> nth=0').textContent();
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/zone-details.png` });
});
"""


_LINE = _HEAD + r"""
finish(async () => {
  const page = await start();
  const sw = { id: 'n1', name: 'Quarry core', address: '10.61.0.2', at: '10.61.0.2', port: null, kind: 'switch', shown_kind: 'switch', inside: null, inside_names: [],
    links: [], x: 240, y: 80, login: null, network: { name: 'House', trust: 'yours' }, notes: '', url: null, seen: null };
  const desk = { ...sw, id: 'n2', name: 'Desk', address: '10.61.0.9', at: '10.61.0.9', kind: 'computer', shown_kind: 'computer', x: 520 };
  const whole = () => ({ entries: [sw, desk], plans: [], suggestions: [], changes: [], logins: [], vault_locked: false, networks: [], learn: true,
    consoles: { why: '', ports: [], bauds: [9600], old_gear: '', marked: false } });
  const asked = [];
  await page.route('**/api/infrastructure', (r) => r.fulfill({ json: whole() }));
  await page.route('**/api/infrastructure/plans', (r) => r.fulfill({ json: { plans: [] } }));
  await page.route('**/api/infrastructure/n1/line**', (r) => {
    const act = new URL(r.request().url()).pathname.split('/line')[1];
    asked.push([r.request().method(), act, r.request().postDataJSON()]);
    if (act === '/keys') return r.fulfill({ json: { keys: [{ key: 'ssh-ed25519 AAAA', fingerprint: '256 SHA256:abc no comment (ED25519)' }] } });
    if (act === '/copies') return r.fulfill({ json: r.request().postDataJSON().id ? { text: 'hostname core', name: 'Quarry core 2026-12-26 0200.txt' }
      : { copies: [{ id: 'k2', at: new Date().toISOString(), why: 'the nightly one', lines: 90 }, { id: 'k1', at: new Date(Date.now() - 864e5).toISOString(), why: 'the nightly one', lines: 90 }] } });
    sw.cli = { port: 22, host_key: 'ssh-ed25519 AAAA', apollo: 'change', classical: false, facts: { model: 'C9300', version: '17.12' }, maker: 'Cisco', timer: 3, changes: true,
      tested_at: act === '/try' ? new Date().toISOString() : null };
    return r.fulfill({ json: { ...whole(), done: 'Quarry core answered.' } });
  });
  await ready(page, '#/network');
  const open = async (name) => {
    const at = await page.locator('.infra-name', { hasText: name }).first().boundingBox();
    await page.mouse.click(at.x + at.width / 2, at.y + at.height / 2);
  };
  await page.waitForSelector('.infra-node');
  await page.waitForTimeout(500);
  await open('Desk');
  await page.waitForTimeout(300);
  out.desk = await page.locator('text=For one with no web API').count();   // a computer has no command line row
  await open('Quarry core');
  const row = page.locator('.infra-console', { hasText: 'For one with no web API' });
  await row.waitFor();
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/line-row.png` });
  await row.locator('button:has-text("Set it up")').click();
  const form = page.locator('form.infra-way-in');
  out.asks = await form.locator('label:visible').count();
  out.older = await form.locator('label:has-text("older key exchange")').isVisible();
  await form.locator('button:has-text("Next")').click();
  await form.locator('text=SHA256:abc').waitFor();
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/line-key.png` });
  await form.locator('button:has-text("Save and try it")').click();
  await page.locator('.infra-console', { hasText: 'Cisco, C9300, 17.12' }).waitFor();
  out.says = await page.locator('.infra-console .infra-grow').first().textContent();
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/line-tried.png` });
  await page.locator('.infra-console button:has-text("Copies of its configuration")').click();
  await page.locator('.infra-copies li').first().waitFor();
  out.copies = await page.locator('.infra-copies li').count();
  const down = page.waitForEvent('download');
  await page.locator('.infra-copies button:has-text("Save as a file")').first().click();
  out.file = (await down).suggestedFilename();
  out.onPage = (await page.content()).includes('hostname core');
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/line-copies.png` });
  out.sent = asked.slice(0, 3).map(([how, act]) => how + act);
  out.kept = asked[1][2];
});
"""


_ASK = _HEAD + r"""
finish(async () => {
  const page = await start();
  const ASK = __ASK__;
  const card = { kind: 'infra_plan', title: 'Bring the quarry machine up to date', approve_label: 'Allow and go', logins: [], adds: [], asks: [ASK],
    steps: [{ on: 'Quarry machine', id: 'n3', why: 'Its updates', command: ASK.commands[0][0], undo: '', where: 'as root', note: '', tag: 'reversible' }],
    checks: ['Quarry machine is up'], back: "If a step or a check fails, the steps before it are put back. Step 1 can't be: no way was given." };
  const chat = [
    { role: 'user', content: 'Update the quarry machine and tell me if it worked' },
    { role: 'assistant', content: 'Here is the plan. It needs root on that machine, so it asks for that too.', metadata: { tool_events: [{ ask_user: { kind: 'tool_approval', approval_id: 'p1',
      question: card.title, options: [{ label: 'Allow and go', value: 'approve_once' }, { label: 'Not now', value: 'deny' }], summary: card } }] } }];
  const entry = { id: 'n3', name: 'Quarry machine', address: '172.16.9.4', at: '172.16.9.4', port: null, kind: 'server', shown_kind: 'server', inside: null, inside_names: [],
    links: [], x: 240, y: 200, login: { id: 'v1', label: 'Quarry login', how: 'linked', here: true }, network: null, notes: '', url: null, host: 'quarry', host_changes: true,
    seen: { state: 'up', said: 'It answers.', at: new Date().toISOString() } };
  let plans = [{ id: 'p1', title: card.title, state: 'waiting', session_id: 's1', card, results: [], said: '', can_put_back: false, at: new Date().toISOString() }];
  const whole = () => ({ entries: [entry], plans, suggestions: [], changes: [], logins: [{ id: 'v1', label: 'Quarry login' }], vault_locked: false, networks: [], learn: true });
  await page.route('**/api/infrastructure', (r) => r.fulfill({ json: whole() }));
  await page.route('**/api/infrastructure/plans', (r) => r.fulfill({ json: { plans } }));
  await page.route('**/api/vault/mine', (r) => r.fulfill({ json: { items: [{ id: 'v1', label: 'Quarry login', kind: 'login' }, { id: 'v2', label: 'Spare key', kind: 'key' }, { id: 'v3', label: 'A note', kind: 'note' }] } }));
  await page.route('**/api/assistant/session', (r) => r.fulfill({ json: { session_id: 's1' } }));
  await page.route('**/api/history/s1**', (r) => r.fulfill({ json: { history: chat } }));
  const given = [];
  await page.route('**/api/access/**', (r) => {
    given.push([decodeURIComponent(r.request().url().split('/api/access/')[1]), r.request().postDataJSON()]);
    const no = given.length === 1;
    r.fulfill({ status: no ? 400 : 200, json: no ? { detail: '“Quarry machine” did not take that login for “ops”.' } : { ok: true } });
  });
  const answers = [];
  await page.route('**/api/chat_stream', (r) => { answers.push((r.request().postData() || '').match(/name="tool_approval_decision"\s+(\w+)/)?.[1]);
    plans = plans.map((p) => ({ ...p, state: 'running' }));      // what the server says once it is answered
    r.fulfill({ contentType: 'text/event-stream', body: 'data: {"delta": "It is up to date."}\n\ndata: [DONE]\n\n' }); });
  const shot = async (name, of = null) => { if (SHOTS) await (of || page).screenshot({ path: `${SHOTS}/${name}.png` }); };

  // On the Network page: asked on the plan itself, and a no from the machine keeps the plan.
  await page.emulateMedia({ colorScheme: 'dark' });
  await ready(page, '#/network');
  await page.waitForSelector('.net-plan .access-ask');
  const form = page.locator('.net-plan .access-ask');
  out.says = await form.innerText();
  out.logins = await form.locator('select option').allTextContents();
  out.picked = await form.locator('select').inputValue();
  out.always = await form.locator('input[type=checkbox]').isChecked();
  await page.waitForTimeout(500);
  await shot('ask-network-dark');
  await form.locator('select').selectOption('');
  await form.locator('input[type=password]').fill('Not-the-right-one-1');
  await form.locator('input[type=text]').fill('ops');
  await page.click('.net-plan-go');
  await page.waitForSelector('.net-plan .access-ask-no');
  out.no = await form.locator('.access-ask-say').textContent();
  out.kept = [await form.locator('input[type=password]').inputValue(), answers.length, await page.isEnabled('.net-plan-go')];
  await form.locator('input[type=password]').fill('The-right-one-22');
  await page.click('.net-plan-go');
  await page.waitForFunction(() => !document.querySelector('.net-plan .access-ask'));
  await page.waitForTimeout(300);
  out.given = given.map(([id, body]) => [id, body]);
  out.answers = [...answers];

  // Putting it back asks for the root it gave up.
  plans = [{ ...plans[0], state: 'done', can_put_back: true, said: 'Every step ran.', results: [{ step: 1, ok: true, state: 'done', said: 'done', undo: 'x' }] }];
  let backs = 0;
  await page.route('**/api/infrastructure/plans/*/back', (r) => { backs += 1;
    if (backs === 1) return r.fulfill({ status: 409, json: { detail: 'This needs more access than Apollo has now. Say yes to it here, and it goes on.', key: 'back:p1', asks: [{ ...ASK, always: '' }] } });
    plans = [{ ...plans[0], state: 'put_back', can_put_back: false }];
    return r.fulfill({ json: { ...whole(), done: 'What was done was put back.' } }); });
  await page.waitForSelector('.net-plan button:has-text("Put it back")');      // it was watched to its end
  await page.click('.net-plan button:has-text("Put it back")');
  await page.waitForSelector('.net-plan .access-ask');
  await shot('ask-put-back');
  await page.click('.net-plan button:has-text("Allow and put it back")');
  await page.waitForSelector('.net-plan-put_back');
  out.back = [backs, given[given.length - 1][0], given[given.length - 1][1]];

  // In a chat, on the card that has the plan; and on a phone.
  const width = [];
  for (const [name, size, scheme] of [['ask-chat-light', { width: 1280, height: 900 }, 'light'], ['ask-chat-phone', { width: 390, height: 844 }, 'dark']]) {
    await page.setViewportSize(size);
    await page.emulateMedia({ colorScheme: scheme });
    await page.evaluate(async (payload) => {
      const url = performance.getEntriesByType('resource').map((e) => e.name).find((n) => n.includes('/chatRenderer.js'));     // the page's own copy
      const { renderAskUserCard } = await import(url || '/static/js/chatRenderer.js');
      document.getElementById('ask-shot')?.remove();
      const root = Object.assign(document.createElement('div'), { id: 'ask-shot' });
      root.style.cssText = 'position:fixed;inset:12px;z-index:99999;overflow:auto;background:var(--bg);padding:12px';
      document.body.append(root);
      window.__said = [];
      renderAskUserCard(payload, { root, onSubmit: (d) => { window.__said.push(d.decision); return true; } });
    }, chat[1].metadata.tool_events[0].ask_user);
    await page.waitForSelector('#ask-shot .access-ask select option:nth-child(3)', { state: 'attached' });
    await page.waitForTimeout(900);      // it fades in
    width.push(await page.evaluate(() => { const b = document.querySelector('#ask-shot .access-ask'); return b.scrollWidth <= b.clientWidth + 1; }));
    await shot(name);
  }
  out.once = await page.locator('#ask-shot .ask-user-scope-note').textContent();
  out.fits = width;
  await page.click('#ask-shot button[data-decision="approve_once"]');
  await page.waitForFunction(() => window.__said.length);
  out.chat = [await page.evaluate(() => window.__said), given[given.length - 1][0], given[given.length - 1][1]];
});
"""


def test_a_plan_asks_for_the_access_it_lacks_where_it_is_answered(world, tmp_path):  # noqa: F811
    """`B3040`. The ask is the server's own, made as a card makes it."""
    from src.access_asks import _root
    line = "sudo apt-get update && sudo DEBIAN_FRONTEND=noninteractive apt-get -y full-upgrade"
    ask = _root({"name": "quarry", "id": "h" * 32}, "Quarry machine", {"login": {"id": "v1", "label": "Quarry login"}}, [{"do": line}], (), 60)
    out = _drive(world, tmp_path, _ASK.replace("__ASK__", json.dumps(ask)))
    for words in (ask["wants"], ask["allows"], ask["always"], "Apollo never sees the login"):
        assert words in out["says"], words
    assert out["logins"] == ["Quarry login", "Type one, used once and not kept", "Spare key"] and out["picked"] == "v1"
    assert out["always"] is False, "for good is never ticked for them"
    assert "did not take that login" in out["no"] and out["kept"] == ["", 0, True], "the plan waits, the password is gone"
    typed = {"username": "ops", "secret": "The-right-one-22"}
    assert out["given"][1] == ["p1", {"machines": {"Quarry machine": typed}}] and out["answers"] == ["approve_task"]
    linked = {"machines": {"Quarry machine": {"item": "v1"}}}
    assert out["back"] == [2, "back:p1", linked] and out["fits"] == [True, True]
    assert out["chat"] == [["approve_once"], "p1", linked]
    assert out["once"] == "Runs this plan, once. The next one asks again."


def test_a_switch_is_given_its_command_line_in_three_presses(world, tmp_path):  # noqa: F811
    """`B2912`. A port, what Apollo may do and the nightly copy have an answer already, and there is a key to
    compare; nothing else is asked."""
    out = _drive(world, tmp_path, _LINE)
    assert out["desk"] == 0 and out["asks"] == 3 and out["older"] is False
    assert out["sent"] == ["POST/keys", "PUT", "POST/try"]
    assert out["kept"] == {"port": 22, "apollo": "change", "host_key": "ssh-ed25519 AAAA", "classical": False, "copies": True}
    assert out["copies"] == 2 and out["file"].startswith("Quarry core") and out["onPage"] is False
    assert "A change puts itself back after 3 minutes" in out["says"]


def _drive(world, tmp_path, body):  # noqa: F811
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
    settings = re.search(r"settings\.js\?v=\w+", (ROOT / "static/js/chatStream.js").read_text(encoding="utf-8")).group(0)
    script = tmp_path / "network.cjs"
    script.write_text(body, encoding="utf-8")
    env = dict(os.environ, NODE_PATH=os.pathsep.join(p for p in (str(ROOT / "node_modules"), os.environ.get("NODE_PATH", "")) if p),
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    r = subprocess.run([BROWSER_NODE, str(script), world["url"], settings, SHOTS], capture_output=True, text=True, timeout=240, env=env)
    assert r.returncode == 0, r.stderr[-3000:]
    out = json.loads(r.stdout)
    print(json.dumps(out, indent=1))
    assert out["errors"] == []
    return out


def test_a_plan_is_drawn_before_it_runs_watched_and_put_back(world, tmp_path):  # noqa: F811
    out = _drive(world, tmp_path, _PLAN)
    # Two marks: the host has steps 1 and 2, the gateway 3. Nothing is asked twice.
    assert out["waiting"] == {"ghosts": 1, "marks": ["3", "1 2"], "steps": 3, "inChat": 0, "undo": 3}
    assert out["sent"] == [True, True], "the yes goes to the sealed card"
    assert out["running"] == {"words": ["done", "running"], "touched": 1, "ghosts": 1}
    assert out["done"] == {"ghosts": 0, "wiki": 1} and out["back"] == 0
    assert out["closed"] and out["shown"] and out["phone"], out
    assert out["root"] == {"said": True, "where": 2, "off": True, "reads": True, "asked": True}, "marked where it is read, off until ticked"


def test_a_network_is_built_by_dragging_naming_and_linking(world, tmp_path):  # noqa: F811
    out = _drive(world, tmp_path, _BUILD)
    assert out["opened"] == {"hash": "#/network", "chat": False, "hello": True}
    assert out["focused"] == "Name", "a drop is ready to be named"
    assert out["rack"] == {"at": "192.168.50.10", "port": 9443, "kind": "server", "placed": True}
    assert out["service"] == ["Rack one"], "dropped on a thing, it runs inside it, and an empty name is the kind"
    assert out["core"] == {"kind": "switch", "links": ["Rack one"]}
    assert "range" in out["why"] and out["noPrinter"] is True
    assert out["vault"] and out["login"]["label"] == "Rack login" and out["login"]["here"] is True
    assert out["keys"] == 1 and out["leaked"] is False, "a login's name is on the page and nothing in it"
    # The link is gone; the vault still has it down for this address, and says so.
    assert out["undone"]["how"] == "address" and out["deleted"] is True and out["restored"] == ["Rack one"]
    assert out["both"] == 1 and out["settingsShut"] is True
    assert out["back"] == [True, False]


def test_three_hundred_things_stay_light_to_drag_pan_zoom_and_hover(world, tmp_path):  # noqa: F811
    out = _drive(world, tmp_path, _BIG)
    # What a frame may write: the boxes that move (one and what is in it), the
    # lines on them, and nothing built anew. A drag of 150 moves used to build
    # every line on the box and every label on the map again for each move.
    assert out["drag"]["added"] <= 12, "a drag builds nothing; it lifts what it carries to the front once"
    assert out["drag"]["writes"] <= 14 * out["drag"]["frames"] + 40
    assert out["pan"]["writes"] <= 2 * out["pan"]["frames"] + 10 and out["zoom"]["writes"] <= 2 * out["zoom"]["frames"] + 10
    assert out["pan"]["added"] == out["zoom"]["added"] == out["hover"]["added"] == 0
    # And how it feels, on a runner with no graphics card: no handler blocks the
    # page for as long as a person notices.
    for what in ("hover", "drag", "pan", "zoom"):
        assert max(out[what]["long"], default=0) < 120, (what, out[what])


def test_a_zone_is_drawn_round_things_and_never_looks_done_before_it_is(world, tmp_path):  # noqa: F811
    """`B2787`, `B2788`. The owner, 2026-12-25: *"I draw a box around it and label it
    "DMZ" - but it wasnt assigned as a DMZ device."*"""
    out = _drive(world, tmp_path, _ZONES)
    assert out["quiet"] is True
    assert out["ticked"] == [["House", "The internet"], ["The internet"]], "what a name suggests is shown before it is used"
    assert out["drawn"] == {"to": ["internet"], "from": ["internet"], "apart": True, "drawn": "Public DMZ", "still": "House"}
    assert out["says"] == "not in place yet" and out["drift"] == "Drawn, and not in place yet: 3" and out["counts"]
    assert out["line"][0] is True and out["line"][1] >= 1 and out["dropped"] == "Bench" and out["off"] is False
    assert out["found"] == "Nothing could be told from here."
    assert out["errors"] == []
