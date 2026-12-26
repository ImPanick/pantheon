# SPDX-License-Identifier: AGPL-3.0-or-later
"""A job asked for in the VM, watched in a real browser (`B2760`, `B2762`).

The owner, 2026-12-25: *"if the user requests the Agent to use the VM instead
of any CLI... the LLM should do so. Thats one of the reasons we put it in. The
user can watch the job get done"*, and *"if prompted to use the VM, and its
off... Apollo should turn the VM on. It should notify the User"*.

The real app out of process, the real VM host (`vm.Fleet`) with the real daemon
in each machine, a scripted model over HTTP that reaches for `bash` first, and
headless Chromium. The hypervisor and the display are stand-ins: the display
draws what was typed on it. The CI job `code-browser` runs this file and keeps
the pictures it leaves in `PANTHEON_SHOTS`.

  * asked in the composer, with the VM off: the VM is turned on, the chat says
    the work is in the VM with *Watch in the VM*, the screen comes up beside
    the chat with the typing still in the composer, and shows the job;
  * the shell the model reached for was refused, and nothing ran in it;
  * the inbox has the notice, and its link opens the screen;
  * *Turn off…* asks, says the VM is off, and *Turn it on* brings it back;
  * a reload draws the line again; a phone draws it and opens nothing over the
    chat."""
from __future__ import annotations

import io
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path
from typing import Dict

import pytest

from src.workstation_client import account_for
from test_the_command_palette_in_a_browser import NODE, _SKIP
from tests.helpers import vm_fleet
from tests.helpers.vm_fleet import HOST_TOKEN, CountingScreen, vm_host
from workstation import protocol as P

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "showcase"))

import demo_model  # noqa: E402
import seed  # noqa: E402

needs_a_browser = pytest.mark.skipif(NODE is None, reason=_SKIP or "")

ASK = "Use the VM to check nginx on the web box and restart it if it's down. I want to watch."
AGAIN = "Still in the VM: check it once more."
DONE = "nginx was down and is running again. The last screenshot shows it active."
STEPS = [
    {"call": "bash", "args": {"command": "ssh web systemctl is-active nginx"}},
    {"call": "computer", "args": {"action": "screenshot"}},
    {"call": "computer", "args": {"action": "type", "text": "ssh web systemctl is-active nginx\n"}},
    {"call": "computer", "args": {"action": "type", "text": "ssh web sudo systemctl restart nginx\n"}},
    {"call": "computer", "args": {"action": "wait", "ms": 1500}},
    {"say": DONE},
]
SCRIPT = [{"key": "vm", "title": "nginx", "turns": [
    {"user": ASK, "steps": STEPS},
    {"user": AGAIN, "steps": [{"call": "computer", "args": {"action": "screenshot"}}, {"say": "Still active."}]}]}]


class TerminalScreen(CountingScreen):
    """A desktop with a terminal on it that shows what was typed."""

    def grab(self, fmt: str):
        from PIL import Image, ImageDraw
        typed = "".join(a.get("text", "") for a in self.actions if a.get("action") == "type")
        img = Image.new("RGB", (P.SCREEN_WIDTH, P.SCREEN_HEIGHT), (24, 28, 36))
        d = ImageDraw.Draw(img)
        d.rectangle((180, 60, 1100, 700), fill=(8, 9, 14), outline=(70, 78, 92))
        d.rectangle((180, 60, 1100, 90), fill=(40, 45, 56))
        d.text((560, 68), "Terminal (test display)", fill=(220, 224, 230))
        d.rectangle((0, 760, 1280, 800), fill=(14, 17, 24))
        for i, line in enumerate(("\n" + typed).split("\n")[1:26]):
            d.text((196, 104 + 20 * i), "$ " + line, fill=(168, 222, 150), font_size=16)
        out = io.BytesIO()
        img.save(out, "PNG")
        return out.getvalue(), "image/png"


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """The app, the VM host and the model, with one person signed up."""
    import capture
    import httpx

    work = tmp_path_factory.mktemp("vm-watch")
    (work / "data").mkdir()
    patch = pytest.MonkeyPatch()
    patch.setattr(vm_fleet, "CountingScreen", TerminalScreen)
    with vm_host(work / "vm") as (fleet, url):
        server = capture.Server(sys.executable, work / "data", capture._free_port(), extra_env={
            "PANTHEON_DISABLE_MCP": "1", P.URL_ENV: url, P.TOKEN_ENV: HOST_TOKEN})
        try:
            server.start(timeout=150)
        except RuntimeError as e:
            server.stop()
            pytest.fail(f"{e}\n{server.log_path.read_text(encoding='utf-8', errors='replace')[-3000:]}")
        log: list = []
        try:
            person = httpx.Client(base_url=server.base, timeout=120)
            password = secrets.token_urlsafe(18)
            seed.setup_admin(person, password)
            with demo_model.DemoModel(log=log, conversations=SCRIPT, model_id=seed.DEMO_MODEL_ID) as model:
                made = seed.register_demo_model(person, model.base_url)
                yield {"base": server.base, "person": person, "password": password, "fleet": fleet,
                       "endpoint": made["endpoint_id"], "log": log, "work": work, "server": server}
        finally:
            server.stop()
            patch.undo()


def _computer_use(person) -> None:
    state = person.get("/api/workstation/computer-use").json()
    got = person.post("/api/workstation/computer-use", json={"on": True, "accept_warning": state["warning"]["id"]})
    assert got.status_code == 200 and got.json()["on"], got.text


def _chat(person, endpoint, name) -> str:
    r = person.post("/api/session", data={"endpoint_id": endpoint, "model": seed.DEMO_MODEL_ID, "name": name}).json()
    return r.get("session_id") or r["id"]


def test_the_job_is_done_in_the_vm_whatever_the_composers_mode(world):
    """The same turn over HTTP, so it is checked where there is no browser too:
    the VM is turned on, nothing runs in the shell and the person is told. Sent
    as Chat mode sends it, with the Shell switch off (it is, unseen, there): an
    ask for the VM in words is a yes to its screen and to no shell."""
    person, fleet = world["person"], world["fleet"]
    _computer_use(person)
    account = account_for(seed.PERSON["username"])
    assert person.post("/api/workstation/power", json={"action": "on"}).status_code == 200
    assert person.post("/api/workstation/power", json={"action": "off"}).json()["held"] is True
    sid = _chat(person, world["endpoint"], "Over HTTP")
    resp = person.post("/api/chat_stream", data={
        "message": ASK, "session": sid, "mode": "chat", "plan_mode": "false", "allow_bash": "false",
        "selected_model": seed.DEMO_MODEL_ID, "selected_endpoint_id": world["endpoint"], "allow_web_search": "false"})
    assert resp.status_code == 200, resp.text[:400]
    events = list(seed._sse_events(resp.text))
    said = [e for e in events if e.get("type") == "vm_work"]
    assert [(e["state"], e["fresh"]) for e in said] == [("watch", True)], said
    assert [e["tool"] for e in events if e.get("type") == "tool_blocked"] == ["bash"]
    assert [e["tool"] for e in events if e.get("type") == "tool_start"] == ["computer"] * 4
    assert not [e for e in events if e.get("type") == "ask_user"], "it stopped to ask"
    assert fleet.running_accounts() == [account]
    typed = [a["text"] for a in fleet.machine_for(account).screen().actions if a["action"] == "type"]
    assert typed == [STEPS[2]["args"]["text"], STEPS[3]["args"]["text"]]
    notices = person.get("/api/notifications").json()
    told = [n for n in notices["items"] if n.get("kind") == "vm"]
    assert len(told) == 1 and told[0]["title"] == "Your VM was turned on" and told[0]["link"] == "#/workstation"


_DRIVE = r"""
const { chromium } = require('playwright');
const fs = require('fs');
const C = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const out = { errors: [] };
let last = null;   // the page to picture when a step never comes
const shot = async (page, name) => { if (C.shots) await page.screenshot({ path: `${C.shots}/${name}.png` }); };

async function open(browser, size, sid) {
  const phone = size[0] < 500;
  const ctx = await browser.newContext({ viewport: { width: size[0], height: size[1] }, isMobile: phone, hasTouch: phone,
    serviceWorkers: 'block' });
  await ctx.addInitScript(() => { try {
    localStorage.setItem('pantheon-ui-visibility', JSON.stringify({ 'first-run-tours': false }));
    localStorage.setItem('pantheon-hint-drag-to-snap-seen', '1');
  } catch (_) {} });
  const r = await ctx.request.post(C.base + '/api/auth/login', { data: { username: C.who, password: C.password, remember: true } });
  if (!r.ok()) throw new Error('login ' + r.status());
  const page = await ctx.newPage();
  last = page;
  page.setDefaultTimeout(60000);
  page.on('pageerror', (e) => out.errors.push(String((e && e.message) || e)));
  await page.goto(C.base + '/#' + sid, { waitUntil: 'load' });
  await page.waitForFunction(() => window.__pantheonAppStarted === true, null, { timeout: 90000 });
  await page.waitForTimeout(1500);
  return { ctx, page };
}
const say = async (page, words) => {
  await page.fill('#message', words);
  await page.evaluate(() => { const b = document.querySelector('.send-btn'); b.click(); });
};
const note = (page) => page.evaluate(() => [...document.querySelectorAll('#chat-history .vm-work-note')].map((n) => ({
  text: n.querySelector('span').textContent, state: n.dataset.state, button: !!n.querySelector('button'),
  // Below the person's message, above every card and word of the work it is about.
  aboveReply: (() => {
    const all = [...n.parentElement.children];
    const at = all.indexOf(n);
    const work = all.findIndex((x) => x.matches('.agent-thread') || (x.matches('.msg-ai') && x.innerText.includes('nginx was down')));
    const asked = all.findIndex((x) => x.matches('.msg-user'));
    return asked >= 0 && asked < at && at < work;
  })() })));
const win = (page) => page.evaluate(() => {
  const m = document.getElementById('workstation-screen-modal');
  if (!m || m.classList.contains('hidden') || m.classList.contains('modal-minimized')) return null;
  const img = m.querySelector('.wsv-frame');
  const r = m.querySelector('.modal-content').getBoundingClientRect();
  return { status: m.querySelector('.wsv-status').dataset.state, picture: !!img && !img.hidden && img.naturalWidth > 0,
    off: !m.querySelector('.wsv-off').hidden, inside: r.left >= -1 && r.right <= innerWidth + 1 && r.width > 300 };
});
const wait = (page, fn, arg) => page.waitForFunction(fn, arg, { timeout: 60000 });

(async () => {
  const browser = await chromium.launch({ args: ['--no-sandbox'] });
  {
    const { ctx, page } = await open(browser, [1440, 900], C.desk);
    await say(page, C.ask);
    await page.waitForSelector('#chat-history .vm-work-note');
    await page.waitForSelector('#workstation-screen-modal .wsv-frame:not([hidden])', { state: 'visible' });
    out.focus = await page.evaluate(() => !document.activeElement.closest('#workstation-screen-modal'));
    await page.focus('#message');
    await page.keyboard.type('and tell me when');
    await wait(page, (d) => document.querySelector('#chat-history').innerText.includes(d), C.done);
    await page.waitForTimeout(1500);
    out.typed = await page.evaluate(() => document.getElementById('message').value);
    out.note = await note(page);
    out.win = await win(page);
    await shot(page, '1-watching-the-job');

    // The notice, and where its link goes.
    await page.evaluate(() => { document.getElementById('message').value = ''; });
    // Put away with its column, the line's button brings both back.
    await page.click('#ck-ws-tuck');
    await page.waitForTimeout(900);
    out.tucked = await win(page);
    await page.locator('#chat-history .vm-work-note button').first().click();
    await page.waitForTimeout(1200);
    out.untucked = await win(page);
    await page.click('.ck-pane[data-pane="vm"] .act-close');
    await wait(page, () => !document.getElementById('workstation-screen-modal'));
    await page.click('#inbox-bell');
    await page.waitForSelector('#inbox-panel .inbox-item, #inbox-list li button');
    out.inbox = await page.evaluate(() => document.getElementById('inbox-list').innerText);
    await shot(page, '2-the-notice');
    const before = await page.evaluate(() => location.hash);
    await page.locator('#inbox-list button', { hasText: 'Your VM was turned on' }).first().click();
    await page.waitForSelector('#workstation-screen-modal .wsv-frame:not([hidden])', { state: 'visible' });
    out.address = [before, await page.evaluate(() => location.hash)];

    // Off, and on again, from the window.
    await page.click('#workstation-screen-modal .wsv-more');
    await page.waitForTimeout(300);
    await shot(page, '3-the-menu');
    await page.click('#workstation-screen-modal .wsv-power-off');
    await page.waitForSelector('#styled-confirm-ok', { state: 'visible' });
    out.asked = await page.evaluate(() => document.getElementById('styled-confirm-msg').textContent);
    await page.click('#styled-confirm-ok');
    await page.waitForSelector('#workstation-screen-modal .wsv-off:not([hidden])', { state: 'visible' });
    out.offWin = await win(page);
    await shot(page, '4-turned-off');
    await page.click('#workstation-screen-modal .wsv-power-on');
    await page.waitForSelector('#workstation-screen-modal .wsv-frame:not([hidden])', { state: 'visible' });
    await wait(page, () => document.querySelector('#workstation-screen-modal .wsv-status').dataset.state === 'up');
    out.onWin = await win(page);

    await page.reload({ waitUntil: 'load' });
    await page.waitForSelector('#chat-history .vm-work-note');
    out.reloaded = { note: await note(page), win: await win(page) };
    await ctx.close();
  }
  {
    const { ctx, page } = await open(browser, [390, 844], C.phone);
    await say(page, C.ask);
    await page.waitForSelector('#chat-history .vm-work-note');
    await wait(page, (d) => document.querySelector('#chat-history').innerText.includes(d), C.done);
    out.phone = { note: await note(page), win: await win(page),
      sideways: await page.evaluate(() => document.documentElement.scrollWidth > innerWidth + 1) };
    await shot(page, '5-on-a-phone');
    await page.locator('#chat-history .vm-work-note button').first().click();
    await page.waitForSelector('#workstation-screen-modal', { state: 'visible' });
    out.phone.opened = !!(await win(page));
    await ctx.close();
  }
  console.log(JSON.stringify(out));
  await browser.close();
})().catch(async (e) => {
  console.error(e); console.error(JSON.stringify(out));
  if (last) await shot(last, '0-where-it-stopped').catch(() => {});
  process.exit(1);
});
"""


@needs_a_browser
def test_the_person_watches_it_done_and_holds_the_switch(world):
    person = world["person"]
    _computer_use(person)
    person.post("/api/workstation/power", json={"action": "off"})
    shots = os.environ.get("PANTHEON_SHOTS", "")
    if shots:
        Path(shots).mkdir(parents=True, exist_ok=True)
    config: Dict[str, object] = {
        "base": world["base"], "who": seed.PERSON["username"],
        "password": world["password"], "ask": ASK, "done": DONE, "shots": shots,
        "desk": _chat(person, world["endpoint"], "Watching"), "phone": _chat(person, world["endpoint"], "On a phone")}
    (world["work"] / "config.json").write_text(json.dumps(config))
    (world["work"] / "drive.cjs").write_text(_DRIVE)
    ran = subprocess.run([NODE, str(world["work"] / "drive.cjs"), str(world["work"] / "config.json")],
                         capture_output=True, text=True, timeout=600, cwd=ROOT,
                         env={**os.environ, "NODE_PATH": str(ROOT / "node_modules")})
    assert ran.returncode == 0, ran.stderr[-4000:]
    seen = json.loads(ran.stdout.strip().splitlines()[-1])

    assert seen["errors"] == [], seen["errors"]
    said = seen["note"]
    assert len(said) == 1 and said[0]["state"] == "watch" and said[0]["button"] and said[0]["aboveReply"], said
    assert seen["win"] == {"status": "up", "picture": True, "off": False, "inside": True}
    assert seen["focus"] and seen["typed"] == "and tell me when", "the window took the typing"
    assert not seen["tucked"]["inside"] and seen["untucked"]["inside"], "the button opened it out of sight"
    assert "Your VM was turned on" in seen["inbox"]
    assert seen["address"][0] == seen["address"][1], "the notice's link was left in the address"
    assert "installed are kept" in seen["asked"]
    assert seen["offWin"]["off"] and seen["offWin"]["status"] == "powered_off"
    assert seen["onWin"]["status"] == "up" and seen["onWin"]["picture"]
    assert len(seen["reloaded"]["note"]) == 1 and seen["reloaded"]["win"] is None
    phone = seen["phone"]
    assert len(phone["note"]) == 1 and phone["win"] is None and phone["opened"] and not phone["sideways"], phone
