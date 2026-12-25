# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2760`, `B2762` — the person's half of a job done in the VM, under node.

The owner, 2026-12-25: *"The user can watch the job get done"* and *"It should
notify the User"*. Driven here, on the real modules:

  * the chat's `vm_work` line says where the work is and holds the door to the
    screen, or says why it can't be done there and holds none;
  * the screen comes up by itself when such a job starts, without the focus,
    never on a phone and never over a window the person minimized;
  * the VM turned off is said with the button that turns it on; *Turn off*
    names what is open in it, warns where the VM keeps nothing, and is offered
    only for a machine of the person's own;
  * a notice's link (`#/workstation`) opens the window and leaves the address
    as it was.
"""
from __future__ import annotations

import shutil

import pytest

from test_the_workstation_screen_window_js import _PREAMBLE, _window, sandbox  # noqa: F401
from test_tool_effect_surfaces_js import _make_sandbox, _run

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

#: The workstation of the screen window's shim, with a power switch.
_POWER = r"""
const power = { state: 'on', scope: 'machine', fresh: false, windows: [], terminals: 0, working: 0 };
const posted = [];
const under = globalThis.fetch;
globalThis.fetch = async (url, opts = {}) => {
  const path = String(url).split('?')[0];
  const reply = (status, body, code) => ({ ok: status < 300, status, json: async () => body,
    headers: { get: (h) => (h === 'X-Workstation-Code' ? code || null : null) } });
  if (path === '/api/workstation/power' && (opts.method || 'GET') === 'GET') return reply(200, { ...power });
  if (path === '/api/workstation/power') {
    const { action } = JSON.parse(opts.body);
    posted.push(action);
    if (power.wait) await power.wait;
    power.state = action;
    return reply(200, { ...power, done: true, sentence: action === 'on' ? 'The VM is on.' : 'The VM is off.' });
  }
  if (power.state === 'off' && /\/(screen|control)$/.test(path)) {
    return reply(409, { detail: 'Your VM is powered off. Power it on to use it.' }, 'powered_off');
  }
  return under(url, opts);
};
const look = () => { const w = mod._test.win(); return { state: w.status.dataset.state,
  status: w.statusText.textContent, off: !w.off.hidden, on: !w.powerOn.hidden, busy: !!w.powerOn.disabled,
  words: w.powerOnText.textContent, stage: !w.stage.hidden, offItem: !w.powerOff.hidden }; };
"""


def _powered(sandbox, script):  # noqa: F811
    return _window(sandbox, _POWER + script)


def test_a_vm_that_is_off_is_said_with_the_button_that_turns_it_on(sandbox):  # noqa: F811
    out = _powered(sandbox, """
        power.state = 'off';
        await open();
        const off = look();
        let go; power.wait = new Promise((r) => { go = r; });
        fire(mod._test.win().powerOn, 'click');
        await settle(10);
        const waking = look();
        fire(mod._test.win().powerOn, 'click');     // a second press asks nothing more
        go(); await settle(120);
        out({ off, waking, up: look(), posted, confirms: (globalThis.__confirms || []).length });
    """)
    assert out["off"]["state"] == "powered_off" and out["off"]["off"] and out["off"]["on"]
    assert out["off"]["status"] == "Your VM is powered off. Power it on to use it."
    assert not out["off"]["stage"] and not out["off"]["offItem"]
    assert out["waking"]["busy"] and out["waking"]["words"] == "Turning it on…"
    assert out["up"]["state"] == "up" and out["up"]["stage"] and not out["up"]["off"]
    assert out["posted"] == ["on"] and out["confirms"] == 0


def test_the_picture_from_before_it_was_off_is_not_shown_as_its_screen(sandbox):  # noqa: F811
    out = _powered(sandbox, """
        await open();
        fire(mod._test.win().powerOff, 'click'); await settle(40);
        const real = globalThis.fetch;
        globalThis.fetch = (url, o) => (String(url).startsWith('/api/workstation/screen')
          ? new Promise(() => {}) : real(url, o));     // it is on, and its first picture is slow
        fire(mod._test.win().powerOn, 'click'); await settle(40);
        const w = mod._test.win();
        out({ state: look().state, stage: look().stage, old: !w.img.hidden, words: !w.empty.hidden });
    """)
    assert out == {"state": "checking", "stage": True, "old": False, "words": True}


def test_turning_it_off_asks_first_and_names_what_is_open(sandbox):  # noqa: F811
    out = _powered(sandbox, """
        Object.assign(power, { windows: ['notes.txt - Mousepad'], terminals: 2, working: 1 });
        await open(); await settle(40);
        const item = look().offItem;
        globalThis.__confirmAnswer = false;
        fire(mod._test.win().powerOff, 'click'); await settle(40);
        const afterNo = { ...look(), posted: posted.slice() };
        globalThis.__confirmAnswer = true;
        fire(mod._test.win().powerOff, 'click'); await settle(40);
        out({ item, afterNo, after: look(), posted, asked: globalThis.__confirms });
    """)
    assert out["item"] is True
    assert out["afterNo"]["state"] == "up" and out["afterNo"]["posted"] == []
    asked = out["asked"][0]
    assert asked["opts"]["title"] == "Turn off your VM?" and not asked["opts"]["danger"]
    assert "“notes.txt - Mousepad”, 2 terminals, 1 running command" in asked["message"]
    assert "unsaved there is lost" in asked["message"] and "are kept" in asked["message"]
    assert out["posted"] == ["off"] and out["after"]["state"] == "powered_off" and out["after"]["off"]


def test_a_vm_that_starts_from_its_image_says_what_turning_it_off_erases(sandbox):  # noqa: F811
    out = _powered(sandbox, """
        power.fresh = true; globalThis.__confirmAnswer = false;
        await open(); await settle(40);
        fire(mod._test.win().powerOff, 'click'); await settle(40);
        out({ asked: globalThis.__confirms[0] });
    """)
    assert out["asked"]["opts"]["danger"] is True
    assert "erased" in out["asked"]["message"] and "are kept" not in out["asked"]["message"]


def test_a_desktop_on_a_shared_system_offers_no_power_off(sandbox):  # noqa: F811
    out = _powered(sandbox, """
        power.scope = 'desktop';
        await open(); await settle(40);
        out(look());
    """)
    assert out["state"] == "up" and out["offItem"] is False


@pytest.mark.parametrize("page,opens", [
    ("globalThis.innerWidth = 1400; globalThis.matchMedia = () => ({ matches: false });", True),
    ("globalThis.innerWidth = 390; globalThis.matchMedia = () => ({ matches: false });", False),
    ("globalThis.innerWidth = 1400; globalThis.matchMedia = () => ({ matches: true });", False),
])
def test_the_screen_comes_up_by_itself_where_there_is_room_and_takes_no_focus(sandbox, page, opens):  # noqa: F811
    out = _powered(sandbox, page + """
        const typing = document.createElement('textarea'); typing.focus();
        const came = mod.showWork(); await settle(40);
        out({ came, open: !!mod._test.win(), kept: document.activeElement === typing });
    """)
    assert out == {"came": opens, "open": opens, "kept": True}


def test_a_window_the_person_minimized_stays_minimized(sandbox):  # noqa: F811
    out = _powered(sandbox, """
        globalThis.innerWidth = 1400; globalThis.matchMedia = () => ({ matches: false });
        await open(); Modals.minimize(ID);
        const came = mod.showWork(); await settle(30);
        out({ came, still: Modals.isMinimized(ID) });
    """)
    assert out == {"came": False, "still": True}


def test_a_notices_link_opens_the_window_and_leaves_the_address(sandbox):  # noqa: F811
    out = _powered(sandbox, """
        const went = [];
        globalThis.location = { hash: '#/workstation', pathname: '/', search: '' };
        globalThis.history = { state: null, replaceState: (_s, _t, url) => { went.push(url); globalThis.location.hash = ''; } };
        fireWindow('hashchange', { oldURL: 'http://x/#chat-1' });
        await settle(30);
        const first = !!mod._test.win();
        globalThis.location.hash = '#chat-2';
        fireWindow('hashchange');
        out({ first, went });
    """)
    assert out["first"] is True and len(out["went"]) == 1


# ── the chat's line ──────────────────────────────────────────────────────────

_NOTES = """
import { document } from './shim.js';
import { renderAgentNote } from './agentStops.js';
const box = document.createElement('div');
const draw = (e) => { const n = renderAgentNote(box, { type: 'vm_work', fresh: true, ...e });
  const b = n.querySelector('[data-open-workstation-screen]');
  return { state: n.getAttribute('data-state'), text: n.textContent, button: b ? b.textContent : null }; };
console.log(JSON.stringify(EVENTS.map(draw)));
"""


def test_the_chat_says_where_the_work_is_and_holds_the_door_only_when_there_is_something_to_watch(tmp_path):
    import json

    from src.vm_request import SAID
    from test_background_work_dock_js import _SHIM

    events = [{"state": "watch", "text": SAID["watch"]}, {"state": "asks", "text": SAID["asks"]},
              {"state": "blocked", "text": "The workstation is switched off by your admin. <b>x</b>"},
              {"state": "ended", "text": SAID["ended"]}]
    box = _make_sandbox(tmp_path, ROOT / "static" / "js" / "agentStops.js", _SHIM, {})
    got = _run(box, "", _NOTES.replace("EVENTS", json.dumps(events)))
    assert [g["button"] for g in got] == ["Watch in the VM", "Watch in the VM", None, None]
    assert [g["state"] for g in got] == ["watch", "asks", "blocked", "ended"]
    assert got[2]["text"].endswith("<b>x</b>"), "the reason is text, never markup"


# ── the switch in the person's own hands, over HTTP ──────────────────────────

@pytest.fixture
def pressed(tmp_path, monkeypatch):
    """The routes, a VM host behind them, and who is asking."""
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    from routes import workstation_routes as wr
    from src import auth_helpers, workstation_access as wa, workstation_power as wp
    from src.workstation_client import WorkstationClient, account_for
    from tests.helpers.vm_fleet import HOST_TOKEN, vm_host

    who = {"name": "ada", "person": True}
    told = []
    monkeypatch.setattr(wr, "require_user", lambda request: who["name"])
    monkeypatch.setattr(auth_helpers, "request_is_a_person", lambda request: who["person"])
    monkeypatch.setattr(wp, "_tell", lambda *a: told.append(a))
    wp._seen_up.clear()
    with vm_host(tmp_path / "vm") as (fleet, url):
        monkeypatch.setattr(wa, "workstation_for",
                            lambda owner, **_kw: (WorkstationClient(url, HOST_TOKEN), account_for(owner)))
        monkeypatch.setattr(wr.wa, "workstation_for", wa.workstation_for)

        async def sync(client):
            return await client.health()
        monkeypatch.setattr(wa, "sync_config", sync)
        app = FastAPI()
        app.include_router(wr.setup_workstation_routes())
        yield TestClient(app), who, fleet, told


def test_a_person_turns_their_own_vm_off_and_on(pressed):
    http, _who, fleet, told = pressed
    assert http.get("/api/workstation/power").json()["state"] == "off"
    assert http.post("/api/workstation/power", json={"action": "on"}).json()["sentence"] == "The VM is on."
    now = http.get("/api/workstation/power").json()
    assert (now["state"], now["scope"], now["fresh"]) == ("on", "machine", False)
    off = http.post("/api/workstation/power", json={"action": "off"}).json()
    assert off["done"] and off["state"] == "off" and off["held"]
    seen = http.get("/api/workstation/screen")
    assert seen.status_code == 409 and seen.headers["X-Workstation-Code"] == "powered_off"
    assert "powered off" in seen.json()["detail"]
    assert told == [], "a person is not sent a notice of their own press"
    assert len(fleet.running_accounts()) == 0


def test_the_switch_is_a_persons_press_and_names_nobody_else(pressed):
    http, who, fleet, _told = pressed
    from src.workstation_client import account_for
    http.post("/api/workstation/power", json={"action": "on"})
    who["name"] = "bob"
    http.post("/api/workstation/power", json={"action": "off", "account": "ada", "person": "ada"})
    assert fleet.running_accounts() == [account_for("ada")]
    who["person"] = False
    assert http.post("/api/workstation/power", json={"action": "off"}).status_code == 403
    who["person"] = True
    assert http.post("/api/workstation/power", json={"action": "restart"}).status_code == 400


def test_the_agents_own_bridge_is_kept_off_the_persons_switch():
    """`app_api` runs as the owner; the agent's switch is `computer`'s, with its checks."""
    import asyncio
    import json as _json

    from src.tools.system import do_app_api
    got = asyncio.run(do_app_api(_json.dumps({"action": "call", "method": "POST", "path": "/api/workstation/power",
                                              "body": {"action": "off"}}), owner="ada"))
    assert got.get("exit_code") == 1 or got.get("error"), got
