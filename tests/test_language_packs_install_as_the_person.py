# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P34: language packs, new projects and the tasks they bring.

The plan: "One button per language installs its toolchain, language server,
debugger and formatter into the person's own workstation VM (.NET with
csharp-ls and netcoredbg, Go, Rust, Java, Node, Python, Swift, Dart and so
on), with the size shown first and nothing installed without the click;
"new project" templates (`dotnet new`, `cargo new`, Vite and others) and run
configurations found from the project."

Checked here: the catalogue, every script's syntax and where it downloads
from, the shared helpers run for real in a scratch home (a file of the
person's own is never replaced; removing takes only what the pack put
there), the routes' work against a stand-in workstation, the templates, the
new run configurations, and the pane's wiring in the Code window.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from src import code_dap as D
from src import code_lsp as L
from src import code_packs as PK

ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")


# ── the catalogue ───────────────────────────────────────────────────────────

def test_every_language_the_plan_names_has_a_pack():
    ids = {p.id for p in PK.PACKS}
    assert {"dotnet", "go", "rust", "java", "node", "python", "swift", "dart"} <= ids


def test_each_pack_names_its_toolchain_and_server_and_its_size():
    for p in PK.PACKS:
        roles = {part.role for part in p.parts}
        assert {"toolchain", "language server"} <= roles, p.id
        assert 0 < p.download_mb <= p.disk_mb, p.id


def test_dotnet_brings_csharp_ls_and_netcoredbg():
    parts = {part.command for part in PK.pack("dotnet").parts}
    assert {"dotnet", "csharp-ls", "fsautocomplete", "netcoredbg"} <= parts


def test_the_servers_a_pack_brings_are_ones_the_editor_starts():
    known = {c[0] for s in L.SERVERS for c in s.commands}
    for p in PK.PACKS:
        for part in p.parts:
            if part.role == "language server":
                assert part.command in known, (p.id, part.command)


def test_the_debuggers_a_pack_brings_are_ones_the_debugger_runs():
    known = {c[0] for a in D.ADAPTERS for c in a.commands} | {"debugpy", "gdb"}
    for p in PK.PACKS:
        for part in p.parts:
            if part.role == "debugger":
                assert part.command in known, (p.id, part.command)


def test_an_unknown_pack_is_not_found():
    with pytest.raises(PK.PackError) as e:
        PK.pack("cobol")
    assert e.value.status == 404


# ── the scripts ─────────────────────────────────────────────────────────────

@pytest.mark.skipif(not BASH, reason="bash not on PATH")
@pytest.mark.parametrize("p", PK.PACKS, ids=lambda p: p.id)
def test_every_script_is_valid_bash(p, tmp_path):
    for text in (PK.script_for(p), PK.remove_script_for(p)):
        f = tmp_path / "s.sh"
        f.write_text(text)
        done = subprocess.run([BASH, "-n", str(f)], capture_output=True, text=True)
        assert done.returncode == 0, (p.id, done.stderr)


@pytest.mark.parametrize("p", PK.PACKS, ids=lambda p: p.id)
def test_no_script_uses_sudo_and_each_downloads_from_its_publisher(p):
    text = PK.script_for(p)
    code = "\n".join(x for x in text.splitlines() if not x.lstrip().startswith("#"))
    assert not re.search(r"\bsudo\b", code.replace("sudo is off", "")), p.id
    assert "http://" not in text
    for url in re.findall(r"https://[^\s\"'$]+", p.body):
        host = url.split("/")[2]
        assert host in PK.HOSTS, (p.id, url)
    # Every download goes through the https-only helper or rustup's own.
    assert "curl " not in p.body, p.id


def test_the_sdks_own_usage_reporting_is_turned_off():
    assert "DOTNET_CLI_TELEMETRY_OPTOUT=1" in PK.pack("dotnet").body
    assert "--disable-analytics" in PK.pack("dart").body
    assert "--no-audit" in PK.pack("node").body


def _fake_pack(body: str) -> PK.Pack:
    return PK.Pack("demo", "Demo", ("Demo",), (PK.Part("demo-ls", "demo", "language server"),),
                   1, 1, body)


@pytest.mark.skipif(not BASH, reason="bash not on PATH")
def test_the_helpers_link_wrap_and_never_replace_the_persons_own_file(tmp_path):
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    own = home / ".local" / "bin" / "mine"
    own.write_text("#!/bin/sh\necho mine\n")
    body = r"""
room 1
mkdir -p "$P/demo/real"
printf '#!/bin/sh\necho real\n' > "$P/demo/real/demo-ls"
chmod 755 "$P/demo/real/demo-ls"
link "$P/demo/real/demo-ls" demo-ls
link "$P/demo/real/demo-ls" mine
wrap demo-wrapped "export DEMO=1
exec echo wrapped \"\$DEMO\""
finish
"""
    script = tmp_path / "install.sh"
    script.write_text(PK.script_for(_fake_pack(body)))
    env = {**os.environ, "HOME": str(home)}
    done = subprocess.run([BASH, str(script)], capture_output=True, text=True, env=env, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Left" in done.stdout and "your own file" in done.stdout
    assert own.read_text() == "#!/bin/sh\necho mine\n"
    bin_ = home / ".local" / "bin"
    assert (bin_ / "demo-ls").is_symlink()
    assert subprocess.run([str(bin_ / "demo-ls")], capture_output=True, text=True).stdout == "real\n"
    assert subprocess.run([str(bin_ / "demo-wrapped")], capture_output=True, text=True).stdout == "wrapped 1\n"
    packs = home / ".local" / "share" / "pantheon" / "packs" / "demo"
    assert (packs / ".pantheon-pack").exists()
    remove = tmp_path / "remove.sh"
    remove.write_text(PK.remove_script_for(_fake_pack(body)))
    done = subprocess.run([BASH, str(remove)], capture_output=True, text=True, env=env, timeout=60)
    assert done.returncode == 0, done.stderr
    assert not (bin_ / "demo-ls").exists() and not (bin_ / "demo-wrapped").exists()
    assert own.exists() and not packs.exists()


@pytest.mark.skipif(not BASH, reason="bash not on PATH")
def test_a_pack_stops_before_a_download_that_would_fill_the_home(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    script = tmp_path / "install.sh"
    script.write_text(PK.script_for(_fake_pack("room 999999999\nfinish\n")))
    done = subprocess.run([BASH, str(script)], capture_output=True, text=True,
                          env={**os.environ, "HOME": str(home)}, timeout=60)
    assert done.returncode == 3
    assert "needs about 999999999 MB free" in done.stderr


@pytest.mark.skipif(not BASH, reason="bash not on PATH")
def test_the_download_helper_refuses_anything_but_https(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    script = tmp_path / "install.sh"
    script.write_text(PK.script_for(_fake_pack('fetch http://example.invalid/x "$TMP/x"\n')))
    done = subprocess.run([BASH, str(script)], capture_output=True, text=True,
                          env={**os.environ, "HOME": str(home)}, timeout=60)
    assert done.returncode == 2
    assert "not https" in done.stderr


# ── against a stand-in workstation ─────────────────────────────────────────

class Station:
    def __init__(self, found=None, packs=None, free=50_000, exit_code=0):
        self.found = found or {}
        self.packs = packs or {}
        self.free = free
        self.exit_code = exit_code
        self.writes = []
        self.opened = []
        self.execs = []
        self.closed = []
        self.output = "== Installing\nok\n"
        self.running = True

    async def exec(self, account, command, **kw):
        self.execs.append(command)
        if " find " in command:
            lines = [f"cmd\t{k}\t{v}" for k, v in self.found.items()]
            lines += [f"pack\t{k}\t{v}" for k, v in self.packs.items()]
            lines.append(f"free\t{self.free}")
            return {"stdout": "\n".join(lines) + "\n", "exit_code": 0}
        return {"stdout": "made\n", "stderr": "", "exit_code": self.exit_code}

    async def write(self, account, path, data, **kw):
        self.writes.append((path, data))
        return {}

    async def proc(self, name, account, body=None):
        if name == "proc_open":
            self.opened.append(body)
            return {"id": f"p{len(self.opened)}"}
        if name == "proc_read":
            return {"data_b64": base64.b64encode(self.output.encode()).decode(),
                    "running": self.running, "exit_code": None if self.running else 0}
        if name == "proc_close":
            self.closed.append(body["id"])
            return {"closed": True}
        raise AssertionError(name)


@pytest.fixture(autouse=True)
def _no_jobs():
    PK._JOBS.clear()
    yield
    PK._JOBS.clear()


def test_status_says_which_parts_are_there_and_the_room_free():
    st = Station(found={"dotnet": "/home/a/.local/bin/dotnet", "csharp-ls": "/x/csharp-ls"},
                 packs={"dotnet": "partial"}, free=900)
    got = asyncio.run(PK.status(st, "a"))
    dotnet = next(p for p in got["packs"] if p["id"] == "dotnet")
    found = {x["command"]: bool(x["found"]) for x in dotnet["parts"]}
    assert found["dotnet"] and found["csharp-ls"] and not found["netcoredbg"]
    assert dotnet["ready"] is False and dotnet["partial"] is True
    assert dotnet["fits"] is False   # 900 MB free, 1100 needed
    assert got["free_mb"] == 900
    assert any(t["id"] == "dotnet-console" and t["ready"] for t in got["templates"])
    assert any(t["id"] == "cargo-bin" and not t["ready"] for t in got["templates"])


def test_install_writes_the_script_where_the_person_can_read_it_and_runs_it_as_them():
    st = Station()
    got = asyncio.run(PK.run(st, "a", "/home/a", "go"))
    path, text = st.writes[0]
    assert path == "/home/a/.cache/pantheon/packs/go-install.sh"
    assert text == PK.script_for(PK.pack("go"))
    opened = st.opened[0]
    assert opened["kind"] == "pipe" and opened["cwd"] == "/home/a"
    assert opened["command"].startswith("bash /home/a/.cache/pantheon/packs/go-install.sh")
    assert opened["title"].startswith(PK.TITLE_PREFIX)
    assert got["proc"] == "p1"


def test_one_install_at_a_time_for_each_person():
    st = Station()
    asyncio.run(PK.run(st, "a", "/home/a", "go"))
    with pytest.raises(PK.PackError) as e:
        asyncio.run(PK.run(st, "a", "/home/a", "rust"))
    assert e.value.status == 409 and "Go" in e.value.message
    # Another person is not held up.
    asyncio.run(PK.run(st, "b", "/home/b", "rust"))


def test_the_pane_carries_an_installs_output_and_how_it_ended():
    st = Station()
    asyncio.run(PK.run(st, "a", "/home/a", "go"))
    got = asyncio.run(PK.status(st, "a"))
    job = next(p for p in got["packs"] if p["id"] == "go")["job"]
    assert job["running"] and "Installing" in job["tail"]
    st.running = False
    got = asyncio.run(PK.status(st, "a"))
    job = next(p for p in got["packs"] if p["id"] == "go")["job"]
    assert job["running"] is False and job["ok"] is True
    # Finished, the next pack may start.
    asyncio.run(PK.run(st, "a", "/home/a", "rust"))


def test_remove_runs_the_removal_script_and_stop_ends_an_install():
    st = Station()
    asyncio.run(PK.run(st, "a", "/home/a", "node", "remove"))
    assert st.writes[0][0].endswith("node-remove.sh")
    assert st.writes[0][1] == PK.remove_script_for(PK.pack("node"))
    assert asyncio.run(PK.stop(st, "a", "node")) is True
    assert st.closed == ["p1"]
    assert asyncio.run(PK.stop(st, "a", "node")) is False


def test_rust_removal_uninstalls_rustup_only_when_the_pack_put_it_there():
    text = PK.remove_script_for(PK.pack("rust"))
    assert 'if [ "$OURS" = 1 ]' in text and "rustup\" self uninstall -y" in text


# ── new projects ───────────────────────────────────────────────────────────

def test_the_templates_the_plan_names_are_there():
    ids = {t.id for t in PK.TEMPLATES}
    assert {"dotnet-console", "cargo-bin", "vite-react", "avalonia"} <= ids
    for t in PK.TEMPLATES:
        assert t.pack in {p.id for p in PK.PACKS}, t.id


@pytest.mark.parametrize("bad", ["", "1app", "a b", "../x", "a;rm", "a" * 65, None, 3])
def test_a_new_projects_name_is_a_plain_folder_name(bad):
    with pytest.raises(PK.PackError) as e:
        PK.checked_name(bad)
    assert e.value.status == 400


def test_a_template_runs_its_generator_in_the_projects_folder():
    st = Station(found={"cargo": "/home/a/.local/bin/cargo"})
    got = asyncio.run(PK.create(st, "a", "/home/a", "cargo-bin", "hello"))
    assert got["path"] == "/home/a/projects/hello"
    cmd = st.execs[-1]
    assert "cargo new hello" in cmd and "/home/a/projects" in cmd


def test_a_template_whose_tool_is_missing_names_the_pack():
    st = Station()
    with pytest.raises(PK.PackError) as e:
        asyncio.run(PK.create(st, "a", "/home/a", "dotnet-console", "hello"))
    assert e.value.status == 409 and ".NET pack" in e.value.message


def test_a_folder_already_there_is_not_overwritten():
    st = Station(found={"cargo": "/c"}, exit_code=17)
    with pytest.raises(PK.PackError) as e:
        asyncio.run(PK.create(st, "a", "/home/a", "cargo-bin", "hello"))
    assert e.value.status == 409 and "already a folder" in e.value.message


@pytest.mark.skipif(not BASH, reason="bash not on PATH")
def test_the_go_and_python_templates_make_working_files(tmp_path):
    for tid, fname, want in (("go-module", "main.go", 'fmt.Println("Hello")'),
                             ("python", "main.py", 'print("Hello")')):
        _t, command = PK.create_command(tid, f"demo_{tid.replace('-', '_')}")
        # Only the file-writing part: the generator itself is the language's.
        tail = command.split("&& printf", 1)[1]
        name = f"x_{tid.replace('-', '_')}"
        (tmp_path / name).mkdir()
        done = subprocess.run([BASH, "-c", "printf" + tail], cwd=tmp_path / name,
                              capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        assert want in (tmp_path / name / fname).read_text()


# ── run configurations found from the project ──────────────────────────────

class Project:
    def __init__(self, names, files=None):
        self.names = names
        self.files = files or {}

    async def read(self, account, path, max_bytes=None):
        name = path.rsplit("/", 1)[-1]
        if name in self.files:
            return {"data": self.files[name].encode()}
        if name in self.names:
            return {"data": b"x"}
        raise FileNotFoundError(path)

    async def list(self, account, path=None, **kw):
        return {"entries": [{"path": n} for n in self.names]}


def _tasks(names, files=None):
    return {t["command"] for t in asyncio.run(D.tasks(Project(names, files), "a", "/p"))["tasks"]}


def test_a_dotnet_solution_builds_and_tests():
    got = _tasks(["App.sln", "src"])
    assert {"dotnet build App.sln", "dotnet test App.sln"} <= got


def test_a_lone_dotnet_project_also_runs():
    got = _tasks(["Hello.csproj", "Program.cs"])
    assert "dotnet run --project Hello.csproj" in got


def test_swift_flutter_maven_gradle_and_cmake_projects_get_their_tasks():
    assert {"swift build", "swift test", "swift run"} <= _tasks(["Package.swift"])
    assert "flutter run" in _tasks(["pubspec.yaml"], {"pubspec.yaml": "name: a\ndependencies:\n  flutter:\n    sdk: flutter\n"})
    assert "dart run" in _tasks(["pubspec.yaml"], {"pubspec.yaml": "name: a\n"})
    assert "./mvnw -q package" in _tasks(["pom.xml", "mvnw"])
    assert "gradle build" in _tasks(["build.gradle.kts"])
    assert "cmake -S . -B build && cmake --build build" in _tasks(["CMakeLists.txt"])


def test_the_python_packs_debugpy_is_found_after_the_projects_and_the_systems():
    line = next(x for x in D._FIND.splitlines() if x.startswith("for p in "))
    assert line.index("python3") < line.index("pantheon/packs/python/env/bin/python")


# ── the routes and the pane ────────────────────────────────────────────────

def test_the_routes_are_there():
    text = (ROOT / "routes" / "code_routes.py").read_text()
    for route in ('@router.get("/packs")', '@router.post("/packs/install")',
                  '@router.post("/packs/stop")', '@router.post("/packs/new")'):
        assert route in text, route


def test_the_window_has_a_languages_tab_and_a_new_project_button():
    text = (ROOT / "static" / "js" / "codeWindow.js").read_text()
    assert "import { createPacksPane } from './codePacks.js'" in text
    assert "[langsTab, 'langs']" in text
    assert "_btn('New project…', () => _newProject())" in text
    assert "['New project…', '', () => _newProject()]" in text
    css = (ROOT / "static" / "style.css").read_text()
    assert ".cde-packs {" in css and ".cde-pack-log {" in css


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_pane_says_the_size_and_what_its_button_does(tmp_path):
    shutil.copy(ROOT / "static" / "js" / "codePacks.js", tmp_path / "codePacks.js")
    (tmp_path / "run.mjs").write_text(r"""
import { sizeLine, actionFor, jobLine } from './codePacks.js';
const part = (found) => ({ name: 'x', role: 'toolchain', command: 'x', found });
const out = {
  size: sizeLine({ download_mb: 250, disk_mb: 1100 }),
  fresh: actionFor({ ready: false, parts: [part(null)] }),
  some: actionFor({ ready: false, parts: [part('/x'), part(null)] }),
  ready: actionFor({ ready: true, parts: [part('/x')] }),
  ours: actionFor({ ready: true, installed_by_pantheon: true, parts: [part('/x')] }),
  busy: actionFor({ ready: false, parts: [part(null)], job: { running: true } }),
  room: jobLine({ job: { kind: 'install', running: false, ok: false, exit_code: 3 } }),
  done: jobLine({ job: { kind: 'install', running: false, ok: true, exit_code: 0 } }),
};
console.log(JSON.stringify(out));
""")
    done = subprocess.run(["node", str(tmp_path / "run.mjs")], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout)
    assert got["size"] == "About 250 MB to download, 1.1 GB on disk."
    assert got["fresh"] == "Install" and got["some"] == "Install the rest"
    assert got["ready"] is None and got["ours"] == "Update" and got["busy"] is None
    assert "Not enough room" in got["room"] and got["done"] == "Installed."
