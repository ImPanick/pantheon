# SPDX-License-Identifier: AGPL-3.0-or-later
"""Trying the app the Code window is building (`code-ide` P10, `B2330`).

The plan: "Web apps: start the dev server in the workstation, open it in the
workstation browser, the agent checks the page and screenshots it into the
review pane. Mobile apps: build the APK, install it on the person's Android
VM, the agent taps through it and reports."

**A web app.** `web_plan` reads the project's own files (`package.json`, a
lock file, `manage.py`, a Gemfile, `index.html` …) and says the command that
serves it and the port it listens on; the person sees the command and may
change it before anything runs. `start_web` runs it as the account's own
`pipe` process in the project (`ROUTES["proc_open"]`), waits for the port to
answer, reading the address the server prints when it prints one, and opens
it in the workstation's browser. `page` is the browser's frame: the picture
the agent sees when it checks the page, which the review pane shows.

**An Android app.** `android_plan` finds the Gradle wrapper and the app's id
(`applicationId`, else `namespace`, else the manifest's `package`); the build
runs in the Code window's terminal, where the person watches it. `install_app`
takes the newest `.apk` the build left under `build/outputs/apk`, reads it
from the workstation and installs it on the person's Android VM
(`phone` action `app`: `adb install -r -t`, then opened at its launcher).

Nothing here reaches the agent's loopback bridge: every route is under
`POST /api/code`, which `src/tools/system.py` refuses to it. The agent checks
the page and taps through the app with its own browser and phone tools,
under its own approvals, when the person asks it to.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import posixpath
import re
import shlex
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src.jitter import jittered

logger = logging.getLogger(__name__)

PROC_TITLE = "Pantheon dev server"
WAIT_S = 90.0
TAIL_MAX = 4000
COMMAND_MAX = 500
SCRIPTS = ("dev", "start", "serve", "preview")
APK_DIR = "build/outputs/apk"

#: The port a dev server listens on when its script doesn't say: the tool's
#: own default, in the order a script is searched for them.
_TOOL_PORTS = (
    ("next", 3000), ("nuxt", 3000), ("react-scripts", 3000), ("remix", 3000),
    ("astro", 4321), ("ng serve", 4200), ("vite", 5173), ("svelte-kit", 5173),
    ("webpack serve", 8080), ("webpack-dev-server", 8080), ("parcel", 1234),
    ("eleventy", 8080), ("gatsby", 8000), ("http-server", 8080), ("serve", 3000),
)
_PORT_IN_SCRIPT = re.compile(r"(?:--port|-p)[ =](\d{2,5})\b|\bPORT=(\d{2,5})\b")
#: An address a dev server prints when it is up ("Local: http://localhost:5174/").
_PRINTED = re.compile(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\])(?::(\d{2,5}))?(/[^\s\x1b'\"]*)?")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_APP_ID = re.compile(r"""\bapplicationId\s*(?:=\s*)?["']([A-Za-z][\w.]*)["']""")
_NAMESPACE = re.compile(r"""\bnamespace\s*(?:=\s*)?["']([A-Za-z][\w.]*)["']""")
_MANIFEST_PACKAGE = re.compile(r"""<manifest\b[^>]*\bpackage\s*=\s*["']([A-Za-z][\w.]*)["']""", re.S)


class TryRefused(Exception):
    def __init__(self, sentence: str, status: int = 400):
        super().__init__(sentence)
        self.sentence = sentence
        self.status = status


# ── what serves a web app ──────────────────────────────────────────────────

def _manager(names: Iterable[str]) -> str:
    names = set(names)
    if "pnpm-lock.yaml" in names:
        return "pnpm"
    if "yarn.lock" in names:
        return "yarn"
    if "bun.lockb" in names or "bun.lock" in names:
        return "bun"
    return "npm"


def script_port(script: str) -> Optional[int]:
    """The port a package script names, or its tool's default; None for none."""
    m = _PORT_IN_SCRIPT.search(script or "")
    if m:
        return int(m.group(1) or m.group(2))
    low = (script or "").lower()
    for tool, port in _TOOL_PORTS:
        if re.search(rf"(?<![\w-]){re.escape(tool)}(?![\w-])", low):
            return port
    return None


def web_plan(names: Iterable[str], files: Dict[str, str]) -> Optional[Dict[str, Any]]:
    """How to serve the project, from the names in its top folder and the
    text of the few files read (`package.json`, `requirements.txt`,
    `pyproject.toml`, `Gemfile`). `{"command", "port", "kind", "why"}`, or
    None when nothing here says how it serves."""
    names = set(names)
    pkg = files.get("package.json")
    if pkg:
        try:
            scripts = (json.loads(pkg) or {}).get("scripts") or {}
        except (ValueError, AttributeError):
            scripts = {}
        if isinstance(scripts, dict):
            for name in SCRIPTS:
                script = scripts.get(name)
                if isinstance(script, str) and script.strip():
                    pm = _manager(names)
                    port = script_port(script) or 3000
                    return {"command": f"{pm} run {name}", "port": port, "kind": "node",
                            "why": f"package.json's “{name}” script: {script.strip()[:120]}"}
    if "manage.py" in names:
        return {"command": "python3 manage.py runserver 127.0.0.1:8000", "port": 8000, "kind": "django",
                "why": "a Django project (manage.py)"}
    deps = (files.get("requirements.txt") or "") + "\n" + (files.get("pyproject.toml") or "")
    if re.search(r"(?im)^\s*[\"']?flask\b", deps) or re.search(r"(?i)[\"']flask[<>=~ \"']", deps):
        app = "app" if "app.py" in names else ("wsgi" if "wsgi.py" in names else "app")
        return {"command": f"python3 -m flask --app {app} run --port 5000", "port": 5000, "kind": "flask",
                "why": "a Flask app"}
    if re.search(r"(?im)^\s*[\"']?(fastapi|uvicorn)\b", deps) and "main.py" in names:
        return {"command": "python3 -m uvicorn main:app --port 8000", "port": 8000, "kind": "fastapi",
                "why": "a FastAPI app (main.py)"}
    if "Gemfile" in names and re.search(r"""gem\s+["']rails["']""", files.get("Gemfile") or ""):
        return {"command": "bin/rails server -p 3000", "port": 3000, "kind": "rails", "why": "a Rails app"}
    if names & {"hugo.toml", "hugo.yaml", "hugo.json"}:
        return {"command": "hugo server -p 1313", "port": 1313, "kind": "hugo", "why": "a Hugo site"}
    if "index.html" in names:
        return {"command": "python3 -m http.server 8000 --bind 127.0.0.1", "port": 8000, "kind": "static",
                "why": "a static site (index.html)"}
    return None


def printed_url(text: str, port: int) -> Optional[str]:
    """The local address the server printed, the last one on the port asked
    for first, else the last at all; None when it printed none."""
    clean = _ANSI.sub("", text or "")
    found = [(int(m.group(1)) if m.group(1) else 80, m.group(2) or "/") for m in _PRINTED.finditer(clean)]
    if not found:
        return None
    on_port = [f for f in found if f[0] == port]
    p, path = (on_port or found)[-1]
    return f"http://localhost:{p}{path if path.startswith('/') else '/'}"


def checked_command(value: Any) -> str:
    text = str(value or "").strip()
    if not text or len(text) > COMMAND_MAX or "\n" in text or "\x00" in text:
        raise TryRefused(f"The command is one line of at most {COMMAND_MAX} characters.")
    return text


def checked_port(value: Any) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError):
        raise TryRefused("The port is a number from 1024 to 65535.")
    if not 1024 <= port <= 65535:
        raise TryRefused("The port is a number from 1024 to 65535.")
    return port


# ── running it ─────────────────────────────────────────────────────────────

#: (owner, project) → {"proc", "command", "port", "url"}: the dev server this
#: Pantheon started for that person's project. The process is the account's.
_RUNNING: Dict[Tuple[str, str], Dict[str, Any]] = {}


async def _read_top(client, account: str, root: str) -> Tuple[List[str], Dict[str, str]]:
    listed = await client.list(account, root)
    names = [str(e.get("path") or "").strip("/") for e in (listed.get("entries") or []) if e.get("path")]
    files: Dict[str, str] = {}
    for name in ("package.json", "requirements.txt", "pyproject.toml", "Gemfile"):
        if name in names:
            try:
                got = await client.read(account, posixpath.join(root, name), max_bytes=200_000)
                files[name] = (got.get("data") or b"").decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 — a file that can't be read says nothing
                continue
    return names, files


async def plan_for(client, account: str, root: str) -> Dict[str, Any]:
    """What would serve the project and what runs now, for the Run pane."""
    names, files = await _read_top(client, account, root)
    return {"web": web_plan(names, files), "android": android_plan(names, files),
            "running": None}


async def _alive(client, account: str, proc_id: str) -> bool:
    try:
        got = await client.proc("proc_list", account, {})
    except Exception:  # noqa: BLE001 — unknown is not alive
        return False
    return any(p.get("id") == proc_id and p.get("running") for p in got.get("procs") or [])


async def running(client, owner: str, account: str, root: str) -> Optional[Dict[str, Any]]:
    """The dev server Pantheon started for this project, while it runs."""
    got = _RUNNING.get((owner, root))
    if got and await _alive(client, account, got["proc"]):
        return dict(got)
    _RUNNING.pop((owner, root), None)
    return None


async def _port_open(client, account: str, port: int) -> bool:
    got = await client.exec(account, f"(exec 3<>/dev/tcp/127.0.0.1/{int(port)}) 2>/dev/null && echo up",
                            timeout_s=5)
    return "up" in str(got.get("stdout") or "")


async def start_web(client, owner: str, account: str, root: str, *, command: Any, port: Any,
                    wait_s: float = WAIT_S, sleep=asyncio.sleep) -> Dict[str, Any]:
    """Run the dev server, wait for it, and open it in the workstation's
    browser. A server already running for the project is stopped first.
    `{"url", "port", "command", "proc", "tail", "opened"}`; refused, with the
    server's last words, when it ends or doesn't answer in time."""
    command, port = checked_command(command), checked_port(port)
    await stop_web(client, owner, account, root)
    opened = await client.proc("proc_open", account, {
        "kind": "pipe", "command": command, "cwd": root, "title": PROC_TITLE,
        "env": {"PORT": str(port), "BROWSER": "none", "CI": "1"}})
    pid = opened["id"]
    tail, since = "", {"out": 0, "err": 0}
    url = None
    until = time.monotonic() + wait_s
    try:
        while True:
            alive = True
            for stream in ("out", "err"):
                got = await client.proc("proc_read", account, {"id": pid, "since": since[stream],
                                                              "stream": stream, "wait_ms": 0})
                since[stream] = int(got.get("next") or since[stream])
                tail = (tail + base64.b64decode(got.get("data_b64") or "").decode("utf-8", "replace"))[-TAIL_MAX:]
                alive = alive and bool(got.get("running", True))
            url = printed_url(tail, port) or url
            at = int(re.search(r":(\d+)/", url).group(1)) if url else port
            if await _port_open(client, account, at):
                url = url or f"http://localhost:{port}/"
                port = at
                break
            if not alive:
                raise TryRefused("The dev server stopped before it answered. It said:\n"
                                 + (_ANSI.sub("", tail).strip()[-1500:] or "(nothing)"), 422)
            if time.monotonic() >= until:
                raise TryRefused(f"Nothing answered on port {port} after {int(wait_s)} seconds. "
                                 "The server said:\n" + (_ANSI.sub("", tail).strip()[-1500:] or "(nothing)"), 504)
            await sleep(jittered(1.5))
    except BaseException:
        try:
            await client.proc("proc_close", account, {"id": pid})
        except Exception:  # noqa: BLE001 — the refusal is the answer
            pass
        raise
    _RUNNING[(owner, root)] = {"proc": pid, "command": command, "port": port, "url": url}
    shown = True
    try:
        await client.browser(account, "open", holder="person", url=url)
    except Exception as e:  # noqa: BLE001 — the server runs; the browser is a convenience
        logger.info("dev server up but the browser didn't open it: %s", e)
        shown = False
    return {"url": url, "port": port, "command": command, "proc": pid,
            "tail": _ANSI.sub("", tail)[-1500:], "opened": shown}


async def stop_web(client, owner: str, account: str, root: str) -> bool:
    got = _RUNNING.pop((owner, root), None)
    if not got:
        return False
    try:
        await client.proc("proc_close", account, {"id": got["proc"]})
    except Exception:  # noqa: BLE001 — gone already is stopped
        pass
    return True


async def page(client, account: str) -> Dict[str, Any]:
    """The workstation browser's page as a picture: what the agent sees."""
    got = await client.browser(account, "frame", holder="person")
    if not got or not got.get("data_b64"):
        raise TryRefused("The workstation's browser has no page to show yet.", 404)
    return {k: got.get(k) for k in ("mime", "data_b64", "url", "title", "width", "height")}


# ── an Android app ─────────────────────────────────────────────────────────

def app_id(files: Dict[str, str]) -> Optional[str]:
    """The app's id from its Gradle file or manifest, or None. Only a
    well-formed id is answered: the phone refuses any other."""
    from workstation import protocol as P
    for key in ("app/build.gradle.kts", "app/build.gradle", "build.gradle.kts", "build.gradle"):
        text = files.get(key) or ""
        m = _APP_ID.search(text) or _NAMESPACE.search(text)
        if m and P.is_app_id(m.group(1)):
            return m.group(1)
    for key in ("app/src/main/AndroidManifest.xml", "src/main/AndroidManifest.xml"):
        m = _MANIFEST_PACKAGE.search(files.get(key) or "")
        if m and P.is_app_id(m.group(1)):
            return m.group(1)
    return None


def android_plan(names: Iterable[str], files: Dict[str, str]) -> Optional[Dict[str, Any]]:
    """How to build the project's debug app, or None when it isn't an
    Android project. The app's id is read later (`android_files`)."""
    names = set(names)
    if not (names & {"settings.gradle", "settings.gradle.kts"}) and "gradlew" not in names:
        return None
    gradle = "./gradlew" if "gradlew" in names else "gradle"
    return {"build": f"{gradle} assembleDebug", "kind": "android"}


async def android_files(client, account: str, root: str) -> Dict[str, str]:
    got: Dict[str, str] = {}
    for key in ("app/build.gradle.kts", "app/build.gradle", "build.gradle.kts", "build.gradle",
                "app/src/main/AndroidManifest.xml", "src/main/AndroidManifest.xml"):
        try:
            r = await client.read(account, posixpath.join(root, key), max_bytes=200_000)
        except Exception:  # noqa: BLE001 — a file that isn't there says nothing
            continue
        got[key] = (r.get("data") or b"").decode("utf-8", "replace")
    return got


async def newest_apk(client, account: str, root: str) -> Optional[Dict[str, Any]]:
    """The newest `.apk` a build left in the project, `{"path", "size"}`."""
    cmd = (f"find {shlex.quote(root)} -path '*/{APK_DIR}/*' -name '*.apk' -type f "
           f"-not -path '*/node_modules/*' -printf '%T@ %s %p\\n' 2>/dev/null | sort -rn | head -n 1")
    got = await client.exec(account, cmd, timeout_s=30)
    line = str(got.get("stdout") or "").strip()
    if not line:
        return None
    _t, size, path = line.split(" ", 2)
    if not (path == root or path.startswith(root.rstrip("/") + "/")):
        return None
    return {"path": path, "size": int(size)}


async def install_app(client, account: str, root: str, *, package: Any = None) -> Dict[str, Any]:
    """Install the newest built app on the person's Android VM and open it."""
    from workstation import protocol as P
    apk = await newest_apk(client, account, root)
    if apk is None:
        raise TryRefused("No built app yet: build it first (Build in Run → Try the app), then install.", 404)
    if apk["size"] > P.MAX_FILE_BYTES:
        raise TryRefused(f"{posixpath.basename(apk['path'])} is {apk['size']:,} bytes; the phone takes an app "
                         f"of at most {P.MAX_FILE_BYTES:,}.", 413)
    if package is not None and package != "":
        if not P.is_app_id(package):
            raise TryRefused("The app's id is like com.example.app.")
    else:
        package = app_id(await android_files(client, account, root))
    got = await client.read(account, apk["path"], max_bytes=P.MAX_FILE_BYTES)
    data = got.get("data") or b""
    answer = await client.phone(account, "app", holder="person", name=posixpath.basename(apk["path"]),
                                data_b64=base64.b64encode(data).decode(), package=package or None,
                                launch=True)
    return {"apk": posixpath.relpath(apk["path"], root), "bytes": len(data),
            "package": answer.get("package") or package or "", "opened": bool(answer.get("opened"))}


# ── what the agent is asked ────────────────────────────────────────────────

def check_page_message(url: str) -> str:
    return (f"The dev server is running at {url} and it's open in the workstation's browser. "
            "Check the page with your browser tool: read it, try its main controls, and take a "
            "screenshot. Then report what works and what's broken, with the file to fix for each.")


def tap_through_message(package: str) -> str:
    what = f"The app {package}" if package else "The app"
    return (f"{what} is installed and open on the phone. Tap through it with the phone: each "
            "screen, its main buttons and a back press, taking a screenshot of each. Then report "
            "what works and what's broken, with the file to fix for each.")
