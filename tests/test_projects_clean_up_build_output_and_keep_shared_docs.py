# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2447`, `B2448` — a project's stale build output is cleaned up only on the
person's say, and every project keeps the docs that put its agents on the same
page.

Panick, 2026-12-07: "optional clean-ups for stale files inside a project
folder from various test runs etc... Like Npm builds npx builds etc.. these
can results in THOUSANDS of additional files", and "we need a developer log
handoff, an idea handoff, repo laws doc etc... defining rules. that way all
agents are all on the same page with everything".

The scan is run for real, under bash, in a scratch git repository. Pinned:

  * a scan lists build, test and cache folders with file counts and sizes,
    and removes nothing; `node_modules` is listed unticked;
  * never listed: anything git tracks, a build folder git does not ignore, a
    build folder with no manifest beside it outside git, a symlink, `.git`;
  * removal takes only paths a fresh scan still offers, so `..`, a source
    folder or a folder that became tracked is refused, not removed;
  * the route needs `confirm: true` as JSON and refuses a folder of projects;
  * LAWS.md, DEVLOG.md and IDEAS.md are made where missing, kept out of git,
    and read every turn after the rules, inside the project-rules envelope,
    each within its own share of the block.
"""
import asyncio
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
needs = pytest.mark.skipif(not (shutil.which("bash") and shutil.which("git") and shutil.which("du")),
                           reason="bash, git and du are needed to run the scan")


class _Station:
    """`client.exec` run by bash in the folder, as the workstation does."""

    def __init__(self):
        self.commands = []

    async def exec(self, account, command, shell="bash", cwd=None, timeout_s=0):
        self.commands.append(command)
        r = subprocess.run(["bash", "-c", command], cwd=cwd, capture_output=True, text=True, timeout=60)
        return {"stdout": r.stdout, "stderr": r.stderr, "exit_code": r.returncode}


def _project(tmp_path, git=True):
    d = tmp_path / ("g" if git else "n")
    d.mkdir()

    def mk(rel, n=1):
        p = d / rel
        p.mkdir(parents=True, exist_ok=True)
        for i in range(n):
            (p / f"f{i}").write_text("x" * 1500)

    (d / "package.json").write_text("{}")
    mk("node_modules/left-pad", 4)
    mk("dist", 3)
    mk("build", 2)
    mk("src/__pycache__", 2)
    mk("src/app", 1)
    mk("coverage", 1)
    mk("docs/build", 1)
    if git:
        (d / ".gitignore").write_text("node_modules/\ndist/\ncoverage/\n__pycache__/\n")
        mk("vendor/dist", 1)
        run = lambda *a: subprocess.run(["git", *a], cwd=d, capture_output=True, check=True)  # noqa: E731
        run("init", "-q")
        run("add", "-A")
        run("add", "-f", "vendor/dist")
        run("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "t")
    os.symlink(d / "dist", d / "linked")
    return d


@needs
def test_a_scan_lists_regenerable_output_and_removes_nothing(tmp_path):
    from src import code_cleanup as CC

    d = _project(tmp_path)
    before = sorted(str(p) for p in d.rglob("*"))
    got = asyncio.run(CC.scan(_Station(), "acct", str(d)))
    items = {x["path"]: x for x in got["items"]}
    assert set(items) == {"node_modules", "dist", "src/__pycache__", "coverage"}
    assert items["dist"]["files"] == 3 and items["dist"]["bytes"] > 0 and items["dist"]["ticked"] is True
    assert items["node_modules"]["kind"] == "deps" and items["node_modules"]["ticked"] is False
    assert items["src/__pycache__"]["kind"] == "cache"
    assert got["files"] == sum(x["files"] for x in got["items"])
    # build/ and docs/build aren't ignored by git; vendor/dist is tracked; the
    # symlink isn't followed. Nothing on disk changed.
    assert sorted(str(p) for p in d.rglob("*")) == before


@needs
def test_outside_git_a_build_folder_needs_its_manifest(tmp_path):
    from src import code_cleanup as CC

    d = _project(tmp_path, git=False)
    got = asyncio.run(CC.scan(_Station(), "acct", str(d)))
    paths = {x["path"] for x in got["items"]}
    assert {"dist", "build", "coverage", "node_modules", "src/__pycache__"} <= paths
    assert "docs/build" not in paths   # no package.json beside it


@needs
def test_removal_takes_only_what_a_fresh_scan_still_offers(tmp_path):
    from src import code_cleanup as CC

    d = _project(tmp_path)
    got = asyncio.run(CC.remove(_Station(), "acct", str(d),
                                ["dist", "src/__pycache__", "build", "src", "../etc", "vendor/dist", "linked"]))
    assert got["removed"] == ["dist", "src/__pycache__"]
    assert set(got["refused"]) == {"build", "src", "vendor/dist", "linked"}
    assert got["files"] == 5
    assert not (d / "dist").exists() and not (d / "src/__pycache__").exists()
    for kept in ("build", "src/app", "vendor/dist", "node_modules", "coverage", "package.json"):
        assert (d / kept).exists(), kept
    with pytest.raises(CC.CleanupError):
        asyncio.run(CC.remove(_Station(), "acct", str(d), ["../x", "/etc"]))


def test_classify_never_offers_tracked_or_escaping_paths():
    from src import code_cleanup as CC

    c = CC.classify
    assert c("dist", tracked=True, ignored=True, in_git=True, manifests=["package.json"]) is None
    assert c("../dist", tracked=False, ignored=True, in_git=True, manifests=[]) is None
    assert c("/abs/dist", tracked=False, ignored=True, in_git=True, manifests=[]) is None
    assert c("lib", tracked=False, ignored=True, in_git=True, manifests=["package.json"]) is None
    assert c("target", tracked=False, ignored=False, in_git=False, manifests=["Cargo.toml"]).kind == "build"
    assert c("target", tracked=False, ignored=False, in_git=False, manifests=["package.json"]) is None
    assert "-print0 -prune" in CC.scan_script() and "-name .git -prune" in CC.scan_script()


def test_the_route_asks_for_a_yes_and_the_window_shows_the_list():
    src = (ROOT / "routes" / "code_routes.py").read_text(encoding="utf-8")
    post = src[src.index('@router.post("/project/cleanup")'):src.index('@router.get("/file")')]
    assert 'body.get("confirm") is not True' in post and "await _one_project(place)" in post
    scan = src[src.index('@router.get("/project/cleanup")'):src.index('@router.post("/project/cleanup")')]
    assert "CC.scan(" in scan and "CC.remove(" not in scan
    win = (ROOT / "static" / "js" / "codeWindow.js").read_text(encoding="utf-8")
    fn = win[win.index("async function _cleanUp("):win.index("/* ───────────── settings")]
    assert fn.index("_dialog(") < fn.index("method: 'POST'")
    assert "res.button !== 'remove'" in fn and "c.checked = !!it.ticked" in fn and "confirm: true" in fn
    assert "_ibtn('sweep', 'Clean up build and test output', () => _cleanUp())" in win
    assert ".cde-clean-row" in (ROOT / "static" / "style.css").read_text(encoding="utf-8")


# ── B2448: the shared docs ──────────────────────────────────────────────────

def test_every_turn_carries_the_laws_the_log_and_the_ideas(tmp_path):
    from src import code_notes as CN
    from src import code_rules as CR

    assert CN.ALL_FILES == ["AGENTS.md", "notes.md", "LAWS.md", "DEVLOG.md", "IDEAS.md"]
    for t in (CN.LAWS_TEMPLATE, CN.DEVLOG_TEMPLATE, CN.IDEAS_TEMPLATE):
        assert t.startswith("# ") and "\nEach " in t or "## Laws" in t
    assert "Next:" in CN.DEVLOG_TEMPLATE and "Newest first" in CN.DEVLOG_TEMPLATE
    for name in ("LAWS.md", "DEVLOG.md", "IDEAS.md"):
        assert name in CN.AGENTS_TEMPLATE and name in CR.NOTES_RULE
    assert "widen" in CR.NOTES_RULE
    (tmp_path / "LAWS.md").write_text("Never push to main.")
    (tmp_path / "notes.md").write_text("Our north star.")
    (tmp_path / "DEVLOG.md").write_text("## 2026-12-07\n" + "x" * 20_000)
    docs = CR._notes_on_host(str(tmp_path))
    assert [Path(p).name for p, _t in docs] == ["LAWS.md", "notes.md", "DEVLOG.md"]
    log = dict((Path(p).name, t) for p, t in docs)["DEVLOG.md"]
    assert log.startswith("## 2026-12-07") and "cut at 12,000 bytes" in log
    text = CR.render([("/p/AGENTS.md", "rules")], notes=docs)
    assert text.index("/p/AGENTS.md") < text.index("Never push to main.") < text.index("Our north star.")
    assert CR.NOTES_RULE in text
    # One `(path, text)` still works, as P27 passed it.
    assert "where we are" in CR.render([("/p/AGENTS.md", "r")], notes=("/p/notes.md", "where we are"))
    routes = (ROOT / "routes" / "code_routes.py").read_text(encoding="utf-8")
    assert '"LAWS.md", "DEVLOG.md", "IDEAS.md"' in routes
