# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P13 (`B2333`) — people and agents edit one file live, together.

The plan's tests, each driven rather than read where it can be:

  * two editors converge: two real `@codemirror/collab` editors (the bundle
    the page loads, `static/js/codeLive.js` as shipped) type at once into one
    document, are rejected when behind, rebase and end on the same text, and
    the server, replaying what they sent, holds that same text;
  * an agent's edit and a person's typing both survive: a person types into a
    file open live while an agent's `write_file` runs in the same file in the
    workstation, and the document keeps both, the agent's part named for it;
  * per-person undo: a change that came from someone else is never in this
    editor's history, so Ctrl+Z undoes only what this person typed;
  * no access means no join: another person reaches only their own
    workstation, so they never see or change this person's document;
  * a terminal write merges in: a change made on disk is diffed into the
    document, attributed to the workstation, with the typing kept.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import pathlib
import shutil
import subprocess
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.workstation_daemon import running_workstation

ROOT = pathlib.Path(__file__).resolve().parents[1]

_USERS = {
    "ann": {"admin": False, "privs": {"can_use_workstation": True}},
    "cal": {"admin": False, "privs": {"can_use_workstation": True}},
    "bob": {"admin": False, "privs": {"can_use_workstation": False}},
}


class _Auth:
    is_configured = True

    def is_admin(self, username):
        return bool(_USERS.get(username, {}).get("admin"))

    def get_privileges(self, username):
        return dict(_USERS.get(username, {}).get("privs", {}))


@pytest.fixture(autouse=True)
def _fresh_docs():
    from src import code_live
    code_live._reset_for_tests()
    yield
    code_live._reset_for_tests()


# ── the wire: CodeMirror change sets, UTF-16 positions ──────────────────────

def test_a_change_set_round_trips_in_utf16_positions():
    from src.code_live import apply_json, to_json, LiveError
    text = "a😀b\nline two\n"
    # Replace "b" (UTF-16 offset 3: the emoji is two units) with "BB", and
    # insert two lines at the end.
    changes = [3, [1, "BB"], 10, [0, "x", "y"]]
    new, edits = apply_json(text, changes)
    assert new == "a😀BB\nline two\nx\ny"
    assert edits == [(2, 3, "BB"), (len(text), len(text), "x\ny")]
    assert to_json(text, edits) == [3, [1, "BB"], 10, [0, "x", "y"]]
    with pytest.raises(LiveError) as e:          # built on another version
        apply_json(text, [4, [1, "Z"]])
    assert e.value.status == 409
    with pytest.raises(LiveError) as e:
        apply_json(text, [3, ["no"]])
    assert e.value.status == 400


def test_a_three_way_merge_keeps_both_sides():
    from src.code_live import apply_edits, merge3
    base = "one two three four\n"
    ours = "one two XX three four\n"           # a person typed
    theirs = "one four\n"                      # an agent deleted a run
    got = apply_edits(ours, merge3(base, ours, theirs))
    assert got == "one XX four\n"              # their deletion, our insertion
    base = "def f():\n    return 1\n\nx = 1\n"
    ours = "def f():\n    return 1\n\nx = 1\ny = 2\n"
    theirs = "def f():\n    return 2\n\nx = 1\n"
    assert apply_edits(ours, merge3(base, ours, theirs)) == "def f():\n    return 2\n\nx = 1\ny = 2\n"
    assert merge3(base, ours, base) == []      # nothing new on their side


# ── the document, against an in-memory workstation ──────────────────────────

class _Disk:
    """`client.read`/`client.write` over a dict, as the workstation answers."""

    def __init__(self, files):
        self.files = {k: v.encode() for k, v in files.items()}
        self.writes = 0

    async def read(self, account, path, max_bytes=0):
        from src.workstation_client import WorkstationError
        if path not in self.files:
            raise WorkstationError("not_found", "no such file")
        return {"data": self.files[path], "truncated": False}

    async def write(self, account, path, data, make_dirs=False):
        self.files[path] = bytes(data)
        self.writes += 1
        return {"path": path}


def test_a_stale_push_is_refused_and_the_pull_brings_what_was_missed():
    from src import code_live as LV

    async def go():
        disk = _Disk({"/p/a.txt": "hello\n"})
        a = await LV.join(disk, "acct", "/p/a.txt", user="ann", name="ann", client_id="ea")
        b = await LV.join(disk, "acct", "/p/a.txt", user="ann", name="ann", client_id="eb")
        assert a["version"] == b["version"] == 0 and a["text"] == "hello\n"
        assert [p["id"] for p in b["peers"]] == ["ea"]   # each sees the other
        got = await LV.push("acct", "/p/a.txt", user="ann", client_id="ea", version=0,
                            updates=[{"clientID": "ea", "changes": [5, [0, " world"], 1]}])
        assert got == {"ok": True, "version": 1, "unsaved": True}
        # B typed on version 0 too: refused, nothing applied.
        got = await LV.push("acct", "/p/a.txt", user="ann", client_id="eb", version=0,
                            updates=[{"clientID": "eb", "changes": [[0, "> "], 6]}])
        assert got == {"ok": False, "version": 1, "unsaved": True}
        pulled = await LV.pull("acct", "/p/a.txt", user="ann", client_id="eb", version=0)
        assert [u["clientID"] for u in pulled["updates"]] == ["ea"]
        # Rebased over it (the client's `receiveUpdates`), B sends again.
        got = await LV.push("acct", "/p/a.txt", user="ann", client_id="eb", version=1,
                            updates=[{"clientID": "eb", "changes": [[0, "> "], 12]}])
        assert got["ok"] is True
        doc = LV.doc_for("acct", "/p/a.txt")
        assert doc.text == "> hello world\n"
        # Ctrl+S writes it; the last one out writes and lets it go.
        await LV.save("acct", "/p/a.txt", user="ann", client_id="ea")
        assert disk.files["/p/a.txt"] == b"> hello world\n"
        await LV.leave("acct", "/p/a.txt", user="ann", client_id="ea")
        assert LV.doc_for("acct", "/p/a.txt") is not None
        await LV.leave("acct", "/p/a.txt", user="ann", client_id="eb")
        assert LV.doc_for("acct", "/p/a.txt") is None
    asyncio.run(go())


def test_a_long_pull_wakes_when_someone_else_types():
    from src import code_live as LV

    async def go():
        disk = _Disk({"/p/a.txt": "x\n"})
        await LV.join(disk, "acct", "/p/a.txt", user="ann", name="ann", client_id="ea")
        b = await LV.join(disk, "acct", "/p/a.txt", user="ann", name="ann", client_id="eb")
        first = await LV.pull("acct", "/p/a.txt", user="ann", client_id="eb", version=0)
        waiting = asyncio.create_task(LV.pull("acct", "/p/a.txt", user="ann", client_id="eb",
                                              version=0, wait_s=10, seen_peers=first["peers_sig"]))
        await asyncio.sleep(0.2)
        assert not waiting.done()
        await LV.push("acct", "/p/a.txt", user="ann", client_id="ea", version=0,
                      updates=[{"clientID": "ea", "changes": [[0, "y"], 2]}])
        got = await asyncio.wait_for(waiting, 3)
        assert [u["changes"] for u in got["updates"]] == [[[0, "y"], 2]]
        assert b["version"] == 0
    asyncio.run(go())


def test_a_terminal_write_merges_in_and_keeps_the_typing():
    from src import code_live as LV

    async def go():
        disk = _Disk({"/p/a.py": "a = 1\nb = 2\n"})
        await LV.join(disk, "acct", "/p/a.py", user="ann", name="ann", client_id="ea")
        await LV.push("acct", "/p/a.py", user="ann", client_id="ea", version=0,
                      updates=[{"clientID": "ea", "changes": [12, [0, "c = 3\n"]]}])
        disk.files["/p/a.py"] = b"a = 100\nb = 2\n"        # `sed -i` in the terminal
        doc = LV.doc_for("acct", "/p/a.py")
        assert await LV.check_disk(doc, force=True) is True
        assert doc.text == "a = 100\nb = 2\nc = 3\n"
        last = doc.log[-1]
        assert (last["clientID"], last["who"]) == ("workstation", LV.WORKSTATION)
        shown = await LV.pull("acct", "/p/a.py", user="ann", client_id="ea", version=1)
        assert [p["kind"] for p in shown["peers"]] == ["workstation"]
    asyncio.run(go())


def test_an_editor_is_its_owners_alone():
    from src import code_live as LV

    async def go():
        disk = _Disk({"/p/a.txt": "x\n"})
        await LV.join(disk, "acct", "/p/a.txt", user="ann", name="ann", client_id="ea")
        for call in (
            LV.push("acct", "/p/a.txt", user="cal", client_id="ea", version=0, updates=[]),
            LV.pull("acct", "/p/a.txt", user="cal", client_id="ea", version=0),
        ):
            with pytest.raises(LV.LiveError) as e:
                await call
            assert e.value.status == 409
        with pytest.raises(LV.LiveError) as e:
            await LV.join(disk, "acct", "/p/a.txt", user="cal", name="cal", client_id="ea")
        assert e.value.status == 403
        with pytest.raises(LV.LiveError) as e:
            await LV.join(disk, "acct", "/p/a.txt", user="ann", name="ann", client_id="no spaces")
        assert e.value.status == 400
        disk.files["/p/bin"] = b"\0\1\2"
        with pytest.raises(LV.LiveError) as e:
            await LV.join(disk, "acct", "/p/bin", user="ann", name="ann", client_id="eb")
        assert e.value.status == 415
    asyncio.run(go())


def test_typing_while_an_agents_tool_runs_is_kept_and_the_agent_is_named():
    """The person's unwritten typing goes to disk before the tool; what they
    type while it runs is held; after it, the agent's write is merged in
    around both, named for the agent, and the file holds all of it."""
    from src import code_live as LV

    async def go():
        disk = _Disk({"/p/app.py": "x = 1\ny = 2\n"})
        await LV.join(disk, "acct", "/p/app.py", user="ann", name="ann", client_id="ea")
        await LV.push("acct", "/p/app.py", user="ann", client_id="ea", version=0,
                      updates=[{"clientID": "ea", "changes": [12, [0, "z = 3\n"]]}])
        turn = await LV.agent_turn("acct", "helper", "Test writer").__aenter__()
        assert disk.files["/p/app.py"] == b"x = 1\ny = 2\nz = 3\n"   # written out first
        await LV.push("acct", "/p/app.py", user="ann", client_id="ea", version=1,
                      updates=[{"clientID": "ea", "changes": [[0, "# ann\n"], 18]}])
        disk.files["/p/app.py"] = b"x = 100\ny = 2\nz = 3\n"        # the agent's edit
        await turn.finish(["/p/app.py"])
        doc = LV.doc_for("acct", "/p/app.py")
        assert doc.text == "# ann\nx = 100\ny = 2\nz = 3\n"
        assert doc.log[-1]["who"] == "agent:helper" and doc.hold == 0
        assert disk.files["/p/app.py"].decode() == doc.text
        names = {p["name"]: p["kind"] for p in doc.peer_list("ea")}
        assert names == {"Test writer": "agent"}
    asyncio.run(go())


# ── against a real workstation: routes, access, and an agent's write ────────

@pytest.fixture
def code(tmp_path, monkeypatch):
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
        with TestClient(app) as client:   # one event loop for every request
            yield type("Code", (), {"client": client, "ws": ws})
    code_routes._vetted.clear()


def _project(who: str, files: Dict[str, str]) -> str:
    from src.agent_tools.workstation_tools import _home_path
    from src.workstation_access import workstation_for

    client, account = workstation_for(who, auth_manager=_Auth())

    async def make():
        home = await _home_path(client, account)
        root = f"{home}/projects/live"
        await client.write(account, f"{root}/.keep", b"", make_dirs=True)
        for rel, text in files.items():
            await client.write(account, f"{root}/{rel}", text.encode(), make_dirs=True)
        return root
    return asyncio.run(make())


def _read(who: str, root: str, rel: str) -> str:
    from src.workstation_access import workstation_for
    client, account = workstation_for(who, auth_manager=_Auth())

    async def go():
        got = await client.read(account, f"{root}/{rel}")
        return got["data"].decode()
    return asyncio.run(go())


def _as(who):
    return {"x-test-user": who} if who else {}


def _live(c, who, verb, root, rel, client, **extra):
    return c.post(f"/api/code/live/{verb}", headers=_as(who),
                  json={"project": root, "path": rel, "client": client, **extra})


def test_people_edit_through_the_routes_and_ctrl_s_writes_the_file(code):
    root = _project("ann", {"notes.md": "# Notes\n"})
    c = code.client
    a = _live(c, "ann", "join", root, "notes.md", "tab1")
    assert a.status_code == 200, a.text
    assert (a.json()["text"], a.json()["version"]) == ("# Notes\n", 0)
    b = _live(c, "ann", "join", root, "notes.md", "tab2").json()
    assert [p["id"] for p in b["peers"]] == ["tab1"]
    got = _live(c, "ann", "push", root, "notes.md", "tab1", version=0,
                updates=[{"clientID": "tab1", "changes": [8, [0, "- one\n"]]}],
                sel={"anchor": 14, "head": 14})
    assert got.json() == {"ok": True, "version": 1, "unsaved": True}, got.text
    pulled = _live(c, "ann", "pull", root, "notes.md", "tab2", version=0, wait_ms=0).json()
    assert [u["clientID"] for u in pulled["updates"]] == ["tab1"]
    assert pulled["peers"][0]["sel"]["head"] == 14          # tab1's cursor, for tab2 to draw
    saved = _live(c, "ann", "save", root, "notes.md", "tab2")
    assert saved.status_code == 200, saved.text
    assert _read("ann", root, "notes.md") == "# Notes\n- one\n"
    assert saved.json()["sha256"] == hashlib.sha256(b"# Notes\n- one\n").hexdigest()
    assert _live(c, "ann", "leave", root, "notes.md", "tab1").status_code == 200
    assert _live(c, "ann", "leave", root, "notes.md", "tab2").status_code == 200


def test_no_access_means_no_join(code):
    """Another person's request lands in their own workstation account: they
    never join, see or change this person's document."""
    root = _project("ann", {"secret.txt": "ann's\n"})
    c = code.client
    assert _live(c, "ann", "join", root, "secret.txt", "tab1").status_code == 200
    got = _live(c, "cal", "join", root, "secret.txt", "tab9")
    assert got.status_code in (400, 403, 404, 415), got.text
    assert "ann's" not in got.text
    got = _live(c, "cal", "push", root, "secret.txt", "tab1", version=0,
                updates=[{"clientID": "tab1", "changes": [[0, "pwned "], 6]}])
    assert got.status_code in (400, 403, 404, 409), got.text
    assert _live(c, "bob", "join", root, "secret.txt", "tab3").status_code in (401, 403)
    assert _live(c, None, "join", root, "secret.txt", "tab4").status_code in (401, 403)
    from src import code_live as LV
    docs = [d for d in LV._docs.values()]
    assert len(docs) == 1 and docs[0].text == "ann's\n"


def test_an_agents_write_and_a_persons_typing_both_survive(code):
    """The person types into `app.py` (not yet written to disk) while the chat's
    agent rewrites a line of the same file in the workstation: the document
    keeps both, the agent's change is named for it, and the file on disk
    holds both after."""
    from src.agent_tools.workstation_tools import run_in_workstation
    root = _project("ann", {"app.py": "def f():\n    return 1\n"})
    c = code.client
    _live(c, "ann", "join", root, "app.py", "tab1")
    got = _live(c, "ann", "push", root, "app.py", "tab1", version=0,
                updates=[{"clientID": "tab1", "changes": [22, [0, "\n# typed by ann"]]}])
    assert got.json()["ok"] is True
    # The agent works from the file as it was before ann's line.
    desc, result = asyncio.run(run_in_workstation(
        "edit_file", json.dumps({"path": "app.py", "old_string": "return 1",
                                 "new_string": "return 2"}),
        owner="ann", session_id="chat-1", workspace=root))
    assert not result.get("error"), result
    pulled = _live(c, "ann", "pull", root, "app.py", "tab1", version=1, wait_ms=0).json()
    from src import code_live as LV
    doc = [d for d in LV._docs.values()][0]
    assert "return 2" in doc.text and "# typed by ann" in doc.text, doc.text
    assert doc.text.count("# typed by ann") == 1
    assert pulled["updates"] and pulled["updates"][-1]["who"].startswith("agent:")
    assert any(p["kind"] == "agent" for p in pulled["peers"])
    disk = _read("ann", root, "app.py")
    assert "return 2" in disk and "# typed by ann" in disk, disk


# ── the browser's side: two real collab editors, per-person undo ────────────

_TWO = r"""
import * as cm from './cm.js';
import { createLive } from './codeLive.js';
import { readFileSync, writeFileSync } from 'node:fs';

const S = cm.state;
const start = readFileSync('start.txt', 'utf8');
// A server that does what `src/code_live.py` does: accept a push only on the
// current version, hand back what came after a version, wake waiting pulls.
const log = [];
let wake = [];
const server = async (path, init) => {
  const b = init.body;
  await new Promise((r) => setTimeout(r, Math.random() * 6));   // the network
  if (path.endsWith('/join')) return { text: start, version: 0, peers: [], color: 0 };
  if (path.endsWith('/push')) {
    if (b.version !== log.length) return { ok: false, version: log.length };
    for (const u of b.updates) log.push({ ...u, who: b.client });
    const w = wake; wake = []; w.forEach((f) => f());
    return { ok: true, version: log.length };
  }
  if (path.endsWith('/pull')) {
    if (log.length <= b.version && b.wait_ms) await new Promise((r) => { wake.push(r); setTimeout(r, 40); });
    return { updates: log.slice(b.version), version: log.length, peers: [], peers_sig: '' };
  }
  return {};
};

function editor(id) {
  let state = S.EditorState.create({ doc: start, extensions: [cm.commands.history()] });
  const view = { get state() { return state; }, dispatch: (tr) => { state = (tr.state ? tr : state.update(tr)).state; } };
  const live = createLive({
    cm, api: server, project: '/p', path: 'f.txt', clientId: id,
    onRemote: (changes) => {
      const T = S.Transaction;
      view.dispatch(state.update({ changes, annotations: [T.remote.of(true), T.addToHistory.of(false)] }));
    },
  });
  return {
    live, view,
    type(at, text) {
      const tr = state.update({ changes: { from: Math.min(at, state.doc.length), insert: text } });
      view.dispatch(tr);
      live.local(tr.changes);
    },
  };
}

const a = editor('ea');
const b = editor('eb');
await a.live.start();
await b.live.start();
for (let i = 0; i < 25; i += 1) {
  a.type(i % 3, 'a');
  b.type(1000, 'b');
  await new Promise((r) => setTimeout(r, Math.random() * 10));
}
for (let i = 0; i < 400 && (a.live.pending() || b.live.pending() || a.view.state.doc.toString() !== b.view.state.doc.toString()); i += 1) {
  await new Promise((r) => setTimeout(r, 20));
}
const converged = { a: a.view.state.doc.toString(), b: b.view.state.doc.toString() };

// Per-person undo: B types once more, A gets it as a remote change, and A's
// undo takes back A's last typing only.
const beforeUndo = a.view.state.doc.toString();
a.type(0, 'Z');
await new Promise((r) => setTimeout(r, 120));
b.type(0, 'Q');
for (let i = 0; i < 200 && (b.live.pending() || !a.view.state.doc.toString().includes('Q')); i += 1) {
  await new Promise((r) => setTimeout(r, 20));
}
const withBoth = a.view.state.doc.toString();
cm.commands.undo(a.view);
const afterUndo = a.view.state.doc.toString();
a.live.stop(); b.live.stop();
writeFileSync('out.json', JSON.stringify({ converged, log, withBoth, afterUndo, beforeUndo }));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_two_editors_converge_and_undo_is_each_persons_own(tmp_path):
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", tmp_path / "cm.js")
    shutil.copy(ROOT / "static" / "js" / "codeLive.js", tmp_path / "codeLive.js")
    start = "one 😀 two\nthree\n"
    (tmp_path / "start.txt").write_text(start, encoding="utf-8")
    (tmp_path / "run.mjs").write_text(_TWO, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    out = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    a, b = out["converged"]["a"], out["converged"]["b"]
    assert a == b
    assert a.count("a") - start.count("a") == 25 and a.count("b") - start.count("b") == 25
    # The server, given exactly what the editors sent, holds the same text.
    from src.code_live import apply_json
    text = start
    for u in out["log"]:
        text, _ = apply_json(text, u["changes"])
    assert text == out["withBoth"]
    # Undo: A's "Z" is gone, B's "Q" stays.
    assert out["withBoth"].startswith(("QZ", "ZQ"))
    assert "Q" in out["afterUndo"] and "Z" not in out["afterUndo"]


# ── wiring: the window, the routes, the agents' hook ────────────────────────

def test_the_window_goes_live_and_keeps_remote_changes_out_of_undo():
    src = (ROOT / "static" / "js" / "codeWindow.js").read_text(encoding="utf-8")
    for needle in ("import * as LV from './codeLive.js'", "_goLive(doc)", "doc.live.local(u.changes)",
                   "got = await live.start(asked ? asked.doc.toString()", "if (st && got.typed) {",
                   "T.addToHistory.of(false)", "T.remote.of(true)", "LV.peersField(_cm).field",
                   "doc.live.leave({ save: ", "return _saveLive(doc)", "cde-tab-peers"):
        assert needle in src, needle
    live = (ROOT / "static" / "js" / "codeLive.js").read_text(encoding="utf-8")
    for needle in ("C.receiveUpdates", "C.sendableUpdates", "C.getSyncedVersion", "'/api/code/live/pull'"):
        assert needle in live, needle
    entry = (ROOT / "scripts" / "codemirror" / "entry.mjs").read_text(encoding="utf-8")
    assert "export * as collab from '@codemirror/collab';" in entry
    pkg = json.loads((ROOT / "scripts" / "codemirror" / "package.json").read_text(encoding="utf-8"))
    deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
    assert deps.get("@codemirror/collab") == "6.1.1"
    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    for needle in (".cde-peer-caret", ".cde-peer-name", ".cde-peer-sel", ".cde-tab-peers"):
        assert needle in css, needle


def test_every_workstation_tool_runs_inside_the_live_documents_hold():
    src = (ROOT / "src" / "agent_tools" / "workstation_tools.py").read_text(encoding="utf-8")
    run = src[src.index("async def run_in_workstation("):]
    assert "turn = await _live_turn(st.account, owner, agent)" in run
    assert "await turn.finish(st.written)" in run
    # The hold is taken before the checkpoint (P14) and a background command
    # lets it go before it starts (`turn.finish(())`); every other tool runs
    # inside it and lets it go with what it wrote.
    assert run.index("_live_turn(") < run.index("_HANDLERS[tool](content, st)") < run.index("await turn.finish(st.written)")
    assert run.index("_live_turn(") < run.index("_checkpoint_around(st, tool, session_id, \"before\"")
    routes = (ROOT / "routes" / "code_routes.py").read_text(encoding="utf-8")
    for verb in ("join", "push", "pull", "save", "leave"):
        assert f'@router.post("/live/{verb}")' in routes, verb


# ── `B2619`: keys typed while the join is on its way ────────────────────────

_EARLY = r"""
import * as cm from './cm.js';
import { createLive } from './codeLive.js';
import { writeFileSync } from 'node:fs';

const S = cm.state;
const out = {};
for (const [name, disk, shared] of [
  ['same', 'def area(w, h):\n    return w * h\n', 'def area(w, h):\n    return w * h\n'],
  // Someone else's unsaved line is in the server's text already.
  ['moved', 'def area(w, h):\n    return w * h\n', '# theirs\ndef area(w, h):\n    return w * h\n'],
]) {
  const log = [];
  let release;
  const joined = new Promise((r) => { release = r; });
  const server = async (path, init) => {
    const b = init.body;
    if (path.endsWith('/join')) { await joined; return { text: shared, version: 0, peers: [] }; }
    if (path.endsWith('/push')) {
      if (b.version !== log.length) return { ok: false, version: log.length };
      for (const u of b.updates) log.push(u);
      return { ok: true, version: log.length };
    }
    if (path.endsWith('/pull')) { await new Promise((r) => setTimeout(r, 30)); return { updates: log.slice(b.version), version: log.length, peers: [], peers_sig: '' }; }
    return {};
  };
  let state = S.EditorState.create({ doc: disk });
  const live = createLive({ cm, api: server, project: '/p', path: 'f.py', clientId: 'e1',
    onRemote: (changes) => { state = state.update({ changes }).state; } });
  const base = state.doc.toString();
  const starting = live.start(base);
  // Keys at the end of the file before the join answers, as a person types
  // straight after opening it.
  for (const ch of '# typed') {
    const tr = state.update({ changes: { from: state.doc.length, insert: ch } });
    state = tr.state;
    live.local(tr.changes);
  }
  release();
  const got = await starting;
  if (got.typed) state = state.update({ changes: got.typed }).state;
  for (let i = 0; i < 100 && live.pending(); i += 1) await new Promise((r) => setTimeout(r, 20));
  let text = shared;
  for (const u of log) text = S.ChangeSet.fromJSON(u.changes).apply(S.Text.of(text.split('\n'))).toString();
  live.stop();
  out[name] = { editor: state.doc.toString(), server: text, typed: !!got.typed };
}
writeFileSync('out.json', JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_keys_typed_while_the_join_is_on_its_way_are_kept(tmp_path):
    """`B2619`: the editor joins the file's live document as it opens. Keys
    typed before the join answered were dropped by the live side (it had no
    document yet) and then wiped from the editor, which took the server's
    text in place of its own: the first key of a line typed straight after
    opening a file was lost, as dev's browser job saw."""
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", tmp_path / "cm.js")
    shutil.copy(ROOT / "static" / "js" / "codeLive.js", tmp_path / "codeLive.js")
    (tmp_path / "run.mjs").write_text(_EARLY, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    out = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert out["same"] == {"editor": "def area(w, h):\n    return w * h\n# typed",
                           "server": "def area(w, h):\n    return w * h\n# typed", "typed": True}
    assert out["moved"] == {"editor": "# theirs\ndef area(w, h):\n    return w * h\n# typed",
                            "server": "# theirs\ndef area(w, h):\n    return w * h\n# typed", "typed": True}
