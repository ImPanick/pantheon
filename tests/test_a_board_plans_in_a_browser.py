# SPDX-License-Identifier: AGPL-3.0-or-later
"""A board worked in sprints, one worked in phases, and an older one, in a real
browser (`B2710` to `B2714`).

This boots the real app out of process, fills it through its own API as a
person would (epics, stories, sprints, phases, due days), and drives the page
with a headless Chromium through Playwright. The CI job `code-browser` installs
both and runs this file; elsewhere it is skipped, with the reason. With
`PANTHEON_SHOTS` naming a folder it leaves a picture of each view there, which
is how the job hands them to whoever reviews a change to the page.

What a person would see break, each checked in the browser:
  * a new board asks how it is worked, says what each way means, and an Agile
    one opens with a first sprint;
  * the Plan holds the epics and sprints, "?" says what a word means, and a
    card dragged to a sprint is in it afterwards;
  * the calendar shows what is dated, and a card dragged to a day is due then;
  * an epic an agent planned waits for the person, and Use this plan uses it;
  * a phase's plan reads as a timeline, late by the days it is late;
  * a board from before this looks and counts as it did;
  * the main Calendar shows the boards' dates, and a press opens the board.
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.test_the_code_page_in_a_browser import NODE, _SKIP  # noqa: E402

pytestmark = pytest.mark.skipif(NODE is None, reason=_SKIP or "")

ROOT = Path(__file__).resolve().parents[1]
USER, PASSWORD = "planner", "planner-pass-1"
SHOTS = os.environ.get("PANTHEON_SHOTS", "")


def _day(n: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=n)).strftime("%Y-%m-%d")


class Api:
    """The person's own session with the app."""

    def __init__(self, url: str):
        self.url = url
        self._open = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())).open

    def __call__(self, method: str, path: str, body=None):
        req = urllib.request.Request(self.url + path, method=method, headers={
            "Content-Type": "application/json", "Origin": self.url},
            data=None if body is None else json.dumps(body).encode())
        try:
            with self._open(req, timeout=30) as res:
                return json.loads(res.read() or b"{}")
        except urllib.error.HTTPError as err:
            raise AssertionError(f"{method} {path}: {err.code} {err.read()[:400]!r}") from err


def boot(data: Path):
    """The app on a free port with its own data folder: (url, process, log)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = dict(os.environ, PANTHEON_DATA_DIR=str(data), APP_PORT=str(port), APP_BIND="127.0.0.1",
               PANTHEON_DISABLE_MCP="1", DATABASE_URL=f"sqlite:///{data / 'app.db'}")
    log = open(data / "app.log", "w", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "app.py"], cwd=ROOT, env=env, stdout=log,
                            stderr=subprocess.STDOUT, start_new_session=True)
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 120
    while True:
        assert proc.poll() is None, (data / "app.log").read_text(encoding="utf-8")[-3000:]
        try:
            with urllib.request.urlopen(url + "/login", timeout=2) as res:
                if res.status == 200:
                    return url, proc, log
        except (urllib.error.URLError, OSError):
            pass
        assert time.monotonic() < deadline, "the app did not answer /login within 120 s"
        time.sleep(0.5)


def fill(api: Api, db: Path) -> dict:
    """Three boards, as a few weeks of use leave them."""
    creds = {"username": USER, "password": PASSWORD}
    api("POST", "/api/auth/setup", creds)
    api("POST", "/api/auth/login", {**creds, "remember": True})

    shop = api("POST", "/api/boards", {"name": "Corner shop app", "key": "SHOP", "method": "agile"})
    sid = shop["id"]

    def card(board, title, **kw):
        return api("POST", f"/api/boards/{board}/cards", {"title": title, **kw})

    first = api("GET", f"/api/boards/{sid}")["stages"][0]
    api("PATCH", f"/api/boards/{sid}/stages/{first['id']}", {"goal": "Anyone can make an account and sign in."})
    second = api("POST", f"/api/boards/{sid}/stages", {"goal": "A customer can fill a basket and pay."})["stages"][1]
    signin = card(sid, "People can sign in", kind="epic", body="So orders have an owner.")
    basket = card(sid, "Buy what is in the basket", kind="epic", priority="high")
    done = []
    for title, pts, kw in [
            ("Sign in with a password", 3, {}), ("Reset a forgotten password", 5, {}),
            ("Make an account with an email", 5, {}), ("Stay signed in on this device", 2, {"due": _day(4)}),
            ("Sign out everywhere", 3, {"due": _day(7), "starts": _day(5)})]:
        done.append(card(sid, title, kind="story", parent=signin["id"], points=pts, stage=first["id"], **kw))
    for title, pts in [("Add a thing to the basket", 3), ("Pay with a card", 8), ("Get a receipt by mail", 2)]:
        card(sid, title, kind="story", parent=basket["id"], points=pts, stage=second["id"])
    card(sid, "Tidy the colours on the front page", points=1)
    loose = card(sid, "Try a bigger search box", points=2, due=_day(2))
    api("POST", f"/api/boards/{sid}/stages/{first['id']}/start", {})
    for c in done[:2]:
        api("POST", f"/api/boards/cards/{c['id']}/move", {"column": "done"})
    api("POST", f"/api/boards/cards/{done[2]['id']}/move", {"column": "in_progress"})
    epic = card(sid, "See what sold this week", kind="epic", body="The owner asks every Monday.")
    drafts = [card(sid, t, kind="story", parent=epic["id"], points=p)
              for t, p in [("Count what sold each day", 3), ("Draw the week as a chart", 5), ("Send it on Monday morning", 2)]]

    move = api("POST", "/api/boards", {"name": "New office", "key": "MOVE", "method": "waterfall"})
    phases = move["stages"]
    api("PATCH", f"/api/boards/{move['id']}/stages/{phases[0]['id']}", {"goal": "Everyone's needs are written down and agreed."})
    asks = [card(move["id"], t, stage=phases[0]["id"]) for t in ("Ask each team what it needs", "Agree the budget")]
    card(move["id"], "Draw the floor plan", stage=phases[1]["id"])
    card(move["id"], "Lay the cables", stage=phases[2]["id"], points=8)
    api("POST", f"/api/boards/{move['id']}/stages/{phases[0]['id']}/start", {})
    api("POST", f"/api/boards/cards/{asks[0]['id']}/move", {"column": "done"})

    old = api("POST", "/api/boards", {"name": "Chores", "key": "HOME"})
    parent = card(old["id"], "Fix the fence")
    card(old["id"], "Buy the paint", parent=parent["id"])
    card(old["id"], "Clear the gutters", column="ready")

    # Time and an agent's hand, which no request of a person's can give.
    con = sqlite3.connect(db, timeout=30)

    def at(n):
        return f"{_day(n)} 00:00:00.000000"
    con.execute("UPDATE board_stages SET starts_on=?, ends_on=? WHERE id=?", (at(-6), at(7), first["id"]))
    for c, n in zip(done[:2], (-4, -1)):
        con.execute("UPDATE board_cards SET done_at=? WHERE id=?", (at(n), c["id"]))
    con.execute("UPDATE board_cards SET proposal=? WHERE id=?", (json.dumps(
        {"epic_plan": True, "stories": 3, "by": "Apollo", "why": "The count comes first; the chart and the mail read it."}), epic["id"]))
    inbox = con.execute("SELECT id FROM board_columns WHERE board_id=? AND kind='inbox'", (sid,)).fetchone()[0]
    for c in drafts:
        con.execute("UPDATE board_cards SET source='epic', column_id=? WHERE id=?", (inbox, c["id"]))
    con.execute("UPDATE board_stages SET starts_on=?, ends_on=?, baseline_on=? WHERE id=?",
                (at(-9), at(-3), at(-3), phases[0]["id"]))
    con.execute("UPDATE board_stages SET baseline_on=datetime(baseline_on, '-9 days') WHERE board_id=? AND id<>?",
                (move["id"], phases[0]["id"]))
    con.commit()
    con.close()
    return {"shop": sid, "move": move["id"], "home": old["id"], "epic": epic["id"], "loose": loose["id"],
            "second": second["id"], "due": _day(2), "to": _day(3),
            "calendar_day": done[-1]["starts"][:10]}


_SCRIPT = r"""
const { chromium } = require('playwright');
const [BASE, USER, PASSWORD, SHOTS, IDS_JSON] = process.argv.slice(2);
const IDS = JSON.parse(IDS_JSON);
(async () => {
  const browser = await chromium.launch({ args: ['--no-sandbox'] });
  const context = await browser.newContext({ viewport: { width: 1440, height: 940 }, timezoneId: 'UTC' });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String((e && e.stack) || e)));
  const out = { errors };
  await page.request.post(BASE + '/api/auth/login', { data: { username: USER, password: PASSWORD, remember: true } });
  const shot = async (name) => { if (SHOTS) { await page.waitForTimeout(500); await page.screenshot({ path: `${SHOTS}/${name}.png` }); } };
  // What an eye would catch: a part past the page's edge, two parts of one row
  // on top of each other, a control squeezed to nothing.
  const sight = (where) => page.evaluate((name) => {
    const seen = (e) => { const b = e.getBoundingClientRect(); return b.width > 0 && b.height > 0 && getComputedStyle(e).visibility !== 'hidden'; };
    const say = (e) => `${name}: .${String(e.className.baseVal ?? e.className).replace(/ /g, '.')} "${(e.textContent || '').trim().slice(0, 30)}"`;
    const bad = [];
    const page_ = document.querySelector('#boards-page');
    const edge = page_.getBoundingClientRect();
    for (const e of page_.querySelectorAll('.bd-now *, .bd-plan *, .bd-calendar *')) {
      if (!seen(e) || e.closest('svg')) continue;
      const b = e.getBoundingClientRect();
      if (b.right > edge.right + 1 || b.left < edge.left - 1) bad.push(`past the edge ${say(e)}`);
    }
    for (const row of page_.querySelectorAll('.bd-now-row, .bd-now-plan, .bd-plan-h, .bd-sec-h, .bd-sec-n, .bd-acts, .bd-epic-row, .bd-epic-top, .bd-prow, .bd-tl-row, .bd-cal-h, .bd-tools')) {
      const kids = [...row.children].filter(seen).map((e) => [e, e.getBoundingClientRect()]);
      for (let i = 0; i < kids.length; i++) for (let j = i + 1; j < kids.length; j++) {
        const [a, x] = kids[i]; const [c, y] = kids[j];
        if (Math.min(x.right, y.right) - Math.max(x.left, y.left) > 2 && Math.min(x.bottom, y.bottom) - Math.max(x.top, y.top) > 2) bad.push(`overlap ${say(a)} / ${say(c)}`);
      }
    }
    for (const b of page_.querySelectorAll('.bd-plan button, .bd-calendar button, .bd-now button')) {
      const k = b.getBoundingClientRect();
      if (seen(b) && (k.width < 14 || k.height < 14)) bad.push(`tiny ${say(b)} ${k.width}x${k.height}`);
    }
    return bad;
  }, where);
  out.sight = [];
  const look = async (where) => out.sight.push(...await sight(where));
  const text = (sel) => page.locator(sel).allInnerTexts();
  const board = async (key) => {
    await page.goto(`${BASE}/#/boards/${key}`);
    const name = { HOME: 'Chores', SHOP: 'Corner shop app', MOVE: 'New office' }[key];
    await page.waitForFunction((n) => { const h = document.querySelector('#boards-page .bd-name'); return h && h.textContent.includes(n); }, name, { timeout: 60000 });
    await page.waitForTimeout(400);
  };
  const layout = async (label, sel) => { await page.getByRole('radio', { name: label }).click(); await page.waitForSelector(sel); };
  // The ranged story can be in the next month, beyond today's trailing week.
  // Choose its actual seeded date, rather than taking another clock reading.
  const showDatedMonth = async (day) => {
    const expected = new Intl.DateTimeFormat('en-US', { month: 'long', year: 'numeric', timeZone: 'UTC' })
      .format(new Date(`${day.slice(0, 10)}T12:00:00Z`));
    const calendar = page.locator('#boards-page .bd-calendar');
    const title = calendar.locator('.bd-cal-h .bd-plan-t');
    const initial = await title.innerText();
    if (initial !== expected) await calendar.getByRole('button', { name: 'The month after', exact: true }).click();
    return { initial, expected, shown: await title.innerText() };
  };
  const api = async (path) => (await page.request.get(BASE + path)).json();
  // A hand on the mouse, as the browser's own drag needs it.
  const drag = async (from, to, dy = 0) => {
    await from.scrollIntoViewIfNeeded();
    const a = await from.boundingBox();
    await page.mouse.move(a.x + a.width / 2, a.y + a.height / 2);
    await page.mouse.down();
    await page.mouse.move(a.x + a.width / 2 + 8, a.y + a.height / 2 + 8, { steps: 4 });
    const b = await to.boundingBox();
    await page.mouse.move(b.x + b.width / 2, b.y + (dy || b.height / 2), { steps: 15 });
    await page.waitForTimeout(150);
    await page.mouse.up();
    await page.waitForTimeout(700);
  };

  // An older board first: nothing of the plan on it.
  await board('HOME');
  out.old = { now: await page.locator('.bd-now').count(), cards: await page.locator('.bd-card').count(),
              chips: await page.locator('.bd-epic-chip').count(), stage: await page.locator('.bd-seg-b[data-v="stage"]:visible').count() };
  await shot('0-older-board');

  // The sprint board.
  await board('SHOP');
  out.now = (await text('.bd-now')).join(' ');
  out.waits = (await text('.bd-now-plan')).join(' ');
  await look('agile board');
  await shot('1-agile-board');
  await layout('Plan: epics, sprints and phases', '.bd-plan .bd-sec');
  out.epics = await text('.bd-epic-t');
  out.sections = await text('.bd-sec-t');
  out.burn = await page.locator('.bd-burn-line').count();
  await look('agile plan');
  await shot('2-agile-plan');
  await page.locator('.bd-epics .bd-q').first().click();
  out.why = (await text('.bd-epics .bd-why')).join(' ');
  await page.locator('.bd-epics .bd-q').first().click();
  await page.setViewportSize({ width: 1440, height: 1900 });
  await drag(page.locator(`.bd-prow[data-card-id="${IDS.loose}"]`), page.locator(`.bd-sec[data-sec="${IDS.second}"]`));
  out.moved = (await api(`/api/boards/cards/${IDS.loose}`)).stage_id;
  await page.setViewportSize({ width: 1440, height: 940 });
  await layout('Calendar: what falls on which day', '.bd-cal');
  out.calendarMonth = await showDatedMonth(IDS.calendar_day);
  out.bars = await text('.bd-cal-b');
  await look('agile calendar');
  await shot('3-agile-calendar');

  // The epic an agent planned.
  await board('SHOP');
  await page.locator('.bd-now-plan .bd-btn').first().click();
  await page.waitForSelector('.bd-drawer[open]');
  await page.waitForTimeout(400);
  out.drawer = (await text('.bd-drawer')).join(' ');
  await shot('4-epic-plan-waiting');
  await page.locator('.bd-drawer').getByRole('button', { name: 'Use this plan' }).click();
  await page.waitForTimeout(900);
  out.used = (await api(`/api/boards/cards/${IDS.epic}`)).epic;
  await page.keyboard.press('Escape');

  // The phase board.
  await board('MOVE');
  await layout('Plan: epics, sprints and phases', '.bd-plan .bd-sec');
  out.phases = await text('.bd-sec-t');
  out.timeline = await page.locator('.bd-tl-row').count();
  out.late = await page.locator('.bd-tl-bar.is-late').count();
  await look('waterfall plan');
  await shot('5-waterfall-plan');
  await layout('Show as columns', '.bd-lane');
  out.phaseNow = (await text('.bd-now')).join(' ');
  await look('waterfall board');
  await shot('6-waterfall-board');

  // A new board asks how it is worked.
  await page.locator('#boards-page').getByRole('button', { name: 'New board' }).first().click();
  await page.waitForSelector('.bd-ways');
  out.ways = await text('.bd-way-n');
  await page.locator('.bd-way input[value="agile"]').check();
  await shot('7-new-board');
  await page.keyboard.press('Escape');

  // The main Calendar.
  await page.goto(`${BASE}/`);
  await page.waitForSelector('#tool-calendar-btn', { state: 'attached' });
  await page.evaluate(() => import('/static/js/calendar.js').then((m) => m.openCalendar()));
  out.inCalendar = await page.waitForSelector('.cal-multiday[data-uid^="board:"]', { timeout: 15000 }).then(() => true, () => false);
  out.draggable = await page.locator('[data-uid^="board:"][draggable="true"]').count();
  await shot('8-main-calendar');
  if (out.inCalendar) {
    await page.locator('.cal-multiday[data-uid^="board:sprint:"]').first().click();
    await page.waitForTimeout(600);
    out.wentTo = await page.evaluate(() => location.hash);
    // URL identity is checked at the original sample; also prove the board loads.
    out.calendarBoardReady = await page.waitForFunction((id) => {
      const h = document.querySelector('#boards-page .bd-name');
      const pick = document.querySelector('#boards-page .bd-pick');
      return h && h.textContent.includes('Corner shop app') && pick && pick.value === id;
    }, IDS.shop, { timeout: 60000 }).then(() => true, () => false);
  }

  // A phone.
  await page.setViewportSize({ width: 390, height: 844 });
  await board('SHOP');
  await layout('Plan: epics, sprints and phases', '.bd-plan .bd-sec');
  out.wide = await page.evaluate(() => {
    const p = document.querySelector('#boards-page');
    const over = [...p.querySelectorAll('*')].filter((e) => e.getBoundingClientRect().right > innerWidth + 1 && getComputedStyle(e).display !== 'none');
    return p.scrollWidth > p.clientWidth || over.length
      ? over.slice(0, 8).map((e) => `${e.className} ${Math.round(e.getBoundingClientRect().left)}..${Math.round(e.getBoundingClientRect().right)}`).concat(`${p.scrollWidth}/${p.clientWidth}`) : [];
  });
  await look('phone plan');
  await shot('9-phone-plan');
  console.log(JSON.stringify(out));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@pytest.fixture(scope="module")
def ran(tmp_path_factory):
    data = tmp_path_factory.mktemp("boards-plan")
    if SHOTS:
        Path(SHOTS).mkdir(parents=True, exist_ok=True)
    url, proc, log = boot(data)
    try:
        ids = fill(Api(url), data / "app.db")
        script = data / "drive.cjs"
        script.write_text(_SCRIPT, encoding="utf-8")
        got = subprocess.run([NODE, str(script), url, USER, PASSWORD, SHOTS, json.dumps(ids)], capture_output=True,
                             text=True, timeout=300, cwd=str(ROOT), env={**os.environ, "NODE_PATH": str(ROOT / "node_modules")})
        assert got.returncode == 0, got.stderr[-4000:]
        out = json.loads(got.stdout.strip().splitlines()[-1])
        out["_fixture_url"] = url
        yield out, ids
    finally:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=20)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            os.killpg(proc.pid, signal.SIGKILL)
        log.close()


def test_the_page_raises_nothing(ran):
    assert ran[0]["errors"] == []


def test_a_board_from_before_is_as_it_was(ran):
    assert ran[0]["old"] == {"now": 0, "cards": 3, "chips": 0, "stage": 0}


def test_the_running_sprint_stands_over_the_board_with_its_goal(ran):
    now = ran[0]["now"]
    assert "Sprint 1" in now and "2 of 5 cards done" in now and "8 of 18 points" in now
    assert "Anyone can make an account" in now and "Finish Sprint 1" in now


def test_the_plan_holds_the_epics_and_the_sprints_and_says_what_a_word_means(ran):
    out, ids = ran
    assert set(out["epics"]) == {"People can sign in", "Buy what is in the basket", "See what sold this week"}
    assert out["sections"][:3] == ["Sprint 1", "Sprint 2", "Backlog"]
    assert out["burn"] == 1 and out["why"], "a sprint six days in has a line, and an epic says what it is"
    assert out["moved"] == ids["second"], "a card dragged to a sprint is in it"


def test_the_calendar_shows_what_is_dated(ran):
    month = ran[0]["calendarMonth"]
    assert month["shown"] == month["expected"], month
    assert any("Sprint 1" in b for b in ran[0]["bars"]) and any("Sign out everywhere" in b for b in ran[0]["bars"])


def test_an_agents_plan_waits_and_a_press_uses_it(ran):
    out, _ = ran
    assert "waits for your yes" in out["waits"]
    assert "Count what sold each day" in out["drawer"] and "The count comes first" in out["drawer"]
    assert out["used"]["state"] == "todo" and out["used"]["total"] == 3


def test_a_late_phase_says_so(ran):
    out, _ = ran
    assert out["phases"][:5] == ["Requirements", "Design", "Build", "Test", "Launch"]
    assert out["timeline"] == 5 and out["late"] == 1 and "3 days over" in out["phaseNow"]


def test_a_new_board_asks_how_it_is_worked(ran):
    assert ran[0]["ways"] == ["Flow", "Agile", "Waterfall"]


def test_the_main_calendar_shows_them_and_a_press_opens_the_board(ran):
    out, ids = ran
    assert out["inCalendar"] and out["draggable"] == 0
    assert out["wentTo"] == f"#/boards/{ids['shop']}", "the page writes the board's id into its address"
    assert out["calendarBoardReady"], "the Calendar press itself opens the correct board"


def test_nothing_overlaps_runs_off_the_page_or_is_squeezed_away(ran):
    assert ran[0]["sight"] == []


def test_the_plan_fits_a_phone(ran):
    assert ran[0]["wide"] == []


_ROUTES_SCRIPT = r"""
const {chromium}=require('playwright');
const [BASE,USER,PASSWORD,IDS_JSON]=process.argv.slice(2);const IDS=JSON.parse(IDS_JSON);let browser;
(async()=>{
 browser=await chromium.launch({args:['--no-sandbox']});const context=await browser.newContext({viewport:{width:1440,height:940},timezoneId:'UTC'});const page=await context.newPage();const out={errors:[],steps:[]};
 page.on('pageerror',e=>out.errors.push(String(e)));
 await page.request.post(BASE+'/api/auth/login',{data:{username:USER,password:PASSWORD,remember:true}});
 const ready=async(id,name,card='')=>{
  await page.waitForFunction(({id,name,card})=>{
   const h=document.querySelector('#boards-page .bd-name'),p=document.querySelector('#boards-page .bd-pick');
   return location.hash==='#/boards/'+id+(card?'/'+card:'')&&h?.textContent.includes(name)&&p?.value===id;
  },{id,name,card},{timeout:60000});
  out.steps.push({hash:await page.evaluate(()=>location.hash),name:await page.locator('#boards-page .bd-name').innerText()});
 };
 // Hold the constructor's cold card read while the canonical router echoes.
 let releaseCard;const heldCard=new Promise(r=>releaseCard=r);let coldReads=0;
 const cardURL=BASE+'/api/boards/cards/'+IDS.loose;
 await page.route(cardURL,async route=>{coldReads++;await heldCard;await route.continue();});
 try {
  const seen=page.waitForRequest(r=>r.url()===cardURL&&r.method()==='GET',{timeout:60000});
  await page.goto(BASE+'/#/boards/SHOP/'+IDS.loose);await seen;
  await page.waitForFunction(({board,card})=>location.hash==='#/boards/'+board+'/'+card,{board:IDS.shop,card:IDS.loose},{timeout:60000});
  await page.evaluate(()=>{window._coldRoute=import('/static/js/boardsPage.js').then(m=>m.boardsPage().route());return true;});
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  releaseCard();await page.evaluate(()=>window._coldRoute);await ready(IDS.shop,'Corner shop app',IDS.loose);
  const title=page.locator('.bd-drawer[open]').getByRole('textbox',{name:'Title',exact:true});await title.waitFor();
  const original=await title.inputValue();await title.fill('Unsubmitted route regression edit');
  await page.evaluate(()=>{window._draftNode=document.querySelector('.bd-drawer[open] textarea[aria-label="Title"]');});
  await page.evaluate(()=>import('/static/js/boardsPage.js').then(m=>m.boardsPage().route()));
  out.coldEchoKeepsEdits=await page.evaluate(()=>window._draftNode?.isConnected&&window._draftNode.value==='Unsubmitted route regression edit');
  out.coldCardReads=coldReads;await title.fill(original);
 } finally {releaseCard();await page.unroute(cardURL);}
 await page.goto(BASE+'/#/boards/SHOP');await ready(IDS.shop,'Corner shop app');
 await page.goto(BASE+'/#/boards/'+IDS.shop);await ready(IDS.shop,'Corner shop app');
 const card=await (await page.request.get(BASE+'/api/boards/cards/'+IDS.loose)).json();
 await page.evaluate(hash=>location.hash=hash,'#/boards/SHOP/'+IDS.loose);
 await ready(IDS.shop,'Corner shop app',IDS.loose);await page.waitForFunction(title=>document.querySelector('.bd-drawer[open] textarea[aria-label="Title"]')?.value===title,card.title,{timeout:30000});out.cardOpened=true;
 // A board-only link on the already-open board must also leave the old drawer.
 await page.evaluate(()=>location.hash='#/boards/SHOP');
 await ready(IDS.shop,'Corner shop app');out.oldDrawerClosed=await page.locator('.bd-drawer[open]').count()===0;
 await page.evaluate(()=>import('/static/js/calendar.js').then(m=>m.openCalendar()));
 await page.locator('.cal-multiday[data-uid^="board:sprint:"]').first().click();
 await ready(IDS.shop,'Corner shop app');out.warmCalendar=true;
 await page.evaluate(hash=>location.hash=hash,'#/boards/SHOP/'+IDS.loose);await ready(IDS.shop,'Corner shop app',IDS.loose);
 await page.evaluate(hash=>location.hash=hash,'#/boards/MOVE');await ready(IDS.move,'New office');out.crossBoardDrawerClosed=await page.locator('.bd-drawer[open]').count()===0;
 await page.goBack();await ready(IDS.shop,'Corner shop app',IDS.loose);out.back=true;
 await page.goForward();await ready(IDS.move,'New office');out.forward=true;
 const boards=(await (await page.request.get(BASE+'/api/boards')).json()).boards;
 await page.evaluate(()=>location.hash='#/boards/missing-board');await ready(boards[0].id,boards[0].name);out.unknownFallback=true;
 const anon=await browser.newContext();out.unsignedStatus=(await anon.request.get(BASE+'/api/boards/'+IDS.shop)).status();await anon.close();
 console.log(JSON.stringify(out));await browser.close();
})().catch(async e=>{console.error(e);if(browser)await browser.close().catch(()=>{});process.exitCode=1});

"""

@pytest.fixture(scope="module")
def board_routes(ran, tmp_path_factory):
    out, ids = ran
    script = tmp_path_factory.mktemp("boards-routes") / "drive.cjs"
    script.write_text(_ROUTES_SCRIPT, encoding="utf-8")
    got = subprocess.run([NODE, str(script), out["_fixture_url"], USER, PASSWORD, json.dumps(ids)],
                         capture_output=True, text=True, timeout=240, cwd=str(ROOT),
                         env={**os.environ, "NODE_PATH": str(ROOT / "node_modules")})
    assert got.returncode == 0, got.stderr[-4000:]
    return json.loads(got.stdout.strip().splitlines()[-1])


def test_board_deep_links_calendar_and_history_keep_their_resolved_targets(board_routes):
    assert board_routes["errors"] == []
    assert board_routes["coldCardReads"] == 1 and board_routes["coldEchoKeepsEdits"]
    assert board_routes["cardOpened"]
    assert board_routes["oldDrawerClosed"] and board_routes["crossBoardDrawerClosed"]
    assert board_routes["warmCalendar"]
    assert board_routes["back"] and board_routes["forward"] and board_routes["unknownFallback"]
    assert board_routes["unsignedStatus"] == 401
