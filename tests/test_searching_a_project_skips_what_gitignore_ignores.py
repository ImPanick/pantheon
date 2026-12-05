# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P1 — find in files and quick open skip what `.gitignore` ignores.

The Code surface searches a project in the person's workstation
(`protocol.ROUTES["search"]`, `workstation/code_search.py`). A dependency or
build folder would bury every real match, so what a `.gitignore` ignores is
never searched — by ripgrep, which the image carries, and by `git grep` on a
workstation without it (an older image), the same way. Patterns narrow a
search the same way in both, and a search stays inside the person's jail.

Driven (`Law 20`): the real daemon over HTTP through the real
`WorkstationClient`, real `git` and (where installed) real `rg`; each engine
also called directly so both are held to the same rules.
"""
from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest

from src.workstation_client import WorkstationClient, WorkstationError
from tests.helpers.workstation_daemon import running_workstation
from workstation import code_search
from workstation import protocol as P

ANN = P.account_name("ann")
ENGINES = [e for e in ("rg", "git") if shutil.which(e)]


def run(coro):
    return asyncio.run(coro)


def _project(root: Path) -> Path:
    proj = root / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "build").mkdir()
    (proj / "notes").mkdir()
    (proj / ".gitignore").write_text("build/\n*.log\n")
    (proj / "src" / "app.py").write_text("def main():\n    return 'Needle in app'\n")
    (proj / "src" / "util.js").write_text("const needle = 1;\n")
    (proj / "notes" / "todo.md").write_text("find the NEEDLE later\n")
    (proj / "build" / "out.py").write_text("Needle in the build\n")
    (proj / "debug.log").write_text("Needle in a log\n")
    subprocess.run(["git", "init", "-q", str(proj)], check=True)
    return proj


@pytest.fixture
def ws(tmp_path):
    with running_workstation(tmp_path, with_screen=False) as w:
        c = WorkstationClient(w.url, w.token)
        home = Path(run(c.ensure(ANN))["home"])
        yield c, home, _project(home)


def test_find_in_files_skips_ignored_folders_and_files(ws):
    c, _, _ = ws
    got = run(c.search(ANN, {"action": "text", "query": "needle", "path": "proj"}))
    paths = sorted({m["path"] for m in got["matches"]})
    assert paths == ["notes/todo.md", "src/app.py", "src/util.js"], got
    app = next(m for m in got["matches"] if m["path"] == "src/app.py")
    assert app["line"] == 2 and app["text"].strip() == "return 'Needle in app'"
    assert app["col"] == app["text"].index("Needle") + 1
    # Smart case: a capital in the query makes it exact.
    exact = run(c.search(ANN, {"action": "text", "query": "Needle", "path": "proj"}))
    assert sorted({m["path"] for m in exact["matches"]}) == ["src/app.py"]


def test_quick_open_lists_the_files_git_would_keep(ws):
    c, _, _ = ws
    got = run(c.search(ANN, {"action": "files", "path": "proj"}))
    assert set(got["files"]) >= {"src/app.py", "src/util.js", "notes/todo.md", ".gitignore"}
    assert not any(f.startswith("build/") or f.endswith(".log") for f in got["files"]), got


@pytest.mark.parametrize("engine", ENGINES)
def test_each_engine_reads_ignores_and_patterns_alike(ws, engine):
    _, home, proj = ws
    text = code_search.search({"action": "text", "query": "needle", "globs": ["*.py"]},
                              [], {"PATH": "/usr/bin:/bin", "HOME": str(home)}, proj,
                              engine=engine)
    assert text["engine"] == engine
    assert [m["path"] for m in text["matches"]] == ["src/app.py"]
    files = code_search.search({"action": "files", "globs": ["!*.md"]},
                               [], {"PATH": "/usr/bin:/bin", "HOME": str(home)}, proj,
                               engine=engine)
    assert "notes/todo.md" not in files["files"] and "src/app.py" in files["files"]
    assert not any(f.startswith("build/") for f in files["files"])


def test_a_regular_expression_is_one(ws):
    c, _, _ = ws
    got = run(c.search(ANN, {"action": "text", "query": r"const \w+ = \d", "regex": True,
                             "path": "proj"}))
    assert [m["path"] for m in got["matches"]] == ["src/util.js"]
    with pytest.raises(WorkstationError) as e:
        run(c.search(ANN, {"action": "text", "query": "(", "regex": True, "path": "proj"}))
    assert e.value.code == "bad_request"


@pytest.mark.parametrize("engine", [*ENGINES, "walk"])
def test_each_engine_reads_a_regular_expression_alike(ws, engine):
    # `\d` and `\w` are what a person types; git's POSIX dialect has no
    # `\d`, so every engine is held to the same answer (the CI runner has no
    # ripgrep, so git is the one the daemon picks there).
    _, home, proj = ws
    got = code_search.search({"action": "text", "query": r"const \w+ = \d", "regex": True},
                             [], {"PATH": "/usr/bin:/bin", "HOME": str(home)}, proj,
                             engine=engine)
    assert [m["path"] for m in got["matches"]] == ["src/util.js"], got


def test_a_search_stays_in_the_persons_jail(ws):
    c, _, _ = ws
    with pytest.raises(WorkstationError) as e:
        run(c.search(ANN, {"action": "text", "query": "root", "path": "/etc"}))
    assert e.value.code == "outside_home"
