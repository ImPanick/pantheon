# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2723` — a person's infrastructure drawn as a network map, and changed by
drawing on it.

The owner, 2026-12-24: *"Can we also provide a way to create a network infra
map as well? Like a topographic map/layout of the network?"*

The layout is a pure module, called here under node with setups unlike each
other. The drawing is driven in headless Chromium against the real app, booted
out of process (the harness of `test_the_forge_hubs_switch_in_a_browser.py`):
a thing is moved, put inside another, connected and added with the pointer, and
what the server then holds is read back. The browser half is skipped, with the
reason, where node, `playwright` or its Chromium is missing.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_the_command_palette_in_a_browser import NODE as BROWSER_NODE, _SKIP  # noqa: E402
from test_the_forge_hubs_switch_in_a_browser import world  # noqa: E402,F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
#: The CI job that installs the browser sets the first: there, a missing browser
#: is a broken job, not a reason to skip. The second is a folder to leave a
#: picture of each view in, for whoever reviews a change to the page.
if BROWSER_NODE is None and os.environ.get("PANTHEON_REQUIRE_BROWSER") == "1":
    raise RuntimeError(f"PANTHEON_REQUIRE_BROWSER is set and {_SKIP}")
SHOTS = os.environ.get("PANTHEON_SHOTS", "")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


def _layout(body: str):
    """Run `body` with the layout module as `L`; what it returns, as JSON."""
    script = (f"import * as L from {json.dumps((ROOT / 'static/js/infraLayout.js').as_uri())};\n"
              "const e = (id, o = {}) => ({ id, name: id, inside: null, at: '', network: null, links: [], "
              "shown_kind: 'device', x: null, y: null, ...o });\n"
              f"const out = (() => {{ {body} }})();\nprocess.stdout.write(JSON.stringify(out));")
    r = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _hit(a, b):
    return a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]


@needs_node
@pytest.mark.parametrize("count,nets", [(1, 1), (7, 2), (40, 6), (300, 11)])
def test_nothing_covers_anything_else_however_much_there_is(count, nets):
    m = _layout(f"""
        const kinds = ['internet', 'router', 'switch', 'server', 'storage', 'service'];
        const all = Array.from({{ length: {count} }}, (_, i) => e('n' + i, {{
          at: i % 9 ? `10.${{i % {nets}}}.0.${{i % 250}}` : '', shown_kind: kinds[i % kinds.length],
          inside: i % 5 === 4 ? 'n' + (i - 1) : null, links: i ? [{{ to: 'n' + (i >> 1), label: '' }}] : [] }}));
        return L.layoutMap(all);""")
    assert len(m["nodes"]) == count
    roots = [n for n in m["nodes"] if not n["depth"]]
    for i, a in enumerate(roots):
        assert not any(_hit(a, b) for b in roots[i + 1:]), a["id"]
    for i, a in enumerate(m["zones"]):
        assert not any(_hit(a, b) for b in m["zones"][i + 1:]), a["name"]


@needs_node
def test_what_runs_inside_is_drawn_inside_at_any_depth():
    m = _layout("""
        const all = Array.from({ length: 12 }, (_, i) => e('d' + i, { inside: i ? 'd' + (i - 1) : null }));
        all.push(e('beside', { inside: 'd10' }));
        return L.layoutMap(all);""")
    by = {n["id"]: n for n in m["nodes"]}
    for n in m["nodes"]:
        if n["e"]["inside"]:
            p = by[n["e"]["inside"]]
            assert p["x"] < n["x"] and p["y"] < n["y"], n["id"]
            assert n["x"] + n["w"] < p["x"] + p["w"] and n["y"] + n["h"] < p["y"] + p["h"], n["id"]
    assert not _hit(by["d11"], by["beside"])


@needs_node
def test_a_zone_is_a_declared_network_or_a_guess_and_says_which():
    zones = _layout("""
        return L.layoutMap([e('a', { at: '192.168.4.2' }), e('b', { at: '192.168.4.9' }), e('c', { at: 'fd00:12::5' }),
          e('d', { at: '203.0.113.9' }), e('f', { at: 'db.example.com' }),
          e('g', { at: '10.1.1.1', network: { name: 'Plant floor', trust: 'untrusted' } })]).zones;""")
    assert {(z["name"], z["declared"], z["trust"]) for z in zones} == {
        ("192.168.4.x", False, ""), ("fd00:12::", False, ""), ("Plant floor", True, "untrusted")}


@needs_node
def test_a_place_a_person_chose_is_kept_and_a_new_thing_covers_nothing():
    m = _layout("""
        return L.layoutMap([e('a', { x: 40, y: 60 }), e('b', { x: 900, y: -200 }), e('new')]);""")
    by = {n["id"]: n for n in m["nodes"]}
    assert (by["a"]["x"], by["a"]["y"], by["b"]["x"], by["b"]["y"]) == (40, 60, 900, -200)
    assert not _hit(by["new"], by["a"]) and not _hit(by["new"], by["b"])


@needs_node
def test_a_damaged_loop_is_drawn_and_a_line_is_drawn_once():
    m = _layout("""
        return L.layoutMap([e('a', { inside: 'b', links: [{ to: 'c', label: 'VPN' }] }), e('b', { inside: 'a' }),
          e('c', { links: [{ to: 'a', label: 'VPN' }, { to: 'gone', label: '' }] })]);""")
    assert sorted(n["id"] for n in m["nodes"]) == ["a", "b", "c"]
    assert m["links"] == [{"a": "a", "b": "c", "label": "VPN"}]


@needs_node
def test_a_drawn_zone_stands_with_nothing_in_it_and_says_what_it_is_kept_from():
    """`B2787`, `B2788`. A thing drawn in a zone stands there, whatever its address
    says; a zone inside another machine's box is named and not lost; no zone covers
    a thing that is not in it."""
    m = _layout("""
        const net = (name, o = {}) => ({ name, trust: 'trusted', cidrs: [], to: [], from: [], at: null, yours: true, apart: true, ...o });
        const inn = (name) => ({ name, trust: 'trusted' });
        const map = L.layoutMap([e('a', { at: '10.1.0.5', network: inn('In') }), e('b', { at: '10.1.0.6', network: inn('In'), drawn: 'Out' }),
          e('host', { at: '10.1.0.7', network: inn('In') }), e('guest', { inside: 'host', at: '10.3.0.2', network: inn('Lab') })],
          { networks: [net('In', { apart: false, to: ['Out'] }), net('Out', { stand: 'not_yet', cidrs: ['10.2.0.0/24'] }),
            net('Lab', { at: [0, 0], to: ['Out'], trust: 'out-of-band' }), net('Empty', { at: [10, 10], to: ['Out', 'gone'] }), net('Theirs', { at: [0, 0], yours: false }),
            net('Unplaced')] });
        const out = map.zones.find((z) => z.name === 'Out');
        return { zones: map.zones, lines: map.zoneLines, nodes: map.nodes, words: map.zones.map((z) => L.keptWords(z)),
          at: (L.zoneAt(map.zones, { x: out.x + 5, y: out.y + 5 }) || {}).name, prefix: L.prefixAt(map, { x: out.x + 5, y: out.y + 5 }),
          boxed: L.boxed(map.nodes, { x: -9e3, y: -9e3 }, { x: 9e3, y: 9e3 }), none: L.boxed(map.nodes, { x: -9e3, y: 0 }, { x: -8e3, y: 5 }) };""")
    by = {z["name"]: z for z in m["zones"]}
    assert set(by) == {"In", "Out", "Lab", "Empty"} and by["Out"]["roots"] == ["b"] and sorted(by["In"]["roots"]) == ["a", "host"]
    assert by["Lab"]["within"] == ["guest"] and by["Lab"]["empty"]
    assert dict(zip(by, m["words"])) == {"In": "", "Out": "not in place yet", "Lab": "out-of-band", "Empty": "kept apart"}
    assert {(x["a"], x["b"], x["both"]) for x in m["lines"]} == {("In", "Out", False), ("Lab", "Out", False), ("Empty", "Out", False)}
    assert m["at"] == "Out" and m["prefix"] == "10.2.0." and sorted(m["boxed"]) == ["a", "b", "host"] and m["none"] == []
    for i, a in enumerate(m["zones"]):
        assert not any(_hit(a, b) for b in m["zones"][i + 1:]), a["name"]


@needs_node
def test_adding_in_a_zone_starts_the_address():
    got = _layout("""
        const m = L.layoutMap([e('a', { at: '172.16.9.8' }), e('b', { at: '172.16.9.9' }), e('c')]);
        const z = m.zones[0];
        return [L.prefixAt(m, { x: z.x + 5, y: z.y + 5 }), L.prefixAt(m, { x: -9999, y: 0 }),
          L.fitText('数据库服务器名称很长', 60, 12).endsWith('…'), L.fitText('short', 60, 12)];""")
    assert got == ["172.16.9.", "", True, "short"]


_SCRIPT = r"""
const { chromium } = require('playwright');
const [BASE, SETTINGS, SHOTS] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch({ args: ['--no-sandbox'] });
  const out = { errors: [] };
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 950 }, serviceWorkers: 'block' });
  await ctx.addInitScript(() => {
    try {
      localStorage.setItem('pantheon-ui-visibility', JSON.stringify({ 'first-run-tours': false }));
      localStorage.setItem('pantheon-infra-view', 'map');
    } catch (_) {}
  });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => out.errors.push(String((e && e.message) || e)));
  const who = { username: 'ada', password: 'ada-pass-1234' };
  await page.request.post(BASE + '/api/auth/setup', { data: who });
  await page.request.post(BASE + '/api/auth/login', { data: { ...who, remember: true } });
  const call = async (method, path, data) => (await page.request.fetch(BASE + path, { method, data })).json();
  const add = async (o) => (await call('POST', '/api/infrastructure', o)).entry;
  const hub = await add({ name: 'Hub', address: '192.168.4.2', kind: 'switch' });
  const store = await add({ name: 'Store', address: '192.168.4.9', port: 5001 });
  const queue = await add({ name: 'Queue', port: 5672, inside: store });
  const map = async () => Object.fromEntries((await call('GET', '/api/infrastructure')).entries.map((e) => [e.name, e]));

  await page.goto(BASE + '/', { waitUntil: 'load' });
  await page.waitForFunction(() => window.__pantheonAppStarted === true, null, { timeout: 90000 });
  // The inbox row's link opens the panel.
  await page.evaluate(async (s) => { (await import('/static/js/' + s)).open('account'); window.location.hash = '#/infrastructure'; }, SETTINGS);
  await page.waitForSelector('.infra-node');
  await page.click('#infra-wide');
  await page.waitForTimeout(300);
  const box = (id) => page.locator(`[data-id="${id}"] > .infra-card`).boundingBox();
  const drag = async (from, to) => {
    await page.mouse.move(from.x, from.y);
    await page.mouse.down();
    await page.mouse.move((from.x + to.x) / 2, (from.y + to.y) / 2, { steps: 4 });
    await page.mouse.move(to.x, to.y, { steps: 4 });
    await page.mouse.up();
    await page.waitForTimeout(500);
  };
  const mid = (b) => ({ x: b.x + 60, y: b.y + 24 });

  const before = await box(hub);
  await drag(mid(before), { x: before.x + 60, y: before.y - 40 });
  out.moved = { hub: (await map()).Hub.y, store: (await map()).Store.y };

  // From the dot on its edge to what it is connected to.
  await page.mouse.move(mid(await box(hub)).x, mid(await box(hub)).y);
  const h = await page.locator(`[data-handle="${hub}"]`).boundingBox();
  await drag({ x: h.x + h.width / 2, y: h.y + h.height / 2 }, mid(await box(store)));
  out.links = (await map()).Hub.links.map((l) => l.name);

  // Onto another thing: inside it. Undo puts it back.
  await drag(mid(await box(queue)), mid(await box(hub)));
  out.inside = (await map()).Queue.inside_names;
  await page.click('#toast button >> nth=0');
  await page.waitForTimeout(500);
  out.undone = (await map()).Queue.inside_names;

  // An empty spot in a zone.
  await page.click('#infra-fit');
  const z = await page.locator('.infra-zone rect').first().boundingBox();
  await page.mouse.dblclick(z.x + z.width - 8, z.y + z.height - 8);
  const address = page.locator('#infra-add-form input >> nth=1');
  out.prefix = await address.inputValue();
  await page.fill('#infra-add-form input >> nth=0', 'Camera');
  await address.fill('192.168.4.30');
  await page.click('#infra-add-form button[type=submit]');
  await page.waitForTimeout(500);
  out.camera = [(await map()).Camera.at, Number.isFinite((await map()).Camera.x)];

  const [file] = await Promise.all([page.waitForEvent('download'), page.click('#infra-picture')]);
  out.picture = file.suggestedFilename();
  await page.keyboard.press('Escape');
  await page.waitForTimeout(200);
  out.closed = [await page.locator('.infra-wide').count(), await page.isVisible('#infra-card')];

  // A password goes to the vault and leaves nothing on the page.
  await page.click('#infra-view-list');
  await page.click(`[data-infra-row="${store}"]`);
  await page.selectOption('.infra-login-pick', ':new');
  await page.fill('[name=infra-user]', 'root');
  await page.fill('[name=infra-secret]', 'Pw-store-correct-7');
  await page.click('.infra-new-login button[type=submit]');
  await page.waitForTimeout(500);
  out.login = (await map()).Store.login;
  out.leaked = (await page.content()).includes('Pw-store-correct-7');

  // The empty panel, then a fuller map, in both tones and on a phone.
  if (SHOTS) {
    const shot = async (name) => { await page.waitForTimeout(600); await page.screenshot({ path: `${SHOTS}/${name}.png` }); };
    const open = async (view) => {
      await page.evaluate((v) => localStorage.setItem('pantheon-infra-view', v), view);
      await page.reload();
      await page.waitForFunction(() => window.__pantheonAppStarted === true, null, { timeout: 90000 });
      await page.evaluate(async (s) => { (await import('/static/js/' + s)).open('my-networks'); }, SETTINGS);
      await page.waitForSelector('#infra-tools:not([hidden]), #infra-empty:not([hidden])');
    };
    await shot('details');
    for (const e of Object.values(await map())) if (!e.inside_names.length) await call('DELETE', `/api/infrastructure/${e.id}`);
    await open('list');
    await shot('empty');
    const ids = {};
    for (const [name, address, port, kind, inside] of [
      ['Fibre line', '', null, 'internet'], ['Core switch', '192.168.77.2', null, 'switch'], ['Upstairs wifi', '192.168.77.3', null, 'wifi'],
      ['Shelf storage', '192.168.77.40', 5001, 'storage'], ['Label printer', '192.168.77.41', null, 'printer'],
      ['Basement host', '172.16.9.4', 9443, 'hypervisor'], ['Apps machine', '172.16.9.8', null, 'vm', 'Basement host'],
      ['Wiki', '', 8081, 'service', 'Apps machine'], ['Orders database', '', 5432, 'database', 'Apps machine'],
      ['Rented cloud', '', null, 'cloud'], ['Shop front', 'shop.example.com', 443, 'vm', 'Rented cloud']]) {
      ids[name] = await add({ name, address, port, kind, inside: ids[inside] || null });
    }
    for (const [a, b, label] of [['Fibre line', 'Core switch', ''], ['Core switch', 'Upstairs wifi', ''], ['Core switch', 'Shelf storage', '10G'],
      ['Core switch', 'Basement host', '10G'], ['Fibre line', 'Rented cloud', 'VPN']]) {
      await call('PUT', `/api/infrastructure/${ids[a]}/links/${ids[b]}`, { label });
    }
    for (const tone of ['light', 'dark']) {
      await page.emulateMedia({ colorScheme: tone });
      await open('list');
      await shot(`list-${tone}`);
      await open('map');
      await page.click('#infra-wide');
      await page.click('#infra-fit');
      await shot(`map-${tone}`);
    }
    await page.setViewportSize({ width: 390, height: 844 });
    await open('map');
    await shot('phone-map');
    await open('list');
    await shot('phone-list');
  }
  process.stdout.write(JSON.stringify(out));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@pytest.mark.skipif(BROWSER_NODE is None, reason=_SKIP or "")
def test_the_map_is_changed_by_drawing_on_it(world, tmp_path):  # noqa: F811
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
    # The page's own copy of the module, not a second one.
    settings = re.search(r"settings\.js\?v=\w+", (ROOT / "static/js/chatStream.js").read_text(encoding="utf-8")).group(0)
    script = tmp_path / "map.cjs"
    script.write_text(_SCRIPT, encoding="utf-8")
    env = dict(os.environ, NODE_PATH=os.pathsep.join(p for p in (str(ROOT / "node_modules"), os.environ.get("NODE_PATH", "")) if p),
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    r = subprocess.run([BROWSER_NODE, str(script), world["url"], settings, SHOTS], capture_output=True, text=True, timeout=240, env=env)
    assert r.returncode == 0, r.stderr[-3000:]
    out = json.loads(r.stdout)
    assert out["errors"] == []
    assert all(isinstance(v, (int, float)) for v in out["moved"].values()), "the rest keep the places they had"
    assert out["links"] == ["Store"]
    assert (out["inside"], out["undone"]) == (["Hub"], ["Store"])
    assert out["prefix"] == "192.168.4." and out["camera"] == ["192.168.4.30", True]
    assert out["picture"] == "infrastructure.png" and out["closed"] == [0, True]
    assert out["login"]["label"] == "Store" and out["login"]["here"] is True and out["leaked"] is False
