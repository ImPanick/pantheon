# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2753` — a published image is signed, says what is in it, and says how it was built.

`docker-publish.yml` did none of the three until 2026-12-25 (gap G16): whoever
pulled an image had GitHub's word for it and nothing to check. What happens
after a build is `.github/scripts/release-image.sh`, one script for a release
and for the pull-request job that proves it against a registry of its own. Here
the script's own refusals are run with a stand-in for `docker`, the workflow is
read as the data it is, and what the guides tell an owner to type is held to
what the workflow signs with.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / ".github" / "scripts" / "release-image.sh"
WORKFLOWS = ROOT / ".github" / "workflows"
PUBLISH = yaml.safe_load((WORKFLOWS / "docker-publish.yml").read_text(encoding="utf-8"))

needs_jq = pytest.mark.skipif(
    not (shutil.which("jq") and shutil.which("bash")), reason="needs bash and jq")

INDEX = {"manifests": [
    {"digest": "sha256:aa", "platform": {"os": "linux", "architecture": "amd64"}},
    {"digest": "sha256:bb", "platform": {"os": "unknown", "architecture": "unknown"}},
]}
SBOM = {"SPDX": {"spdxVersion": "SPDX-2.3", "packages": [{"name": "openssl"}]}}
FULL = {"SLSA": {"buildDefinition": {"internalParameters": {"buildConfig": {"llbDefinition": []}}}}}
SHORT = {"SLSA": {"buildDefinition": {"internalParameters": {}}}}


def _run(tmp_path: Path, *args: str, index=INDEX, sbom=SBOM, provenance=FULL):
    """The script, with a `docker` that answers from files and writes down what it was asked."""
    for name, value in (("index", index), ("SBOM", sbom), ("Provenance", provenance)):
        (tmp_path / name).write_text(json.dumps(value))
    fake = tmp_path / "bin" / "docker"
    fake.parent.mkdir(exist_ok=True)
    fake.write_text(f"""#!/usr/bin/env bash
echo "$*" >> {tmp_path}/asked
case "$*" in
  *"inspect --raw"*) cat {tmp_path}/index ;;
  *.SBOM*) cat {tmp_path}/SBOM ;;
  *.Provenance*) cat {tmp_path}/Provenance ;;
  *"imagetools create"*)
    while [ "$1" != --metadata-file ]; do shift; done
    echo '{{"containerimage.descriptor": {{"digest": "sha256:joined"}}}}' > "$2" ;;
  *) exit 64 ;;
esac
""")
    fake.chmod(0o755)
    return subprocess.run(
        [str(SCRIPT), *args], capture_output=True, text=True, timeout=30,
        env={"PATH": f"{fake.parent}:/usr/local/bin:/usr/bin:/bin"})


@needs_jq
def test_an_image_with_both_records_passes(tmp_path):
    done = _run(tmp_path, "check", "r/i@sha256:x")
    assert done.returncode == 0, done.stderr
    assert "linux/amd64" in done.stdout
    assert "unknown" not in done.stdout


@needs_jq
@pytest.mark.parametrize("missing, says", [
    ({"sbom": {}}, "SBOM"),
    ({"sbom": {"SPDX": {"packages": []}}}, "SBOM"),
    ({"provenance": {}}, "provenance"),
    ({"provenance": SHORT}, "provenance"),
    ({"index": {"schemaVersion": 2, "config": {}}}, "no platform"),
])
def test_an_image_without_them_is_refused_and_told_which(tmp_path, missing, says):
    done = _run(tmp_path, "check", "r/i@sha256:x", **missing)
    assert done.returncode != 0
    assert says in done.stderr


@needs_jq
def test_an_image_without_them_never_gets_a_name(tmp_path):
    digests = tmp_path / "digests"
    digests.mkdir()
    (digests / "11").touch()
    (digests / "22").touch()

    refused = _run(tmp_path, "join", "r/i", str(digests), "r/i:1.0", sbom={})
    assert refused.returncode != 0
    assert "imagetools create" not in (tmp_path / "asked").read_text()

    joined = _run(tmp_path, "join", "r/i", str(digests), "r/i:1.0", "r/i:latest")
    assert joined.returncode == 0, joined.stderr
    # Only the digest on stdout: the workflow signs exactly that.
    assert joined.stdout.strip() == "sha256:joined"
    create = [a for a in (tmp_path / "asked").read_text().splitlines() if "create" in a][-1]
    assert "--tag=r/i:1.0 --tag=r/i:latest" in create
    assert create.endswith("r/i@sha256:11 r/i@sha256:22")


@needs_jq
def test_each_platforms_sbom_becomes_a_file_the_release_can_carry(tmp_path):
    done = _run(tmp_path, "sbom", "r/i@sha256:x", str(tmp_path / "pantheon-1.0"),
                sbom={"linux/amd64": SBOM})
    assert done.returncode == 0, done.stderr
    written = json.loads((tmp_path / "pantheon-1.0-linux-amd64.spdx.json").read_text())
    assert written["packages"] == [{"name": "openssl"}]


def _steps(job: str) -> list[dict]:
    return PUBLISH["jobs"][job]["steps"]


def test_a_published_build_asks_for_both_records():
    build = next(s for s in _steps("build") if "build-push-action" in s.get("uses", ""))
    assert build["with"]["sbom"] is True
    assert build["with"]["provenance"] == "mode=max"


def test_only_the_job_that_signs_can_ask_for_an_identity():
    holders = set()
    for path in WORKFLOWS.glob("*.yml"):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        scopes = {"": doc.get("permissions")} | {
            k: j.get("permissions") for k, j in doc["jobs"].items()}
        for job, granted in scopes.items():
            if granted == "write-all" or (
                    isinstance(granted, dict) and granted.get("id-token") == "write"):
                holders.add((path.name, job))
    assert holders == {("docker-publish.yml", "merge")}


def test_a_pull_request_proves_the_signing_and_cannot_publish():
    job = PUBLISH["jobs"]["signing-proof"]
    assert job["permissions"] == {"contents": "read"}
    assert any("release-image.sh prove localhost:" in s.get("run", "") for s in job["steps"])
    on = PUBLISH[True]  # YAML 1.1 reads a bare `on` as true.
    assert ".github/scripts/release-image.sh" in on["pull_request"]["paths"]
    # The proof and the release install the same signer.
    signer = {s["uses"] for j in ("signing-proof", "merge") for s in _steps(j)
              if "cosign-installer" in s.get("uses", "")}
    assert len(signer) == 1


def test_the_guides_name_the_identity_the_workflow_signs_with():
    """The certificate names repository, workflow file and ref. A guide that
    says anything else tells an owner that a good image is a bad one."""
    where = "https://github.com/ImPanick/pantheon/.github/workflows/docker-publish.yml@refs/tags/v"
    issuer = "https://token.actions.githubusercontent.com"
    guide = (ROOT / "docs" / "setup.md").read_text(encoding="utf-8")
    line = next(x for x in guide.splitlines() if "cosign:v" in x and " verify " in x)
    image, tag = re.search(r"verify ghcr\.io/impanick/(pantheon):(\S+)", line).groups()
    assert f"--certificate-identity {where}{tag} " in line
    assert line.endswith(f"--certificate-oidc-issuer {issuer}")

    policy = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert f"`{where}X.Y.Z`" in policy and f"`{issuer}`" in policy

    own = next(s["run"] for s in _steps("merge") if "cosign verify" in s.get("run", ""))
    assert f"--certificate-oidc-issuer {issuer}" in own
