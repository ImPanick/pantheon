# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2755`. Two things a first start met that nobody had met yet.

SearXNG's image listens on `::`. On a host whose kernel has IPv6 switched off
there is no such address, so it exited at once, and because the app waits for
SearXNG to be healthy, `docker compose up -d` on a hardened server started
nothing. Found by the first run of the Compose boot job's steps on such a host.

And the workstation image, built where Mozilla's package repository could not
be reached, came out with Ubuntu's `firefox`, a wrapper around a snap that does
not run in a container: a green build of a desktop with no browser.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
STACKS = ("docker-compose.yml", "docker-compose.gpu-nvidia.yml", "docker-compose.gpu-amd.yml",
          "deploy/swarm/pantheon-stack.yml")
CHART = "deploy/helm/pantheon/templates/services.yaml"
LAST = "exec /usr/local/searxng/entrypoint.sh"


def _wrapper(rel: str) -> str:
    """The shell each file starts SearXNG with, as the container gets it."""
    text = (ROOT / rel).read_text(encoding="utf-8")
    if rel != CHART:
        return yaml.safe_load(text)["services"]["searxng"]["entrypoint"][2].replace("$$", "$")
    body = re.search(r"- \|\n(\s+set -eu\n.*?" + re.escape(LAST) + ")", text, re.S).group(1)
    return "\n".join(line.strip() for line in body.splitlines())


@pytest.mark.parametrize("rel", (*STACKS, CHART))
@pytest.mark.parametrize("ipv6", (True, False))
def test_searxng_listens_on_an_address_the_host_has(rel, ipv6, tmp_path):
    if not shutil.which("sh"):
        pytest.skip("needs a POSIX shell")
    listing = tmp_path / "if_inet6"
    if ipv6:
        listing.write_text("")
    script = _wrapper(rel)
    # From the end of the settings work on: what decides the address, and what runs.
    tail = script[script.index("|| true") + len("|| true"):]
    assert "/proc/net/if_inet6" in tail
    tail = tail.replace("/proc/net/if_inet6", str(listing)).replace(LAST, "echo $GRANIAN_HOST")
    out = subprocess.run(["sh", "-euc", tail], capture_output=True, text=True, timeout=30,
                         env={"PATH": "/usr/bin:/bin", "GRANIAN_HOST": "::"})
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ("::" if ipv6 else "0.0.0.0")


def test_a_workstation_never_gets_ubuntus_firefox_wrapper(tmp_path):
    """The pins `provision.sh` writes, read as apt reads them: a package pinned
    below zero from an origin is never installed from it."""
    source = (ROOT / "workstation/provision.sh").read_text(encoding="utf-8")
    command = re.search(r"^\s*(printf '.*?')\s*\\\n\s*> /etc/apt/preferences\.d/mozilla$",
                        source, re.M).group(1)
    written = subprocess.run(["sh", "-c", command], capture_output=True, text=True,
                             check=True, timeout=30).stdout
    pins = [dict(line.split(": ", 1) for line in stanza.splitlines())
            for stanza in written.strip().split("\n\n")]
    assert {"Package": "*", "Pin": "origin packages.mozilla.org", "Pin-Priority": "1000"} in pins
    assert {"Package": "firefox", "Pin": "release o=Ubuntu", "Pin-Priority": "-1"} in pins
