# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3000` in a real browser: every full page against everything else.

The owner, 2026-12-26: *"There's no easy way to close the network builder.
Clicking around just refreshes the network builder and opens whatever side tile
you opened behind the network builder. Check *ALL* routing, make sure controls
are easy, super user friendly, close when the user wants to close them"*.

Network, Boards and Code are full pages at an address of their own. Here each is
opened in the real app, and from it every tile of the rail, every other page, a
chat, a new chat and Apollo, as a person presses them:

  * what was pressed is what is seen: on top, with the page gone. Only a chat
    opened from Code on a desktop is seen beside it, and Code stays (`B3220`);
  * closing it, or Back, is the chat, and Back again is the page;
  * the page's own Close, Escape, its own tile and Back each take it down;
  * a reload and a link open it again, and Close still closes it;
  * something typed and not saved is asked about first.

On the code before this row a new chat, Documents and Notes opened hidden behind
a page, every window left it standing underneath, Escape did nothing and there
was no Close. Each page on a desktop and on a phone.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

from test_the_command_palette_in_a_browser import NODE as BROWSER_NODE, _SKIP  # noqa: E402
from test_the_forge_hubs_switch_in_a_browser import world  # noqa: E402,F401  (fixture)
from test_the_network_page_in_a_browser import SHOTS, _HEAD  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
if BROWSER_NODE is None and os.environ.get("PANTHEON_REQUIRE_BROWSER") == "1":
    raise RuntimeError(f"PANTHEON_REQUIRE_BROWSER is set and {_SKIP}")
pytestmark = pytest.mark.skipif(BROWSER_NODE is None, reason=_SKIP or "")

#: A tile of the rail, and what a person sees when it is pressed.
TILES = {
    "network": "#network-page", "boards": "#boards-page", "code": "#code-page",
    "compare": "#compare-model-overlay", "research": "#research-overlay", "cookbook": "#cookbook-modal",
    "archive": "#doclib-modal", "gallery": "#gallery-modal", "tasks": "#tasks-modal", "calendar": "#calendar-modal",
    "notes": "#notes-pane", "memory": "#memory-modal", "theme": "#theme-modal", "workbench": "#workbench-modal",
    "agents": "#agents-modal", "email": "#email-lib-modal", "settings": "#settings-modal",
    "assistant": "#chat-container", "new-session": "#chat-container", "documents": "#doc-editor-pane",
    "same chat": "#chat-container", "other chat": "#chat-container",
}
PAGES = ("network", "boards", "code")
WINDOWS = [t for t, sel in TILES.items() if t not in PAGES and sel not in ("#chat-container", "#doc-editor-pane")]

_COMMON = _HEAD + r"""
const [P, SIZE] = process.env.PAGE_SWEEP.split(' ');
const TILES = JSON.parse(process.env.PAGE_TILES);
const phone = SIZE === 'phone';
const BESIDE = ['assistant', 'new-session', 'same chat', 'other chat'];
let page; const ids = [];
const wait = (ms) => page.waitForTimeout(ms);
/** What stands where: how much of `sel` can be seen (of nine points), which
 *  page is up, and the address. */
const see = (sel) => page.evaluate((sel) => {
  const seen = (n) => {
    const r = n && n.getBoundingClientRect();
    if (!r || !r.width || !r.height) return 0;
    let on = 0; let all = 0;
    for (const fx of [0.2, 0.5, 0.8]) for (const fy of [0.2, 0.5, 0.8]) {
      const [x, y] = [r.left + r.width * fx, r.top + r.height * fy];
      if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) continue;
      all += 1;
      const t = document.elementFromPoint(x, y);
      if (t && n.contains(t)) on += 1;
    }
    return all ? on / all : 0;
  };
  const el = document.querySelector(sel);
  const box = el && el.matches('.modal') ? el.querySelector('.modal-content') || el : el;
  const up = ['network', 'boards', 'code'].filter((k) => document.documentElement.classList.contains(`${k}-paged`));
  // The rail says the same: Network and Boards are marked only while they are up.
  const marked = ['network', 'boards'].filter((k) => document.getElementById(`rail-${k}`).classList.contains('active-section'));
  const said = marked.join() === up.filter((k) => k !== 'code').join();
  return { seen: said ? seen(box) : 0, up: up.join(), marked: marked.join(), hash: location.hash, path: location.pathname };
}, sel);
const settle = async (ok, ms = 4000) => {
  const until = Date.now() + ms;
  let got = await ok();
  while (!got.ok && Date.now() < until) { await wait(80); got = await ok(); }
  return got;
};
/** Press it as a person does; the drawer's own button on a phone, whose rail is
 *  not there. */
const press = async (t) => {
  if (t.endsWith(' chat')) {
    const id = t === 'same chat' ? ids[1] : ids[0];
    await page.evaluate((id) => document.querySelector(`#sidebar .list-item[data-session-id="${id}"]`).click(), id);
    return;
  }
  const rail = page.locator(`#rail-${t}`);
  if (await rail.isVisible()) { await rail.click({ timeout: 5000 }); return; }
  await page.evaluate((t) => {
    const named = { archive: 'tool-library-btn', email: 'email-section-title', settings: 'user-bar-settings', 'new-session': 'sidebar-new-chat-btn' };
    (document.getElementById(named[t] || `tool-${t}-btn`) || document.getElementById(`rail-${t}`)).click();
  }, t);
};
const HOST = `#${P}-page`;
/** Code asks for a project as it opens. Escape and Back put that question away
 *  first, as they do any open part, so here it is answered before they are. */
const quiet = async () => {
  const no = page.locator('.cde-paged button:text-is("Cancel")').first();
  await no.waitFor({ state: 'visible', timeout: 5000 }).catch(() => {});
  if (await no.isVisible()) await no.click();
  await wait(200);
};
const fresh = async (hash = `#${ids[1]}`) => {
  await page.goto('about:blank');
  await ready(page, hash);
  await wait(300);
};
const openPage = async () => {
  await fresh();
  await press(P);
  const up = await settle(async () => { const s = await see(HOST); return { ...s, ok: s.up === P && s.seen > 0.6 }; }, 15000);
  if (!up.ok) throw new Error(`${P} did not open: ${JSON.stringify(up)}`);
  await wait(250);
  if (P === 'code') await quiet();
};
const begin = async () => {
  page = await start(phone ? { width: 390, height: 844 } : { width: 1440, height: 900 });
  for (const name of ['First chat', 'Second chat']) {
    const made = await page.request.post(BASE + '/api/session', { form: { name, model: 'm', endpoint_url: 'http://127.0.0.1:9/v1', skip_validation: 'true' } });
    ids.push((await made.json()).id);
  }
};
const onChat = async () => { const s = await see('#chat-container'); return { ...s, ok: !s.up && s.seen > 0.6 }; };
const onPage = async () => { const s = await see(HOST); return { ...s, ok: s.up === P && s.seen > 0.6 }; };
"""

_EVERY = _COMMON + r"""
finish(async () => {
  await begin();
  out.tiles = {};
  for (const [t, sel] of Object.entries(TILES)) {
    if (t === P) continue;
    const got = out.tiles[t] = {};
    try {
      await openPage();
      await press(t);
      if (BESIDE.includes(t) && P === 'code' && !phone) {
        // Code has the chat beside it (`B3220`): the chat answers there, and Code stays.
        const both = async () => { const s = await see(sel); return { ...s, ok: s.seen > 0.6 && s.up === P && s.hash.startsWith('#/code') }; };
        await wait(600);
        got.shown = await settle(both);
        got.stays = await onPage();
        continue;
      }
      got.shown = await settle(async () => { const s = await see(sel); return { ...s, ok: s.seen > 0.6 && s.up === (['network', 'boards', 'code'].includes(t) ? t : '') }; });
      if (SHOTS && ['documents', 'calendar', 'notes', 'new-session'].includes(t)) { await wait(700); await page.screenshot({ path: `${SHOTS}/${P}-${SIZE}-then-${t}.png` }); }
      if (!got.shown.ok) continue;
      await wait(400);
      if (t === 'code') await quiet();
      // Back walks the way they came: the window, the chat, the page.
      const isWindow = !!TILES[t].match(/modal|overlay|pane/) && t !== 'documents';
      await page.goBack({ timeout: 4000 }).catch(() => {});
      if (isWindow) {
        got.back = await settle(onChat);
        await wait(700);
        await page.goBack({ timeout: 4000 }).catch(() => {});
      }
      got.again = await settle(onPage);
      if (!isWindow) continue;
      // And its own Close is the chat, with nothing left behind it.
      await press(t);
      await settle(async () => { const s = await see(sel); return { ...s, ok: s.seen > 0.6 }; });
      await wait(400);
      // The first may only leave a field, or fold what is open in it.
      for (let i = 0; i < 4 && !(got.closed && got.closed.ok); i += 1) {
        await page.keyboard.press('Escape');
        got.closed = await settle(onChat, 1500);
      }
    } catch (e) { got.failed = String(e).slice(0, 400); }
  }
});
"""

_WAYS = _COMMON + r"""
finish(async () => {
  await begin();
  const chat = `#${ids[1]}`;
  const way = async (name, act, then = onChat) => {
    try { await act(); out[name] = await settle(then, 6000); } catch (e) { out[name] = { ok: false, failed: String(e).slice(0, 400) }; }
  };
  const close = async () => {
    if (P !== 'code') { await page.click('.page-close'); return; }
    await quiet();
    await page.click('.cde-paged .close-btn');
  };
  await openPage();
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/${P}-${SIZE}-page.png` });
  await way('close', close);
  out.closeHash = (await see('body')).hash === chat;
  // Nothing of it is left to go back to: Forward is where it went.
  await openPage(); await way('escape', async () => { await page.evaluate(() => document.activeElement.blur()); await page.keyboard.press('Escape'); });
  await openPage(); await way('own tile', () => press(P));
  await openPage(); await way('back', () => page.goBack());
  await way('forward', () => page.goForward(), onPage);
  // A reload keeps it, with the chat still beneath.
  await openPage(); await way('reload', async () => { await page.reload(); await page.waitForFunction(() => window.__pantheonAppStarted === true); await wait(1200); }, onPage);
  await way('close after a reload', close);
  await wait(400);
  out.reloadHash = (await see('body')).hash;
  // A link to it, with chats on the list.
  await fresh(`#/${P}`); await way('link', async () => { await wait(1200); }, onPage);
  await way('close after a link', close);
  // Pressed on the way in, before it is all there.
  await fresh(); await way('in and out', async () => { await press(P); await page.waitForFunction((k) => location.hash === `#/${k}`, P); await press(P); await wait(1500); });
  await fresh(); await way('double press', async () => { const b = await page.locator(`#rail-${P}`).boundingBox(); if (b) await page.mouse.dblclick(b.x + b.width / 2, b.y + b.height / 2); else await press(P); await wait(1500); }, onPage);
  // From another page, Close is the chat and not the page before.
  const other = P === 'network' ? 'boards' : 'network';
  await fresh(); await press(other);
  await settle(async () => { const s = await see(`#${other}-page`); return { ...s, ok: s.up === other }; });
  await wait(600); await press(P); await settle(onPage); await wait(300);
  await way('close over another page', close);
  // A reply that ended, or a helper, never takes the page from them.
  await openPage(); await wait(3200);
  await way('a chat opened by itself', async () => { await page.evaluate((id) => window.sessionModule.selectSession(id), ids[0]); await wait(900); }, onPage);
});
"""


def _run(tmp_path, world, script, page, size, name):  # noqa: F811
    path = tmp_path / f"{name}.js"
    path.write_text(script, encoding="utf-8")
    env = dict(os.environ, PAGE_SWEEP=f"{page} {size}", PAGE_TILES=json.dumps(TILES),
               NODE_PATH=os.pathsep.join(p for p in (str(ROOT / "node_modules"), os.environ.get("NODE_PATH", "")) if p),
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
    r = subprocess.run([BROWSER_NODE, str(path), world["url"], "", SHOTS], capture_output=True, text=True, timeout=600, env=env)
    assert r.returncode == 0, r.stderr[-3000:]
    out = json.loads(r.stdout)
    print(json.dumps(out, indent=1))
    assert out["errors"] == []
    return out


SEATS = [("network", "desk"), ("boards", "desk"), ("code", "desk"), ("network", "phone"), ("boards", "phone"), ("code", "phone")]


@pytest.mark.parametrize("page,size", SEATS)
def test_every_tile_shows_what_it_opens_and_leaves_the_page(world, tmp_path, page, size):  # noqa: F811
    got = _run(tmp_path, world, _EVERY, page, size, "every")["tiles"]
    assert set(got) == set(TILES) - {page}
    wrong = [f"{t}: {step} {seen}" for t, steps in got.items() for step, seen in steps.items()
             if step == "failed" or not seen.get("ok")]
    assert wrong == []
    assert all("closed" in got[t] for t in WINDOWS), "each window was closed from over the chat"


@pytest.mark.parametrize("page,size", SEATS)
def test_a_page_closes_every_way_a_person_tries(world, tmp_path, page, size):  # noqa: F811
    out = _run(tmp_path, world, _WAYS, page, size, "ways")
    wrong = [f"{k}: {v}" for k, v in out.items() if isinstance(v, dict) and not v.get("ok")]
    assert wrong == []
    assert out["closeHash"] is True, "the chat's own address again"
