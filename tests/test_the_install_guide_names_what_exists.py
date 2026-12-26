# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2750`. What the install guide tells people to run works today.

On 2026-12-24 the guide cloned `v0.3.0`, a release nobody had cut, and `dev`
called itself `0.2.0` 2,448 commits after `v0.2.0`, with a compose file that
pulled that release over whatever had just been built: a plain `docker compose
up -d` ran October's code on December's data. `check-release.py` refuses each
of those now, and `cut-release.py` makes the edits a release needs, so the
guide moves from `dev` to the tag in the commit that is tagged.
"""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_a_release_pulls_what_it_pushed import CHECK, ROOT, _edit, tree  # noqa: F401

COMPOSE = "docker-compose.yml"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"),
                                                  ROOT / ".pantheon" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CUT = _load("cut-release")


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                   cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tree: Path) -> Path:  # noqa: F811
    """The files a release touches, as a repository with `v0.2.0` cut."""
    for rel in (*CHECK.GUIDES, "CHANGELOG.md", "SECURITY.md", "scripts/_lib/cli.py",
                "deploy/helm/pantheon/Chart.yaml", "deploy/swarm/pantheon-stack.yml"):
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, tree / rel)
    _git(tree, "init", "-q", "-b", "dev")
    _git(tree, "commit", "-q", "--allow-empty", "-m", "the release")
    _git(tree, "tag", "v0.2.0")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-q", "-m", "work after it")
    return tree


def _problems(root: Path, tag: str = "") -> list[str]:
    tags = CHECK.released_tags(root)
    return (CHECK.problems_in_tree(root)[0] + CHECK.problems_in_version(root, tags)
            + CHECK.problems_in_guide(root, tags, tag)
            + (CHECK.problems_for_tag(tag, root) if tag else []))


def test_the_guide_as_shipped_works_today(repo: Path):
    assert _problems(repo) == []
    assert CHECK.problems_in_guide(ROOT) == []


def test_a_guide_naming_a_release_nobody_cut_is_refused(repo: Path):
    _edit(repo / "README.md", "--branch dev ", "--branch v0.3.0 ")
    assert any("README.md" in p and "no such release has been cut (newest: v0.2.0)" in p
               for p in _problems(repo))
    _git(repo, "tag", "v0.3.0")
    assert not any("no such release" in p for p in _problems(repo))


def test_a_clone_with_no_branch_or_a_stray_one_is_refused(repo: Path):
    _edit(repo / "docs/setup.md", "--branch dev ", "")
    _edit(repo / "docs/deployment.md", "--branch dev ", "--branch my-work ")
    found = _problems(repo)
    assert any("docs/setup.md" in p and "no --branch" in p for p in found)
    assert any("docs/deployment.md" in p and "neither a release tag" in p for p in found)


def test_a_clone_without_tags_does_not_judge_what_was_released(repo: Path):
    _edit(repo / "README.md", "--branch dev ", "--branch v0.3.0 ")
    _git(repo, "tag", "-d", "v0.2.0")
    assert _problems(repo) == []


def test_a_commit_past_a_release_may_not_still_carry_its_version(repo: Path):
    """The state `dev` was in from October to December."""
    version = CHECK.app_version(repo)
    _git(repo, "tag", f"v{version}")
    assert _problems(repo) == []            # the released commit itself
    _git(repo, "commit", "-q", "--allow-empty", "-m", "the next thing")
    assert any("cut-release.py next" in p for p in _problems(repo))


def test_a_service_that_builds_may_not_always_pull(repo: Path):
    version = CHECK.app_version(repo)
    line = f"    image: ghcr.io/impanick/pantheon:${{PANTHEON_VERSION:-{version}}}\n"
    _edit(repo / COMPOSE, line, line + "    pull_policy: always\n")
    assert any(COMPOSE in p and "pull_policy: always" in p for p in _problems(repo))


def test_a_release_tag_is_refused_while_the_guide_still_sends_people_to_dev(repo: Path):
    tag = f"v{CHECK.app_version(repo)}"
    found = _problems(repo, tag)
    assert any("README.md" in p and "'dev'" in p for p in found)
    assert any("draft" in p for p in found)
    # A pre-release is cut from work in progress, and nobody is sent to it.
    assert _problems(repo, f"{tag}-rc.1") == []


def test_one_command_makes_the_release_commit(repo: Path):
    version = CHECK.app_version(repo)
    CUT.prepare(repo, "2027-01-02")
    assert _problems(repo, f"v{version}") == []
    changelog = (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    assert changelog.count(f"## [{version}] — 2027-01-02\n") == 1
    released = changelog.split(f"## [{version}] — ", 1)[1].split("\n## [", 1)[0]
    assert [h for h in ("#### Renamed", "#### Added", "#### Changed — read this before upgrading",
                        "#### Fixed") if f"\n{h}\n" not in released] == []
    assert "not released yet" not in released
    assert f"| `v{version}` (tagged 2027-01-02) |" in (repo / "SECURITY.md").read_text(encoding="utf-8")
    assert "Install a release, not a branch" in (repo / "README.md").read_text(encoding="utf-8")
    # Someone changing the code still works on `dev`.
    assert "--branch dev " in (repo / "CONTRIBUTING.md").read_text(encoding="utf-8")


def test_and_one_moves_the_tree_on_after_it(repo: Path):
    version = CHECK.app_version(repo)
    CUT.prepare(repo, "2027-01-02")
    _git(repo, "commit", "-qam", "the release")
    _git(repo, "tag", f"v{version}")
    CUT.start_next(repo, "9.0.0")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "on to 9.0.0")
    assert CHECK.app_version(repo) == "9.0.0"
    assert _problems(repo) == []   # the guide keeps naming the release just cut
    assert CHECK.is_draft(repo, "9.0.0")
    assert "This becomes `9.0.0`" in (repo / "CHANGELOG.md").read_text(encoding="utf-8")
    for rel in ("scripts/_lib/cli.py", "deploy/helm/pantheon/Chart.yaml",
                "deploy/swarm/pantheon-stack.yml"):
        text = (repo / rel).read_text(encoding="utf-8")
        assert "9.0.0" in text and f":-{version}" not in text, rel
    with pytest.raises(SystemExit):
        CUT.start_next(repo, "8.0.0")
