# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P20 (`B2434`): any model, cloud or local, drives the Code page.

Inside Pantheon a model calls the `code` tool natively or writes a fenced
```code block; outside it, a client speaks MCP to `/api/mcp/code` (or through
`scripts/pantheon_mcp_bridge.py` over stdio) with a token that has the
`code_ide` profile. Both run `src/code_drive.py`. Eight skills ship with it:
one that drives the Code page and seven design skills, one per kind of app.
"""

from __future__ import annotations

import asyncio
import http.server
import io
import json
import re
import sys
import threading
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes import mcp_code_routes as M
from src import code_drive as D

REPO = Path(__file__).resolve().parent.parent
SKILLS = REPO / "library" / "pantheon" / "skills"


def _run(coro):
    return asyncio.run(coro)


# ── 1. the arguments ────────────────────────────────────────────────────────

def test_a_call_is_a_json_object_with_an_action():
    assert D.parse('{"action": "open", "project": "site"}') == {"action": "open", "project": "site"}
    assert D.parse({"action": "Run-Tests"})["action"] == "run_tests"
    assert D.parse({"action": "list_projects"})["action"] == "projects"
    assert D.parse({"action": "switch", "project": "x"})["action"] == "open"
    for bad in ("open site", "[1]", '{"action": "fly"}', ""):
        with pytest.raises(D.DriveError) as e:
            D.parse(bad)
        assert e.value.status == 400


def test_the_agent_tool_reads_and_runs_tests_but_writes_with_its_own_tools():
    """Edits and commands stay with the chat's file and shell tools, which put
    every change up for review; the `code` tool adds what they lack."""
    for action in ("write", "edit", "run", "accept", "deny", "read"):
        with pytest.raises(D.DriveError):
            D.parse({"action": action}, allowed=D.AGENT_ACTIONS)
    for action in D.AGENT_ACTIONS:
        assert D.parse({"action": action}, allowed=D.AGENT_ACTIONS)["action"] == action
    assert set(D.ACTIONS) == set(D._ACTS)
    assert set(D.AGENT_ACTIONS) <= set(D.ACTIONS)


def test_the_command_line_names_the_action_and_its_target():
    assert D.command_line('{"action": "open", "project": "site"}') == "open site"
    assert D.command_line("not json") == "not json"


def test_a_model_without_tool_calls_writes_a_fenced_code_block():
    from src.tool_parsing import parse_tool_blocks
    blocks = parse_tool_blocks('```code\n{"action": "open", "project": "site"}\n```')
    assert [b.tool_type for b in blocks] == ["code"]
    assert json.loads(blocks[0].content) == {"action": "open", "project": "site"}


def test_the_tool_is_registered_everywhere_a_tool_must_be():
    from src import agent_tools, tool_capabilities, tool_index, tool_schemas
    from src.agent_loop import TOOL_SECTIONS
    assert "code" in agent_tools.TOOL_HANDLERS and "code" in agent_tools.TOOL_TAGS
    schema = next(s for s in tool_schemas.FUNCTION_TOOL_SCHEMAS
                  if s.get("function", s).get("name") == "code")
    params = schema.get("function", schema)["parameters"]
    assert params["properties"]["action"]["enum"] == list(D.AGENT_ACTIONS)
    assert "code" in tool_index.BUILTIN_TOOL_DESCRIPTIONS
    assert "```code" in str(TOOL_SECTIONS["code"])
    src = (REPO / "src" / "tool_execution.py").read_text(encoding="utf-8")
    assert 'tool == "code"' in src and "run_code(" in src
    assert '"code"' in (REPO / "src" / "tool_map.py").read_text(encoding="utf-8")
    assert '"code"' in (REPO / "src" / "tool_capabilities.py").read_text(encoding="utf-8")


def test_the_tool_surface_gate_counts_it():
    import subprocess
    got = subprocess.run([sys.executable, str(REPO / ".pantheon" / "check-tool-surface.py")],
                         cwd=REPO, capture_output=True, text=True)
    assert got.returncode == 0, got.stdout + got.stderr


# ── 2. the drive, against a fake workstation ────────────────────────────────

class _Client:
    def __init__(self, files):
        self.files = files            # full path -> bytes
        self.searched = None

    async def list(self, account, path, recursive=False, max_entries=None):
        out, seen = [], set()
        for p in sorted(self.files):
            if not p.startswith(path.rstrip("/") + "/"):
                continue
            rest = p[len(path.rstrip("/")) + 1:]
            parts = rest.split("/")
            if not recursive and len(parts) > 1:
                if parts[0] not in seen:
                    seen.add(parts[0])
                    out.append({"path": parts[0], "type": "dir"})
                continue
            out.append({"path": rest, "type": "file", "size": len(self.files[p])})
        return {"path": path, "entries": out, "truncated": False}

    async def read(self, account, path, max_bytes=None):
        if path not in self.files:
            from src.workstation_client import WorkstationError
            raise WorkstationError("not_found", "no such file")
        return {"path": path, "data": self.files[path], "size": len(self.files[path]),
                "truncated": False}

    async def search(self, account, body):
        self.searched = body
        hits = []
        for p, data in self.files.items():
            if not p.startswith(body["path"].rstrip("/") + "/"):
                continue
            for n, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
                if body["query"] in line:
                    hits.append({"path": p[len(body["path"].rstrip("/")) + 1:], "line": n,
                                 "col": line.index(body["query"]) + 1, "text": line})
        return {"matches": hits, "truncated": False}


ROOT = "/home/alice/projects/site"


@pytest.fixture
def place():
    client = _Client({
        f"{ROOT}/index.html": b"<h1>Keystone</h1>\n",
        f"{ROOT}/src/app.js": b"const name = 'Keystone';\n",
        f"{ROOT}/node_modules/x/index.js": b"Keystone\n",
        f"{ROOT}/logo.png": b"\x89PNG\0\0data",
    })
    return D.Place("alice", client, "alice", "/home/alice", ["/home/alice/projects"], ROOT)


def test_a_path_stays_in_the_project(place):
    assert place.path("src/app.js") == ("src/app.js", f"{ROOT}/src/app.js")
    assert place.path("", need=False) == ("", ROOT)
    for bad in ("../other/x", "/etc/passwd", "src/../../x"):
        with pytest.raises(D.DriveError) as e:
            place.path(bad)
        assert e.value.status == 400
    with pytest.raises(D.DriveError) as e:
        place.path(".ssh/id_rsa")
    assert e.value.status == 403


def test_without_a_project_it_says_how_to_open_one():
    p = D.Place("alice", None, "alice", "/home/alice", ["/home/alice/projects"], None)
    with pytest.raises(D.DriveError) as e:
        p.need_project()
    assert '"action": "open"' in e.value.message


def test_the_tree_leaves_out_tool_folders(place):
    got = _run(D._tree(place, {"path": ""}))
    paths = [e["path"] for e in got["data"]["entries"]]
    assert "index.html" in paths and "src" in paths
    got = _run(D._tree(place, {"path": "", "recursive": True}))
    paths = [e["path"] for e in got["data"]["entries"]]
    assert "src/app.js" in paths
    assert not any(p.startswith("node_modules/") for p in paths)


def test_a_file_reads_back_and_a_binary_says_so(place):
    assert _run(D._read(place, {"path": "src/app.js"}))["text"].startswith("const name")
    got = _run(D._read(place, {"path": "logo.png"}))
    assert got["data"]["binary"] is True and "binary" in got["text"]


def test_a_read_that_lands_in_a_private_folder_is_refused(place):
    place.client.files[f"{ROOT}/link"] = b"secret"

    async def read(account, path, max_bytes=None):
        return {"path": "/home/alice/.ssh/id_rsa", "data": b"secret", "size": 6}
    place.client.read = read
    with pytest.raises(D.DriveError) as e:
        _run(D._read(place, {"path": "link"}))
    assert e.value.status == 403


def test_search_answers_with_path_line_and_text(place):
    got = _run(D._search(place, {"query": "Keystone"}))
    assert "src/app.js:1: const name = 'Keystone';" in got["text"]
    assert place.client.searched["case"] == "smart"
    _run(D._search(place, {"query": "Keystone", "case": True, "path": "src"}))
    assert place.client.searched["case"] == "sensitive"
    assert place.client.searched["path"] == f"{ROOT}/src"
    with pytest.raises(D.DriveError):
        _run(D._search(place, {"query": ""}))


def test_write_and_edit_go_through_the_workstation_tools_for_review(place, monkeypatch):
    calls = []

    async def fake(tool, content, **kw):
        calls.append((tool, json.loads(content), kw["workspace"]))
        return "", {"output": "ok", "exit_code": 0}
    import src.agent_tools.workstation_tools as W
    monkeypatch.setattr(W, "run_in_workstation", fake)
    got = _run(D._write(place, {"path": "a.txt", "text": "hi"}))
    assert got["data"]["pending"] is True
    got = _run(D._edit(place, {"path": "a.txt", "old": "hi", "new": "yo"}))
    assert calls[0] == ("write_file", {"path": f"{ROOT}/a.txt", "content": "hi"}, ROOT)
    assert calls[1] == ("edit_file", {"path": f"{ROOT}/a.txt", "old_string": "hi",
                                      "new_string": "yo"}, ROOT)
    from src.agent_tools.filesystem_tools import _edit_file_args, _write_file_intent
    assert _write_file_intent(json.dumps(calls[0][1]))[:2] == (f"{ROOT}/a.txt", "hi")
    assert _edit_file_args(json.dumps(calls[1][1]))[:3] == (f"{ROOT}/a.txt", "hi", "yo")


def test_a_workstation_refusal_comes_back_as_a_drive_error(place, monkeypatch):
    async def fake(tool, content, **kw):
        return "", {"error": "edit_file: old_string not found", "exit_code": 1}
    import src.agent_tools.workstation_tools as W
    monkeypatch.setattr(W, "run_in_workstation", fake)
    with pytest.raises(D.DriveError) as e:
        _run(D._edit(place, {"path": "a.txt", "old": "zz", "new": "yo"}))
    assert "old_string not found" in e.value.message


def test_opening_a_project_moves_the_persons_code_page(place, monkeypatch):
    from src import code_focus
    noted = []
    monkeypatch.setattr(code_focus, "note", lambda owner, root, **kw: noted.append((owner, root, kw)))
    got = _run(D._open(place, {"path": "src/app.js"}))
    assert noted[0][0] == "alice" and noted[0][1] == ROOT
    assert noted[0][2]["path"] == f"{ROOT}/src/app.js"
    assert got["text"].startswith("Opened site")


def test_test_results_read_as_counts_and_failures():
    text = D._say_results({"results": [{"id": "a", "status": "passed"},
                                       {"id": "b", "status": "failed", "message": "boom",
                                        "name": "test_b", "runner": "pytest", "file": "t.py"}]})
    assert text.startswith("1 failed, 1 passed")
    assert "b: The test test_b (pytest, t.py) failed." in text and "boom" in text


def test_act_runs_one_action_for_its_owner(place, monkeypatch):
    seen = {}

    async def place_for(owner, project=None, *, workspace=None):
        seen.update(owner=owner, project=project, workspace=workspace)
        return place
    monkeypatch.setattr(D, "place_for", place_for)
    got = _run(D.act("alice", {"action": "read", "path": "index.html", "project": "site"}))
    assert got["text"].startswith("<h1>")
    assert seen == {"owner": "alice", "project": "site", "workspace": None}


def test_nobody_signed_in_is_refused_before_the_workstation_is_asked():
    with pytest.raises(D.DriveError) as e:
        _run(D.place_for(None, "site"))
    assert e.value.status == 401


def test_the_agent_tool_answers_with_output_or_error(place, monkeypatch):
    from src.agent_tools.code_tools import run_code

    async def place_for(owner, project=None, *, workspace=None):
        return place
    monkeypatch.setattr(D, "place_for", place_for)
    got = _run(run_code('{"action": "search", "query": "Keystone"}', owner="alice"))
    assert got["exit_code"] == 0 and "index.html:1:" in got["output"]
    got = _run(run_code('{"action": "write", "path": "x"}', owner="alice"))
    assert got["exit_code"] == 1 and got["error"].startswith("code:")


# ── 3. the MCP server ──────────────────────────────────────────────────────

def _h(msg, writes=True):
    return _run(M.handle(msg, "alice", writes))


def test_initialize_answers_in_the_version_the_client_asked_for():
    got = _h({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2025-06-18"}})
    assert got["result"]["protocolVersion"] == "2025-06-18"
    assert got["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert got["result"]["serverInfo"]["name"] == "pantheon-code"
    got = _h({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "1999-01-01"}})
    assert got["result"]["protocolVersion"] == M.PROTOCOL_VERSIONS[0]


def test_a_read_token_sees_no_write_tools():
    names = {t["name"] for t in _h({"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                                   writes=False)["result"]["tools"]}
    assert "code_read" in names and not names & M.WRITES
    every = _h({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    assert {t["name"] for t in every} == set(M.ACTION_OF)
    for t in every:
        assert t["inputSchema"]["type"] == "object"
        assert t["annotations"]["readOnlyHint"] is (t["name"] not in M.WRITES)
        assert set(t["inputSchema"]["required"]) <= set(t["inputSchema"]["properties"])
    assert set(M.ACTION_OF.values()) == set(D.ACTIONS)


def test_a_write_tool_without_code_write_is_an_error_result():
    got = _h({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
              "params": {"name": "code_write", "arguments": {"path": "a", "text": "b"}}},
             writes=False)
    assert got["result"]["isError"] is True
    assert "code:write" in got["result"]["content"][0]["text"]


def test_a_tool_call_runs_the_drive_as_the_tokens_owner(monkeypatch):
    seen = {}

    async def act(owner, args, **kw):
        seen.update(owner=owner, args=args, by=kw.get("by"))
        return {"text": "site  /home/alice/projects/site", "data": {"projects": []}}
    monkeypatch.setattr(D, "act", act)
    got = _h({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
              "params": {"name": "code_projects", "arguments": {}}})
    assert got["result"]["isError"] is False
    assert got["result"]["content"][0]["text"].startswith("site")
    assert seen == {"owner": "alice", "args": {"action": "projects"}, "by": "mcp"}

    async def refuse(owner, args, **kw):
        raise D.DriveError(404, "No project is named nope.")
    monkeypatch.setattr(D, "act", refuse)
    got = _h({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
              "params": {"name": "code_open", "arguments": {"project": "nope"}}})
    assert got["result"]["isError"] is True


def test_notifications_get_no_answer_and_unknown_methods_say_so():
    assert _h({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert _h({"jsonrpc": "2.0", "id": 6, "method": "resources/list"})["error"]["code"] == -32601
    assert _h({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
               "params": {"name": "rm_rf"}})["error"]["code"] == -32602
    assert _h({"id": 8})["error"]["code"] == -32600
    assert _h({"jsonrpc": "2.0", "id": 9, "method": "ping"})["result"] == {}


@pytest.fixture
def web(monkeypatch):
    """The route on a small app whose middleware stands in for Pantheon's:
    `X-Test-Token: scope,scope` is a token owned by alice, `X-Test-User` a
    browser session."""
    app = FastAPI()

    @app.middleware("http")
    async def auth(request, call_next):
        tok = request.headers.get("x-test-token")
        if tok is not None:
            request.state.api_token = True
            request.state.api_token_owner = "alice"
            request.state.api_token_scopes = [s for s in tok.split(",") if s]
        request.state.current_user = request.headers.get("x-test-user")
        return await call_next(request)
    app.include_router(M.setup_mcp_code_routes())
    return TestClient(app)


def _post(web, body, **headers):
    return web.post("/api/mcp/code", content=json.dumps(body),
                    headers={"content-type": "application/json", **headers})


LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def test_the_route_needs_a_token_with_code_read(web):
    assert _post(web, LIST).status_code == 401
    assert _post(web, LIST, **{"x-test-token": "chat"}).status_code == 403
    got = _post(web, LIST, **{"x-test-token": "code:read"})
    assert got.status_code == 200
    assert not {t["name"] for t in got.json()["result"]["tools"]} & M.WRITES
    got = _post(web, LIST, **{"x-test-token": "code:read,code:write"})
    assert {t["name"] for t in got.json()["result"]["tools"]} == set(M.ACTION_OF)
    got = _post(web, LIST, **{"x-test-user": "alice"})
    assert {t["name"] for t in got.json()["result"]["tools"]} == set(M.ACTION_OF)


def test_another_sites_page_cannot_drive_it_through_the_browser(web):
    got = _post(web, LIST, **{"x-test-user": "alice", "origin": "https://evil.example"})
    assert got.status_code == 403
    got = _post(web, LIST, **{"x-test-user": "alice", "origin": "http://testserver"})
    assert got.status_code == 200


def test_batches_notifications_bad_json_and_the_stream(web):
    tok = {"x-test-token": "code:read"}
    assert _post(web, {"jsonrpc": "2.0", "method": "notifications/initialized"}, **tok).status_code == 202
    got = _post(web, [LIST, {"jsonrpc": "2.0", "method": "notifications/initialized"},
                      {"jsonrpc": "2.0", "id": 2, "method": "ping"}], **tok)
    assert [a["id"] for a in got.json()] == [1, 2]
    got = web.post("/api/mcp/code", content=b"{nope", headers=tok)
    assert got.status_code == 400 and got.json()["error"]["code"] == -32700
    assert web.get("/api/mcp/code", headers=tok).status_code == 405


def test_the_app_serves_it():
    src = (REPO / "app.py").read_text(encoding="utf-8")
    assert "setup_mcp_code_routes" in src


# ── 4. the token ───────────────────────────────────────────────────────────

def test_the_code_ide_profile_reads_and_writes():
    from routes.api_token_routes import ALLOWED_SCOPES, TOKEN_PROFILES, _normalize_scopes
    assert {"code:read", "code:write"} <= ALLOWED_SCOPES
    assert _normalize_scopes(profile="code_ide") == ["code:read", "code:write"]
    assert _normalize_scopes(["code:write"]) == ["code:read", "code:write"]
    assert TOKEN_PROFILES["code_ide"] == ["code:read", "code:write"]


def test_the_settings_page_offers_the_scopes():
    js = (REPO / "static" / "js" / "settings.js").read_text(encoding="utf-8")
    assert "code:read" in js and "code:write" in js


# ── 5. the stdio bridge ────────────────────────────────────────────────────

def _bridge():
    import importlib.util
    spec = importlib.util.spec_from_file_location("pantheon_mcp_bridge",
                                                  REPO / "scripts" / "pantheon_mcp_bridge.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def fake_pantheon():
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            seen.append((self.path, self.headers.get("Authorization"), body))
            msg = json.loads(body)
            if self.headers.get("Authorization") != "Bearer pan_good":
                out, code = json.dumps({"detail": "API token missing required scope"}), 403
            elif "id" not in msg:
                out, code = "", 202
            else:
                out, code = json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {}}), 200
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(out.encode())

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", seen
    srv.shutdown()


def _pipe(monkeypatch, mod, url, token, lines):
    monkeypatch.setenv("PANTHEON_TOKEN", token)
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(lines) + "\n"))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    assert mod.main(["--url", url]) == 0
    return [json.loads(x) for x in out.getvalue().splitlines() if x.strip()]


def test_the_bridge_carries_each_line_to_pantheon_and_back(monkeypatch, fake_pantheon):
    url, seen = fake_pantheon
    got = _pipe(monkeypatch, _bridge(), url, "pan_good", [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
    ])
    assert got == [{"jsonrpc": "2.0", "id": 1, "result": {}}]
    assert [s[0] for s in seen] == ["/api/mcp/code", "/api/mcp/code"]


def test_the_bridge_turns_a_refusal_into_a_json_rpc_error(monkeypatch, fake_pantheon):
    url, _ = fake_pantheon
    got = _pipe(monkeypatch, _bridge(), url, "pan_bad",
                [json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"})])
    assert got[0]["id"] == 7 and "scope" in got[0]["error"]["message"]


def test_the_bridge_says_so_when_pantheon_is_not_there(monkeypatch):
    got = _pipe(monkeypatch, _bridge(), "http://127.0.0.1:9", "pan_good",
                [json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"})])
    assert got[0]["id"] == 3 and "did not answer" in got[0]["error"]["message"]


def test_the_bridge_needs_a_token_and_never_takes_one_on_the_command_line(monkeypatch):
    mod = _bridge()
    monkeypatch.delenv("PANTHEON_TOKEN", raising=False)
    assert mod.main(["--url", "http://127.0.0.1:9"]) == 2
    with pytest.raises(SystemExit):
        mod.main(["--token", "pan_x"])


# ── 6. the skills ──────────────────────────────────────────────────────────

NEW = {
    "drive-the-code-ide": ("code", ["code"]),
    "design-a-mobile-app": ("frontend", []),
    "design-a-desktop-app": ("frontend", []),
    "design-a-dashboard": ("frontend", []),
    "build-a-design-system": ("frontend", []),
    "design-a-terminal-interface": ("frontend", []),
    "design-a-game-interface": ("frontend", []),
    "design-motion-and-interaction": ("frontend", []),
}


@pytest.fixture
def store(tmp_path, monkeypatch):
    import src.constants as constants
    from services.memory.skills import SkillsManager, invalidate_skill_cache
    monkeypatch.setattr(constants, "DATA_DIR", str(tmp_path), raising=False)
    invalidate_skill_cache()
    yield SkillsManager(str(tmp_path))
    invalidate_skill_cache()


def test_the_new_skills_ship_published(store):
    rows = {s["name"]: s for s in store.load_all() if s.get("library") == "pantheon"}
    for name, (category, needs) in NEW.items():
        assert name in rows, name
        assert rows[name]["status"] == "published", name
        assert rows[name]["category"] == category, name
        assert sorted(rows[name].get("requires_toolsets") or []) == sorted(needs), name


def test_each_lints_clean(store):
    from services.memory.skill_lint import MAX_DESCRIPTION, lint_skill, unknown_toolsets
    rows = [s for s in store.load_all() if s.get("name") in NEW]
    assert len(rows) == len(NEW)
    for s in rows:
        assert unknown_toolsets(NEW[s["name"]][1]) == []
        assert len(s["description"]) <= MAX_DESCRIPTION, s["name"]
        errors = [i for i in (lint_skill(s, rows).get("issues") or [])
                  if (i.get("level") or i.get("severity")) == "error"]
        assert errors == [], (s["name"], errors)


def test_a_skill_names_no_tool_it_does_not_require():
    from src.tool_policy import selectable_tool_names
    known = set(selectable_tool_names())
    for name, (_, needs) in NEW.items():
        body = (SKILLS / name / "SKILL.md").read_text(encoding="utf-8").split("---", 2)[2]
        named = {t for t in known if re.search(rf"(?<![\w-]){re.escape(t)}(?![\w-])", body)
                 and "_" in t}
        assert named <= set(needs), (name, named - set(needs))
        for part in ("## When to Use", "## Procedure", "## Pitfalls", "## Verification"):
            assert part in body, (name, part)


def test_the_library_and_the_docs_list_them():
    readme = (REPO / "library" / "README.md").read_text(encoding="utf-8")
    for name in NEW:
        assert name in readme, name
    docs = (REPO / "docs" / "mcp-code.md").read_text(encoding="utf-8")
    for tool in M.ACTION_OF:
        assert tool in docs, tool
    assert "pantheon_mcp_bridge.py" in docs and "code_ide" in docs
