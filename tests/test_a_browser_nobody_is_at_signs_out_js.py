# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2740`, the page's half: `static/js/idleSignOut.js` driven under node on a
clock of its own, and the admin's menu for it (`static/js/admin.js`) on the
card's own markup.

The server can't see a person, so the page says when there is one, and only for
a press, a click, a tap, a scroll or a moved pointer. It asks at most once a
minute however many tabs are open, warns a minute ahead, and goes to the
sign-in page at the limit.
"""
import json
import shutil
from pathlib import Path

import pytest

from test_tool_effect_surfaces_js import _DOM, _run  # noqa: E402
from tests.helpers.js_source import js_function

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "static" / "js" / "idleSignOut.js"
ADMIN_JS = ROOT / "static" / "js" / "admin.js"
INDEX = ROOT / "static" / "index.html"

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

# A browser with two tabs' worth of the few things the module touches: one
# localStorage, one clock, and per tab a window, a document and its timers.
_WORLD = r"""
let t = 1_800_000_000_000;
const timers = [];
let ids = 0;
globalThis.setTimeout = (fn, ms) => { timers.push({ id: ++ids, at: t + ms, fn }); return ids; };
globalThis.setInterval = (fn, ms) => { timers.push({ id: ++ids, at: t + ms, fn, every: ms }); return ids; };
globalThis.clearTimeout = globalThis.clearInterval = (id) => {
  const i = timers.findIndex((x) => x.id === id); if (i >= 0) timers.splice(i, 1);
};
const flush = async () => { for (let i = 0; i < 20; i++) await Promise.resolve(); };
async function pass(ms) {
  const end = t + ms;
  for (;;) {
    const next = timers.filter((x) => x.at <= end).sort((a, b) => a.at - b.at)[0];
    if (!next) break;
    t = Math.max(t, next.at);
    if (next.every) next.at += next.every; else timers.splice(timers.indexOf(next), 1);
    next.fn(); await flush();
  }
  t = end; await flush();
}
const MIN = 60_000;
const store = new Map();
globalThis.localStorage = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, v) };
class Target {
  constructor() { this.l = {}; }
  addEventListener(e, fn) { (this.l[e] ||= []).push(fn); }
  fire(e, ev = {}) { (this.l[e] || []).forEach((fn) => fn(ev)); }
}
const sent = [];
let answer = () => ({ status: 200, ok: true, json: async () => ({ ok: true, idle_seconds: 15 * 60 }) });
globalThis.fetch = async (url) => { sent.push([url, t]); return answer(url); };
const beats = () => sent.filter(([u]) => u === '/api/auth/activity').length;
const { startIdleSignOut } = await import('./idleSignOut.js');
function tab(minutes = 15) {
  const said = { warned: 0, calmed: 0, left: 0, notice: null };
  globalThis.window = new Target();
  globalThis.document = Object.assign(new Target(), { hidden: false });
  const w = globalThis.window, d = globalThis.document;
  const idle = startIdleSignOut({ minutes, now: () => t, leave: () => { said.left++; },
    warn: (msg, opts) => { said.warned++; said.notice = [msg, opts]; }, calm: () => { said.calmed++; } });
  return { said, w, d, idle };
}
"""


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("idle")
    shutil.copy(MODULE, tmp / "idleSignOut.js")
    return lambda script: _run(tmp, _WORLD, script)


def test_nobody_there_is_warned_then_signed_out(world):
    out = world("""
        const a = tab();
        await pass(13 * MIN); const early = { ...a.said, notice: null };
        await pass(1.5 * MIN); const warned = { ...a.said };
        await pass(MIN);
        console.log(JSON.stringify({ early, warned: [warned.warned, warned.left, warned.notice[0], warned.notice[1].action],
          left: a.said.left, beats: beats(), logout: sent.filter(([u]) => u === '/api/auth/logout').length }));
    """)
    assert out["early"] == {"warned": 0, "calmed": 0, "left": 0, "notice": None}
    assert out["warned"][:2] == [1, 0] and "signed out in a minute" in out["warned"][2]
    assert out["warned"][3] == "Stay signed in"
    assert out["left"] == 1 and out["logout"] == 1
    assert out["beats"] == 1, "opening the page was the only sign of a person"


def test_a_person_working_stays_and_is_told_of_once_a_minute(world):
    out = world("""
        const a = tab();
        for (let i = 0; i < 40 * 60; i++) { await pass(1000); a.w.fire(['keydown','pointermove','wheel'][i % 3]); }
        console.log(JSON.stringify({ ...a.said, notice: null, beats: beats() }));
    """)
    assert out["left"] == 0 and out["warned"] == 0
    assert 38 <= out["beats"] <= 41


def test_the_notices_button_or_a_moved_mouse_keeps_them_in(world):
    out = world("""
        const a = tab();
        await pass(14.2 * MIN);
        a.said.notice[1].onAction(); await flush();
        const kept = { calmed: a.said.calmed, beats: beats() };
        await pass(14.2 * MIN); const second = a.said.warned;
        a.w.fire('pointermove'); await pass(5 * MIN);
        console.log(JSON.stringify({ kept, second, left: a.said.left, calmed: a.said.calmed }));
    """)
    assert out == {"kept": {"calmed": 1, "beats": 2}, "second": 2, "left": 0, "calmed": 2}


def test_the_last_press_of_a_burst_reaches_the_server(world):
    """Pressed 50 seconds after the last beat: it goes out when the minute is up."""
    out = world("""
        const a = tab();
        await pass(50_000); a.w.fire('keydown'); const during = beats();
        await pass(11_000);
        console.log(JSON.stringify([during, beats()]));
    """)
    assert out == [1, 2]


def test_two_tabs_are_one_person(world):
    out = world("""
        const a = tab(), b = tab();
        const opened = beats();
        for (let i = 0; i < 30; i++) { await pass(MIN); a.w.fire('pointerdown'); }
        console.log(JSON.stringify({ opened, left: [a.said.left, b.said.left], warned: b.said.warned, beats: beats() }));
    """)
    assert out["left"] == [0, 0] and out["warned"] == 0
    assert out["beats"] - out["opened"] <= 31


def test_a_laptop_that_wakes_up_past_the_limit_is_not_somebody_who_stayed(world):
    out = world("""
        const a = tab();
        t += 60 * MIN;                      // asleep: no timer ran
        a.w.fire('pointermove'); await flush();
        console.log(JSON.stringify([a.said.left, beats()]));
    """)
    assert out == [1, 1]


def test_working_inside_the_desktops_frame_counts(world):
    out = world("""
        const a = tab();
        const inside = Object.assign(new Target(), { document: {} });
        a.d.fire('load', { target: { tagName: 'IFRAME', contentWindow: inside } });
        a.d.fire('load', { target: { tagName: 'IFRAME', get contentWindow() { throw new Error('cross-origin'); } } });
        for (let i = 0; i < 30; i++) { await pass(MIN); inside.fire('keydown'); }
        console.log(JSON.stringify(a.said.left));
    """)
    assert out == 0


def test_off_means_off_and_a_new_limit_reaches_an_open_page(world):
    out = world("""
        answer = () => ({ status: 200, ok: true, json: async () => ({ ok: true, idle_seconds: 0 }) });
        const a = tab(0);
        await pass(3 * 24 * 60 * MIN); const off = { ...a.said, notice: null };
        answer = () => ({ status: 200, ok: true, json: async () => ({ ok: true, idle_seconds: 900 }) });
        a.w.fire('keydown'); await flush();
        await pass(16 * MIN);
        console.log(JSON.stringify([off.left, off.warned, a.said.left]));
    """)
    assert out == [0, 0, 1]


def test_a_session_ended_elsewhere_goes_to_the_sign_in_page_and_no_answer_does_not(world):
    out = world("""
        const a = tab();
        await flush();
        answer = () => { throw new Error('offline'); };
        await pass(2 * MIN); a.w.fire('keydown'); await flush(); const offline = a.said.left;
        answer = () => ({ status: 401, ok: false, json: async () => ({}) });
        await pass(2 * MIN); a.w.fire('keydown'); await flush();
        console.log(JSON.stringify([offline, a.said.left, sent.filter(([u]) => u === '/api/auth/logout').length]));
    """)
    assert out == [0, 1, 0]


def _registration_card() -> str:
    html = INDEX.read_text(encoding="utf-8")
    at = html.index('id="adm-sessionIdle"')
    start = html.rindex('<div class="admin-card">', 0, at)
    return html[start:html.index("<!-- `B2552`", at)]


def test_the_admins_menu_asks_for_the_password_and_shows_what_was_kept(tmp_path):
    src = ADMIN_JS.read_text(encoding="utf-8")
    (tmp_path / "dom.js").write_text(_DOM)
    out = _run(tmp_path, "\n".join([
        "import { installDom, installHtmlParsing } from './dom.js';",
        "const document = installDom(); installHtmlParsing();",
        f"document.body.innerHTML = {json.dumps(_registration_card())};",
        "const el = (id) => document.getElementById(id);",
        "async function readRefusal(res, fb) { const b = await res.json(); return { sentence: b.detail || fb }; }",
        "let kept = 1440; const put = [];",
        "globalThis.fetch = async (url, opts = {}) => {",
        "  if (url === '/api/auth/policy') return { ok: true, json: async () => ({ session_idle_minutes: kept }) };",
        "  const body = JSON.parse(opts.body); put.push([url, opts.method, body]);",
        "  if (body.password !== 'right') return { ok: false, status: 403, json: async () => ({ detail: \"That password isn't right\" }) };",
        "  kept = body.minutes; return { ok: true, json: async () => ({ ok: true, minutes: kept }) };",
        "};",
        "let sessionIdleNow = ''; let signInPolicyTurn = 0; let require2faStateTurn = 0;",
        "function showSessionIdle(minutes) " + js_function(src, "function showSessionIdle"),
        "async function loadSessionIdle() " + js_function(src, "async function loadSessionIdle"),
        "function initSessionIdle() " + js_function(src, "function initSessionIdle"),
        "const tick = () => new Promise((r) => setTimeout(r, 0));",
        "const menu = el('adm-sessionIdle'), pw = el('adm-require2faPassword'), msg = el('adm-require2faMsg');",
        "const choose = async (v, p) => { pw.value = p; menu.value = v; menu.dispatchEvent({ type: 'change' }); await tick(); await tick();",
        "  return [menu.value, msg.textContent, pw.value]; };",
        "initSessionIdle(); await loadSessionIdle();",
        "",
    ]), """
        const out = { offers: menu.options.map((o) => o.value), now: menu.value };
        out.none = await choose('15', ''); out.asked = put.length;
        out.wrong = await choose('15', 'nope');
        out.right = await choose('15', 'right');
        out.put = put[put.length - 1];
        out.never = await choose('0', 'right');
        kept = 45; await loadSessionIdle(); out.other = [menu.value, menu.options.map((o) => o.textContent).pop()];
        console.log(JSON.stringify(out));
    """)
    assert "15" in out["offers"] and "0" in out["offers"] and out["now"] == "1440"
    assert out["none"][0] == "1440" and "password first" in out["none"][1] and out["asked"] == 0
    assert out["wrong"][0] == "1440" and "isn't right" in out["wrong"][1]
    assert out["right"][0] == "15" and out["right"][1].startswith("Saved") and out["right"][2] == ""
    assert out["put"] == ["/api/auth/session-idle", "PUT", {"minutes": 15, "password": "right"}]
    assert out["never"][0] == "0" and out["other"] == ["45", "After 45 minutes"]


@pytest.mark.parametrize("reply_first", [True, False], ids=["read-before-change", "read-after-change"])
@pytest.mark.parametrize("action", ["idle-empty", "idle-wrong", "idle-saved", "2fa-empty"])
@pytest.mark.parametrize("required", [False, True], ids=["2fa-off", "2fa-on"])
def test_a_policy_read_keeps_newer_password_feedback(tmp_path, reply_first, action, required):
    src = ADMIN_JS.read_text(encoding="utf-8")
    (tmp_path / "dom.js").write_text(_DOM)
    setup = "\n".join([
        "import { installDom, installHtmlParsing } from './dom.js';",
        "const document = installDom(); installHtmlParsing();",
        f"document.body.innerHTML = {json.dumps(_registration_card())};",
        "const el = (id) => document.getElementById(id);",
        "let sessionIdleNow = ''; let signInPolicyTurn = 0; let require2faStateTurn = 0;",
        "const uiModule = { styledConfirm: async () => true };",
        "async function readRefusal(res, fb) { const d = await res.json(); return { sentence: d.detail || fb }; }",
        "const put = []; let release; let hold = true;",
        "globalThis.fetch = async (url, opts = {}) => {",
        "  if (url === '/api/auth/policy') return { ok: true, json: async () => ({ session_idle_minutes: 1440 }) };",
        "  if (!opts.method) return { ok: true, json: async () => { if (hold) await new Promise(r => { release = r; }); return { enabled: required, without_2fa: ['ada'] }; } };",
        "  const body = JSON.parse(opts.body); put.push([url, body]);",
        "  return body.password === 'right' ? { ok: true, json: async () => ({ minutes: body.minutes }) } : { ok: false, json: async () => ({ detail: \"That password isn't right\" }) };",
        "};",
        "async function loadRequire2fa() " + js_function(src, "async function loadRequire2fa"),
        "function initRequire2fa() " + js_function(src, "function initRequire2fa"),
        "function showSessionIdle(minutes) " + js_function(src, "function showSessionIdle"),
        "async function loadSessionIdle() " + js_function(src, "async function loadSessionIdle"),
        "function initSessionIdle() " + js_function(src, "function initSessionIdle"),
        "const tick = () => new Promise(r => setTimeout(r, 0));",
        "initRequire2fa(); initSessionIdle(); await loadSessionIdle();",
    ])
    script = f"const replyFirst = {json.dumps(reply_first)}, action = {json.dumps(action)}, required = {json.dumps(required)};" + r"""
        const pending = loadRequire2fa(); await tick();
        if (replyFirst) { release(); await pending; }
        const pw = el('adm-require2faPassword'), menu = el('adm-sessionIdle'), msg = el('adm-require2faMsg');
        pw.value = action === 'idle-wrong' ? 'wrong' : action === 'idle-saved' ? 'right' : '';
        if (action === '2fa-empty') { const t=el('adm-require2faToggle'); t.checked=!t.checked; t.dispatchEvent({type:'change'}); }
        else { menu.value='15'; menu.dispatchEvent({type:'change'}); }
        await tick(); await tick();
        const feedback = msg.textContent;
        if (!replyFirst) { release(); await pending; }
        const result = { feedback, after:msg.textContent, value:menu.value, toggle:el('adm-require2faToggle').checked, puts:put.length, password:pw.value };
        hold=false; await loadRequire2fa(); result.fresh=msg.textContent;
        console.log(JSON.stringify(result));
    """
    out = _run(tmp_path, setup, script)
    expected = "That password isn't right" if action == "idle-wrong" else "Saved. Everyone starts from now." if action == "idle-saved" else "Type your password first."
    assert out["feedback"] == expected
    assert out["after"] == expected
    assert out["value"] == ("15" if action == "idle-saved" else "1440")
    assert out["puts"] == (1 if action in {"idle-wrong", "idle-saved"} else 0)
    assert out["toggle"] is required
    assert out["password"] == ("wrong" if action == "idle-wrong" else "")
    assert "second factor" in out["fresh"], "a new passive read still updates its own status"


@pytest.mark.parametrize("during_save", [False, True], ids=["read-before-save", "read-during-save"])
def test_a_late_read_keeps_a_successful_second_factor_change(tmp_path, during_save):
    src = ADMIN_JS.read_text(encoding='utf-8')
    (tmp_path / 'dom.js').write_text(_DOM)
    setup = '\n'.join([
        "import { installDom, installHtmlParsing } from './dom.js';",
        "const document = installDom(); installHtmlParsing();",
        f"document.body.innerHTML = {json.dumps(_registration_card())};",
        "const el = id => document.getElementById(id); let signInPolicyTurn = 0; let require2faStateTurn = 0;",
        "const uiModule = { styledConfirm: async () => true };",
        "async function readRefusal() { return { sentence: 'Refused' }; }",
        f"const during={json.dumps(during_save)}; let reads=0, release, finishPut; const put=[];",
        "globalThis.fetch = async (url, opts={}) => {",
        "  if (opts.method) { put.push(JSON.parse(opts.body)); return {ok:true,json:async()=>{if(during)await new Promise(r=>{finishPut=r;});return {enabled:true,sessions_ended:2};}}; }",
        "  if (++reads === 1) return {ok:true,json:async()=>{ await new Promise(r=>{release=r;}); return {enabled:false,without_2fa:['ada']}; }};",
        "  return {ok:true,json:async()=>({enabled:true,without_2fa:[]})};",
        "};",
        "async function loadRequire2fa() " + js_function(src, 'async function loadRequire2fa'),
        "function initRequire2fa() " + js_function(src, 'function initRequire2fa'),
        "const tick=()=>new Promise(r=>setTimeout(r,0));",
    ])
    out = _run(tmp_path, setup, """
        initRequire2fa(); let old; if(!during){old=loadRequire2fa(); await tick();}
        const toggle=el('adm-require2faToggle'), pw=el('adm-require2faPassword'), msg=el('adm-require2faMsg');
        pw.value='right'; toggle.checked=true; toggle.dispatchEvent({type:'change'});
        await tick(); if(during){old=loadRequire2fa(); await tick(); finishPut();}
        await tick(); await tick(); const saved=msg.textContent;
        release(); await old;
        console.log(JSON.stringify({saved,after:msg.textContent,enabled:toggle.checked,password:pw.value,put}));
    """)
    assert out['saved'] == 'Everyone has a second factor. 2 sessions ended.'
    assert out['after'] == out['saved']
    assert out['enabled'] is True and out['password'] == ''
    assert out['put'] == [{'enabled': True, 'password': 'right'}]
