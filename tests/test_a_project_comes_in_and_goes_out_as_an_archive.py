# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2545` — a project comes into the Code page from a .zip or a tarball and
goes back out as one, with no git host involved.

Panick (2026-12-12): *"Need an import/export project that doesnt involve
github/gitlab/forgejo etc... bring a zip/tarball/etc - extract and work...
then re-zip/barbell etc, and download.."*

Driven, not read: the real routes through `TestClient`, against a real
workstation daemon whose account's own `tar` unpacks and packs. Pinned:

  * a zip and every tarball kind come in as a new project in the projects
    folder, named for the archive's one top folder, which is not repeated
    inside; a name already taken gets `-2`; the person's own name wins;
  * a member that climbs out (`..`), an absolute one, a link (in or out of
    the project), a device and macOS's `__MACOSX` copy never land, and each
    is listed back with why; nothing appears outside the new folder;
  * an executable keeps its execute bit, setuid never comes through;
  * a zip bomb, too many files and a format this cannot read are refused
    whole and leave nothing behind;
  * the project goes out as .zip, .tar.gz, .tar.xz and .tar, its folder the
    top, modes kept, `node_modules` left out unless asked for;
  * another person's project, or a folder that holds projects, is refused.
"""
from __future__ import annotations

import asyncio
import io
import stat
import tarfile
import zipfile
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src import code_archive as CA
from tests.helpers.workstation_daemon import running_workstation

_USERS = {
    "ann": {"admin": False, "privs": {"can_use_workstation": True}},
    "cal": {"admin": False, "privs": {"can_use_workstation": True}},
}


class _Auth:
    is_configured = True

    def is_admin(self, username):
        return False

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
        yield TestClient(app)
    code_routes._vetted.clear()


def _as(who):
    return {"x-test-user": who}


def _sh(who: str, command: str, cwd: str = "") -> Dict[str, Any]:
    from src.workstation_access import workstation_for
    client, account = workstation_for(who, auth_manager=_Auth())
    return asyncio.run(client.exec(account, command, cwd=cwd or None))


def _home(who: str) -> str:
    return _sh(who, "printf %s \"$HOME\"")["stdout"]


def _zip(entries) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data, mode in entries:
            zi = zipfile.ZipInfo(name)
            zi.create_system = 3
            zi.external_attr = mode << 16
            zi.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zi, data)
    return buf.getvalue()


def _tar(entries, mode="w:gz") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=mode) as tf:
        for name, data, kind, extra in entries:
            ti = tarfile.TarInfo(name)
            ti.type = kind
            ti.mode = extra.get("mode", 0o644)
            if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                ti.linkname = extra["link"]
                tf.addfile(ti)
            elif kind == tarfile.DIRTYPE:
                tf.addfile(ti)
            else:
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def _import(c, who, blob, filename, **form):
    return c.post("/api/code/project/import", headers=_as(who),
                  files={"file": (filename, blob, "application/octet-stream")}, data=form)


GOOD_ZIP = [
    ("shop/README.md", b"# Shop\n", stat.S_IFREG | 0o644),
    ("shop/run.sh", b"#!/bin/sh\necho hi\n", stat.S_IFREG | 0o4755),
    ("shop/src/app.py", b"print(1)\n", stat.S_IFREG | 0o644),
    ("shop/../../escaped.txt", b"x", stat.S_IFREG | 0o644),
    ("/etc/evil.txt", b"x", stat.S_IFREG | 0o644),
    ("C:\\evil.txt", b"x", stat.S_IFREG | 0o644),
    ("shop/link", b"/etc/passwd", stat.S_IFLNK | 0o777),
    ("__MACOSX/shop/._README.md", b"x", stat.S_IFREG | 0o644),
]


def test_a_zip_becomes_a_new_project_and_what_was_unsafe_is_listed(code):
    got = _import(code, "ann", _zip(GOOD_ZIP), "shop-1.0.zip")
    assert got.status_code == 200, got.text
    body = got.json()
    home = _home("ann")
    assert body["project"] == f"{home}/projects/shop" and body["name"] == "shop"
    assert body["files"] == 3 and body["top"] == "shop"
    why = {s["name"]: s["why"] for s in body["skipped"]}
    assert "climbs out" in why["shop/../../escaped.txt"]
    assert "absolute" in why["/etc/evil.txt"] and "absolute" in why["C:\\evil.txt"]
    assert "links are left out" in why["shop/link"]
    assert "macOS" in why["__MACOSX/shop/._README.md"]
    root = body["project"]
    listing = _sh("ann", "find . | sort", root)["stdout"].split()
    assert listing == [".", "./README.md", "./run.sh", "./src", "./src/app.py"]
    # The script stays executable; setuid never comes through.
    mode = int(_sh("ann", "stat -c %a run.sh", root)["stdout"].strip(), 8)
    assert mode & 0o100 and not mode & 0o4000
    # Nothing landed outside the new folder.
    out = _sh("ann", "ls -A ..; ls / | grep -c evil || true; test -e ~/escaped.txt && echo LEAK || true", root)["stdout"]
    assert "LEAK" not in out and ".pantheon-import" not in out and "escaped" not in out


def test_every_tarball_kind_comes_in_and_names_do_not_clash(code):
    entries = [("site/", b"", tarfile.DIRTYPE, {"mode": 0o755}),
               ("site/index.html", b"<p>hi</p>", tarfile.REGTYPE, {}),
               ("site/build.sh", b"#!/bin/sh\n", tarfile.REGTYPE, {"mode": 0o755}),
               ("site/out", b"", tarfile.SYMTYPE, {"link": "../../.."}),
               ("site/hard", b"", tarfile.LNKTYPE, {"link": "/etc/shadow"}),
               ("site/dev", b"", tarfile.CHRTYPE, {}),
               ("../up.txt", b"x", tarfile.REGTYPE, {})]
    names = []
    for mode, fn in (("w:gz", "site.tar.gz"), ("w:bz2", "site.tbz2"), ("w:xz", "site.txz"), ("w", "site.tar")):
        got = _import(code, "ann", _tar(entries, mode), fn)
        assert got.status_code == 200, (fn, got.text)
        body = got.json()
        names.append(body["name"])
        assert body["files"] == 2, body
        why = {s["name"]: s["why"] for s in body["skipped"]}
        assert "links" in why["site/out"] and "links" in why["site/hard"]
        assert "devices" in why["site/dev"] and "climbs out" in why["../up.txt"]
        assert _sh("ann", "test -x build.sh && echo X", body["project"])["stdout"].strip() == "X"
    assert names == ["site", "site-2", "site-3", "site-4"]


def test_the_persons_own_name_wins_and_a_loose_archive_is_one_folder(code):
    blob = _zip([("a.txt", b"a", stat.S_IFREG | 0o644), ("b/c.txt", b"c", stat.S_IFREG | 0o644)])
    got = _import(code, "ann", blob, "loose.zip", name="My Thing")
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["name"] == "My Thing" and body["top"] == ""
    assert sorted(_sh("ann", "find . -type f | sort", body["project"])["stdout"].split()) == ["./a.txt", "./b/c.txt"]
    # Unnamed, it takes the file's own name.
    assert _import(code, "ann", blob, "loose.zip").json()["name"] == "loose"


def test_a_bomb_too_many_files_and_unknown_formats_are_refused_whole(code, monkeypatch):
    home = _home("ann")
    before = _sh("ann", "ls -A projects 2>/dev/null", home)["stdout"]
    bomb = _zip([("big/zeros.bin", b"\0" * (4 << 20), stat.S_IFREG | 0o644)])
    monkeypatch.setattr(CA, "RATIO_FLOOR", 1 << 20)
    got = _import(code, "ann", bomb, "big.zip")
    assert got.status_code == 413 and "zip bomb" in got.json()["detail"]
    monkeypatch.setattr(CA, "MAX_MEMBERS", 3)
    many = _zip([(f"m/{i}.txt", b"x", stat.S_IFREG | 0o644) for i in range(5)])
    got = _import(code, "ann", many, "many.zip")
    assert got.status_code == 413 and "more than 3" in got.json()["detail"]
    got = _import(code, "ann", b"7z\xbc\xaf\x27\x1c rest", "thing.7z")
    assert got.status_code == 400 and "7z archive can’t be imported" in got.json()["detail"]
    got = _import(code, "ann", b"just some text", "notes.txt")
    assert got.status_code == 400 and "isn’t an archive" in got.json()["detail"]
    assert _sh("ann", "ls -A projects 2>/dev/null", home)["stdout"] == before


def test_the_project_goes_out_in_each_format_with_modes_and_without_dependencies(code):
    body = _import(code, "ann", _zip(GOOD_ZIP), "shop.zip").json()
    root = body["project"]
    _sh("ann", "mkdir -p node_modules/x && echo m > node_modules/x/i.js", root)
    for fmt in ("zip", "tar.gz", "tar.xz", "tar"):
        got = code.get("/api/code/project/export", headers=_as("ann"), params={"project": root, "format": fmt})
        assert got.status_code == 200, (fmt, got.text)
        assert f'filename="shop.{fmt}"' in got.headers["content-disposition"]
        if fmt == "zip":
            zf = zipfile.ZipFile(io.BytesIO(got.content))
            names = set(zf.namelist())
            run = zf.getinfo("shop/run.sh")
            assert (run.external_attr >> 16) & 0o100
            assert zf.read("shop/src/app.py") == b"print(1)\n"
        else:
            tf = tarfile.open(fileobj=io.BytesIO(got.content), mode="r:*")
            names = {m.name + ("/" if m.isdir() else "") for m in tf.getmembers()}
            assert tf.getmember("shop/run.sh").mode & 0o100
        assert "shop/README.md" in names and "shop/src/app.py" in names
        assert not any("node_modules" in n for n in names), (fmt, names)
    got = code.get("/api/code/project/export", headers=_as("ann"),
                   params={"project": root, "format": "tar.gz", "deps": "true"})
    names = tarfile.open(fileobj=io.BytesIO(got.content), mode="r:gz").getnames()
    assert "shop/node_modules/x/i.js" in names
    # A round trip: what went out comes back in as the same files.
    back = _import(code, "ann", got.content, "shop.tar.gz").json()
    assert back["name"] == "shop-2" and back["files"] == 4
    # Nothing is left in the workstation's cache.
    assert _sh("ann", "ls -A .cache/pantheon 2>/dev/null | grep -c export || true", _home("ann"))["stdout"].strip() == "0"


def test_others_projects_holders_and_bad_formats_are_refused(code):
    root = _import(code, "ann", _zip(GOOD_ZIP), "shop.zip").json()["project"]
    assert code.get("/api/code/project/export", headers=_as("cal"), params={"project": root}).status_code in (403, 404)
    holder = f"{_home('ann')}/projects"
    got = code.get("/api/code/project/export", headers=_as("ann"), params={"project": holder})
    assert got.status_code == 409
    got = code.get("/api/code/project/export", headers=_as("ann"), params={"project": root, "format": "rar"})
    assert got.status_code == 400 and ".zip" in got.json()["detail"]
    got = _import(code, "ann", _zip(GOOD_ZIP), "shop.zip", root="/etc")
    assert got.status_code == 400


@pytest.mark.parametrize("raw,ok", [
    ("a/b.txt", "a/b.txt"), ("./a//b.txt", "a/b.txt"), ("a\\b.txt", "a/b.txt"),
    ("../x", None), ("a/../../x", None), ("/x", None), ("C:/x", None), ("a\x00b", None),
    ("a/" + "x" * 300, None), ("", None),
])
def test_names_are_cleaned_or_refused(raw, ok):
    assert CA.clean_name(raw)[0] == ok


def test_a_project_name_is_a_plain_folder_name():
    assert CA.project_name("../../etc/passwd") == "passwd"
    assert CA.project_name("shop-1.0.tar.gz") == "shop-1.0"
    assert CA.project_name(".hidden") == "hidden"
    assert CA.project_name('a<b>:c"d|e?f*g') == "a-b--c-d-e-f-g"
    assert CA.project_name("...") == ""


# --- the Code page ---------------------------------------------------------

def _code_window() -> str:
    from pathlib import Path
    return (Path(__file__).resolve().parents[1] / "static" / "js" / "codeWindow.js").read_text(encoding="utf-8")


def test_the_code_page_imports_and_exports_from_the_welcome_page_and_the_palette():
    js = _code_window()
    assert "_btn('Import .zip or tarball…', () => _importArchive())" in js
    assert "_btn('Export project…', () => _exportArchive())" in js
    assert "['Import a project from a .zip or tarball…', '', () => _importArchive()]" in js
    assert "['Export the project as a .zip or tarball…', '', () => _exportArchive()]" in js


def test_the_upload_shows_progress_opens_the_project_and_lists_what_was_left_out():
    js = _code_window()
    body = js[js.index("function _uploadArchive("):js.index("function _showLeftOut(")]
    assert "xhr.open('POST', '/api/code/project/import')" in body
    assert "xhr.upload.onprogress" in body
    assert "await _setProject(body.project)" in body
    assert "if (left) _showLeftOut(body)" in body
    assert "'error'" in body


def test_the_export_asks_for_a_format_and_downloads_the_file():
    js = _code_window()
    body = js[js.index("async function _exportArchive("):js.index("/* ───────────── settings")]
    for fmt in ("'zip'", "'tar.gz'", "'tar.xz'", "'tar'"):
        assert fmt in body
    assert "/api/code/project/export?project=${_q(project)}&format=${_q(fmt)}" in body
    assert "&deps=true" in body
    assert "a.download = `${_base(project)}.${fmt}`" in body
    assert "URL.revokeObjectURL" in body
