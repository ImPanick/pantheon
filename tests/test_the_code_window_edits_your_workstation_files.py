# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P2 (`B2321`) — the Code window reads and writes a project folder
in the person's own workstation, through `/api/code/*` (`routes/code_routes.py`).

Driven, not read (`Law 20`): the real routes through `TestClient`, against a
real workstation daemon (`tests/helpers/workstation_daemon.py`) whose homes are
folders under the test's tmp directory. What is pinned, and why each is a
defect if it breaks:

  * a file opens with its text and a fingerprint, and a save with that
    fingerprint lands — the editor's whole round trip;
  * a save over a file that changed since it was opened is refused with the
    new fingerprint, and a save over a file that was deleted says it is gone —
    the agent and the terminal write the same files, and a silent overwrite of
    their work is the one thing an editor beside them must never do;
  * two people never see each other's projects, even by naming the folder
    outright — users are separate (`Law 4`);
  * a path cannot climb out of the project, and a private folder such as
    `.ssh` is never opened;
  * new file, new folder, rename and delete do what they say, and refuse to
    clobber what is there;
  * find in files and quick open answer from the project, with paths written
    from the project's folder, so a click opens the file;
  * the editor's settings are checked before they are stored — a stored value
    the editor cannot read would break it on every device the person uses.
"""
from __future__ import annotations

import asyncio
import hashlib
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.workstation_daemon import running_workstation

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
        client = TestClient(app)
        yield type("Code", (), {"client": client, "ws": ws})
    code_routes._vetted.clear()


def _project(who: str, files: Dict[str, str]) -> str:
    """A project in `who`'s workstation, `projects/demo`, holding `files`."""
    from src.agent_tools.workstation_tools import _home_path
    from src.workstation_access import workstation_for

    client, account = workstation_for(who, auth_manager=_Auth())

    async def make():
        home = await _home_path(client, account)
        root = f"{home}/projects/demo"
        await client.write(account, f"{root}/.keep", b"", make_dirs=True)
        for rel, text in files.items():
            await client.write(account, f"{root}/{rel}", text.encode(), make_dirs=True)
        return home, root
    home, root = asyncio.run(make())
    return root


def _as(who):
    return {"x-test-user": who}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def test_a_file_opens_and_saves_with_its_fingerprint(code):
    root = _project("ann", {"src/main.py": "print('hi')\n"})
    c = code.client
    tree = c.get("/api/code/tree", params={"project": root}, headers=_as("ann")).json()
    names = [(e["name"], e["type"]) for e in tree["entries"]]
    assert ("src", "dir") in names and names[0][1] == "dir"   # folders first
    sub = c.get("/api/code/tree", params={"project": root, "path": "src"}, headers=_as("ann")).json()
    assert [e["name"] for e in sub["entries"]] == ["main.py"]

    got = c.get("/api/code/file", params={"project": root, "path": "src/main.py"}, headers=_as("ann"))
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["text"] == "print('hi')\n" and body["binary"] is False
    assert body["sha256"] == _sha("print('hi')\n")

    saved = c.post("/api/code/file", headers=_as("ann"), json={
        "project": root, "path": "src/main.py", "text": "print('bye')\n", "base": body["sha256"]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["sha256"] == _sha("print('bye')\n")
    again = c.get("/api/code/file", params={"project": root, "path": "src/main.py"}, headers=_as("ann")).json()
    assert again["text"] == "print('bye')\n"


def test_a_save_over_a_changed_or_deleted_file_is_refused_with_what_is_there_now(code):
    root = _project("ann", {"a.txt": "one\n"})
    c = code.client
    opened = c.get("/api/code/file", params={"project": root, "path": "a.txt"}, headers=_as("ann")).json()
    # The terminal (or the agent) writes the file meanwhile.
    c.post("/api/code/file", headers=_as("ann"), json={"project": root, "path": "a.txt", "text": "two\n"})
    refused = c.post("/api/code/file", headers=_as("ann"), json={
        "project": root, "path": "a.txt", "text": "mine\n", "base": opened["sha256"]})
    assert refused.status_code == 409
    detail = refused.json()["detail"]
    assert detail["sha256"] == _sha("two\n") and detail["gone"] is False
    assert "changed" in detail["message"]
    # Nothing was overwritten.
    now = c.get("/api/code/file", params={"project": root, "path": "a.txt"}, headers=_as("ann")).json()
    assert now["text"] == "two\n"
    # Keep mine: saved over theirs, with their fingerprint as the base.
    kept = c.post("/api/code/file", headers=_as("ann"), json={
        "project": root, "path": "a.txt", "text": "mine\n", "base": detail["sha256"]})
    assert kept.status_code == 200

    deleted = c.post("/api/code/entry", headers=_as("ann"), json={"project": root, "action": "delete", "path": "a.txt"})
    assert deleted.status_code == 200, deleted.text
    gone = c.post("/api/code/file", headers=_as("ann"), json={
        "project": root, "path": "a.txt", "text": "mine\n", "base": _sha("mine\n")})
    assert gone.status_code == 409 and gone.json()["detail"]["gone"] is True


def test_two_saves_at_once_from_the_same_text_are_one_save_and_one_409(code):
    """Two windows on one file: the second is told, not written over the first."""
    import httpx
    root = _project("ann", {"b.txt": "one\n"})

    async def both():
        transport = httpx.ASGITransport(app=code.client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            return await asyncio.gather(*(c.post("/api/code/file", headers=_as("ann"), json={
                "project": root, "path": "b.txt", "text": text, "base": _sha("one\n")})
                for text in ("left\n", "right\n")))

    came = asyncio.run(both())
    assert sorted(r.status_code for r in came) == [200, 409], [r.text for r in came]
    [saved] = [r for r in came if r.status_code == 200]
    now = code.client.get("/api/code/file", params={"project": root, "path": "b.txt"}, headers=_as("ann")).json()
    assert now["sha256"] == saved.json()["sha256"]


def test_two_people_never_see_each_others_projects(code):
    anns = _project("ann", {"secret.py": "KEY = 1\n"})
    _project("cal", {"cal.py": "x = 1\n"})
    c = code.client
    for path, params in (("/api/code/tree", {"project": anns}),
                         ("/api/code/file", {"project": anns, "path": "secret.py"})):
        r = c.get(path, params=params, headers=_as("cal"))
        assert r.status_code in (403, 404), r.text
        assert "KEY" not in r.text
    r = c.post("/api/code/file", headers=_as("cal"), json={"project": anns, "path": "secret.py", "text": "pwned"})
    assert r.status_code in (403, 404)
    assert c.get("/api/code/file", params={"project": anns, "path": "secret.py"},
                 headers=_as("ann")).json()["text"] == "KEY = 1\n"
    # Without the workstation privilege there is nothing to open at all.
    assert c.get("/api/code/tree", params={"project": anns}, headers=_as("bob")).status_code == 403
    # And nobody signed in reaches none of it.
    assert c.get("/api/code/tree", params={"project": anns}).status_code in (401, 403)


@pytest.mark.parametrize("bad", ["../../etc/passwd", "/etc/passwd", "src/../../x"])
def test_a_path_cannot_climb_out_of_the_project(code, bad):
    root = _project("ann", {"ok.txt": "ok\n"})
    r = code.client.get("/api/code/file", params={"project": root, "path": bad}, headers=_as("ann"))
    assert r.status_code == 400, r.text


def test_a_private_folder_is_never_opened(code):
    from src.agent_tools.workstation_tools import _home_path
    from src.workstation_access import workstation_for
    root = _project("ann", {"ok.txt": "ok\n"})
    client, account = workstation_for("ann", auth_manager=_Auth())
    home = asyncio.run(_home_path(client, account))
    asyncio.run(client.write(account, f"{home}/.ssh/id_ed25519", b"PRIVATE", make_dirs=True))
    c = code.client
    r = c.get("/api/code/tree", params={"project": f"{home}/.ssh"}, headers=_as("ann"))
    assert r.status_code in (403, 404) and "PRIVATE" not in r.text
    # Nor through a project that is the home itself.
    r = c.get("/api/code/file", params={"project": home, "path": ".ssh/id_ed25519"}, headers=_as("ann"))
    assert r.status_code in (403, 404) and "PRIVATE" not in r.text
    assert c.get("/api/code/file", params={"project": root, "path": "ok.txt"}, headers=_as("ann")).status_code == 200


def test_new_rename_and_delete_do_what_they_say_and_never_clobber(code):
    root = _project("ann", {"keep.txt": "keep\n"})
    c = code.client
    post = lambda body: c.post("/api/code/entry", headers=_as("ann"), json={"project": root, **body})  # noqa: E731
    assert post({"action": "new_folder", "path": "pkg/sub"}).status_code == 200
    assert post({"action": "new_file", "path": "pkg/sub/mod.py"}).status_code == 200
    assert post({"action": "new_file", "path": "keep.txt"}).status_code == 409   # already there
    assert c.get("/api/code/file", params={"project": root, "path": "keep.txt"}, headers=_as("ann")).json()["text"] == "keep\n"
    assert post({"action": "rename", "path": "pkg/sub/mod.py", "to": "keep.txt"}).status_code == 409
    moved = post({"action": "rename", "path": "pkg/sub/mod.py", "to": "pkg/mod.py"})
    assert moved.status_code == 200, moved.text
    names = [e["name"] for e in c.get("/api/code/tree", params={"project": root, "path": "pkg"},
                                      headers=_as("ann")).json()["entries"]]
    assert names == ["sub", "mod.py"]
    assert post({"action": "delete", "path": "pkg"}).status_code == 200
    names = [e["name"] for e in c.get("/api/code/tree", params={"project": root}, headers=_as("ann")).json()["entries"]]
    assert "pkg" not in names and "keep.txt" in names
    # The project itself is not renamed or deleted from inside it.
    assert post({"action": "delete", "path": ""}).status_code == 400
    assert post({"action": "launch", "path": "x"}).status_code == 400


def test_find_in_files_and_quick_open_answer_from_the_project(code):
    root = _project("ann", {"src/app.py": "def needle():\n    return 1\n", "README.md": "no match\n",
                            "docs/guide.md": "the needle is here\n"})
    c = code.client
    found = c.post("/api/code/search", headers=_as("ann"), json={"project": root, "action": "text", "query": "needle"})
    assert found.status_code == 200, found.text
    hits = {(m["path"], m["line"]) for m in found.json()["matches"]}
    assert hits == {("src/app.py", 1), ("docs/guide.md", 1)}
    inside = c.post("/api/code/search", headers=_as("ann"),
                    json={"project": root, "action": "text", "query": "needle", "path": "src"}).json()
    assert {m["path"] for m in inside["matches"]} == {"src/app.py"}
    files = c.post("/api/code/search", headers=_as("ann"), json={"project": root, "action": "files"}).json()["files"]
    assert {"src/app.py", "README.md", "docs/guide.md"} <= set(files)
    # The watch answers for the project too.
    w = c.post("/api/code/watch", headers=_as("ann"), json={"project": root, "wait_ms": 0})
    assert w.status_code == 200, w.text
    assert w.json()["path"] == "" and "next" in w.json()


def test_a_binary_file_is_not_opened_as_text_but_can_be_shown(code):
    root = _project("ann", {})
    from src.workstation_access import workstation_for
    client, account = workstation_for("ann", auth_manager=_Auth())
    png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    asyncio.run(client.write(account, f"{root}/logo.png", png))
    c = code.client
    as_text = c.get("/api/code/file", params={"project": root, "path": "logo.png"}, headers=_as("ann")).json()
    assert as_text["binary"] is True and as_text["text"] is None
    as_bytes = c.get("/api/code/file", params={"project": root, "path": "logo.png", "as": "bytes"},
                     headers=_as("ann")).json()
    import base64
    assert base64.b64decode(as_bytes["data_b64"]) == png


def test_the_editors_settings_are_checked_before_they_are_stored():
    from routes.code_routes import DEFAULT_SETTINGS, checked_settings
    assert checked_settings(None) == DEFAULT_SETTINGS
    s = checked_settings({"keymap": "vim", "font_size": 18, "word_wrap": True,
                          "recent_projects": ["/home/ann/projects/a", "/home/ann/projects/a"]})
    assert s["keymap"] == "vim" and s["font_size"] == 18 and s["word_wrap"] is True
    assert s["recent_projects"] == ["/home/ann/projects/a"]
    assert s["minimap"] is DEFAULT_SETTINGS["minimap"]
    for bad in ({"keymap": "nano"}, {"font_size": 99}, {"font_size": True}, {"word_wrap": "yes"},
                {"recent_projects": ["relative/path"]}, {"recent_projects": ["/a"] * 11},
                {"colour": "red"}, ["vim"]):
        with pytest.raises(ValueError):
            checked_settings(bad)


def test_the_settings_go_through_the_persons_own_prefs(tmp_path, monkeypatch):
    import routes.prefs_routes as prefs_routes
    from tests.helpers.signed_in import MEMBER, as_person
    monkeypatch.setattr(prefs_routes, "PREFS_FILE", str(tmp_path / "prefs.json"))
    app = as_person(FastAPI(), MEMBER)
    app.include_router(prefs_routes.setup_prefs_routes())
    c = TestClient(app)
    ok = c.put("/api/prefs/code_editor", json={"value": {"keymap": "emacs", "tab_size": 2}})
    assert ok.status_code == 200, ok.text
    stored = c.get("/api/prefs/code_editor").json()["value"]
    assert stored["keymap"] == "emacs" and stored["tab_size"] == 2 and stored["line_numbers"] is True
    bad = c.put("/api/prefs/code_editor", json={"value": {"tab_size": 40}})
    assert bad.status_code == 400 and "tab_size" in bad.json()["detail"]
    assert c.get("/api/prefs/code_editor").json()["value"]["tab_size"] == 2
