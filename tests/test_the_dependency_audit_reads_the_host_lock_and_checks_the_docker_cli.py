# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2665`, the monthly dependency audit of 2026-12-22. Two inputs reached the
product with nothing checking them:

  * the Android host worker's hashed lock
    (`workstation/native_android/host-requirements.lock`) named Pillow,
    cryptography, PyAV and the rest at versions no `requirements*.txt` carries,
    so `pip-audit` never saw them: Pillow 13.0.0's advisory reached the worker
    unseen by the gate that accepted it for the server;
  * the Docker CLI tarball the image downloads was unpacked on the word of the
    connection alone, the one download in the Dockerfile with no hash.

Both are held here offline; the audit itself runs in CI with a network.
"""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "workstation" / "native_android" / "host-requirements.lock"


def _audit_module():
    spec = importlib.util.spec_from_file_location(
        "pantheon_audit_dependencies", ROOT / ".pantheon" / "audit-dependencies.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _locked() -> set[tuple[str, str]]:
    pins = set()
    for line in LOCK.read_text(encoding="utf-8").splitlines():
        m = re.match(r"([A-Za-z0-9_.\-]+)==([^\s;\\]+)", line)
        if m:
            pins.add((m.group(1).lower(), m.group(2)))
    return pins


def test_the_audit_reads_every_package_the_host_lock_installs():
    audit = _audit_module()
    assert audit.HOST_LOCK == "workstation/native_android/host-requirements.lock"
    got = set()
    for pin in audit.host_lock_pins():
        name, rest = pin.split("==", 1)
        got.add((name.lower(), re.split(r"[;\s]", rest, maxsplit=1)[0]))
    assert _locked() and got == _locked()


def test_the_host_lock_pins_carry_no_hashes_or_continuations_into_the_audit():
    for pin in _audit_module().host_lock_pins():
        assert "--hash" not in pin and "\\" not in pin and pin == pin.strip(), pin


def test_the_docker_cli_is_checked_against_its_hash_before_it_is_unpacked():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    version = re.search(r"^ARG DOCKER_CLI_VERSION=(\S+)$", text, re.M)
    amd = re.search(r"^ARG DOCKER_CLI_SHA256_AMD64=([0-9a-f]{64})$", text, re.M)
    arm = re.search(r"^ARG DOCKER_CLI_SHA256_ARM64=([0-9a-f]{64})$", text, re.M)
    assert version and amd and arm and amd.group(1) != arm.group(1)
    run = text[text.index("ARG DOCKER_CLI_SHA256_ARM64"):]
    run = run[:run.index("install -m 0755 /tmp/docker/docker")]
    assert 'DSHA="$DOCKER_CLI_SHA256_AMD64"' in run and 'DSHA="$DOCKER_CLI_SHA256_ARM64"' in run
    check = run.index('sha256sum -c /tmp/docker.tgz.sha256')
    assert run.index("curl -fsSL") < check < run.index("tar -xzf /tmp/docker.tgz")
