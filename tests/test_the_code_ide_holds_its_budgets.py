# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P38 performance budgets (`B2603`): a 100,000-file project and a
10 MB file, through the real routes and a real workstation daemon, inside
budgets that fail the build when they are broken.

The owner's plan, P38: "Performance budgets fail the build: a 100k-file tree,
a 10 MB file, under 16 ms per keystroke." This file holds the server's half:
the tree, quick open and the file round trip. The keystroke is measured where
it happens, in the editor: its state half under node
(`tests/test_the_code_editor_keeps_up_with_typing.py`) and the whole of it in
a real browser (`tests/test_the_code_page_in_a_browser.py`).

The budgets are wall-clock on a shared CI runner, so each is a few times what
this machine measures, never a hundred times: a regression that makes a step
quadratic still breaks them. What each budget measured when it was set is
beside it.

What is pinned, each a way a big project stops being usable:
  * the tree opens a folder of 50,000 files within budget, lists the
    workstation's page of them and says that quick open finds the rest;
  * quick open lists every file of a 100,000-file project, not the first
    50,000 (the page asked for 50,000 until this row, so half such a project
    could not be found by name);
  * a 10 MB file opens in the editor and saves (the editor's limit was 5 MB
    until this row, so a 10 MB file was "too large for the editor").
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient  # noqa: F401  (the fixture's client)

from test_the_code_window_edits_your_workstation_files import code  # noqa: F401
from src.workstation_client import account_for

#: Seconds. Measured when set, on the build machine: tree 0.3 s, quick open
#: 0.4 s, a 10 MB file opened and saved 1.0 s together.
TREE_BUDGET_S = 5.0
QUICK_OPEN_BUDGET_S = 8.0
OPEN_BUDGET_S = 4.0
SAVE_BUDGET_S = 4.0
FILES = 100_000
TEN_MB = 10 * 1024 * 1024


def _as(who="ann"):
    return {"x-test-user": who}


def _project_dir(code, files: int) -> str:
    """A project of `files` small files, written straight to the workstation's
    disk (writing 100,000 through the daemon would test the test)."""
    home = code.ws.root / account_for("ann")
    root = home / "projects" / "big"
    for d in range(files // 1000):
        folder = root / "src" / f"m{d:03d}"
        folder.mkdir(parents=True, exist_ok=True)
        for n in range(1000):
            (folder / f"f{n:04d}.py").write_text("x = 1\n")
    (root / "flat").mkdir(parents=True, exist_ok=True)
    return str(root)


@pytest.fixture
def big(code):
    root = _project_dir(code, FILES)
    flat = Path(root) / "flat"
    for n in range(FILES // 2):
        (flat / f"g{n:05d}.txt").write_text("")
    return code, root


def test_quick_open_lists_every_file_of_a_100k_project_within_budget(big):
    code, root = big
    began = time.monotonic()
    r = code.client.post("/api/code/search", headers=_as(),
                         json={"project": root, "action": "files", "max_results": 200_000})
    took = time.monotonic() - began
    assert r.status_code == 200, r.text
    files = r.json()["files"]
    assert len(files) == FILES + FILES // 2, "every file can be found by name"
    assert "src/m099/f0999.py" in files and "flat/g49999.txt" in files
    assert took < QUICK_OPEN_BUDGET_S, f"quick open took {took:.2f}s"


def test_the_page_asks_quick_open_for_the_whole_project():
    """The page's own ask (`_fileList`) is the workstation's whole cap, so the
    route above is the one it makes."""
    src = (Path(__file__).resolve().parents[1] / "static/js/codeWindow.js").read_text()
    from workstation import protocol as P
    assert f"action: 'files', max_results: {P.SEARCH_MAX_FILES:_}".replace("_", "") in \
        src.replace("_", ""), "quick open asks for the workstation's whole cap"


def test_the_tree_opens_a_folder_of_50k_files_within_budget(big):
    code, root = big
    began = time.monotonic()
    r = code.client.get("/api/code/tree", headers=_as(), params={"project": root, "path": "flat"})
    took = time.monotonic() - began
    assert r.status_code == 200, r.text
    from workstation import protocol as P
    got = r.json()
    assert len(got["entries"]) == P.MAX_LIST_ENTRIES and got["truncated"] is True
    assert took < TREE_BUDGET_S, f"the tree took {took:.2f}s"
    src = (Path(__file__).resolve().parents[1] / "static/js/codeWindow.js").read_text()
    assert "Quick open (Ctrl+P) finds them all." in src, "the tree says where the rest are"


def test_a_10mb_file_opens_and_saves_within_budget(code):
    from routes.code_routes import EDITOR_MAX_BYTES
    assert EDITOR_MAX_BYTES >= TEN_MB + TEN_MB // 2
    root = _project_dir(code, 0)
    line = "value_%07d = compute(alpha, beta, gamma)  # a line of ordinary code\n"
    body = "".join(line % n for n in range(TEN_MB // len(line % 0) + 1))[:TEN_MB]
    (Path(root) / "huge.py").write_text(body)

    began = time.monotonic()
    r = code.client.get("/api/code/file", headers=_as(), params={"project": root, "path": "huge.py"})
    took = time.monotonic() - began
    assert r.status_code == 200, r.text
    got = r.json()
    assert not got.get("too_large") and got["text"] == body, "the editor opens it whole"
    assert took < OPEN_BUDGET_S, f"opening took {took:.2f}s"

    edited = body.replace("value_0000000", "value_first", 1)
    began = time.monotonic()
    r = code.client.post("/api/code/file", headers=_as(),
                         json={"project": root, "path": "huge.py", "text": edited,
                               "base": got["sha256"]})
    took = time.monotonic() - began
    assert r.status_code == 200, r.text
    assert (Path(root) / "huge.py").read_text() == edited
    assert took < SAVE_BUDGET_S, f"saving took {took:.2f}s"
