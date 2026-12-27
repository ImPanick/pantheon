# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2751`, `B2752`, `B2754` — CI starts the images an install starts.

Every deployment file used to be read, rendered and compared, and nothing was
ever started. Three jobs in `ci.yml` start them now. They prove something only
while the images they load are the ones the compose files and the chart ask
for: under any other name `up` would quietly build or pull something else. The
runs themselves are the scripts in `.github/scripts/`, for CI and for a person.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import yaml

from src.constants import APP_VERSION

ROOT = Path(__file__).resolve().parent.parent
JOBS = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
BOOT = {
    "boot-compose": ("boot-compose.sh clean", "boot-compose.sh upgrade v0.2.0"),
    "boot-kubernetes": ("boot-kubernetes.sh one", "boot-kubernetes.sh two"),
    "host-access": ("host-tools-tests.sh",),
}


def _default(reference: str) -> str:
    """`${NAME:-value}` as compose reads it with an empty `.env`."""
    while "${" in reference:
        reference = re.sub(r"\$\{\w+:-([^${}]*)\}", r"\1", reference)
    return reference


def test_the_images_ci_builds_are_the_ones_an_install_asks_for():
    text = "\n".join(str(s.get("with", {}).get("tags", "")) for s in JOBS["boot-images"]["steps"])
    built = {line.strip() for line in
             text.replace("${{ steps.version.outputs.version }}", APP_VERSION).splitlines()
             if line.strip()}
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    # Every service `up` starts from an image of ours.
    wanted = {_default(s["image"]) for s in compose.values()
              if "build" in s and not s.get("profiles")}
    assert built == wanted


def test_each_boot_job_runs_its_script_and_only_documentation_skips_it():
    for name, runs in BOOT.items():
        job = JOBS[name]
        assert job["needs"] == "boot-images", name
        assert job["if"] == "needs.boot-images.outputs.docs_only != 'true'", name
        assert "continue-on-error" not in str(job), name
        script = "\n".join(s.get("run", "") for s in job["steps"])
        for run in runs:
            assert f".github/scripts/{run}" in script, (name, run)
            assert os.access(ROOT / ".github/scripts" / run.split()[0], os.X_OK), run


def test_the_upgrade_starts_from_a_release_that_exists():
    old = BOOT["boot-compose"][1].split()[-1]
    assert (ROOT / "docs/release-notes" / f"{old[1:]}.md").exists()
    assert old != f"v{APP_VERSION}"
