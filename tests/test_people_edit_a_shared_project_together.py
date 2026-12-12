# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2565` — people edit a shared Code project together.

Team collaboration plan, phase 8, part 2 (the owner, 2026-12-11: *"Shared
chats, shared IDE access (on select repos/projects) etc…"*; the plan: "live
docs keyed by project and path; human presence; claims across people").
Driven against a real workstation daemon and the real routes:

  * a file of a shared project is one live document for everyone who edits
    it, keyed by the project, so the owner and an editor see each other's
    typing; anyone's own project stays keyed by their account;
  * a viewer joins and reads along, and is refused a change or a save, and
    their leaving never writes what an editor chose not to save;
  * a share taken back mid-edit stops that person and leaves the document
    working for the rest;
  * the Code window's strip names the people with a file open;
  * one person's running chat holds a file against every editor's chats, and
    the refusal says it is someone else's; an agent's tool holds and merges
    the shared documents its account edits;
  * a viewer's editor is read-only.
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import subprocess

import pytest

from tests.helpers.shared_code_project import as_, give, own_project, shared
from tests.helpers.shared_code_project import world  # noqa: F401

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _fresh():
    from src import code_claims, code_live
    code_live._reset_for_tests()
    code_claims._reset()
    yield
    code_live._reset_for_tests()
    code_claims._reset()


def _live(w, who, verb, root, rel, client, **extra):
    return w.client.post(f"/api/code/live/{verb}", headers=as_(who),
                         json={"project": root, "path": rel, "client": client, **extra})


def _hello(w):
    got = shared(w, files={"app.py": "print('hi')\n"})
    return got, f"project:{got['id']}"


# ── one document for everyone who edits it ──────────────────────────────────

def test_the_owner_and_an_editor_meet_in_one_document(world):
    from src import code_live as LV
    w = world
    got, room = _hello(w)
    give(w, got["id"], name="bob", role="editor")
    a = _live(w, "ada", "join", got["path"], "app.py", "ada1")
    assert a.status_code == 200, a.text
    b = _live(w, "bob", "join", got["path"], "app.py", "bob1")
    assert b.status_code == 200, b.text
    assert [p["name"] for p in b.json()["peers"]] == ["ada"]
    pushed = _live(w, "bob", "push", got["path"], "app.py", "bob1", version=0,
                   updates=[{"clientID": "bob1", "changes": [[0, "# bob\n"], 12]}])
    assert pushed.json()["ok"] is True, pushed.text
    pulled = _live(w, "ada", "pull", got["path"], "app.py", "ada1", version=0, wait_ms=0).json()
    assert [u["clientID"] for u in pulled["updates"]] == ["bob1"]
    saved = _live(w, "ada", "save", got["path"], "app.py", "ada1")
    assert saved.status_code == 200, saved.text
    assert (pathlib.Path(got["path"]) / "app.py").read_text() == "# bob\nprint('hi')\n"
    # Keyed by the project, read and written as its owner.
    from src.workstation_access import account_of
    doc = LV.doc_for(room, f"{got['path']}/app.py")
    assert doc is not None and doc.account == account_of("ada")
    assert LV.doc_for(account_of("bob"), f"{got['path']}/app.py") is None


def test_anyones_own_project_stays_their_own(world):
    from src import code_live as LV
    from src.workstation_access import account_of
    w = world
    root = own_project(w, "bob", {"mine.py": "x = 1\n"})
    assert _live(w, "bob", "join", root, "mine.py", "bob1").status_code == 200
    assert LV.doc_for(account_of("bob"), f"{root}/mine.py") is not None
    assert _live(w, "ada", "join", root, "mine.py", "ada1").status_code in (403, 404)


# ── a viewer reads along ─────────────────────────────────────────────────────

def test_a_viewer_reads_along_and_changes_nothing(world):
    w = world
    got, _room = _hello(w)
    give(w, got["id"], name="carol", role="viewer")
    assert _live(w, "ada", "join", got["path"], "app.py", "ada1").status_code == 200
    c = _live(w, "carol", "join", got["path"], "app.py", "car1")
    assert c.status_code == 200 and c.json()["text"] == "print('hi')\n", c.text
    _live(w, "ada", "push", got["path"], "app.py", "ada1", version=0,
          updates=[{"clientID": "ada1", "changes": [11, [0, "!"], 1]}])
    pulled = _live(w, "carol", "pull", got["path"], "app.py", "car1", version=0, wait_ms=0)
    assert [u["clientID"] for u in pulled.json()["updates"]] == ["ada1"], pulled.text
    for verb, extra in (("push", {"version": 1, "updates": [{"clientID": "car1", "changes": [[0, "x"], 13]}]}),
                        ("save", {})):
        refused = _live(w, "carol", verb, got["path"], "app.py", "car1", **extra)
        assert refused.status_code == 403, refused.text
        assert "only the people who edit it change it" in refused.json()["detail"]
    # ada leaves without saving; carol, last out, never writes ada's typing.
    assert _live(w, "ada", "leave", got["path"], "app.py", "ada1", save=False).status_code == 200
    assert _live(w, "carol", "leave", got["path"], "app.py", "car1", save=True).status_code == 200
    assert (pathlib.Path(got["path"]) / "app.py").read_text() == "print('hi')\n"


def test_a_share_taken_back_mid_edit_stops_that_person_and_no_one_else(world):
    w = world
    got, _room = _hello(w)
    shares = give(w, got["id"], name="bob", role="editor")
    assert _live(w, "ada", "join", got["path"], "app.py", "ada1").status_code == 200
    assert _live(w, "bob", "join", got["path"], "app.py", "bob1").status_code == 200
    w.client.delete(f"/api/code/projects/{got['id']}/shares/{shares[0]['id']}", headers=as_("ada"))
    assert _live(w, "bob", "pull", got["path"], "app.py", "bob1", version=0, wait_ms=0).status_code == 404
    assert _live(w, "bob", "push", got["path"], "app.py", "bob1", version=0,
                 updates=[{"clientID": "bob1", "changes": [[0, "x"], 12]}]).status_code == 404
    ok = _live(w, "ada", "push", got["path"], "app.py", "ada1", version=0,
               updates=[{"clientID": "ada1", "changes": [[0, "# ada\n"], 12]}])
    assert ok.json()["ok"] is True
    assert _live(w, "ada", "save", got["path"], "app.py", "ada1").status_code == 200
    assert (pathlib.Path(got["path"]) / "app.py").read_text() == "# ada\nprint('hi')\n"


# ── who is here ──────────────────────────────────────────────────────────────

def test_the_strip_names_the_people_with_a_file_open(world):
    w = world
    got, _room = _hello(w)
    give(w, got["id"], name="bob", role="editor")
    _live(w, "ada", "join", got["path"], "app.py", "ada1")
    _live(w, "bob", "join", got["path"], "app.py", "bob1")
    seen = w.client.get("/api/code/presence", headers=as_("bob"), params={"project": got["path"]})
    assert seen.status_code == 200, seen.text
    assert [(p["name"], p["files"], p["you"]) for p in seen.json()["people"]] == \
        [("ada", ["app.py"], False), ("bob", ["app.py"], True)]


def test_the_strip_draws_the_others_first_and_never_the_person_themself():
    script = r"""
import { stripItems } from './static/js/codePresence.js';
const got = {working: [{kind: 'lead', name: 'Apollo’s lead', doing: 'profiling', active: true}],
  people: [{name: 'ada', files: ['app.py', 'b.py'], you: false}, {name: 'bob', files: ['app.py'], you: true}]};
console.log(JSON.stringify(stripItems(got).map((i) => [i.kind, i.name, i.doing])));
"""
    out = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True,
                         text=True, cwd=str(ROOT))
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == [["person", "ada", "has app.py open and 1 more"],
                                      ["lead", "Apollo’s lead", "profiling"]]


# ── holds across people, and agents in the shared documents ─────────────────

def test_one_persons_running_chat_holds_a_file_against_every_editor(world, monkeypatch):
    from src import agent_runs, code_claims as C
    from src.workstation_access import account_of
    w = world
    got, room = _hello(w)
    give(w, got["id"], name="bob", role="editor")
    monkeypatch.setattr(agent_runs, "is_active", lambda sid: sid in {"ada-chat", "bob-chat"})
    path = f"{got['path']}/app.py"
    assert C.take(account_of("ada"), [path], "ada-chat") is None
    held = C.take(account_of("bob"), [path], "bob-chat")
    assert held == {"path": path, "session": "ada-chat", "theirs": True}
    assert "another person who edits this shared project" in C.refusal("edit_file", "app.py", theirs=True)["error"]
    assert "another of your chats" in C.refusal("edit_file", "app.py")["error"]
    # Each person's own project is still theirs alone.
    assert C.take(account_of("bob"), ["/home/bob/mine.py"], "bob-chat") is None
    assert C.take(account_of("ada"), ["/home/bob/mine.py"], "ada-chat") is None
    assert [(h["path"], h["mine"]) for h in C.held(account_of("bob"), [room])] == \
        [("/home/bob/mine.py", True), (path, False)]


def test_an_agents_tool_holds_and_merges_the_shared_documents_its_account_edits(world):
    from src import code_live as LV
    from src.workstation_access import account_of, workstation_for
    w = world
    got, room = _hello(w)
    give(w, got["id"], name="bob", role="editor")
    assert LV._shared_rooms(account_of("bob")) == [room]
    assert LV._shared_rooms(account_of("carol")) == []
    assert _live(w, "ada", "join", got["path"], "app.py", "ada1").status_code == 200
    client, bob = workstation_for("bob", auth_manager=w.am)

    async def agent_writes():
        async with LV.agent_turn(bob, "helper", "Bob’s helper") as turn:
            assert [d.path for d, _ in turn.docs] == [f"{got['path']}/app.py"]
            await client.write(bob, f"{got['path']}/app.py", b"print('hi')\nprint('bye')\n")
            await turn.finish([f"{got['path']}/app.py"])
    asyncio.run(agent_writes())
    pulled = _live(w, "ada", "pull", got["path"], "app.py", "ada1", version=0, wait_ms=0).json()
    assert [u["clientID"] for u in pulled["updates"]] == ["agent-helper"]
    assert pulled["peers"][0]["name"] == "Bob’s helper"


def test_a_viewers_editor_is_read_only():
    src = (ROOT / "static/js/codeWindow.js").read_text(encoding="utf-8")
    assert "...(_readsOnly() ? [_cm.state.EditorState.readOnly.of(true)] : [])," in src
    assert "label: `${_readsOnly() ? 'Reading' : 'Editing'} ${doc.path}`," in src
