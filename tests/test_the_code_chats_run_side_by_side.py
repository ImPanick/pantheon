# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2438` — several of the Code window's agent chats run at once.

Panick (2026-12-06): "multiple-chats to multiple-actions in parallel in the
IDE". The plan for two agents touching one file was part of the ask.

What it was: one agent chat in the Code window. A second run in the same
project could only come from another tab, and nothing stopped two runs
writing one file over each other, or an undo in one chat taking back what
the other had written.

What it is:

  * lanes (`static/js/codeLanes.js`): a strip of tabs over the chat panel,
    each tab a whole chat with its own run, + for another, up to six;
  * a hold per file (`src/code_claims.py`): the first running chat to write
    a file holds it until its run ends, and another chat's `write_file` of
    a file it never read is refused before anything is written, with words
    that send its agent to read it first or edit it in place. `B2591` (the
    owner, 2026-12-19: *"LLM + LLM + Human coding all at once"*): its
    `edit_file`, `apply_patch` and a `write_file` after reading it go ahead
    and are merged with the other chat's work
    (`tests/test_two_models_and_a_person_edit_one_file.py`);
  * an undo, a redo or "back to before this message" in one lane leaves the
    files only the other lanes' chats wrote, and those they share with it
    (`keep_sessions`, `code_checkpoints.split_kept`);
  * one chat is open in one lane.

Driven where it can be: the holds and the restore run through the real
`run_in_workstation` and routes against a real workstation daemon, and the
lanes run under node with a stand-in page.
"""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.workstation_daemon import running_workstation

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"
CHAT = (JS / "codeChat.js").read_text(encoding="utf-8")
LANES = (JS / "codeLanes.js").read_text(encoding="utf-8")
WINDOW = (JS / "codeWindow.js").read_text(encoding="utf-8")
node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

_USERS = {"ann": {"admin": False, "privs": {"can_use_workstation": True}},
          "cal": {"admin": False, "privs": {"can_use_workstation": True}}}


class _Auth:
    is_configured = True

    def is_admin(self, username):
        return False

    def get_privileges(self, username):
        return dict(_USERS.get(username, {}).get("privs", {}))


# ── the holds, on their own ──────────────────────────────────────────────────

@pytest.fixture
def running(monkeypatch):
    """The chats whose runs are going, as `agent_runs` would say."""
    from src import agent_runs, code_claims
    live = set()
    monkeypatch.setattr(agent_runs, "is_active", lambda sid: sid in live)
    code_claims._reset()
    yield live
    code_claims._reset()


def test_the_first_running_chat_holds_what_it_writes(running):
    from src import code_claims as C
    running.update({"a", "b"})
    assert C.take("ann", ["/p/x.py", "/p/y.py"], "a") is None
    assert C.take("ann", ["/p/x.py"], "a") is None, "a chat is never held off its own files"
    assert C.take("ann", ["/p/z.py", "/p/y.py"], "b") == {"path": "/p/y.py", "session": "a"}
    # All or none: the refused write took nothing.
    assert [h["path"] for h in C.held("ann")] == ["/p/x.py", "/p/y.py"]
    # Another person, or another account, is never held by ann's chats.
    assert C.take("cal", ["/p/x.py"], "b") is None
    # When a's run ends its holds lapse by themselves.
    running.discard("a")
    assert C.take("ann", ["/p/y.py"], "b") is None
    assert {h["session"] for h in C.held("ann")} == {"b"}


def test_a_writer_with_no_run_of_its_own_neither_holds_nor_is_held(running):
    from src import code_claims as C
    running.add("a")
    assert C.take("ann", ["/p/x.py"], "a") is None
    assert C.take("ann", ["/p/x.py"], "child-1") is None, "a fleet child is its parent's helper"
    assert C.take("ann", ["/p/x.py"], None) is None and C.take("ann", [], "a") is None
    assert [h["session"] for h in C.held("ann")] == ["a"]


def test_a_patch_names_its_files_and_the_refusal_says_what_to_do():
    from src import code_claims as C
    patch = ("*** Begin Patch\n*** Update File: src/a.py\n@@\n-x\n+y\n"
             "*** Add File: docs/new.md\n+hi\n*** Delete File: old.txt\n"
             "*** Update File: src/a.py\n@@\n-y\n+z\n*** End Patch\n")
    assert C.patch_paths(patch) == ["src/a.py", "docs/new.md", "old.txt"]
    assert C.patch_paths("") == [] and C.patch_paths(None) == []
    r = C.refusal("edit_file", "src/a.py")
    assert r["exit_code"] == 1
    assert r["error"].startswith("edit_file: src/a.py is being changed by another of your chats")
    # `B2591`: what to do is read it first, or edit it in place.
    assert "Nothing was written" in r["error"]
    assert "read_file" in r["error"] and "edit_file, which keeps their work" in r["error"]


def test_which_files_an_undo_leaves_to_the_other_chats():
    from src.code_checkpoints import split_kept
    who = {
        "mine.py": [{"agent": "Code chat", "session": "a"}],
        "theirs.py": [{"agent": "Code chat", "session": "b"}],
        "both.py": [{"agent": "Code chat", "session": "a"}, {"agent": "Code chat", "session": "b"}],
        "by-hand.py": [],
    }
    changed = ["mine.py", "theirs.py", "both.py", "by-hand.py", "unlogged.py"]
    assert split_kept(changed, who, ["b"]) == {
        "restore": ["mine.py", "by-hand.py", "unlogged.py"], "kept": ["theirs.py"], "shared": ["both.py"]}
    assert split_kept(changed, who, ["", "nobody"])["restore"] == changed


# ── driven: the tools and the restore, on a real workstation ─────────────────

@pytest.fixture
def code(tmp_path, monkeypatch, running):
    import core.auth
    import routes.code_routes as code_routes
    import src.settings as S
    from workstation import protocol as P

    monkeypatch.setattr(core.auth, "AuthManager", _Auth)
    monkeypatch.delenv(P.URL_ENV, raising=False)
    monkeypatch.delenv(P.TOKEN_ENV, raising=False)
    values: Dict[str, Any] = {}
    real = S.get_setting
    monkeypatch.setattr(S, "get_setting",
                        lambda key, default=None: values[key] if key in values else real(key, default))
    code_routes._vetted.clear()
    with running_workstation(tmp_path) as ws:
        values.update({"workstation_enabled": True, "workstation_url": ws.url,
                       "workstation_token": ws.token, "workstation_sudo": False})
        app = FastAPI()
        app.state.auth_manager = _Auth()

        @app.middleware("http")
        async def _who(request, call_next):
            request.state.current_user = request.headers.get("x-test-user")
            return await call_next(request)

        app.include_router(code_routes.setup_code_routes())
        yield type("Code", (), {"client": TestClient(app), "running": running})
    code_routes._vetted.clear()


def _project(who: str, files: Dict[str, str]) -> str:
    from src.agent_tools.workstation_tools import _home_path
    from src.workstation_access import workstation_for
    client, account = workstation_for(who, auth_manager=_Auth())

    async def make():
        home = await _home_path(client, account)
        root = f"{home}/projects/lanes"
        await client.write(account, f"{root}/.keep", b"", make_dirs=True)
        for rel, text in files.items():
            await client.write(account, f"{root}/{rel}", text.encode(), make_dirs=True)
        return root
    return asyncio.run(make())


def _run(who, tool, content, root, session):
    from src.agent_tools.workstation_tools import run_in_workstation
    return asyncio.run(run_in_workstation(tool, content, owner=who, session_id=session, workspace=root))[1]


def _cat(who, root, rel):
    from src.workstation_access import workstation_for
    client, account = workstation_for(who, auth_manager=_Auth())

    async def go():
        return (await client.exec(account, f"cat -- {rel} 2>/dev/null || echo MISSING", cwd=root))["stdout"]
    return asyncio.run(go())


def test_another_running_chats_blind_write_to_a_held_file_is_refused(code):
    root = _project("ann", {"a.py": "a = 0\n", "b.py": "b = 0\n"})
    code.running.update({"lane-1", "lane-2"})
    got = _run("ann", "write_file", "a.py\na = 1\n", root, "lane-1")
    assert not got.get("error"), got
    # lane-2 never read a.py, so its whole new text would replace lane-1's.
    refused = _run("ann", "write_file", "a.py\na = 2\n", root, "lane-2")
    assert refused.get("exit_code") == 1, refused
    assert "a.py is being changed by another of your chats" in refused["error"], refused
    assert _cat("ann", root, "a.py") == "a = 1\n"
    # `B2591`. An edit or a patch changes the text as it stands, so it goes
    # ahead beside lane-1 and says who else is on the file.
    edited = _run("ann", "edit_file", json.dumps({"path": "a.py", "old_string": "a = 1",
                                                  "new_string": "a = 2"}), root, "lane-2")
    assert not edited.get("error"), edited
    assert "also being changed by another of your chats" in edited.get("note", ""), edited
    patched = _run("ann", "apply_patch", "*** Begin Patch\n*** Update File: b.py\n@@\n-b = 0\n+b = 2\n"
                   "*** Update File: a.py\n@@\n-a = 2\n+a = 3\n*** End Patch\n", root, "lane-2")
    assert not patched.get("error"), patched
    assert _cat("ann", root, "a.py") == "a = 3\n"
    assert _cat("ann", root, "b.py") == "b = 2\n"
    # Once lane-1's run has ended, lane-2 may write it whole.
    code.running.discard("lane-1")
    assert not _run("ann", "write_file", "a.py\na = 4\n", root, "lane-2").get("error")
    assert _cat("ann", root, "a.py") == "a = 4\n"


def test_an_undo_in_one_lane_leaves_the_other_lanes_files(code):
    root = _project("ann", {"a.py": "a0\n", "b.py": "b0\n", "c.py": "c0\n"})
    c = code.client
    start = c.post("/api/code/checkpoints", headers={"x-test-user": "ann"},
                   json={"project": root, "session": "lane-1", "message": 1}).json()["checkpoint"]["id"]
    code.running.update({"lane-1", "lane-2"})
    assert not _run("ann", "write_file", "a.py\na1\n", root, "lane-1").get("error")
    assert not _run("ann", "write_file", "c.py\nc1\n", root, "lane-1").get("error")
    assert not _run("ann", "write_file", "b.py\nb2\n", root, "lane-2").get("error")
    code.running.discard("lane-1")
    assert not _run("ann", "write_file", "c.py\nc2\n", root, "lane-2").get("error")
    back = c.post("/api/code/checkpoints/restore", headers={"x-test-user": "ann"},
                  json={"project": root, "to": start, "session": "lane-1", "revert_message": 1,
                        "keep_sessions": ["lane-2"]})
    assert back.status_code == 200, back.text
    body = back.json()
    assert body["paths"] == ["a.py"] and body["kept"] == ["b.py"] and body["shared"] == ["c.py"]
    assert _cat("ann", root, "a.py") == "a0\n"
    assert _cat("ann", root, "b.py") == "b2\n" and _cat("ann", root, "c.py") == "c2\n"
    # With no other lanes, the same undo puts every file back, as before.
    whole = c.post("/api/code/checkpoints/restore", headers={"x-test-user": "ann"},
                   json={"project": root, "to": start})
    assert whole.status_code == 200, whole.text
    assert "kept" not in whole.json()
    assert [_cat("ann", root, f) for f in ("a.py", "b.py", "c.py")] == ["a0\n", "b0\n", "c0\n"]
    for bad in ({"keep_sessions": "lane-2"}, {"keep_sessions": ["x" * 121]}, {"keep_sessions": [""]},
                {"keep_sessions": ["s"] * 33}, {"keep_sessions": ["lane-2"], "paths": ["a.py"]}):
        got = c.post("/api/code/checkpoints/restore", headers={"x-test-user": "ann"},
                     json={"project": root, "to": start, **bad})
        assert got.status_code == 400, (bad, got.text)


def test_the_hold_is_taken_before_anything_is_written_or_recorded():
    src = (ROOT / "src" / "agent_tools" / "workstation_tools.py").read_text(encoding="utf-8")
    body = src[src.index("async def run_in_workstation"):]
    hold = body.index("refused = await _held_by_another(st, tool, content, session_id)")
    assert hold < body.index("await _live_turn(") < body.index("await _checkpoint_around(st, tool, session_id, \"before\"")
    assert '_HELD_TOOLS = frozenset({"write_file", "edit_file", "apply_patch"})' in src


# ── the lanes, under node ────────────────────────────────────────────────────

LANES_SCRIPT = r"""
class El {
  constructor(tag) { this.tag = tag; this.children = []; this.attrs = {}; this.hidden = false; this.handlers = {};
    this.className = ''; this.textContent = ''; this.style = { setProperty() {} };
    const self = this;
    this.classList = { toggle(c, on) { const s = new Set(self.className.split(' ').filter(Boolean)); if (on) s.add(c); else s.delete(c); self.className = [...s].join(' '); } }; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  appendChild(c) { this.children.push(c); return c; }
  append(...cs) { for (const c of cs) this.children.push(c); }
  addEventListener(t, f) { this.handlers[t] = f; }
  remove() { this.removed = true; }
  set textContent(v) { this._t = v; if (v === '') this.children = []; }
  get textContent() { return this._t; }
}
globalThis.document = { createElement: (t) => new El(t) };
const store = {};
globalThis.localStorage = { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = v; } };
store['pantheon-code-lanes:/p'] = JSON.stringify({ chats: ['s-2', 's-2', '', 's-3'], front: 2 });

const L = await import('./codeLanes.js');
const made = [];
function fake(o) {
  const me = { o, sid: '', busy: false, shown: false, w: 400, strip: 0, destroyed: false, node: new El('div') };
  me.chat = {
    node: me.node,
    session: () => me.sid, project: () => '', busy: () => me.busy, title: () => me.sid || 'New chat',
    isShown: () => me.shown, show: () => { me.shown = true; }, hide: () => { me.shown = false; },
    toggle: () => { me.shown = !me.shown; }, focus() {}, width: () => me.w, setWidth: (w) => { me.w = w; },
    mountStrip: () => { me.strip += 1; }, setProject: async () => {}, openChat: async (sid) => { me.sid = sid; o.onState(); },
    destroy: () => { me.destroyed = true; }, model: () => 'm', models: () => [], undo() {}, redo() {},
    askAboutSelection() {}, handOver() {},
  };
  made.push(me);
  return me.chat;
}
const statuses = [];
const shown = [];
const lanes = L.createCodeLanes({ status: (t) => statuses.push(t), onShown: (on) => shown.push(on), choose: async () => 'close' }, fake);
const out = {};
out.read = [L.readLanes({ chats: ['a', 'a', 7, 'b', 'c', 'd', 'e', 'f'], front: 9 }), L.readLanes(null), L.readLanes({ chats: ['a'], front: 1 })];
out.tabs = [L.laneTab({ title: 'Fix', busy: true }), L.laneTab({ title: '', unseen: true }), L.laneTab({ title: 'X' })];
out.firstIsLane = made[0].o.lane;
await lanes.newLane();
out.noProject = statuses.slice();
await lanes.setProject('/p');
out.restored = made.filter((m) => !m.destroyed).map((m) => [m.sid, m.o.lane]);
out.front = made.findIndex((m) => m.strip > 0 && m === made.filter((x) => !x.destroyed)[2]);
const [one, two, three] = made.filter((m) => !m.destroyed);
one.sid = 's-1';
out.others = one.o.otherSessions();
out.claimOwn = one.o.claimChat('s-9');
out.claimOther = one.o.claimChat('s-2');
out.afterClaimFrontIsTwo = two.strip >= 1;
// A lane out of sight that finishes is marked.
two.busy = true; three.o.onState();
three.o.onState();
lanes.show();
out.shownAfterShow = [one.shown, two.shown, three.shown];
two.busy = false;
await lanes.newLane();
out.count = made.filter((m) => !m.destroyed).length;
for (let i = 0; i < 4; i += 1) await lanes.newLane();
out.capped = statuses[statuses.length - 1];
out.atCap = made.filter((m) => !m.destroyed).length;
// Onshown only from the lane in front.
shown.length = 0;
one.o.onShown(true);
out.backShown = shown.slice();
out.saved = JSON.parse(store['pantheon-code-lanes:/p']);
// Another project: the lanes past the first go.
await lanes.setProject('/q');
out.afterSwitch = made.filter((m) => !m.destroyed).length;
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def lanes(tmp_path_factory):
    d = tmp_path_factory.mktemp("code-lanes")
    shutil.copy(JS / "codeLanes.js", d / "codeLanes.js")
    # The lanes are driven with a stand-in chat; the real one is not loaded.
    (d / "codeChat.js").write_text("export function createCodeChat() { throw new Error('not here'); }\n",
                                   encoding="utf-8")
    (d / "run.mjs").write_text(LANES_SCRIPT, encoding="utf-8")
    got = subprocess.run([shutil.which("node"), "run.mjs"], cwd=d, capture_output=True, text=True, timeout=30)
    assert got.returncode == 0, got.stderr
    return json.loads(got.stdout)


@node
def test_saved_lanes_and_tabs_read_back_sensibly(lanes):
    r = lanes
    assert r["read"][0] == {"chats": ["a", "b", "c", "d", "e"], "front": 0}
    assert r["read"][1] == {"chats": [], "front": 0}
    assert r["read"][2] == {"chats": ["a"], "front": 1}
    assert r["tabs"] == [{"text": "Fix", "label": "Fix, working"},
                         {"text": "New chat", "label": "New chat, finished"},
                         {"text": "X", "label": "X"}]


@node
def test_a_project_opens_its_lanes_again_and_each_keeps_its_own_chat(lanes):
    r = lanes
    assert r["firstIsLane"] is False, "the first lane keeps the project's current chat"
    assert r["noProject"] == ["Open a project first: the agent works in its folder."]
    assert r["restored"] == [["", False], ["s-2", True], ["s-3", True]]
    assert r["others"] == ["s-2", "s-3"]
    assert r["claimOwn"] is True and r["claimOther"] is False, "a chat open in another lane is not opened twice"
    assert r["afterClaimFrontIsTwo"] is True
    assert r["shownAfterShow"] == [False, True, False], "only the lane in front is open"


@node
def test_lanes_are_capped_and_belong_to_their_project(lanes):
    r = lanes
    assert r["count"] == 4 and r["atCap"] == 6
    assert r["capped"] == "Up to 6 chats can run side by side."
    assert r["backShown"] == [], "a lane out of sight does not open or close the panel"
    assert r["saved"]["chats"][:2] == ["s-2", "s-3"]
    assert r["afterSwitch"] == 1


def test_each_lane_is_a_whole_chat_wired_to_the_strip():
    assert "import { createCodeLanes } from './codeLanes.js';" in WINDOW
    assert "_chat = createCodeLanes({" in WINDOW and "createCodeChat(" not in WINDOW
    assert "['New agent chat beside this one', '', () => _chat && _chat.newLane()]" in WINDOW
    assert "import { createCodeChat } from './codeChat.js';" in LANES
    # A lane past the first never moves the project's current chat.
    assert CHAT.count("if (!opts.lane) c.current =") == 2
    assert "_sid = opts.lane ? '' : (c.current || '');" in CHAT
    assert "if (sid && opts.claimChat && !opts.claimChat(sid)) { pick.value = _sid; return; }" in CHAT
    assert "pick.addEventListener('change', () => { _pickChat(pick.value); });" in CHAT
    for part in ("session: () => _sid", "busy: () => _busy", "openChat: (sid) =>", "mountStrip: (el) =>"):
        assert part in CHAT, part


def test_undo_redo_and_revert_tell_the_server_which_chats_to_leave():
    keep = CHAT[CHAT.index("function _keep()"):CHAT.index("function _sayKept")]
    assert "opts.otherSessions" in keep and "keep_sessions: others" in keep
    assert len(re.findall(r"/api/code/checkpoints/restore', \{ method: 'POST', body: \{[^}]*\.\.\._keep\(\) \}", CHAT)) == 2
    assert CHAT.count("_sayKept(got);") == 2


def test_the_strip_is_drawn_in_the_theme():
    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    for sel in (".cde-lanes-strip", ".cde-lane", ".cde-lane-go", ".cde-lane-dot", ".cde-lane-x",
                ".cde-lane-add", ".cde-chat-kept"):
        assert sel in css, sel
    assert "prefers-reduced-motion" in css[css.index(".cde-lanes-strip"):]
