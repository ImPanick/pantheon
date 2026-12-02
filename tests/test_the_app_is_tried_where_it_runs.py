# SPDX-License-Identifier: AGPL-3.0-or-later
"""Trying the app the Code window builds (`code-ide` P10, `B2330`).

The plan: "Web apps: start the dev server in the workstation, open it in the
workstation browser, the agent checks the page and screenshots it into the
review pane. Mobile apps: build the APK, install it on the person's Android
VM, the agent taps through it and reports."

`src/code_try.py` over a fake workstation that keeps the protocol's shapes
(`proc_open`/`proc_read`/`proc_close`, `exec`, `browser`, `read`, `phone`),
and the phone's own `app` action's checks (`workstation/phone.py`).
"""
from types import SimpleNamespace

import asyncio
import base64
import json
import subprocess

import pytest

from src import code_try as TRY
from workstation import protocol as P

ROOT = "/home/ada/projects/shop"


# ── what serves a web app ──────────────────────────────────────────────────

@pytest.mark.parametrize("names,pkg,command,port", [
    ({"package.json"}, {"scripts": {"dev": "vite"}}, "npm run dev", 5173),
    ({"package.json", "pnpm-lock.yaml"}, {"scripts": {"dev": "next dev -p 4000"}}, "pnpm run dev", 4000),
    ({"package.json", "yarn.lock"}, {"scripts": {"start": "react-scripts start"}}, "yarn run start", 3000),
    ({"package.json", "bun.lock"}, {"scripts": {"dev": "astro dev"}}, "bun run dev", 4321),
    ({"package.json"}, {"scripts": {"start": "ng serve"}}, "npm run start", 4200),
    ({"package.json"}, {"scripts": {"dev": "PORT=8123 node server.js"}}, "npm run dev", 8123),
    ({"package.json"}, {"scripts": {"dev": "node server.js"}}, "npm run dev", 3000),
])
def test_a_node_project_serves_with_its_own_script_and_manager(names, pkg, command, port):
    got = TRY.web_plan(names, {"package.json": json.dumps(pkg)})
    assert (got["command"], got["port"], got["kind"]) == (command, port, "node")
    assert "package.json" in got["why"]


def test_other_projects_and_none():
    assert TRY.web_plan({"manage.py"}, {})["command"].startswith("python3 manage.py runserver 127.0.0.1:8000")
    flask = TRY.web_plan({"app.py", "requirements.txt"}, {"requirements.txt": "Flask==3.1\n"})
    assert flask["port"] == 5000 and "--app app" in flask["command"]
    rails = TRY.web_plan({"Gemfile", "bin"}, {"Gemfile": "gem 'rails', '~> 8.0'\n"})
    assert rails["command"] == "bin/rails server -p 3000"
    assert TRY.web_plan({"index.html"}, {})["kind"] == "static"
    assert TRY.web_plan({"package.json"}, {"package.json": "{not json"}) is None
    assert TRY.web_plan({"README.md"}, {}) is None
    # A test script is not a server.
    assert TRY.web_plan({"package.json"}, {"package.json": json.dumps({"scripts": {"test": "jest"}})}) is None


def test_the_address_the_server_printed_wins():
    vite = "\x1b[32m  ➜  Local:\x1b[0m   http://localhost:5174/\n  ➜  Network: use --host"
    assert TRY.printed_url(vite, 5173) == "http://localhost:5174/"
    assert TRY.printed_url("Listening on http://127.0.0.1:3000 and http://localhost:9999/x", 3000) == "http://localhost:3000/"
    assert TRY.printed_url("nothing yet", 3000) is None


@pytest.mark.parametrize("bad", ["", "a\nb", "x" * 501])
def test_the_command_is_one_line(bad):
    with pytest.raises(TRY.TryRefused):
        TRY.checked_command(bad)


@pytest.mark.parametrize("bad", [None, "http", 80, 70000])
def test_the_port_is_an_unprivileged_one(bad):
    with pytest.raises(TRY.TryRefused):
        TRY.checked_port(bad)


# ── running it ─────────────────────────────────────────────────────────────

class Station:
    """A workstation: one dev server process that prints, then listens."""

    def __init__(self, *, prints=b"", up_after=1, dies=False, files=None, apk=None):
        self.prints, self.up_after, self.dies = prints, up_after, dies
        self.reads = 0
        self.opened, self.closed, self.browsed, self.phoned = [], [], [], []
        self.files = files or {}
        self.apk = apk

    async def proc(self, name, account, body=None):
        body = body or {}
        if name == "proc_open":
            self.opened.append(body)
            return {"id": "p1"}
        if name == "proc_read":
            self.reads += 1
            data = self.prints if body.get("stream") == "out" and body.get("since") == 0 else b""
            running = not (self.dies and self.reads >= 2)
            return {"data_b64": base64.b64encode(data).decode(), "next": len(data), "running": running}
        if name == "proc_close":
            self.closed.append(body["id"])
            return {"id": body["id"], "closed": True}
        if name == "proc_list":
            return {"procs": [{"id": "p1", "running": "p1" not in self.closed}]}
        raise AssertionError(name)

    async def exec(self, account, command, **kw):
        if "/dev/tcp/" in command:
            return {"stdout": "up\n" if self.reads >= 2 * self.up_after and not self.dies else ""}
        if command.startswith("find "):
            assert ROOT in command and "build/outputs/apk" in command
            return {"stdout": f"1700000000.0 {self.apk[1]} {self.apk[0]}\n" if self.apk else ""}
        raise AssertionError(command)

    async def browser(self, account, action, *, holder="agent", **fields):
        self.browsed.append((action, holder, fields))
        if action == "frame":
            return {"mime": "image/png", "data_b64": "iVBO", "url": "http://localhost:5174/", "title": "Shop"}
        return {"ok": True}

    async def list(self, account, path=None, **kw):
        return {"entries": [{"path": n, "type": "file"} for n in self.files]}

    async def read(self, account, path, *, offset=0, max_bytes=None):
        rel = path[len(ROOT) + 1:]
        if self.apk and path == self.apk[0]:
            return {"data": b"PK\x03\x04apk"}
        if rel not in self.files:
            raise OSError(path)
        return {"data": self.files[rel].encode()}

    async def phone(self, account, action, *, holder="agent", **fields):
        self.phoned.append((action, holder, fields))
        return {"ok": True, "action": "app", "package": fields.get("package") or "", "opened": bool(fields.get("package"))}


async def _no_sleep(_s):
    return None


@pytest.fixture(autouse=True)
def _clear():
    TRY._RUNNING.clear()
    yield
    TRY._RUNNING.clear()


def test_the_dev_server_runs_as_the_account_answers_and_opens_in_its_browser():
    st = Station(prints=b"  Local:   http://localhost:5174/\n", up_after=2)
    got = asyncio.run(TRY.start_web(st, "ada", "ada", ROOT, command="npm run dev", port=5173, sleep=_no_sleep))
    assert got["url"] == "http://localhost:5174/" and got["port"] == 5174 and got["opened"]
    opened = st.opened[0]
    assert opened["kind"] == "pipe" and opened["cwd"] == ROOT and opened["command"] == "npm run dev"
    assert opened["env"]["PORT"] == "5173" and opened["env"]["BROWSER"] == "none"
    assert st.browsed == [("open", "person", {"url": "http://localhost:5174/"})]
    assert asyncio.run(TRY.running(st, "ada", "ada", ROOT))["url"] == "http://localhost:5174/"
    assert asyncio.run(TRY.running(st, "bea", "bea", ROOT)) is None      # another person's isn't theirs
    assert "localhost:5174" in TRY.check_page_message(got["url"]) and "screenshot" in TRY.check_page_message(got["url"])


def test_a_server_that_stops_is_refused_with_what_it_said_and_closed():
    st = Station(prints=b"Error: Cannot find module 'vite'\n", dies=True)
    with pytest.raises(TRY.TryRefused) as no:
        asyncio.run(TRY.start_web(st, "ada", "ada", ROOT, command="npm run dev", port=5173, sleep=_no_sleep))
    assert no.value.status == 422 and "Cannot find module 'vite'" in no.value.sentence
    assert st.closed == ["p1"] and TRY._RUNNING == {} and st.browsed == []


def test_a_server_that_never_answers_is_refused_in_time_and_closed():
    st = Station(prints=b"compiling...\n", up_after=10_000)
    with pytest.raises(TRY.TryRefused) as no:
        asyncio.run(TRY.start_web(st, "ada", "ada", ROOT, command="npm run dev", port=3000,
                                  wait_s=0, sleep=_no_sleep))
    assert no.value.status == 504 and "compiling" in no.value.sentence and st.closed == ["p1"]


def test_starting_again_stops_the_one_before_and_stop_stops_it():
    st = Station(up_after=1)
    asyncio.run(TRY.start_web(st, "ada", "ada", ROOT, command="npm run dev", port=3000, sleep=_no_sleep))
    asyncio.run(TRY.start_web(st, "ada", "ada", ROOT, command="npm run dev", port=3000, sleep=_no_sleep))
    assert st.closed == ["p1"]
    assert asyncio.run(TRY.stop_web(st, "ada", "ada", ROOT)) is True
    assert asyncio.run(TRY.stop_web(st, "ada", "ada", ROOT)) is False


def test_the_page_is_the_browsers_frame():
    got = asyncio.run(TRY.page(Station(), "ada"))
    assert got["mime"] == "image/png" and got["data_b64"] and got["title"] == "Shop"


# ── an Android app ─────────────────────────────────────────────────────────

def test_an_android_project_builds_with_its_wrapper_and_its_id_is_read():
    assert TRY.android_plan({"gradlew", "settings.gradle.kts", "app"}, {}) == {"build": "./gradlew assembleDebug", "kind": "android"}
    assert TRY.android_plan({"settings.gradle"}, {})["build"] == "gradle assembleDebug"
    assert TRY.android_plan({"package.json"}, {}) is None
    assert TRY.app_id({"app/build.gradle.kts": 'android {\n  namespace = "com.x.ns"\n  defaultConfig { applicationId = "com.shop.app" }\n}'}) == "com.shop.app"
    assert TRY.app_id({"app/build.gradle": "android { namespace 'com.shop.ns' }"}) == "com.shop.ns"
    assert TRY.app_id({"app/src/main/AndroidManifest.xml": '<manifest xmlns:android="x"\n package="com.old.app">'}) == "com.old.app"
    assert TRY.app_id({}) is None


def test_the_newest_build_is_installed_on_the_persons_phone_and_opened():
    st = Station(files={"app/build.gradle.kts": 'defaultConfig { applicationId = "com.shop.app" }'},
                 apk=(f"{ROOT}/app/build/outputs/apk/debug/app-debug.apk", 7))
    got = asyncio.run(TRY.install_app(st, "ada", ROOT))
    assert got == {"apk": "app/build/outputs/apk/debug/app-debug.apk", "bytes": 7, "package": "com.shop.app", "opened": True}
    action, holder, fields = st.phoned[0]
    assert (action, holder) == ("app", "person")
    assert fields["name"] == "app-debug.apk" and base64.b64decode(fields["data_b64"]) == b"PK\x03\x04apk"
    assert fields["package"] == "com.shop.app" and fields["launch"] is True
    assert "com.shop.app" in TRY.tap_through_message("com.shop.app")


def test_no_build_too_big_a_build_or_a_bad_id_is_refused():
    with pytest.raises(TRY.TryRefused) as none:
        asyncio.run(TRY.install_app(Station(), "ada", ROOT))
    assert none.value.status == 404
    big = Station(apk=(f"{ROOT}/app/build/outputs/apk/debug/app-debug.apk", P.MAX_FILE_BYTES + 1))
    with pytest.raises(TRY.TryRefused) as too_big:
        asyncio.run(TRY.install_app(big, "ada", ROOT))
    assert too_big.value.status == 413 and big.phoned == []
    elsewhere = Station(apk=("/home/ada/other/app.apk", 7))
    with pytest.raises(TRY.TryRefused):
        asyncio.run(TRY.install_app(elsewhere, "ada", ROOT))           # only an app built in this project
    bad = Station(apk=(f"{ROOT}/app/build/outputs/apk/debug/app-debug.apk", 7))
    with pytest.raises(TRY.TryRefused):
        asyncio.run(TRY.install_app(bad, "ada", ROOT, package="rm -rf /"))


# ── the phone's own checks ─────────────────────────────────────────────────

def test_the_phone_installs_only_an_apk_by_its_own_bytes():
    from workstation import phone as PH
    assert "app" in P.PHONE_ACTIONS and "app" not in P.PHONE_LOOK_ACTIONS
    fake = SimpleNamespace()
    with pytest.raises(PH.PhoneError) as not_apk:
        PH.AccountPhone.app(fake, "notes.txt", base64.b64encode(b"hello").decode())
    assert "Android app" in not_apk.value.message
    with pytest.raises(PH.PhoneError):
        PH.AccountPhone.app(fake, "app.apk", base64.b64encode(b"hello").decode())        # not a zip
    with pytest.raises(PH.PhoneError):
        PH.AccountPhone.app(fake, "../app.apk", base64.b64encode(b"PK..").decode())
    with pytest.raises(PH.PhoneError) as bad_id:
        PH.AccountPhone.app(fake, "app.apk", base64.b64encode(b"PK..").decode(), "com.x; reboot")
    assert "app's id" in bad_id.value.message
    assert P.is_app_id("com.example.app") and P.is_app_id("a.b_2")
    for bad in ("example", "com..app", ".com.app", "com.app.", "com.2app", "com.x; reboot", "a." * 200 + "b", None, 7):
        assert not P.is_app_id(bad)


def test_the_daemon_hands_the_app_to_the_phone():
    src = open("workstation/agentd.py", encoding="utf-8").read()
    assert 'if action == "app":' in src and "phone.app(body.get(\"name\"), body.get(\"data_b64\")" in src
    vm = open("workstation/vm.py", encoding="utf-8").read()
    assert '("start", "install", "edition", "transfer", "app")' in vm      # a real Android VM only


# ── the routes ─────────────────────────────────────────────────────────────

def test_the_routes_are_the_callers_and_never_the_agents(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import routes.code_routes as code_routes
    st = Station(files={"package.json": json.dumps({"scripts": {"dev": "vite"}})}, up_after=1)
    monkeypatch.setattr(code_routes, "require_user", lambda request: "ada")

    async def place(request, project):
        return SimpleNamespace(client=st, account="ada", root=ROOT)
    monkeypatch.setattr(code_routes, "_place", place)
    real = TRY.start_web

    async def start_web(*a, **k):
        return await real(*a, **k, sleep=_no_sleep)
    monkeypatch.setattr(TRY, "start_web", start_web)
    app = FastAPI()
    app.include_router(code_routes.setup_code_routes())
    c = TestClient(app)
    plan = c.get(f"/api/code/try?project={ROOT}").json()
    assert plan["web"]["command"] == "npm run dev" and plan["running"] is None and plan["android"] is None
    got = c.post("/api/code/try/web", json={"project": ROOT, "command": "npm run dev", "port": 5173})
    assert got.status_code == 200, got.text
    assert got.json()["url"] == "http://localhost:5173/" and "browser tool" in got.json()["check"]
    plan = c.get(f"/api/code/try?project={ROOT}").json()
    assert plan["running"]["command"] == "npm run dev" and plan["check"]
    assert c.get(f"/api/code/try/page?project={ROOT}").json()["mime"] == "image/png"
    assert c.post("/api/code/try/web", json={"project": ROOT, "command": "a\nb", "port": 5173}).status_code == 400
    assert c.post("/api/code/try/web/stop", json={"project": ROOT}).json() == {"stopped": True}
    assert c.post("/api/code/try/android", json={"project": ROOT}).status_code == 404
    from src.tools import system
    assert '("POST",   "/api/code")' in open(system.__file__).read()


# ── the Run pane and the review pane ───────────────────────────────────────

def test_the_run_pane_says_what_start_runs_and_the_review_pane_shows_the_page():
    script = r"""
import { webWords, androidWords } from './static/js/codeTry.js';
console.log(JSON.stringify({
  plan: webWords({web: {why: 'package.json’s “dev” script: vite', command: 'npm run dev', port: 5173}}),
  running: webWords({running: {command: 'npm run dev', url: 'http://localhost:5173/'}}),
  none: webWords({}),
  droid: androidWords({android: {build: './gradlew assembleDebug'}}),
  nodroid: androidWords({}),
}));
"""
    got = json.loads(subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True,
                                    text=True, check=True, cwd=".").stdout)
    assert got["plan"].endswith("Start runs npm run dev on port 5173.")
    assert got["running"] == "Running npm run dev at http://localhost:5173/"
    assert "asks for the command" in got["none"]
    assert "./gradlew assembleDebug" in got["droid"] and got["nodroid"] == ""
    review = open("static/js/codeReview.js", encoding="utf-8").read()
    assert "function showPage(shot)" in review and "showPage, isShown" in review
    window = open("static/js/codeWindow.js", encoding="utf-8").read()
    assert "createTryIt({" in window and "_review.showPage(shot)" in window
