# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2564` — a Code project is shared with people and groups.

Team collaboration plan, phase 8, part 1 (the owner, 2026-12-11: *"Shared
chats, shared IDE access (on select repos/projects) etc…"*). Driven against
a real workstation daemon (`tests/helpers/workstation_daemon.py`) with its
projects folder mounted, a real auth manager and a real database:

  * sharing moves the project out of its owner's own projects folder into a
    shared folder of its own, and the owner keeps working in it;
  * an editor works in it from their own workstation account, and the daemon
    admits that account to that folder and to no other;
  * a viewer reads it and changes nothing;
  * a stranger gets "not found", and a share taken back stops at once;
  * a group's members edit it as the group is now;
  * each share is in the access audit, and in the person's inbox;
  * the daemon checks the map it is given, reports it, and names each shared
    folder `safe.directory` for git after any entries a command set.
"""
from __future__ import annotations

import os
import pathlib
import threading
from typing import Any, Dict

import pytest

from tests.helpers.shared_code_project import as_ as _as, give as _give, read_file as _file
from tests.helpers.shared_code_project import shared as _shared, world, write_file as _write  # noqa: F401

ROOT = pathlib.Path(__file__).resolve().parents[1]


# ── sharing moves the project, and its owner keeps working in it ─────────────

def test_sharing_moves_the_project_into_a_shared_folder_of_its_own(world):
    w = world
    got = _shared(w)
    from workstation import protocol as P
    assert got["path"] == str(w.mount / P.SHARED_PROJECTS_DIR / got["path"].rsplit("/", 1)[1])
    assert got["path"].rsplit("/", 1)[1].startswith("shop-") and got["name"] == "shop"
    assert not pathlib.Path(got["was"]).exists()                      # moved, not copied
    assert (pathlib.Path(got["path"]) / "app.py").read_text() == "print('hi')\n"
    mine = _file(w, "ada", got["path"], "app.py")
    assert mine.status_code == 200 and mine.json()["text"] == "print('hi')\n", mine.text
    listed = w.client.get("/api/code/projects", headers=_as("ada")).json()["shared"]
    assert [(s["name"], s["role"]) for s in listed] == [("shop", "owner")]
    again = w.client.post("/api/code/projects/share", headers=_as("ada"), json={"project": got["path"]})
    assert again.status_code == 409


def test_an_editor_works_in_it_from_their_own_account(world):
    w = world
    got = _shared(w)
    _give(w, got["id"], name="bob", role="editor")
    seen = _file(w, "bob", got["path"], "app.py")
    assert seen.status_code == 200, seen.text
    wrote = _write(w, "bob", got["path"], "app.py", "print('bob')\n")
    assert wrote.status_code == 200, wrote.text
    assert (pathlib.Path(got["path"]) / "app.py").read_text() == "print('bob')\n"
    listed = w.client.get("/api/code/projects", headers=_as("bob")).json()["shared"]
    assert [(s["name"], s["role"], s["owner"]) for s in listed] == [("shop", "editor", "ada")]
    # The daemon admits bob's account to this folder, and carol's to none.
    from src.workstation_access import account_of
    slug = got["path"].rsplit("/", 1)[1]
    assert w.ws.system.shared_projects[slug] == (account_of("ada"), account_of("bob"))
    assert w.ws.station.resolve(account_of("bob"), got["path"]) == pathlib.Path(got["path"])
    from workstation.agentd import WorkstationError
    with pytest.raises(WorkstationError):
        w.ws.station.resolve(account_of("carol"), got["path"])


def test_a_stranger_gets_not_found_and_a_viewer_only_reads(world):
    w = world
    got = _shared(w)
    assert _file(w, "carol", got["path"], "app.py").status_code == 404
    _give(w, got["id"], name="carol", role="viewer")
    seen = _file(w, "carol", got["path"], "app.py")
    assert seen.status_code == 200 and seen.json()["text"] == "print('hi')\n", seen.text
    tree = w.client.get("/api/code/tree", headers=_as("carol"), params={"project": got["path"]})
    assert tree.status_code == 200 and "app.py" in [e["name"] for e in tree.json()["entries"]]
    for refused in (_write(w, "carol", got["path"], "app.py", "x\n"),
                    w.client.post("/api/code/term/open", headers=_as("carol"),
                                  json={"project": got["path"]})):
        assert refused.status_code == 403, refused.text
        assert "only the people who edit it change it" in refused.json()["detail"]
    assert (pathlib.Path(got["path"]) / "app.py").read_text() == "print('hi')\n"
    # Only the owner shares it on.
    on = w.client.post(f"/api/code/projects/{got['id']}/shares", headers=_as("carol"),
                       json={"name": "dave", "role": "editor"})
    assert on.status_code == 403


def test_a_share_taken_back_stops_at_once(world):
    w = world
    got = _shared(w)
    shares = _give(w, got["id"], name="bob", role="editor")
    assert _file(w, "bob", got["path"], "app.py").status_code == 200
    gone = w.client.delete(f"/api/code/projects/{got['id']}/shares/{shares[0]['id']}",
                           headers=_as("ada"))
    assert gone.status_code == 200 and gone.json()["shares"] == []
    assert _file(w, "bob", got["path"], "app.py").status_code == 404
    from src.workstation_access import account_of
    w.client.get("/api/code/projects", headers=_as("ada"))   # the map goes out with the next call
    slug = got["path"].rsplit("/", 1)[1]
    assert account_of("bob") not in w.ws.system.shared_projects[slug]


def test_a_groups_members_edit_it_as_the_group_is_now(world):
    w = world
    from src import groups
    gid = groups.create(w.am, "ada", "Shop team")["id"]
    groups.add_member(w.am, "ada", gid, "dave")
    got = _shared(w)
    _give(w, got["id"], group=gid, role="editor")
    assert _write(w, "dave", got["path"], "notes.md", "dave was here\n").status_code == 200
    assert (pathlib.Path(got["path"]) / "notes.md").read_text() == "dave was here\n"
    from src.code_projects import daemon_map
    from src.workstation_access import account_of
    slug = got["path"].rsplit("/", 1)[1]
    assert daemon_map()[slug] == [account_of("ada"), account_of("dave")]


def test_each_share_is_audited_and_reaches_the_inbox(world):
    w = world
    got = _shared(w)
    _give(w, got["id"], name="bob", role="editor")
    db = w.db()
    try:
        note = db.query(w.cdb.Notification).filter(w.cdb.Notification.kind == "share").one()
        assert note.recipient_id == w.am.account_id("bob")
        assert note.title == "ada shared the Code project shop with you as an editor"
        assert note.link == "#/code"
    finally:
        db.close()
    from src.events import access_audit_rows
    rows = [r for r in access_audit_rows() if r["action"] == "grant"]
    assert [(r["actor"], r["subject"]) for r in rows] == [("ada", "bob")], rows


# ── the daemon's half ────────────────────────────────────────────────────────

def test_the_daemon_checks_and_reports_the_map(world):
    w = world
    from src.workstation_access import account_of
    from workstation.agentd import WorkstationError
    st = w.ws.station
    for bad in ([], {"Not A Slug": []}, {"shop-1a2b3c4d": ["nobody"]}, {"shop-1a2b3c4d": "pw-x"}):
        with pytest.raises(WorkstationError) as e:
            st.config({"shared_projects": bad})
        assert e.value.code == "bad_request"
    st.config({"shared_projects": {"shop-1a2b3c4d": [account_of("ada"), account_of("ada")]}})
    assert st.settings()["shared_projects"] == {"shop-1a2b3c4d": [account_of("ada")]}
    assert (w.mount / "group" / "shop-1a2b3c4d").is_dir()


def test_git_is_told_each_shared_folder_is_safe_after_what_a_command_set(world):
    w = world
    from src.workstation_access import account_of
    st = w.ws.station
    st.config({"shared_projects": {"shop-1a2b3c4d": [account_of("bob")]}})
    folder = str(w.mount / "group" / "shop-1a2b3c4d")
    env = st._shared_git({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "credential.helper",
                          "GIT_CONFIG_VALUE_0": "x"}, account_of("bob"))
    assert env["GIT_CONFIG_COUNT"] == "3" and env["GIT_CONFIG_KEY_0"] == "credential.helper"
    assert [env["GIT_CONFIG_VALUE_1"], env["GIT_CONFIG_VALUE_2"]] == [folder, f"{folder}/*"]
    assert st._shared_git({}, account_of("carol")) == {}


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0 or os.uname().machine
                    not in ("x86_64", "aarch64"), reason="needs root on Linux to set groups")
def test_a_threads_groups_are_its_own_and_put_back():
    """The editors' group is given to one file operation's thread only."""
    from workstation.ubuntu import _thread_groups
    seen: Dict[str, Any] = {}
    before = os.getgroups()
    go, done = threading.Event(), threading.Event()

    def other():   # a thread already running, as each request's is
        go.wait(5)
        seen["other"] = os.getgroups()
        done.set()

    t = threading.Thread(target=other)
    t.start()
    _thread_groups([4242])
    try:
        assert os.getgroups() == [4242]
        go.set()
        done.wait(5)
    finally:
        _thread_groups(before)
        t.join()
    assert seen["other"] == before and os.getgroups() == before


# ── the page ─────────────────────────────────────────────────────────────────

def test_the_code_page_shares_a_project_and_a_viewer_is_told():
    src = (ROOT / "static/js/codeWindow.js").read_text(encoding="utf-8")
    assert "['Share this project…', '', () => _shareProject()]" in src
    assert "await import('./shareDialog.js')" in src
    assert "`/api/code/projects/${encodeURIComponent(s.id)}/shares`" in src
    assert "if (_readsOnly()) { _status(READ_ONLY_WORDS, 'warn'); return false; }" in src
    from src import access
    assert "project" in access.KINDS and access.LINKS["project"] == "#/code"
    assert "only the people who edit it change it" in src
