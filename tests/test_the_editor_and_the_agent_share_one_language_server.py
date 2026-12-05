# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2325` (`code-ide` P6) — the project's language servers, for the editor and
the agent (`src/code_lsp.py`, `src/agent_tools/lsp_tools.py`, the `/api/code/lsp`
routes).

Driven (`Law 20`) against a real workstation daemon, with a real language
server process (`tests/helpers/fake_lsp_server.py`, a small one that needs
nothing installed) found where a person's own would be, in `~/.local/bin`.
Pinned:

  * an agent's edit that breaks a type comes back with the error in its tool
    result, and an edit that fixes it says there are none;
  * the editor and the agent see the same diagnostic from one server process:
    the editor's text and the agent's write go to the one server, and the
    workstation has one language server running, not two;
  * the editor's routes: diagnostics for unsaved text, hover, definition,
    references, completion, rename (as edits, applied only by `/lsp/apply`
    after a checkpoint), the Problems list, and a server that is not a
    terminal tab;
  * the agent's `lsp` tool: definition, references and symbols, with line and
    column from 1, and a sentence where no server reads a file;
  * another person cannot ask about ann's project;
  * the protocol pieces by themselves: frames split across reads, UTF-16
    columns, edits applied last first.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import stat
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import src.tool_execution as te
from src.agent_tools import ToolBlock
from src.workstation_client import account_for
from tests.helpers.workstation_daemon import running_workstation

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "tests" / "helpers" / "fake_lsp_server.py"
pytestmark = pytest.mark.skipif(not shutil.which("python3"), reason="python3 not on PATH")

_USERS = {"ann": {}, "cal": {}}


class _Auth:
    is_configured = True

    def is_admin(self, username):
        return False

    def get_privileges(self, username):
        return {"can_use_workstation": True, "can_use_bash": False}


GOOD = "def area(w: int, h: int) -> int:\n    return w * h\n\n\ntotal: int = area(2, 3)\n"


@pytest.fixture
def station(tmp_path, monkeypatch, request):
    fake = getattr(request, "param", "fake") == "fake"
    import core.auth
    import routes.code_routes as code_routes
    import src.code_lsp as L
    import src.settings as S
    from workstation import protocol as P
    monkeypatch.setattr(core.auth, "AuthManager", _Auth)
    values: Dict[str, Any] = {}
    real = S.get_setting
    monkeypatch.setattr(S, "get_setting",
                        lambda key, default=None: values[key] if key in values else real(key, default))
    monkeypatch.delenv(P.URL_ENV, raising=False)
    monkeypatch.delenv(P.TOKEN_ENV, raising=False)
    code_routes._vetted.clear()
    L._SESSIONS.clear()
    L._FOUND.clear()
    with running_workstation(tmp_path) as ws:
        values.update({"workstation_enabled": True, "workstation_url": ws.url,
                       "workstation_token": ws.token, "workstation_sudo": False})
        for who in _USERS:
            home = ws.root / account_for(who)
            (home / "proj").mkdir(parents=True, exist_ok=True)
        home = ws.root / account_for("ann")
        if fake:
            # Found under pyright's name, where a person's own `pip install
            # --user` puts it: first on the PATH, ahead of any real one.
            bin_dir = home / ".local" / "bin"
            bin_dir.mkdir(parents=True)
            shutil.copy(SERVER, bin_dir / "pyright-langserver")
            (bin_dir / "pyright-langserver").chmod(
                (bin_dir / "pyright-langserver").stat().st_mode | stat.S_IEXEC)
        (home / "proj" / "shapes.py").write_text(GOOD)
        (home / "proj" / "notes.txt").write_text("plain words\n")
        app = FastAPI()
        app.state.auth_manager = _Auth()

        @app.middleware("http")
        async def _who(request, call_next):
            request.state.current_user = request.headers.get("x-test-user")
            return await call_next(request)

        app.include_router(code_routes.setup_code_routes())
        yield type("Station", (), {"ws": ws, "home": home, "root": str(home / "proj"), "app": app})
    code_routes._vetted.clear()
    L._SESSIONS.clear()
    L._FOUND.clear()


def _client(who="ann"):
    from src.workstation_access import workstation_for
    return workstation_for(who, auth_manager=_Auth())


async def _servers_running(client, account):
    from src.code_lsp import TITLE_PREFIX
    got = await client.proc("proc_list", account, {})
    return [p for p in got["procs"] if str(p.get("title") or "").startswith(TITLE_PREFIX)
            and p.get("running")]


def test_an_edit_that_breaks_a_type_returns_the_error_and_the_editor_sees_the_same(station):
    from src import code_lsp as L
    from src.agent_tools.workstation_tools import run_in_workstation
    client, account = _client()
    root = station.root

    async def go():
        # The editor opens the file: its server starts, and says nothing is wrong.
        seen = await L.sync_editor(client, account, root, "shapes.py", GOOD)
        assert seen["server"] == "Python" and seen["diagnostics"] == []
        # The agent breaks a type.
        _, result = await run_in_workstation(
            "edit_file", json.dumps({"path": "shapes.py", "old_string": "total: int = area(2, 3)",
                                     "new_string": 'total: int = "six"'}),
            owner="ann", session_id="s1", workspace=root)
        note = result.get("note") or ""
        assert "reports 1 error(s)" in note and "shapes.py" in note, note
        assert '5:14 error: Type "str" is not assignable to declared type "int"' in note, note
        # The editor (its text now the file's) is told the same, by the same process.
        broken = (await client.read(account, f"{root}/shapes.py"))["data"].decode()
        seen = await L.sync_editor(client, account, root, "shapes.py", broken)
        (d,) = seen["diagnostics"]
        assert d["message"] == 'Type "str" is not assignable to declared type "int"'
        procs = await _servers_running(client, account)
        assert len(procs) == 1, procs
        problems = await L.problems(account, root)
        assert [x["code"] for x in problems["files"]["shapes.py"]] == [d["code"]]
        # The agent's own question gets the same, from the same process id.
        from src.agent_tools.lsp_tools import run_lsp
        asked = await run_lsp({"action": "diagnostics", "path": "shapes.py"}, owner="ann",
                              station_workspace=root)
        assert "shapes.py:5:14 error: Type \"str\"" in asked["output"], asked
        # Fixed: the next edit says there are none.
        _, result = await run_in_workstation(
            "edit_file", json.dumps({"path": "shapes.py", "old_string": '"six"', "new_string": "6"}),
            owner="ann", session_id="s1", workspace=root)
        assert "reports no errors in shapes.py" in (result.get("note") or ""), result
        assert len(await _servers_running(client, account)) == 1
    asyncio.run(go())


def test_a_file_no_server_reads_gets_no_note(station):
    from src.agent_tools.workstation_tools import run_in_workstation

    async def go():
        _, result = await run_in_workstation(
            "write_file", json.dumps({"path": "notes.txt", "content": "more words\n"}),
            owner="ann", session_id="s1", workspace=station.root)
        assert "language server" not in (result.get("note") or "")
    asyncio.run(go())


def _post(c, path, body, who="ann"):
    return c.post(f"/api/code/lsp/{path}", json=body, headers={"x-test-user": who})


def test_the_editors_routes(station):
    root = station.root
    with TestClient(station.app) as c:
        r = c.get("/api/code/lsp/servers", params={"project": root}, headers={"x-test-user": "ann"})
        assert r.status_code == 200, r.text
        py = next(s for s in r.json()["servers"] if s["id"] == "python")
        assert py["found"] and py["command"] == "pyright-langserver --stdio" and not py["running"]
        assert not next(s for s in r.json()["servers"] if s["id"] == "go")["found"]

        # Unsaved text is what is checked.
        r = _post(c, "sync", {"project": root, "path": "shapes.py", "text": GOOD + "x: str = 1\nTODO\n"})
        assert r.status_code == 200, r.text
        sev = sorted((d["severity"], d["message"]) for d in r.json()["diagnostics"])
        assert sev == [("error", 'Type "int" is not assignable to declared type "str"'),
                       ("warning", "TODO left in the code")]
        r = _post(c, "sync", {"project": root, "path": "shapes.py", "text": GOOD})
        assert r.json()["diagnostics"] == []

        # hover, definition, references, completion
        at = {"line": 4, "character": 15}           # `area` in `total: int = area(2, 3)`
        r = _post(c, "request", {"project": root, "path": "shapes.py", "action": "hover",
                                 "position": {"line": 4, "character": 2}})
        assert "total: int" in r.json()["markdown"]
        r = _post(c, "request", {"project": root, "path": "shapes.py", "action": "definition",
                                 "position": at})
        (loc,) = r.json()["locations"]
        assert loc["path"] == "shapes.py" and loc["inside"] and loc["range"]["start"]["line"] == 0
        r = _post(c, "request", {"project": root, "path": "shapes.py", "action": "references",
                                 "position": at})
        assert sorted(x["range"]["start"]["line"] for x in r.json()["locations"]) == [0, 4]
        r = _post(c, "request", {"project": root, "path": "shapes.py", "action": "completion",
                                 "position": at})
        assert "area" in {i["label"] for i in r.json()["items"]}

        # Rename comes back as edits; nothing on disk changes until /lsp/apply.
        r = _post(c, "request", {"project": root, "path": "shapes.py", "action": "rename",
                                 "position": at, "new_name": "surface"})
        assert r.status_code == 200, r.text
        files = r.json()["files"]
        assert list(files) == ["shapes.py"] and len(files["shapes.py"]) == 2
        assert (station.home / "proj/shapes.py").read_text() == GOOD
        r = _post(c, "apply", {"project": root, "files": files})
        assert r.status_code == 200, r.text
        assert r.json()["changed"] == ["shapes.py"] and r.json()["checkpoint"]
        assert (station.home / "proj/shapes.py").read_text() == GOOD.replace("area", "surface")

        # A server is not a terminal tab.
        r = c.get("/api/code/term/list", headers={"x-test-user": "ann"})
        assert r.status_code == 200 and r.json()["procs"] == []

        # The Problems list waits for news.
        r = _post(c, "sync", {"project": root, "path": "shapes.py", "text": "def (\n"})
        r = c.get("/api/code/lsp/problems", params={"project": root}, headers={"x-test-user": "ann"})
        got = r.json()
        assert got["files"]["shapes.py"][0]["message"].startswith("Syntax error")
        assert [s["id"] for s in got["servers"]] == ["python"]

        # No server for the file, in a sentence.
        r = _post(c, "request", {"project": root, "path": "notes.txt", "action": "hover",
                                 "position": {"line": 0, "character": 0}})
        assert r.status_code == 404 and "No language server reads" in r.json()["detail"]
        # A climb out of the project is refused before anything is asked.
        r = _post(c, "sync", {"project": root, "path": "../x.py", "text": ""})
        assert r.status_code == 400
        # Another person.
        r = _post(c, "sync", {"project": root, "path": "shapes.py", "text": GOOD}, who="cal")
        assert r.status_code in (403, 404)


def test_the_agents_lsp_tool(station):
    root = station.root

    def call(content):
        return asyncio.run(te.execute_tool_block(
            ToolBlock("lsp", json.dumps(content)), session_id="s1", owner="ann", workspace=root,
            security_context=te.NO_TOOL_SECURITY_CONTEXT))

    _, r = call({"action": "definition", "path": "shapes.py", "line": 5, "column": 16})
    assert r.get("exit_code") == 0, r
    assert r["output"].startswith("shapes.py:1:5  def area(w: int, h: int) -> int:"), r["output"]
    _, r = call({"action": "references", "path": "shapes.py", "line": 1, "column": 6})
    assert r["output"].splitlines()[0] == "2 place(s):"
    assert "shapes.py:5:14  total: int = area(2, 3)" in r["output"]
    _, r = call({"action": "symbols", "path": "shapes.py"})
    assert r["output"].strip() == "function area  shapes.py:1:5"
    _, r = call({"action": "workspace_symbols", "query": "are"})
    assert "function area  shapes.py:1:5" in r["output"], r
    _, r = call({"action": "hover", "path": "notes.txt", "line": 1, "column": 1})
    assert r.get("exit_code") == 1 and "No language server reads" in r["error"]
    _, r = call({"action": "definition", "path": "shapes.py"})
    assert r.get("exit_code") == 1 and "“line” and “column”" in r["error"]
    _, r = call({"action": "definition", "path": "../../etc/passwd", "line": 1, "column": 1})
    assert r.get("exit_code") == 1 and "not a file in this project" in r["error"]


def test_the_protocol_pieces_by_themselves():
    from src import code_lsp as L
    # Frames arrive in pieces, and two in one read.
    one = L._frame({"id": 1, "result": "é"})
    two = L._frame({"method": "x"})
    buf = bytearray(one[:7])
    assert L.parse_frames(buf) == []
    buf.extend(one[7:] + two[:3])
    assert L.parse_frames(buf) == [{"id": 1, "result": "é"}]
    buf.extend(two[3:])
    assert L.parse_frames(buf) == [{"method": "x"}] and not buf
    # A column counts UTF-16 units: an emoji is two.
    text = "a😀b\nx"
    assert L.position_of(text, 2) == {"line": 0, "character": 3}
    assert L.offset_of(text, 0, 3) == 2 and L.offset_of(text, 1, 1) == 5
    assert L.from_columns(text, 1, 3) == {"line": 0, "character": 3}
    assert L.to_columns(text, {"line": 0, "character": 3}) == (1, 3)
    # Edits apply last first; overlapping edits change nothing.
    r = lambda a, b: {"start": {"line": 0, "character": a}, "end": {"line": 0, "character": b}}  # noqa: E731
    assert L.apply_edits("abcdef", [{"range": r(0, 1), "newText": "X"},
                                    {"range": r(4, 6), "newText": "YZW"}]) == "XbcdYZW"
    with pytest.raises(L.LspError):
        L.apply_edits("abcdef", [{"range": r(0, 3), "newText": ""}, {"range": r(2, 4), "newText": ""}])
    assert L.server_for("a/b.tsx")[1] == "typescriptreact" and L.server_for("Dockerfile")[0].id == "dockerfile"
    assert L.server_for("x.unknown") is None
    # A WorkspaceEdit outside the project, or a file operation, is not applied.
    got = L.edits_out("/h/p", {"changes": {"file:///h/p/a.py": [{"newText": "x"}],
                                           "file:///etc/hosts": [{"newText": "x"}]},
                               "documentChanges": [{"kind": "delete", "uri": "file:///h/p/b.py"}]})
    assert list(got["files"]) == ["a.py"] and got["skipped"] == ["/etc/hosts", "delete file:///h/p/b.py"]


@pytest.mark.skipif(not shutil.which("pyright-langserver"), reason="pyright is not installed here")
@pytest.mark.parametrize("station", ["real"], indirect=True)
def test_with_the_real_pyright_the_agent_is_told_the_same_error(station):
    """The same path with pyright itself, where this machine has it: the
    message is pyright's own, at the column it gives."""
    from src.agent_tools.workstation_tools import run_in_workstation

    async def go():
        _, result = await run_in_workstation(
            "edit_file", json.dumps({"path": "shapes.py", "old_string": "total: int = area(2, 3)",
                                     "new_string": 'total: int = "six"'}),
            owner="ann", session_id="s1", workspace=station.root)
        note = result.get("note") or ""
        assert "reports 1 error(s)" in note and "5:14 error:" in note, note
        assert "is not assignable to declared type" in note and "Pyright" in note, note
    asyncio.run(go())
