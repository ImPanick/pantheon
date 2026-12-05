# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P19 (`B2433`): Pantheon's own folders are no project, and no
person and no agent opens or changes them through any route.

The owner, 2026-12-05: *"Pantheon's system routing was displayed instead of
just the project"* and *"someone can DEFINITELY fuck their own platform up if
Pantheon's system itself isnt 'ignored' from user file discovery in project
setups"*. Each route is tried here: discovery, the folder picker, binding a
workspace, the file tree and files, the live documents, the terminal's folder
and the agents' file tools, by plain path, by `..`, by a different case and
through a symlink. A project's own `.pantheon/` folder stays the person's.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from fastapi import HTTPException

from src import system_paths as SP
from src import tool_execution as TE

ROOT = Path(__file__).resolve().parents[1]


# ── in a home: the state Pantheon keeps for a person ───────────────────────

@pytest.mark.parametrize("path", [
    "/home/ann/.local/share/pantheon",
    "/home/ann/.local/share/pantheon/checkpoints/site/pending.json",
    "/home/ann/.cache/pantheon/repomap",
    "/home/ann/.cache/pantheon-run/cwd",
    "/home/ann/.pantheon-workstation",
    "/home/ann/.pantheon-starting-points/x",
    "/home/ann/.pantheon-tests.ab12/report.xml",
    "/home/ann/projects/site/../../.local/share/pantheon/x",   # climbs back in
    "a/../.local/share/pantheon",                               # relative
    "~/.cache/pantheon-run",                                    # from the home
    "/home/ann/.LOCAL/Share/Pantheon/x",                        # another case
    "C:\\Users\\ann\\.cache\\pantheon\\x",                      # Windows
])
def test_pantheons_state_in_a_home_is_caught(path):
    assert SP.in_home_state(path)
    assert TE._is_sensitive_path(path.replace("/", os.sep))


@pytest.mark.parametrize("path", [
    "/home/ann/projects/site/.pantheon/rules.md",   # a project's own folder
    "/home/ann/projects/pantheon/src/app.py",       # a clone of Pantheon is a project
    "/home/ann/.local/share/pantheon-notes",
    "/home/ann/.cache/pip",
    "/home/ann/projects/site/index.html",
])
def test_a_persons_own_files_are_not_caught(path):
    assert not SP.in_home_state(path)


def test_the_workstation_says_what_the_folder_is():
    from src.agent_tools.workstation_tools import _sensitive, _sensitive_message
    assert _sensitive("/home/ann/.local/share/pantheon/checkpoints")
    said = _sensitive_message("/home/ann/.local/share/pantheon/checkpoints")
    assert "one of Pantheon's own folders" in said and "projects folder" in said
    # `.ssh` keeps the wording the host gives for it.
    assert "sensitive directory" in _sensitive_message("/home/ann/.ssh/id_ed25519")


# ── on this machine: the install and its stores ────────────────────────────

@pytest.fixture
def host(tmp_path, monkeypatch):
    app = tmp_path / "app"
    data = app / "data"
    for d in (app / "core", app / "routes", data / "projects" / "ann" / "site",
              data / "chroma", data / "uploads"):
        d.mkdir(parents=True)
    (app / "core" / "app.py").write_text("x")
    (data / "projects" / "ann" / "site" / "index.html").write_text("<p>")
    import src.constants
    import src.runtime_paths
    monkeypatch.setattr(src.runtime_paths, "get_app_root", lambda: str(app))
    monkeypatch.setattr(src.constants, "DATA_DIR", str(data))
    return app


def test_the_install_is_pantheons_own(host):
    data = host / "data"
    assert SP.in_install(str(host / "core" / "app.py"))
    assert SP.in_install(str(host))
    assert SP.in_install(str(data / "chroma" / "x.bin"))
    assert not SP.in_install(str(data / "projects" / "ann" / "site"))
    assert not SP.in_install(str(data / "uploads"))
    assert SP.holds_install(str(host.parent))


def test_no_folder_of_pantheons_is_bound_as_a_project(host):
    data = host / "data"
    for folder in (host, host / "core", host.parent, data, data / "chroma", data / "uploads"):
        assert SP.project_refusal(str(folder)), folder
        assert TE.vet_workspace(str(folder)) is None, folder
    site = data / "projects" / "ann" / "site"
    assert SP.project_refusal(str(site)) is None
    assert TE.vet_workspace(str(site)) == os.path.realpath(site)


def test_the_agents_file_tools_refuse_the_install(host, monkeypatch):
    monkeypatch.setattr(TE, "get_active_workspace", lambda: None)
    monkeypatch.setattr(TE, "_tool_path_roots", lambda: [str(host.parent)])
    with pytest.raises(ValueError, match="one of Pantheon's own folders"):
        TE._resolve_tool_path(str(host / "core" / "app.py"))
    with pytest.raises(ValueError, match="one of Pantheon's own folders"):
        TE._resolve_tool_path(str(host / "data" / "projects" / ".." / ".." / "core"))
    site = host / "data" / "projects" / "ann" / "site"
    assert TE._resolve_tool_path(str(site / "index.html")) == os.path.realpath(site / "index.html")


def test_a_symlink_from_a_workspace_into_the_install_is_refused(host):
    site = host / "data" / "projects" / "ann" / "site"
    (site / "link").symlink_to(host / "core")
    with pytest.raises(ValueError, match="one of Pantheon's own folders"):
        TE._resolve_tool_path_in_workspace(str(site), "link/app.py")
    with pytest.raises(ValueError, match="one of Pantheon's own folders"):
        TE._resolve_tool_path_in_workspace(str(site), "../../../../core/app.py")
    assert TE._resolve_tool_path_in_workspace(str(site), "index.html").endswith("index.html")


def test_a_symlink_into_a_homes_pantheon_state_is_refused(tmp_path):
    state = tmp_path / ".local" / "share" / "pantheon"
    state.mkdir(parents=True)
    site = tmp_path / "projects" / "site"
    site.mkdir(parents=True)
    (site / "notes").symlink_to(state)
    with pytest.raises(ValueError):
        TE._resolve_tool_path_in_workspace(str(site), "notes/pending.json")


def test_search_and_listing_leave_the_install_out(host):
    assert TE._hidden_from_search(str(host / "core" / "app.py"))
    assert not TE._hidden_from_search(str(host / "data" / "projects" / "ann" / "site" / "index.html"))
    src = (ROOT / "src/agent_tools/filesystem_tools.py").read_text(encoding="utf-8")
    assert "if in_install(os.path.realpath(entry.path)):" in src


def test_the_host_folder_picker_leaves_the_install_out(host):
    src = (ROOT / "routes/workspace_routes.py").read_text(encoding="utf-8")
    assert "and not in_install(entry.path)" in src and "not is_system_folder(entry.name)" in src


# ── the Code window's routes, against a workstation that follows links ─────

def _client(links):
    """A workstation whose files resolve through `links` (a path prefix and
    where it really points), as the daemon's `realpath` does."""
    from src.workstation_client import WorkstationError

    def real(path):
        for src, dst in links.items():
            if path == src or path.startswith(src + "/"):
                return dst + path[len(src):]
        return path

    class Client:
        files = {"/home/ann/projects/site/index.html": b"<p>",
                 "/home/ann/.local/share/pantheon/checkpoints/site/state.json": b"{}"}
        dirs = {"/home/ann/projects/site", "/home/ann/.local/share/pantheon",
                "/home/ann/.local/share/pantheon/checkpoints"}
        written = []

        async def read(self, account, path, max_bytes=None, offset=0):
            r = real(path)
            if r not in self.files:
                raise WorkstationError("not_found", f"There is no file at {path}.")
            return {"path": r, "size": len(self.files[r]), "data": self.files[r][:max_bytes],
                    "truncated": False}

        async def list(self, account, path=None, recursive=False, max_entries=None):
            r = real(path)
            if r not in self.dirs:
                raise WorkstationError("not_found", f"{path} is not a directory.")
            return {"path": r, "entries": [], "truncated": False}

        async def write(self, account, path, data, make_dirs=True, append=False):
            self.written.append(real(path))
            return {"path": real(path), "size": len(data)}

    return Client()


def _place(client):
    from routes.code_routes import _Place
    return _Place(client, "ann", "/home/ann/projects/site")


def test_a_project_file_that_links_into_pantheons_state_is_refused():
    client = _client({"/home/ann/projects/site/state": "/home/ann/.local/share/pantheon/checkpoints"})
    place = _place(client)
    full = place.path("state/site/state.json")   # its own name is harmless
    with pytest.raises(HTTPException) as e:
        asyncio.run(place.real("state/site/state.json", full))
    assert e.value.status_code == 403 and "one of Pantheon's own folders" in e.value.detail


def test_a_new_file_under_such_a_link_is_refused_too():
    client = _client({"/home/ann/projects/site/state": "/home/ann/.local/share/pantheon"})
    place = _place(client)
    with pytest.raises(HTTPException):
        asyncio.run(place.real("state/new/file.txt", place.path("state/new/file.txt")))


def test_a_plain_project_file_passes():
    place = _place(_client({}))
    full = place.path("index.html")
    assert asyncio.run(place.real("index.html", full)) == full
    assert asyncio.run(place.real("new/file.txt", place.path("new/file.txt"))) \
        == "/home/ann/projects/site/new/file.txt"


@pytest.mark.parametrize("rel", ["../../.local/share/pantheon/x", "/home/ann/.cache/pantheon"])
def test_a_path_that_climbs_out_is_refused(rel):
    from routes.code_routes import _rel
    with pytest.raises(HTTPException):
        _rel(rel)


def test_a_path_named_into_pantheons_state_is_refused_before_any_read():
    from routes.code_routes import _Place
    place = _Place(_client({}), "ann", "/home/ann")
    with pytest.raises(HTTPException) as e:
        place.path(".local/share/pantheon/checkpoints/site/state.json")
    assert e.value.status_code == 403


def test_every_route_that_opens_or_changes_a_file_follows_its_links():
    src = (ROOT / "routes/code_routes.py").read_text(encoding="utf-8")

    def body(marker):
        start = src.index(marker)
        return src[start:src.index("@router.", start + len(marker))]

    assert 'place.landed(rel, str(got.get("path") or ""))' in body("async def code_file(")
    assert "await place.real(rel, full)" in body("async def code_save(")
    assert "await place.real(rel, full)" in body("async def code_entry(")
    assert "await place.real(rel, place.path(rel))" in body("async def code_term_open(")
    assert "await place.real(" in body("async def code_live_join(")
    assert "await place.real(" in body("async def code_live_save(")
