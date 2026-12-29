# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3001` in a real browser: what is drawn is taken off, stays off, and comes
back with Undo.

The owner, 2026-12-26: *"make sure controls are easy, super user friendly, close
when the user wants to close them, lines delete when they should be deleted
etc..."*.

On the drawing of the Network page, with a mouse and with the keyboard:

  * a line, a thing with what is in it, a zone and a line between two zones are
    each taken off by the × on them and by Delete, and are still gone after a
    reload;
  * a thing takes its lines with it, and Undo brings both back, name and all;
  * Undo is always the last thing done, a move among them;
  * **nothing of it reaches a machine**: a line between zones taken off is a
    drawing that is not in place yet, and waits for the person's Go;
  * Escape lets go of what is chosen, then closes the page; leaving keeps a
    thing half named, asks about a form half filled, and keeps a message to
    Apollo that was not sent.
"""

import pytest

from test_the_forge_hubs_switch_in_a_browser import world  # noqa: E402,F401  (fixture)
from test_the_network_page_in_a_browser import _HEAD, _drive, pytestmark  # noqa: E402,F401

_SETUP = _HEAD + r"""
let page; const sent = [];
const call = async (method, path, data) => (await page.request.fetch(BASE + path, { method, data })).json();
const map = () => call('GET', '/api/infrastructure');
const thing = async (name) => (await map()).entries.find((e) => e.name === name);
const net = async (name) => (await map()).networks.find((n) => n.name === name);
const lines = async (name) => ((await thing(name)) || { links: [] }).links.map((l) => [l.name, l.label]).sort();
const card = (name) => page.locator('.infra-node', { has: page.locator(`xpath=./*[contains(@class, "infra-name")][text()="${name}"]`) }).locator('> .infra-card');
const pressCard = async (name) => { const b = await card(name).boundingBox(); await page.mouse.click(b.x + 60, b.y + 14); await page.waitForTimeout(120); };
/** Where a person would press a line: the words on it, or its middle. */
const middle = (sel) => page.evaluate((sel) => {
  const words = document.querySelector(sel.replace('.infra-join', '.infra-labels > g'));
  if (words && !words.matches('.infra-join, .infra-zone-line')) { const r = words.getBoundingClientRect(); return { x: r.x + r.width / 2, y: r.y + r.height / 2 }; }
  const g = document.querySelector(sel); const p = g.querySelector('.infra-line');
  const at = p.getPointAtLength(p.getTotalLength() / 2).matrixTransform(p.getScreenCTM());
  return { x: at.x, y: at.y };
}, sel);
const pressLine = async (sel) => { const m = await middle(sel); await page.mouse.click(m.x, m.y); await page.waitForTimeout(150); };
// Until the page has heard back about everything it asked: a slow runner is no fault.
let _open = 0; let _at = 0;
const calm = async (ms = 400) => {
  _at = Date.now();
  for (let i = 0; i < 100; i += 1) { await page.waitForTimeout(50); if (!_open && Date.now() - _at > ms) return; }
};
const cross = async () => { const b = await page.locator('.infra-x circle >> nth=1').boundingBox(); await page.mouse.click(b.x + b.width / 2, b.y + b.height / 2); await calm(); };
const undo = async () => { await page.click('.net-tools [data-part="undo"]'); await calm(); };
const reload = async () => { await page.reload(); await page.waitForFunction(() => window.__pantheonAppStarted === true); await page.waitForSelector('.infra-node'); await page.waitForTimeout(400); };
const begin = async (tag, size) => {
  page = await start(size);
  const ours = (r) => r.url().includes('/api/infrastructure');
  page.on('request', (r) => { if (ours(r)) { _open += 1; _at = Date.now(); } });
  for (const what of ['requestfinished', 'requestfailed']) page.on(what, (r) => { if (ours(r)) { _open -= 1; _at = Date.now(); } });
  const add = async (name, more) => (await call('POST', '/api/infrastructure', { name: `${tag} ${name}`, ...more })).entry;
  const rack = await add('rack', { kind: 'server', address: '10.71.0.10', at: [40, 60] });
  const nas = await add('store', { kind: 'storage', address: '10.71.0.20', at: [40, 260] });
  const vm = await add('vm', { kind: 'vm', inside: rack });
  await call('PUT', `/api/infrastructure/${rack}/links/${nas}`, { label: '10G' });
  await call('PUT', `/api/infrastructure/${vm}/links/${nas}`, {});
  page.on('request', (r) => { const u = new URL(r.url()); if (r.method() !== 'GET') sent.push(`${r.method()} ${u.pathname}`); });
  return { rack, nas, vm, line: (a, b) => `.infra-join[data-line="${[a, b].sort().join(' ')}"]` };
};
"""

_THINGS = _SETUP + r"""
finish(async () => {
  const id = await begin('Slate');
  const wire = id.line(id.rack, id.nas);
  await ready(page, '#/network');
  await page.waitForSelector('.infra-node'); await page.waitForTimeout(500);
  out.before = await lines('Slate store');

  // A line, by the × on it. Still gone after a reload; Undo brings its words back.
  await pressLine(wire);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/line-chosen.png` });
  out.word = await page.locator('.infra-x').getAttribute('aria-label');
  await cross();
  out.lineGone = [await page.locator(wire).count(), await lines('Slate store')];
  await reload();
  out.lineStillGone = await page.locator(wire).count();
  await undo();
  out.lineBack = [await page.locator(wire).count(), await lines('Slate store')];

  // The same with the keyboard, and Ctrl+Z.
  await pressLine(wire);
  await page.keyboard.press('Delete'); await calm();
  out.keyGone = await page.locator(wire).count();
  await page.keyboard.press('Control+z'); await calm();
  out.keyBack = await lines('Slate store');

  // A thing takes its lines with it.
  await pressCard('Slate store');
  await page.keyboard.press('Delete'); await calm();
  out.thingGone = [!!(await thing('Slate store')), await page.locator('.infra-join').count(), await lines('Slate rack')];
  await reload();
  out.thingStillGone = await card('Slate store').count();
  await undo();
  out.thingBack = [await lines('Slate store'), await page.locator('.infra-join').count()];

  // One with something inside asks, by name and number, and comes back whole.
  await pressCard('Slate rack');
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/thing-chosen.png` });
  await cross();
  out.asks = await page.locator('#styled-confirm-overlay').innerText();
  await page.locator('#styled-confirm-overlay button:has-text("Remove")').click(); await calm();
  out.allGone = [!!(await thing('Slate rack')), !!(await thing('Slate vm'))];
  await undo();
  out.allBack = [(await thing('Slate vm')).inside_names, await lines('Slate store')];

  // Undo is the last thing done, and a move is one.
  const from = await card('Slate store').boundingBox();
  await drag(page, { x: from.x + 60, y: from.y + 14 }, { x: from.x + 260, y: from.y + 74 }); await calm();
  const to = await card('Slate store').boundingBox();
  out.moved = Math.round(to.x - from.x) > 100;
  await undo();
  const home = await card('Slate store').boundingBox();
  out.home = [Math.abs(home.x - from.x) < 3, Math.abs(home.y - from.y) < 3, await lines('Slate store')];

  // Escape lets go, then closes.
  await pressCard('Slate rack');
  await page.keyboard.press('Escape');
  out.letGo = [await page.locator('.infra-x').count(), await page.isVisible('.net-room')];
  await page.keyboard.press('Escape'); await page.waitForTimeout(600);
  out.closed = await page.isVisible('#chat-container') && !(await page.isVisible('#network-page'));
  out.sent = [...new Set(sent.map((s) => s.replace(/[0-9a-f]{8}-?[0-9a-f-]{8,}|[0-9a-f]{16,}/g, 'ID')))].filter((s) => s.includes('infrastructure')).sort();
});
"""

_ZONES = _SETUP + r"""
finish(async () => {
  await begin('Basalt');
  await call('POST', '/api/infrastructure/zones', { name: 'Yard', range: '10.72.0.0/24', kept: 'apart', at: [420, 60] });
  await call('POST', '/api/infrastructure/zones', { name: 'Shed', range: '10.73.0.0/24', kept: 'apart', at: [420, 340] });
  await call('PUT', '/api/infrastructure/zones/line', { from: 'Yard', to: 'Shed', on: true });
  await call('PUT', '/api/infrastructure/zones/line', { from: 'Shed', to: 'Yard', on: true });
  await call('PUT', '/api/infrastructure/zones/line', { from: 'internet', to: 'Yard', on: true });
  await call('POST', '/api/infrastructure/zones/so', {});
  await ready(page, '#/network');
  await page.waitForSelector('.infra-zone-line', { state: 'attached' }); await page.waitForTimeout(500);
  const across = '.infra-zone-line';
  const both = async () => [(await net('Yard')).to.includes('Shed'), (await net('Shed')).to.includes('Yard')];
  out.start = [await both(), await page.isVisible('.net-drift')];

  await pressLine(across);
  out.says = await page.locator('.net-under .infra-details').innerText();
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/zone-line-chosen.png` });
  await page.keyboard.press('Delete'); await calm();
  out.gone = [await both(), await page.locator(across).count()];
  // Only the drawing: it says that it is not in place, and nothing was run.
  out.waits = await page.locator('.net-drift').innerText();
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/zone-line-gone.png` });
  out.plans = (await map()).plans.length;
  out.sent = [...new Set(sent)].filter((s) => /infrastructure|chat|hosts|tools/.test(s)).sort();
  await undo();
  out.back = [await both(), await page.locator(across).count(), await page.isVisible('.net-drift')];
  await pressLine(across); await cross();
  out.crossed = await both();
  await undo();

  // A zone, with its range, how it is kept, its lines and where it stood.
  const was = await net('Yard');
  const z = await page.locator('.infra-zone[data-zone="n:Yard"] > rect').boundingBox();
  await page.mouse.click(z.x + 40, z.y + 12); await page.waitForTimeout(500);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/zone-chosen.png` });
  await cross();
  out.zoneGone = [!!(await net('Yard')), await page.locator('.infra-zone[data-zone="n:Yard"]').count()];
  await undo();
  const now = await net('Yard');
  const of = (n) => JSON.stringify([n.cidrs, n.apart, n.trust, [...n.to].sort(), n.from, n.at, n.apollo]);
  out.zoneBack = [of(now) === of(was), of(now), of(was)];
});
"""

_LEAVING = _SETUP + r"""
finish(async () => {
  const id = await begin('Flint');
  await ready(page, ''); await page.waitForTimeout(400);
  const open = async () => { await page.click('#rail-network'); await page.waitForSelector('.infra-node'); await page.waitForTimeout(500); };
  const gone = async () => { await page.waitForTimeout(700); return !(await page.isVisible('#network-page')); };
  const drop = async (name) => {
    const c = await page.locator('.net-canvas').boundingBox();
    await drag(page, mid(await page.locator('.net-item[data-kind="switch"]').boundingBox()), { x: c.x + c.width - 200, y: c.y + c.height - 120 });
    await page.waitForSelector('.net-name');
    await page.keyboard.type(name);
  };
  // A thing half named is kept, whichever way they leave.
  await open(); await drop('Flint one');
  await page.click('#rail-calendar');
  out.tile = [await gone(), !!(await thing('Flint one')), await page.isVisible('#calendar-modal .modal-content')];
  await page.keyboard.press('Escape'); await page.waitForTimeout(500);
  await open(); await drop('Flint two');
  await page.goBack();
  out.back = [await gone(), !!(await thing('Flint two'))];

  // A form half filled asks, and Keep editing keeps it.
  await open(); await pressCard('Flint rack');
  await page.click('.net-under button:has-text("Edit")');
  await page.locator('.net-under input').first().fill('Flint renamed');
  await page.click('.page-close'); await page.waitForTimeout(400);
  out.asked = await page.locator('#styled-confirm-overlay').innerText();
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/asks-first.png` });
  await page.locator('#styled-confirm-overlay button:has-text("Keep editing")').click(); await page.waitForTimeout(300);
  out.kept = [await page.isVisible('.net-room'), await page.locator('.net-under input').first().inputValue()];
  await page.goBack(); await page.waitForTimeout(500);
  out.backAsks = [await page.isVisible('#styled-confirm-overlay'), await page.isVisible('.net-room'), await page.evaluate(() => location.hash)];
  await page.locator('#styled-confirm-overlay button:has-text("Keep editing")').click(); await page.waitForTimeout(300);
  await page.click('#rail-calendar'); await page.waitForTimeout(400);
  await page.locator('#styled-confirm-overlay button:has-text("Discard")').click();
  out.discarded = [await gone(), await page.isVisible('#calendar-modal .modal-content'), !!(await thing('Flint rack'))];
  await page.keyboard.press('Escape'); await page.waitForTimeout(500);

  // Words to Apollo that were not sent are there again.
  await open(); await page.fill('.net-side .apo-chat-input', 'Check the store, then');
  await page.click('.page-close');
  out.quiet = [await gone(), await page.isVisible('#styled-confirm-overlay')];
  await open();
  out.half = await page.inputValue('.net-side .apo-chat-input');
});
"""


def test_things_and_lines_are_taken_off_and_put_back(world, tmp_path):  # noqa: F811
    out = _drive(world, tmp_path, _THINGS)
    whole = [["Slate rack", "10G"], ["Slate vm", ""]]
    assert out["before"] == whole
    assert out["word"] in ("Remove the line between Slate rack and Slate store", "Remove the line between Slate store and Slate rack")
    assert out["lineGone"] == [0, [["Slate vm", ""]]] and out["lineStillGone"] == 0
    assert out["lineBack"] == [1, whole]
    assert out["keyGone"] == 0 and out["keyBack"] == whole
    assert out["thingGone"] == [False, 0, []] and out["thingStillGone"] == 0
    assert out["thingBack"] == [whole, 2]
    assert "Slate rack" in out["asks"] and "the 1 inside it" in out["asks"]
    assert out["allGone"] == [False, False]
    assert out["allBack"] == [["Slate rack"], whole]
    assert out["moved"] is True and out["home"] == [True, True, whole]
    assert out["letGo"] == [0, True] and out["closed"] is True
    # The map, and nothing that reaches a machine.
    assert out["sent"] == ["DELETE /api/infrastructure/ID", "DELETE /api/infrastructure/ID/links/ID",
                           "POST /api/infrastructure/changes/ID/undo", "PUT /api/infrastructure/positions"]


def test_a_zone_and_a_line_between_two_wait_for_a_go_and_come_back(world, tmp_path):  # noqa: F811
    out = _drive(world, tmp_path, _ZONES)
    assert out["start"] == [[True, True], False]
    assert "Each may start connections to the other." in out["says"]
    assert out["gone"] == [[False, False], 0]
    assert "Drawn, and not in place yet" in out["waits"], "taken off the drawing, not off the network"
    assert out["plans"] == 0
    assert out["sent"] == ["PUT /api/infrastructure/zones/line"]
    assert out["back"] == [[True, True], 1, False]
    assert out["crossed"] == [False, False]
    assert out["zoneGone"] == [False, 0]
    assert out["zoneBack"][0] is True, out["zoneBack"]


def test_leaving_loses_nothing_without_saying_so(world, tmp_path):  # noqa: F811
    out = _drive(world, tmp_path, _LEAVING)
    assert out["tile"] == [True, True, True]
    assert out["back"] == [True, True]
    assert "“Network” has changes that are not saved." in out["asked"]
    assert out["kept"] == [True, "Flint renamed"]
    assert out["backAsks"] == [True, True, "#/network"]
    assert out["discarded"] == [True, True, True]
    assert out["quiet"] == [True, False]
    assert out["half"] == "Check the store, then"
