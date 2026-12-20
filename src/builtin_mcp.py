# SPDX-License-Identifier: AGPL-3.0-or-later
"""
builtin_mcp.py

Auto-registration of built-in MCP servers on startup.
Each server runs as a stdio subprocess managed by McpManager.
"""

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys

from core.platform_compat import IS_WINDOWS, which_tool
from src.runtime_paths import get_app_root
from src.env_flags import env_flag

logger = logging.getLogger(__name__)


def _find_npx() -> str:
    """Find the npx binary, checking common locations if not on PATH.

    On Windows the shim is `npx.cmd`, which `which_tool` resolves via PATHEXT.
    """
    npx = which_tool("npx")
    if npx:
        return npx
    if IS_WINDOWS:
        # Minimal-PATH fallbacks: npm's global bin lives under %APPDATA%\npm,
        # and node's installer dir carries npx.cmd alongside node.exe.
        appdata = os.environ.get("APPDATA", os.path.expanduser("~"))
        for candidate in (
            os.path.join(appdata, "npm", "npx.cmd"),
            r"C:\Program Files\nodejs\npx.cmd",
        ):
            if os.path.isfile(candidate):
                return candidate
        node = which_tool("node")
        if node:
            cand = os.path.join(os.path.dirname(node), "npx.cmd")
            if os.path.isfile(cand):
                return cand
        return "npx.cmd"  # fallback, will fail with a clear error
    # Common POSIX locations when PATH is minimal (e.g. systemd)
    for candidate in [
        os.path.expanduser("~/.npm-global/bin/npx"),
        os.path.expanduser("~/.local/bin/npx"),
        "/usr/local/bin/npx",
        "/usr/bin/npx",
    ]:
        if os.path.isfile(candidate):
            return candidate
    # Try to find node and use npx from same dir
    node = shutil.which("node")
    if node:
        npx_candidate = os.path.join(os.path.dirname(node), "npx")
        if os.path.isfile(npx_candidate):
            return npx_candidate
    return "npx"  # fallback, will fail with a clear error

# Server definitions: id -> (script path relative to project root, display name)
#
# bash / python / filesystem / web_search were folded into native in-process
# execution (src/tool_execution.py:_direct_fallback). Those trivial subprocess
# wrappers are gone.
#
# image_gen / rag / email still run as stdio MCP servers — each carries
# hundreds of LOC of unique IMAP / HTTP / manager logic not worth duplicating
# into the native path right now.
#
# **`memory` was here and is not, and the reason is a correctness one rather
# than a tidiness one** (`B67`, `D-2026-09-14-01`). `manage_memory` dispatches
# **in-process** through `dispatch_ai_tool` -> `do_manage_memory`; it has no
# `_MCP_TOOL_MAP` entry and no `mcp__*` name in `TOOL_TAGS`, so nothing could
# reach `mcp__memory__manage_memory` by any path. Connecting it spawned a
# subprocess that built a second `MemoryVectorStore` — an embedding model in
# RAM — and held it for the process lifetime to serve zero calls. On the
# owner's deployment the tool was offered 22 times and called 0 (`P17-08`).
#
# **`B66`'s answer does not transfer, and that is the interesting part.** There
# the fix was to ROUTE `manage_rag` to its server, because the in-process form
# was a third, smaller implementation missing the action the prompt asked for.
# Here the two are identical in surface — the same five actions and the same
# four properties, the prose descriptions differing in wording only — so
# routing buys nothing, and it would cost something real:
# `src/app_initializer.py`'s `initialize_managers` builds a `MemoryVectorStore` in THIS process and
# holds it for the process lifetime, and retrieval reads it during a turn. A
# write performed in the subprocess updates the subprocess's index; this
# process's does not learn about it. Memory added during a turn would be
# invisible to retrieval until a reload. That is a regression, not a latency
# trade.
#
# The file stays. `mcp_servers/memory_server.py` is a working standalone MCP
# server and anybody may point a client at it — what changed is that Pantheon
# no longer spawns one nothing can call (`Law 1`: no capability a person can
# reach today stops working).
_BUILTIN_SERVERS = {
    "image_gen":  ("mcp_servers/image_gen_server.py",  "Built-in: Image Generation"),
    "rag":        ("mcp_servers/rag_server.py",        "Built-in: RAG"),
    "email":      ("mcp_servers/email_server.py",      "Built-in: Email"),
}

# `B2615`. The browser server's package, as `package.json` pins it.
#
# It was `@playwright/mcp@latest`, and nothing put that package on disk: the
# image installed node, npm and Chromium but not the server, and
# `BROWSER_MCP_REQUIRE_CACHE` (below, `Law 16`) rightly refuses to fetch it at
# boot. So on every fresh install, Docker and native alike, the built-in browser
# was skipped with a warning before anyone had clicked anything — measured on
# `89827c7` by booting a clean checkout: RAG, Image Generation and Email
# connected, `Built-in: Browser is not available`. `@latest` also meant the
# version was whatever the registry said that day (`B320`'s defect, in npm).
#
# Now the version is a reviewed line in `package.json` that Dependabot watches,
# the image installs it with `npm ci` (lockfile, sha512) at build time, and the
# launchers do the same, so the server is on disk from the first boot.
BROWSER_MCP_PACKAGE = "@playwright/mcp"


def _pinned_browser_package(base_dir: str | None = None) -> str:
    """`@playwright/mcp@<version>` from `package.json`, or the bare name."""
    path = os.path.join(base_dir or get_app_root(), "package.json")
    try:
        with open(path, encoding="utf-8") as fh:
            version = str((json.load(fh).get("dependencies") or {}).get(BROWSER_MCP_PACKAGE) or "").strip()
    except (OSError, ValueError, AttributeError):
        version = ""
    return f"{BROWSER_MCP_PACKAGE}@{version}" if version else BROWSER_MCP_PACKAGE


def _node_modules_roots(base_dir: str | None = None) -> list[str]:
    """Where an installed `@playwright/mcp` may live, most specific first.

    `PANTHEON_NODE_MODULES` is the image's (`/opt/pantheon/node/node_modules`,
    outside `/app`, which compose may bind-mount over); the app root's own
    `node_modules` is what the launchers' `npm ci` fills on a native install.
    """
    roots = []
    configured = os.environ.get("PANTHEON_NODE_MODULES", "").strip()
    if configured:
        roots.append(configured)
    roots.append(os.path.join(base_dir or get_app_root(), "node_modules"))
    return list(dict.fromkeys(roots))


def vendored_browser_cli(base_dir: str | None = None) -> str:
    """The installed Playwright MCP entry point, or "" when none is on disk."""
    for root in _node_modules_roots(base_dir):
        cli = os.path.join(root, *BROWSER_MCP_PACKAGE.split("/"), "cli.js")
        if os.path.isfile(cli):
            return cli
    return ""


# NPX-based built-in servers (run via npx, not Python). The browser runs from
# its installed copy with node when there is one (`builtin_connect_spec`); npx
# is the fallback for an install that has not run `npm ci`.
_BUILTIN_NPX_SERVERS = {
    "builtin_browser": {
        "name": "Built-in: Browser",
        "command": "npx",
        "args": ["-y", _pinned_browser_package(), "--headless", "--caps", "vision"],
    }
}

# Global flag to disable MCP if there are compatibility issues
MCP_DISABLED = env_flag("PANTHEON_DISABLE_MCP", False)
# Default ON as of 2026-08-31 (`Law 16`). This used to default OFF, which meant
# `npx -y @playwright/mcp@latest` ran ~3 seconds after every boot — installing
# from registry.npmjs.org on first start and re-checking the `@latest` dist-tag
# on every subsequent one. A fresh install with no account, no key and no user
# action reached the public internet before anyone had clicked anything, which
# is the single clearest contradiction of a self-hosted-first product.
#
# The capability is not removed. Browser automation still starts the instant the
# package is present in the npm cache or vendored into the image. What changed is
# that Pantheon no longer goes and gets it uninvited.
BROWSER_MCP_REQUIRE_CACHE = env_flag("PANTHEON_BROWSER_MCP_REQUIRE_CACHE", True)


# Strong references to the fire-and-forget startup tasks scheduled below, so
# the server registration is not collected mid-run (`src/background_tasks.py`).
from src.background_tasks import BACKGROUND_TASKS as _BG_TASKS  # noqa: E402,F401 — tests read it
from src.background_tasks import spawn_tracked as _spawn_bg  # noqa: E402

def _find_browser_executable() -> str:
    """Find a browser binary for the built-in Playwright MCP server.

    Docker images ship Debian's `chromium`; desktop installs may already have
    Chrome/Chromium in a conventional location. If nothing is found, return an
    empty string and let Playwright MCP use its own default browser/channel.
    """
    configured = os.environ.get("PANTHEON_BROWSER_EXECUTABLE", "").strip()
    if configured:
        return configured
    for name in ("google-chrome", "chromium", "chromium-browser"):
        path = shutil.which(name)
        if path:
            return path
    for candidate in (
        "/opt/google/chrome/chrome",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ):
        if os.path.isfile(candidate):
            return candidate
    return ""


def _browser_mcp_args(args: list[str]) -> list[str]:
    """Return Playwright MCP args with a concrete browser executable when found."""
    out = list(args or [])
    if "--executable-path" not in out:
        browser = _find_browser_executable()
        if browser:
            out.extend(["--executable-path", browser])
    # env-spelling: `B91` holds this one, and it is the mirror image of its
    # neighbour below. Widening the OFF-list drops `--isolated` for a host
    # carrying `PANTHEON_BROWSER_ISOLATED=off`, so the browser would start
    # reusing a persistent profile — a loosening, where `NO_SANDBOX` widening is
    # a tightening. Same shape, opposite direction, so only one moved.
    if os.environ.get("PANTHEON_BROWSER_ISOLATED", "1").lower() not in ("0", "false", "no"):
        if "--isolated" not in out and "--user-data-dir" not in out:
            out.append("--isolated")
    # `B91`. `PANTHEON_BROWSER_NO_SANDBOX=off` used to leave `--no-sandbox` on,
    # because `off` was in no off-list here. Widening only ever restores the
    # sandbox.
    if env_flag("PANTHEON_BROWSER_NO_SANDBOX", True):
        if "--no-sandbox" not in out and "--sandbox" not in out:
            out.append("--no-sandbox")
    return out


def builtin_python_env(base_dir: str) -> dict[str, str]:
    """Environment for built-in Python MCP subprocesses.

    The app root must be importable so mcp_servers can import local modules, but
    replacing PYTHONPATH entirely hides site-packages in container/dev launches
    that rely on PYTHONPATH for their active environment.
    """
    existing = os.environ.get("PYTHONPATH", "")
    parts = [base_dir]
    for item in existing.split(os.pathsep):
        if item and item not in parts:
            parts.append(item)
    return {"PYTHONPATH": os.pathsep.join(parts)}


def builtin_connect_spec(server_id: str, base_dir: str | None = None) -> dict | None:
    """How one built-in MCP server is launched. Returns None for a stranger.

    `P8-43`. There were two answers to this question and only one of them was
    a function. Boot built the launch line inline inside
    `register_builtin_servers._start_npx_servers` — the browser's
    `_browser_mcp_args` rewrite, its `XDG_CACHE_HOME` /
    `PLAYWRIGHT_BROWSERS_PATH` pair, the npx binary — while the reconnect path
    (`McpManager._reconnect_builtin`) knew only `_BUILTIN_SERVERS`, the
    **three**-entry Python map, and returned False for everything else. So
    `builtin_browser`, which `McpManager.is_builtin` calls built-in by its own
    prefix rule and which therefore takes the reconnect branch when a call
    fails, could never be reconnected: a crashed Playwright server answered
    every subsequent call with "MCP server crashed and reconnect failed" until
    somebody opened Settings and pressed Reconnect by hand.

    (The row said four entries. It is three: `memory` was removed from this map
    by `B67` and the count was not re-measured.)

    One definition, so a change to how the browser starts reaches
    the restart as well as the start (`Law 14`).
    """
    base_dir = base_dir or get_app_root()

    if server_id in _BUILTIN_SERVERS:
        script, name = _BUILTIN_SERVERS[server_id]
        script_path = os.path.join(base_dir, script)
        return {
            "kind": "python",
            "name": name,
            "command": sys.executable,
            "args": [script_path],
            "env": builtin_python_env(base_dir),
            "script_path": script_path,
            "package": None,
        }

    cfg = _BUILTIN_NPX_SERVERS.get(server_id)
    if cfg is None:
        return None

    args = _browser_mcp_args(cfg["args"]) if server_id == "builtin_browser" else list(cfg["args"])
    command = _find_npx()
    kind = "npx"
    if server_id == "builtin_browser":
        # `B2615`. The installed copy, run by node: no npx, no registry, no
        # cache probe. The flags are the same ones npx would have passed.
        cli = vendored_browser_cli(base_dir)
        node = which_tool("node") if cli else None
        if cli and node:
            kind, command = "node", node
            # `cfg["args"]` opens with `-y <package>`, which only npx reads.
            args = [cli] + args[2:]
    env = None
    if server_id == "builtin_browser":
        cache_home = os.environ.get(
            "PANTHEON_BROWSER_MCP_CACHE",
            os.path.join(base_dir, "data", "local", "playwright-mcp-cache"),
        )
        try:
            os.makedirs(cache_home, exist_ok=True)
        except OSError as e:
            logger.warning(f"Could not create browser MCP cache dir {cache_home}: {e}")
        env = {
            "XDG_CACHE_HOME": cache_home,
            "PLAYWRIGHT_BROWSERS_PATH": os.path.join(cache_home, "browsers"),
        }
    return {
        "kind": kind,
        "name": cfg["name"],
        "command": command,
        "args": args,
        "env": env,
        "script_path": None,
        # A node launch has no package to look for in npx's cache.
        "package": _npx_package_from_args(args) if kind == "npx" else None,
    }


async def register_builtin_servers(mcp_manager):
    """Connect all built-in MCP servers to the manager."""
    if MCP_DISABLED:
        logger.info("Built-in MCP servers disabled via PANTHEON_DISABLE_MCP")
        return

    base_dir = get_app_root()

    async def _connect_python_server(server_id: str, spec: dict):
        name = spec["name"]
        try:
            ok = await mcp_manager.connect_server(
                server_id=server_id,
                name=name,
                transport="stdio",
                command=spec["command"],
                args=spec["args"],
                env=spec["env"],
            )
            if ok:
                logger.info(f"Built-in MCP server registered: {name}")
            else:
                logger.warning(f"Built-in MCP server failed to connect: {name}")
        except asyncio.CancelledError:
            logger.warning(f"Built-in MCP server {name} cancelled")
            raise
        except BaseException as e:
            logger.warning(f"Built-in MCP server {name} error: {type(e).__name__}: {e}")

    for server_id in _BUILTIN_SERVERS:
        spec = builtin_connect_spec(server_id, base_dir)
        if not os.path.exists(spec["script_path"]):
            logger.warning(f"Built-in MCP server script not found: {spec['script_path']}")
            continue
        _spawn_bg(_connect_python_server(server_id, spec))

    # Register NPX-based servers in the background (they take longer to start)
    npx_path = _find_npx()
    logger.info(f"NPX binary resolved to: {npx_path}")

    async def _start_npx_servers():
        await asyncio.sleep(3)  # let Python servers finish first
        for server_id, cfg in _BUILTIN_NPX_SERVERS.items():
            # Browser automation is a shipped built-in, and it starts as soon
            # as its package is on disk. It is not fetched at boot: an install
            # that wants Pantheon to download it can set
            # PANTHEON_BROWSER_MCP_REQUIRE_CACHE=0, which is a deliberate,
            # recorded choice rather than the silent default it used to be.
            spec = builtin_connect_spec(server_id, base_dir)
            args = spec["args"]
            pkg_spec = spec["package"]
            if BROWSER_MCP_REQUIRE_CACHE and pkg_spec and not await _is_npx_package_cached(npx_path, pkg_spec):
                logger.warning(
                    f"{cfg['name']} is not available.\n"
                    f"  Reason: npm package {pkg_spec!r} is not installed in the npx cache.\n"
                    f"  Impact: tools provided by this MCP server will be unavailable.\n"
                    f"  Fix:    in the Pantheon folder: npm ci --omit=dev --ignore-scripts\n"
                    f"          (or {os.path.basename(npx_path)} -y {pkg_spec} --version),\n"
                    f"          then restart Pantheon. The launchers and the image do this.\n"
                    f"  Notes:  PANTHEON_BROWSER_MCP_REQUIRE_CACHE=1 is set, "
                    f"so Pantheon will not install browser automation on startup."
                )
                continue

            logger.info(f"Starting built-in server: {cfg['name']} ({spec['command']} {' '.join(args)})")
            try:
                ok = await mcp_manager.connect_server(
                    server_id=server_id,
                    name=spec["name"],
                    transport="stdio",
                    command=spec["command"],
                    args=args,
                    env=spec["env"],
                )
                if ok:
                    logger.info(f"Built-in NPX server registered: {cfg['name']}")
                else:
                    logger.warning(f"Built-in NPX server failed to connect: {cfg['name']}")
            except asyncio.CancelledError:
                raise
            except BaseException as e:
                logger.warning(f"Built-in NPX server {cfg['name']} error: {type(e).__name__}: {e}")

    _spawn_bg(_start_npx_servers())


def _npx_package_from_args(args):
    """Pick the package spec out of an npx args list shaped like
    ['-y', '<package@version>', ...flags]. Returns None if the
    convention doesn't match (we then skip the cache check and just
    try the connect)."""
    if not args:
        return None
    if "-y" in args:
        idx = args.index("-y") + 1
        if idx < len(args) and not args[idx].startswith("-"):
            return args[idx]
    # No -y prefix: first non-flag arg is the package
    for a in args:
        if not a.startswith("-"):
            return a
    return None


async def _is_npx_package_cached(npx_path, package_spec, timeout_s=5):
    """Probe whether an npx package is already in the local cache.

    First checks the local `_npx` cache for an installed package. If the
    package is not found there, falls back to `npx --no-install <pkg>
    --version` so older npm layouts still work without downloading.
    """
    if _is_package_in_npx_cache(package_spec):
        return True

    try:
        proc = await asyncio.create_subprocess_exec(
            npx_path, "--no-install", package_spec, "--version",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except NotImplementedError:
        try:
            result = subprocess.run(
                [npx_path, "--no-install", package_spec, "--version"],
                capture_output=True,
                timeout=timeout_s,
            )
        except (subprocess.TimeoutExpired, OSError, ValueError):
            return False
        return result.returncode == 0 and bool(result.stdout.strip())
    except (OSError, ValueError):
        return False
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except asyncio.TimeoutError:
        try:
            proc.kill()
            await proc.wait()
        except Exception:
            pass
        return False
    except asyncio.CancelledError:
        # The probe was cancelled (e.g. app shutdown). Reap the child so it
        # isn't orphaned, then propagate the cancellation.
        try:
            proc.kill()
            await proc.wait()
        except Exception:
            pass
        raise
    return proc.returncode == 0 and bool(stdout.strip())


def _is_package_in_npx_cache(package_spec):
    """Return True when npm's `_npx` cache already contains package_spec."""
    package_name = _npx_package_name(package_spec)
    if not package_name:
        return False

    for cache_root in _npm_cache_roots():
        npx_root = os.path.join(cache_root, "_npx")
        if _npx_cache_contains_package(npx_root, package_name):
            return True
    return False


def _npx_package_name(package_spec):
    """Strip a version/range suffix from an npm package spec."""
    if not package_spec:
        return ""
    if package_spec.startswith("@"):
        parts = package_spec.split("@", 2)
        if len(parts) >= 3:
            return f"@{parts[1]}"
        return package_spec
    return package_spec.split("@", 1)[0]


def _npm_cache_roots():
    roots = []
    configured = os.environ.get("npm_config_cache")
    if configured:
        roots.append(os.path.expanduser(configured))
    roots.append(os.path.join(os.path.expanduser("~"), ".npm"))
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        roots.append(os.path.join(local_app_data, "npm-cache"))
    return list(dict.fromkeys(roots))


def _npx_cache_contains_package(npx_root, package_name):
    if not os.path.isdir(npx_root):
        return False
    package_path = os.path.join("node_modules", *package_name.split("/"), "package.json")
    try:
        entries = list(os.scandir(npx_root))
    except OSError:
        return False
    for entry in entries:
        try:
            is_dir = entry.is_dir()
        except OSError:
            continue
        cached_name = _cached_package_name(os.path.join(entry.path, package_path))
        if is_dir and cached_name == package_name:
            return True
    return False


def _cached_package_name(package_json_path):
    try:
        with open(package_json_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return ""
    return str(data.get("name", "")).strip()
