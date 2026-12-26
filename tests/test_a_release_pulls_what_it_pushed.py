# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2360` — a version tag publishes images, and every install pulls those images.

Three things have to agree for `docker compose pull` to fetch what a release
pushed: the list of images a release publishes (`.github/release-images.json`),
the `image:` line of each service in the three compose files, and the version
in `src/constants.py`. `.pantheon/check-release.py` holds them together; these
tests make it fail on each way they can drift, and pin the tags each workflow
mode writes, because a `main` push that moved `:latest` would update every
install with work nobody released.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "docker-publish.yml"


def _checker():
    spec = importlib.util.spec_from_file_location(
        "check_release", ROOT / ".pantheon" / "check-release.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CHECK = _checker()


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A copy of just the files the checker reads."""
    manifest = json.loads((ROOT / CHECK.MANIFEST).read_text(encoding="utf-8"))
    wanted = {CHECK.MANIFEST, CHECK.CONSTANTS, *CHECK.COMPOSE_FILES}
    wanted |= {i["file"] for i in manifest["images"]}
    for rel in wanted:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, tmp_path / rel)
    shutil.copytree(ROOT / CHECK.NOTES_DIR, tmp_path / CHECK.NOTES_DIR)
    return tmp_path


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, old
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_the_tree_as_shipped_is_consistent():
    problems, facts = CHECK.problems_in_tree()
    assert problems == []
    assert facts["version"] == CHECK.app_version()


def test_a_compose_default_that_is_not_the_version_is_caught(tree: Path):
    version = CHECK.app_version(tree)
    _edit(tree / "docker-compose.yml", f"pantheon:${{PANTHEON_VERSION:-{version}}}",
          "pantheon:${PANTHEON_VERSION:-0.0.1}")
    problems, _ = CHECK.problems_in_tree(tree)
    assert any("docker-compose.yml" in p and "pantheon" in p for p in problems), problems


def test_a_bumped_version_with_stale_compose_defaults_is_caught(tree: Path):
    _edit(tree / CHECK.CONSTANTS, f'APP_VERSION = "{CHECK.app_version(tree)}"',
          'APP_VERSION = "9.9.9"')
    problems, _ = CHECK.problems_in_tree(tree)
    # Every published service in every compose file now pulls the wrong tag.
    assert len(problems) >= len(CHECK.COMPOSE_FILES)


def test_a_service_naming_an_image_no_release_pushes_is_caught(tree: Path):
    manifest = json.loads((tree / CHECK.MANIFEST).read_text(encoding="utf-8"))
    manifest["images"] = [i for i in manifest["images"] if i["key"] != "android-vm"]
    (tree / CHECK.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")
    problems, _ = CHECK.problems_in_tree(tree)
    assert any("android-vm" in p for p in problems), problems


def test_a_tag_must_be_the_version_and_have_notes(tree: Path):
    version = CHECK.app_version(tree)
    assert CHECK.problems_for_tag(f"v{version}-rc.1", tree) == []
    notes = tree / CHECK.NOTES_DIR / f"{version}.md"
    if CHECK.is_draft(tree, version):   # between releases (`B2750`)
        assert any("draft" in p for p in CHECK.problems_for_tag(f"v{version}", tree))
        notes.write_text(notes.read_text(encoding="utf-8").replace(CHECK.DRAFT_MARK, ""),
                         encoding="utf-8")
    assert CHECK.problems_for_tag(f"v{version}", tree) == []
    assert CHECK.problems_for_tag("v9.9.9", tree)
    assert CHECK.problems_for_tag(version, tree)            # no leading v
    assert CHECK.problems_for_tag(f"v{version}.1", tree)    # not X.Y.Z
    (tree / CHECK.NOTES_DIR / f"{version}.md").unlink()
    assert any("does not exist" in p for p in CHECK.problems_for_tag(f"v{version}", tree))


def _plan(tmp_path: Path, mode: str, version: str = "1.2.3", short: str = "abc1234"):
    if not (shutil.which("bash") and shutil.which("jq")):
        pytest.skip("needs bash and jq, as the workflow's runner has")
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["plan"]["steps"]
    script = next(s["run"] for s in steps if s.get("id") == "matrix")
    (tmp_path / ".github").mkdir(exist_ok=True)
    shutil.copy(ROOT / CHECK.MANIFEST, tmp_path / CHECK.MANIFEST)
    out = tmp_path / "out"
    out.write_text("")
    env = {**os.environ, "MODE": mode, "VERSION": version, "SHORT": short,
           "GITHUB_OUTPUT": str(out)}
    subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, check=True,
                   capture_output=True)
    lines = dict(line.split("=", 1) for line in out.read_text().splitlines())
    merge = {m["key"]: m["tags"].replace("type=raw,value=", "").split("\n")
             for m in json.loads(lines["merge"])}
    return json.loads(lines["build"]), merge


def test_a_release_moves_latest_and_a_main_push_does_not(tmp_path: Path):
    build, merge = _plan(tmp_path, "release")
    assert merge["pantheon"] == ["1.2.3", "latest"]
    assert merge["workstation"] == ["1.2.3", "latest", "1.2.3-phone-off", "latest-phone-off"]
    assert {b["key"] for b in build} == {i["key"] for i in CHECK.load_manifest()["images"]}

    _, merge = _plan(tmp_path, "prerelease", version="1.2.3-rc.1")
    assert merge["pantheon"] == ["1.2.3-rc.1"]

    build, merge = _plan(tmp_path, "main")
    assert merge == {"pantheon": ["main", "main-abc1234"]}
    assert {b["arch"] for b in build} == {"amd64", "arm64"}


def test_an_image_built_for_one_arch_only_is_not_promised_for_the_other(tmp_path: Path):
    build, _ = _plan(tmp_path, "release")
    vm = [b for b in build if b["key"] == "workstation-vm"]
    assert [b["arch"] for b in vm] == ["amd64"]
    assert all(b["runner"] == ("ubuntu-24.04-arm" if b["arch"] == "arm64" else "ubuntu-latest")
               for b in build)
