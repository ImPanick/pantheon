# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2632`. The built-in browser server is installed, pinned, from the first boot.

**What was measured.** A clean checkout of `dev` at `89827c7`, its requirements
installed, booted with no `data/`: RAG, Image Generation and Email connected,
and then

    Built-in: Browser is not available.
      Reason: npm package '@playwright/mcp@latest' is not installed in the npx cache.

Nothing put that package on disk. The image installed node, npm and Chromium
but not the server; the launchers installed Python packages only; and
`BROWSER_MCP_REQUIRE_CACHE` (`Law 16`) rightly refuses to fetch it at boot. So
every fresh install, Docker and native, shipped a built-in it never started,
and `@latest` meant its version was whatever the registry said that day.

**What holds it now.** `package.json` pins the version (Dependabot watches it),
the image and both launchers install it with `npm ci` from the lockfile, and
`builtin_connect_spec` runs the installed copy with node — no npx, no registry,
no cache probe. npx with the pinned version is the fallback for an install that
never ran `npm ci`.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _pin() -> str:
    return json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["dependencies"]["@playwright/mcp"]


def test_package_json_pins_an_exact_version_and_the_lockfile_carries_it():
    pin = _pin()
    assert re.fullmatch(r"\d+\.\d+\.\d+", pin), f"not an exact version: {pin!r}"
    lock = json.loads((ROOT / "package-lock.json").read_text(encoding="utf-8"))
    assert lock["packages"][""]["dependencies"]["@playwright/mcp"] == pin
    entry = lock["packages"]["node_modules/@playwright/mcp"]
    assert entry["version"] == pin and entry["integrity"].startswith("sha512-")
    assert not entry.get("dev"), "a dev dependency is left out by `npm ci --omit=dev`"


def test_the_fallback_launch_line_names_the_pin_never_latest():
    from src import builtin_mcp

    args = builtin_mcp._BUILTIN_NPX_SERVERS["builtin_browser"]["args"]
    assert args[:2] == ["-y", f"@playwright/mcp@{_pin()}"]
    assert not any(a.endswith("@latest") for a in args)


def _installed_copy(tmp_path) -> Path:
    cli = tmp_path / "node_modules" / "@playwright" / "mcp" / "cli.js"
    cli.parent.mkdir(parents=True)
    cli.write_text("// stand-in\n", encoding="utf-8")
    return cli


def test_an_installed_copy_runs_with_node_and_keeps_every_flag(tmp_path, monkeypatch):
    from src import builtin_mcp

    cli = _installed_copy(tmp_path)
    monkeypatch.setenv("PANTHEON_NODE_MODULES", str(tmp_path / "node_modules"))
    monkeypatch.setattr(builtin_mcp, "which_tool", lambda name: "/usr/bin/node" if name == "node" else None)
    spec = builtin_mcp.builtin_connect_spec("builtin_browser", str(tmp_path / "app"))

    assert spec["kind"] == "node" and spec["command"] == "/usr/bin/node"
    assert spec["args"][0] == str(cli)
    assert "-y" not in spec["args"], "npx's flag reached node"
    for flag in ("--headless", "--caps", "vision", "--isolated"):
        assert flag in spec["args"]
    assert spec["package"] is None, "a node launch has no npx cache to probe"


def test_without_node_the_pinned_npx_line_is_used(tmp_path, monkeypatch):
    from src import builtin_mcp

    _installed_copy(tmp_path)
    monkeypatch.setenv("PANTHEON_NODE_MODULES", str(tmp_path / "node_modules"))
    monkeypatch.setattr(builtin_mcp, "which_tool", lambda name: None)
    spec = builtin_mcp.builtin_connect_spec("builtin_browser", str(tmp_path / "app"))
    assert spec["kind"] == "npx"
    assert spec["package"] == f"@playwright/mcp@{_pin()}"


def test_the_app_roots_own_node_modules_is_found(tmp_path, monkeypatch):
    """What the launchers' `npm ci` fills on a native install."""
    from src import builtin_mcp

    monkeypatch.delenv("PANTHEON_NODE_MODULES", raising=False)
    cli = _installed_copy(tmp_path)
    assert builtin_mcp.vendored_browser_cli(str(tmp_path)) == str(cli)
    assert builtin_mcp.vendored_browser_cli(str(tmp_path / "elsewhere")) == ""


def test_boot_starts_the_installed_browser_with_the_cache_rule_on(tmp_path, monkeypatch):
    """The regression itself: `REQUIRE_CACHE` on, the package not in npx's cache,
    and the browser still starts, because it is on disk."""
    from src import builtin_mcp

    _installed_copy(tmp_path)
    monkeypatch.setenv("PANTHEON_NODE_MODULES", str(tmp_path / "node_modules"))
    monkeypatch.setattr(builtin_mcp, "BROWSER_MCP_REQUIRE_CACHE", True)
    monkeypatch.setattr(builtin_mcp, "_BUILTIN_SERVERS", {})
    monkeypatch.setattr(builtin_mcp, "which_tool", lambda name: "/usr/bin/node" if name == "node" else None)

    async def _never_cached(*a, **k):
        return False
    monkeypatch.setattr(builtin_mcp, "_is_npx_package_cached", _never_cached)
    real_sleep = asyncio.sleep

    async def _no_wait(seconds, *a, **k):
        return await real_sleep(0)
    monkeypatch.setattr(builtin_mcp.asyncio, "sleep", _no_wait)

    class _Recorder:
        def __init__(self):
            self.connects = []

        async def connect_server(self, **kw):
            self.connects.append(kw)
            return True

    async def drive():
        rec = _Recorder()
        await builtin_mcp.register_builtin_servers(rec)
        pending = [t for t in builtin_mcp._BG_TASKS if not t.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        return rec

    rec = asyncio.run(drive())
    browser = [c for c in rec.connects if c["server_id"] == "builtin_browser"]
    assert browser, "the installed browser server was skipped at boot"
    assert browser[0]["command"] == "/usr/bin/node"


def test_the_image_installs_it_from_the_lockfile_outside_app():
    docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY package.json package-lock.json /opt/pantheon/node/" in docker
    assert "npm ci --prefix /opt/pantheon/node --omit=dev --ignore-scripts" in docker
    assert "test -f /opt/pantheon/node/node_modules/@playwright/mcp/cli.js" in docker, (
        "a build without it must fail")
    assert "ENV PANTHEON_NODE_MODULES=/opt/pantheon/node/node_modules" in docker
    # Before `COPY . .`, so a new commit does not reinstall it.
    assert docker.index("/opt/pantheon/node/") < docker.index("\nCOPY . .\n")


@pytest.mark.parametrize("launcher", ["launch-windows.ps1", "start-macos.sh"])
def test_both_launchers_install_it_and_go_on_without_node(launcher):
    text = (ROOT / launcher).read_text(encoding="utf-8")
    assert "ci --omit=dev --ignore-scripts" in text
    assert "@playwright" in text and "cli.js" in text
    assert "package-lock.json" in text, "re-run only when the lockfile changes"
    assert "Node.js" in text and "not installed" in text, "no node is said, not fatal"
