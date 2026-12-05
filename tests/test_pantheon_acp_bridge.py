# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ACP bridge (`scripts/acp/pantheon_acp.py`) drives a Pantheon chat for an editor.

The bridge runs as a real subprocess, spoken to over stdin/stdout the way Zed
or a JetBrains IDE speaks to it, and talks to a fake Pantheon served in this
process on 127.0.0.1. The fake implements only the routes the bridge calls,
with the event shapes `routes/chat_routes.py` and `src/agent_loop.py` stream:
`{"delta": ...}` (with `thinking: true` for reasoning), `tool_start`,
`tool_output`, `plan_update`, `ask_user` carrying a `tool_approval` card from
`PendingToolApproval.public_payload`, `tool_approval_resolved`, an error line,
and `[DONE]`.
"""
from __future__ import annotations

import json
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "scripts" / "acp" / "pantheon_acp.py"
WAIT = 10.0

CARD = {
    "kind": "tool_approval",
    "approval_id": "appr-1",
    "session_id": "chat-1",
    "question": "Allow this task to continue?",
    "description": "This action needs a yes from you.",
    "options": [
        {"label": "Allow for this task", "value": "approve_task", "description": "..."},
        {"label": "Allow for this chat", "value": "approve", "description": "..."},
        {"label": "Deny", "value": "deny", "description": "Do not execute the proposed action."},
    ],
    "action": {"tool": "bash", "content": "rm -rf build", "digest": "0123456789abcdef",
               "effects": ["delete_files"], "workspace": "/home/me/proj"},
    "effect_labels": ["Deletes files"],
}


class FakePantheon:
    """Just the routes the bridge calls, answering as Pantheon does."""

    def __init__(self, token: str):
        self.token = token
        self.requests: list[dict] = []
        self.stopped = threading.Event()
        # Pantheon as it stands (`_reject_delegated_tool_approval`, B70).
        self.refuse_token_approvals = False
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # quiet
                pass

            def _form(self) -> dict:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n).decode() if n else ""
                return {k: v[0] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}

            def _json(self, status: int, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _handle(self, method: str) -> None:
                form = self._form() if method == "POST" else {}
                fake.requests.append({"method": method, "path": self.path, "form": form,
                                      "auth": self.headers.get("Authorization"),
                                      "run_id": self.headers.get("X-Pantheon-Run-Id")})
                if self.headers.get("Authorization") != f"Bearer {fake.token}":
                    return self._json(401, {"error": "Invalid API token"})
                path = self.path.split("?")[0]
                if method == "GET" and path == "/api/models":
                    return self._json(200, {"hosts": [], "items": [
                        {"endpoint_id": "ep-down", "url": "http://down/v1/chat/completions",
                         "models": [], "offline": True},
                        {"endpoint_id": "ep-1", "endpoint_name": "Local",
                         "url": "http://llm:8000/v1/chat/completions", "models": ["qwen-coder", "other"]},
                    ]})
                if method == "POST" and path == "/api/session":
                    return self._json(200, {"id": "chat-1", "name": form.get("name"), "model": form.get("model"),
                                            "rag": False, "archived": False})
                if method == "POST" and path.startswith("/api/chat/stop/"):
                    fake.stopped.set()
                    return self._json(200, {"stopped": True})
                if method == "GET" and path == "/api/history/chat-1":
                    return self._json(200, {"history": [
                        {"role": "user", "content": "earlier question"},
                        {"role": "assistant", "content": "earlier answer"},
                        {"role": "assistant", "content": "summary", "metadata": {"hidden": True}},
                    ], "model": "qwen-coder", "endpoint_url": "x", "name": "n"})
                if method == "GET" and path.startswith("/api/history/"):
                    return self._json(404, {"detail": "That chat is gone."})
                if method == "POST" and path == "/api/chat_stream":
                    if form.get("tool_approval_id") and fake.refuse_token_approvals:
                        return self._json(403, {"detail": "Tool approvals require an interactive session. "
                                                          "API tokens cannot authorize a gated action."})
                    return self._stream(form)
                return self._json(404, {"detail": "Not Found"})

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

            def _stream(self, form: dict) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("X-Pantheon-Run-Id", "run-42")
                self.end_headers()

                def ev(obj) -> None:
                    data = obj if isinstance(obj, str) else json.dumps(obj)
                    self.wfile.write(f"data: {data}\n\n".encode())
                    self.wfile.flush()

                decision = form.get("tool_approval_decision")
                if form.get("tool_approval_id"):
                    if decision == "deny":
                        ev({"type": "tool_approval_resolved", "decision": "deny"})
                    else:
                        ev({"type": "tool_start", "tool": "bash", "command": "rm -rf build", "round": 1,
                            "full_command": "rm -rf build"})
                        ev({"type": "tool_output", "tool": "bash", "command": "rm -rf build", "round": 1,
                            "output": "removed", "exit_code": 0, "status": "ok", "approved": True})
                        ev({"delta": "Cleaned."})
                    ev("[DONE]")
                    return
                msg = form.get("message", "")
                if msg.startswith("hello"):
                    ev({"type": "user_message_saved", "id": 7})
                    ev({"delta": "Let me think.", "thinking": True})
                    ev({"delta": "Hi "})
                    self.wfile.write(b": heartbeat 1\n\n")
                    ev({"delta": "there."})
                    ev({"type": "message_saved", "id": 8})
                    ev("[DONE]")
                elif msg.startswith("tool"):
                    ev({"type": "tool_start", "tool": "read_file", "command": "src/app.py",
                        "full_command": '{"path": "/home/me/proj/src/app.py"}', "round": 1})
                    ev({"type": "tool_output", "tool": "read_file", "command": "src/app.py", "round": 1,
                        "output": "print('hi')", "exit_code": None, "status": "ok"})
                    ev({"type": "tool_start", "tool": "bash", "command": "false", "full_command": "false"})
                    ev({"type": "tool_output", "tool": "bash", "command": "false", "output": "",
                        "exit_code": 1, "status": "error"})
                    ev({"type": "plan_update", "data": {"plan": "- [x] Read it\n- [ ] Fix it"}})
                    ev({"delta": "Read it."})
                    ev("[DONE]")
                elif msg.startswith("approve"):
                    ev({"type": "tool_output", "tool": "bash", "command": "rm -rf build", "round": 1,
                        "output": "Waiting for an exact user approval.", "exit_code": None, "status": "ok"})
                    ev({"delta": "Allow this task to continue?"})
                    ev({"type": "ask_user", "data": CARD})
                    ev("[DONE]")
                elif msg.startswith("slow"):
                    ev({"delta": "working"})
                    fake.stopped.wait(WAIT)
                    ev({"delta": " (stopped)"})
                    ev("[DONE]")
                elif msg.startswith("fail"):
                    ev({"error": "The model endpoint did not answer.", "status": 502})
                    ev("[DONE]")
                else:
                    ev({"delta": "ok"})
                    ev("[DONE]")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.stopped.set()
        self.server.shutdown()
        self.server.server_close()

    def seen(self, method: str, path_start: str) -> list[dict]:
        return [r for r in self.requests if r["method"] == method and r["path"].startswith(path_start)]


class Editor:
    """Plays the editor: writes requests to the bridge, reads what it says."""

    def __init__(self, url: str, token: str | None, extra_args=(), env_extra=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PANTHEON_")}
        env.pop("HTTPS_PROXY", None)
        env.pop("https_proxy", None)
        if token is not None:
            env["PANTHEON_TOKEN"] = token
        env["PANTHEON_ACP_LOG"] = "debug"
        env.update(env_extra or {})
        self.proc = subprocess.Popen(
            [sys.executable, str(BRIDGE), "--url", url, *extra_args],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
        )
        self.lines: list[str] = []
        self.inbox: queue.Queue = queue.Queue()
        self.err: list[str] = []
        self.ids = iter(range(1, 10_000))
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    def _read(self):
        for raw in self.proc.stdout:
            line = raw.decode("utf-8")
            self.lines.append(line)
            self.inbox.put(json.loads(line))

    def _read_err(self):
        for raw in self.proc.stderr:
            self.err.append(raw.decode("utf-8", "replace"))

    def write(self, text: str) -> None:
        self.proc.stdin.write(text.encode("utf-8"))
        self.proc.stdin.flush()

    def send(self, msg: dict) -> None:
        self.write(json.dumps(msg) + "\n")

    def next(self, timeout: float = WAIT) -> dict:
        return self.inbox.get(timeout=timeout)

    def call(self, method: str, params: dict, on_request=None) -> tuple[dict, list[dict]]:
        """Send a request; return its answer and the notifications before it.
        `on_request(msg)` answers any request the bridge makes meanwhile."""
        rid = next(self.ids)
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        return self.until_answer(rid, on_request)

    def until_answer(self, rid, on_request=None) -> tuple[dict, list[dict]]:
        notes: list[dict] = []
        deadline = time.monotonic() + WAIT
        while True:
            left = deadline - time.monotonic()
            assert left > 0, f"no answer to {rid}; saw {notes}"
            msg = self.next(left)
            assert msg.get("jsonrpc") == "2.0"
            if msg.get("id") == rid and "method" not in msg:
                return msg, notes
            if "method" in msg and "id" in msg:
                assert on_request is not None, f"unexpected request {msg}"
                notes.append(msg)
                self.send({"jsonrpc": "2.0", "id": msg["id"], "result": on_request(msg)})
            else:
                notes.append(msg)

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)


@pytest.fixture
def token():
    return "pan_" + secrets.token_urlsafe(32)


@pytest.fixture
def pantheon(token):
    fake = FakePantheon(token)
    yield fake
    fake.close()


@pytest.fixture
def editor(pantheon, token):
    ed = Editor(f"http://127.0.0.1:{pantheon.port}", token, extra_args=["--workspace", "/home/me/proj"])
    yield ed
    ed.close()


def _start(ed: Editor) -> str:
    got, _ = ed.call("initialize", {"protocolVersion": 1, "clientCapabilities": {}})
    assert "result" in got
    got, _ = ed.call("session/new", {"cwd": "/work/proj", "mcpServers": []})
    return got["result"]["sessionId"]


def _updates(notes: list[dict]) -> list[dict]:
    return [n["params"]["update"] for n in notes if n.get("method") == "session/update"]


def _text(updates: list[dict], kind: str = "agent_message_chunk") -> str:
    return "".join(u["content"]["text"] for u in updates if u["sessionUpdate"] == kind)


def test_initialize_answers_version_one_and_only_what_it_carries(editor):
    got, notes = editor.call("initialize", {"protocolVersion": 1,
                                            "clientCapabilities": {"fs": {"readTextFile": True}}})
    res = got["result"]
    assert res["protocolVersion"] == 1
    assert res["authMethods"] == []
    caps = res["agentCapabilities"]
    assert caps["loadSession"] is True
    assert caps["promptCapabilities"] == {"image": False, "audio": False, "embeddedContext": True}
    assert res["agentInfo"]["name"] == "pantheon-acp"
    assert notes == []


def test_a_new_session_is_a_pantheon_chat_made_with_the_bearer_token(editor, pantheon, token):
    sid = _start(editor)
    assert sid == "chat-1"
    made = pantheon.seen("POST", "/api/session")
    assert len(made) == 1
    assert made[0]["auth"] == f"Bearer {token}"
    form = made[0]["form"]
    # The first answering model: the offline endpoint is passed over.
    assert form["model"] == "qwen-coder" and form["endpoint_id"] == "ep-1"
    assert form["skip_validation"] == "true"
    assert "proj" in form["name"]


def test_a_prompt_streams_text_and_reasoning_and_ends_the_turn(editor, pantheon):
    sid = _start(editor)
    got, notes = editor.call("session/prompt", {"sessionId": sid, "prompt": [
        {"type": "text", "text": "hello"},
        {"type": "resource", "resource": {"uri": "file:///work/proj/a.py", "text": "x = 1",
                                          "mimeType": "text/x-python"}},
    ]})
    assert got["result"] == {"stopReason": "end_turn"}
    ups = _updates(notes)
    assert _text(ups) == "Hi there."
    assert _text(ups, "agent_thought_chunk") == "Let me think."
    sent = pantheon.seen("POST", "/api/chat_stream")[0]["form"]
    assert sent["session"] == "chat-1" and sent["mode"] == "agent"
    assert sent["workspace"] == "/home/me/proj"
    assert sent["selected_model"] == "qwen-coder" and sent["selected_endpoint_id"] == "ep-1"
    assert sent["message"].startswith("hello")
    assert "x = 1" in sent["message"] and "file:///work/proj/a.py" in sent["message"]


def test_without_a_workspace_the_first_reply_says_so_once(pantheon, token):
    ed = Editor(f"http://127.0.0.1:{pantheon.port}", token)
    try:
        sid = _start(ed)
        _, notes = ed.call("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "hello"}]})
        assert "No workspace is set" in _text(_updates(notes))
        _, notes = ed.call("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "hello"}]})
        assert "No workspace" not in _text(_updates(notes))
        assert all("workspace" not in r["form"] for r in pantheon.seen("POST", "/api/chat_stream"))
    finally:
        ed.close()


def test_tool_calls_become_tool_call_then_tool_call_update_and_a_plan(editor):
    sid = _start(editor)
    got, notes = editor.call("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "tool"}]})
    assert got["result"]["stopReason"] == "end_turn"
    ups = _updates(notes)
    calls = [u for u in ups if u["sessionUpdate"] == "tool_call"]
    done = [u for u in ups if u["sessionUpdate"] == "tool_call_update"]
    assert [c["kind"] for c in calls] == ["read", "execute"]
    assert calls[0]["status"] == "in_progress"
    # The workstation path is shown at the editor's own folder.
    assert calls[0]["locations"] == [{"path": "/work/proj/src/app.py"}]
    by_id = {u["toolCallId"]: u for u in done}
    first = by_id[calls[0]["toolCallId"]]
    assert first["status"] == "completed"
    assert first["content"][0]["content"]["text"] == "print('hi')"
    assert by_id[calls[1]["toolCallId"]]["status"] == "failed"
    plan = [u for u in ups if u["sessionUpdate"] == "plan"][0]
    assert plan["entries"] == [
        {"content": "Read it", "priority": "medium", "status": "completed"},
        {"content": "Fix it", "priority": "medium", "status": "pending"},
    ]
    # Order: the call is announced before it is finished.
    kinds = [u["sessionUpdate"] for u in ups]
    assert kinds.index("tool_call") < kinds.index("tool_call_update")


def _approval_turn(editor, sid, answer):
    asked = []

    def on_request(msg):
        assert msg["method"] == "session/request_permission"
        asked.append(msg["params"])
        return answer(msg["params"])

    got, notes = editor.call("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "approve"}]},
                             on_request=on_request)
    return got, notes, asked


def test_an_approval_asks_the_editor_and_its_allow_reaches_pantheon(editor, pantheon):
    sid = _start(editor)
    got, notes, asked = _approval_turn(
        editor, sid, lambda p: {"outcome": {"outcome": "selected", "optionId": "approve_task"}})
    assert got["result"]["stopReason"] == "end_turn"
    assert len(asked) == 1
    opts = asked[0]["options"]
    assert [(o["optionId"], o["name"], o["kind"]) for o in opts] == [
        ("approve_task", "Allow for this task", "allow_once"),
        ("approve", "Allow for this chat", "allow_always"),
        ("deny", "Deny", "reject_once"),
    ]
    tc = asked[0]["toolCall"]
    assert tc["status"] == "pending" and tc["kind"] == "execute"
    assert "rm -rf build" in tc["content"][0]["content"]["text"]
    streams = pantheon.seen("POST", "/api/chat_stream")
    assert len(streams) == 2
    assert streams[1]["form"]["tool_approval_id"] == "appr-1"
    assert streams[1]["form"]["tool_approval_decision"] == "approve_task"
    assert streams[1]["form"]["message"] == ""
    ups = _updates(notes)
    final = [u for u in ups if u.get("toolCallId") == tc["toolCallId"]]
    assert final[-1]["sessionUpdate"] == "tool_call_update" and final[-1]["status"] == "completed"
    assert "Cleaned." in _text(ups)


def test_a_reject_in_the_editor_is_pantheons_deny(editor, pantheon):
    sid = _start(editor)
    got, notes, asked = _approval_turn(
        editor, sid, lambda p: {"outcome": {"outcome": "selected", "optionId": "deny"}})
    assert got["result"]["stopReason"] == "end_turn"
    second = pantheon.seen("POST", "/api/chat_stream")[1]["form"]
    assert second["tool_approval_decision"] == "deny"
    tc = asked[0]["toolCall"]["toolCallId"]
    last = [u for u in _updates(notes) if u.get("toolCallId") == tc][-1]
    assert last["status"] == "failed"


def test_a_cancelled_permission_request_declines(editor, pantheon):
    sid = _start(editor)
    got, _, asked = _approval_turn(editor, sid, lambda p: {"outcome": {"outcome": "cancelled"}})
    assert len(asked) == 1
    assert pantheon.seen("POST", "/api/chat_stream")[1]["form"]["tool_approval_decision"] == "deny"


def test_an_unknown_option_is_never_read_as_a_yes(editor, pantheon):
    sid = _start(editor)
    _approval_turn(editor, sid, lambda p: {"outcome": {"outcome": "selected", "optionId": "approve_everything"}})
    assert pantheon.seen("POST", "/api/chat_stream")[1]["form"]["tool_approval_decision"] == "deny"


def test_pantheons_refusal_of_a_token_approval_reaches_the_editor_in_its_words(editor, pantheon):
    pantheon.refuse_token_approvals = True
    sid = _start(editor)
    got, notes, asked = _approval_turn(
        editor, sid, lambda p: {"outcome": {"outcome": "selected", "optionId": "approve_task"}})
    assert got["error"]["message"] == ("Tool approvals require an interactive session. "
                                       "API tokens cannot authorize a gated action.")
    tc = asked[0]["toolCall"]["toolCallId"]
    assert [u for u in _updates(notes) if u.get("toolCallId") == tc][-1]["status"] == "failed"


def test_cancel_stops_the_run_and_the_prompt_ends_cancelled(editor, pantheon):
    sid = _start(editor)
    rid = 900
    editor.send({"jsonrpc": "2.0", "id": rid, "method": "session/prompt",
                 "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "slow"}]}})
    first = editor.next()
    assert first["params"]["update"]["content"]["text"] == "working"
    editor.send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
    got, _ = editor.until_answer(rid)
    assert got["result"] == {"stopReason": "cancelled"}
    stops = pantheon.seen("POST", "/api/chat/stop/chat-1")
    assert len(stops) == 1 and stops[0]["run_id"] == "run-42"


def test_cancel_while_the_editor_is_asked_ends_cancelled_and_declines(editor, pantheon):
    sid = _start(editor)
    rid = 901
    editor.send({"jsonrpc": "2.0", "id": rid, "method": "session/prompt",
                 "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "approve"}]}})
    while True:
        msg = editor.next()
        if msg.get("method") == "session/request_permission":
            break
    editor.send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
    # As the spec has a client do: the pending question is answered cancelled.
    editor.send({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": {"outcome": "cancelled"}}})
    got, _ = editor.until_answer(rid)
    assert got["result"] == {"stopReason": "cancelled"}
    assert pantheon.seen("POST", "/api/chat_stream")[1]["form"]["tool_approval_decision"] == "deny"


def test_a_pantheon_error_is_a_json_rpc_error_in_its_own_words(editor):
    sid = _start(editor)
    got, _ = editor.call("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "fail"}]})
    assert got["error"]["message"] == "The model endpoint did not answer."


def test_a_wrong_token_is_reported_not_hung(pantheon):
    ed = Editor(f"http://127.0.0.1:{pantheon.port}", "pan_" + "x" * 43)
    try:
        ed.call("initialize", {"protocolVersion": 1})
        got, _ = ed.call("session/new", {"cwd": "/w", "mcpServers": []})
        assert got["error"]["code"] == -32000
        assert "Invalid API token" in got["error"]["message"]
    finally:
        ed.close()


def test_load_replays_the_chat(editor):
    editor.call("initialize", {"protocolVersion": 1})
    got, notes = editor.call("session/load", {"sessionId": "chat-1", "cwd": "/work/proj", "mcpServers": []})
    assert got["result"] == {}
    ups = _updates(notes)
    assert [(u["sessionUpdate"], u["content"]["text"]) for u in ups] == [
        ("user_message_chunk", "earlier question"), ("agent_message_chunk", "earlier answer")]
    got, _ = editor.call("session/load", {"sessionId": "gone", "cwd": "/w", "mcpServers": []})
    assert got["error"]["code"] == -32002
    assert got["error"]["message"] == "That chat is gone."


def test_garbage_gets_json_rpc_errors_and_the_bridge_keeps_working(editor):
    editor.write("this is not json\n")
    assert editor.next()["error"]["code"] == -32700
    editor.write("[1, 2]\n")
    assert editor.next()["error"]["code"] == -32600
    editor.send({"jsonrpc": "2.0", "id": 77, "method": "session/set_mode", "params": {}})
    got = editor.next()
    assert got["id"] == 77 and got["error"]["code"] == -32601
    editor.send({"jsonrpc": "2.0", "method": "some/notification", "params": {}})
    sid = _start(editor)
    got, _ = editor.call("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "hello"}]})
    assert got["result"]["stopReason"] == "end_turn"


def test_the_token_never_reaches_stdout_or_stderr(editor, token):
    sid = _start(editor)
    editor.call("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "tool"}]})
    editor.call("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "fail"}]})
    editor.close()
    assert editor.lines, "the bridge said nothing"
    assert all(token not in line for line in editor.lines)
    assert token not in "".join(editor.err)
    # And stdout is protocol only: every line is one JSON-RPC message.
    assert all(json.loads(line)["jsonrpc"] == "2.0" for line in editor.lines)


def test_plain_http_to_another_host_is_refused(token):
    ed = Editor("http://pantheon.example.com", token)
    try:
        got, _ = ed.call("initialize", {"protocolVersion": 1})
        assert got["result"]["protocolVersion"] == 1
        got, _ = ed.call("session/new", {"cwd": "/w", "mcpServers": []})
        assert "Refusing plain http" in got["error"]["message"]
    finally:
        ed.close()
    assert token not in "".join(ed.err)


def test_no_token_is_said_plainly(pantheon):
    ed = Editor(f"http://127.0.0.1:{pantheon.port}", None)
    try:
        got, _ = ed.call("session/new", {"cwd": "/w", "mcpServers": []})
        assert "PANTHEON_TOKEN" in got["error"]["message"]
        assert pantheon.requests == []
    finally:
        ed.close()


# ── headless: one message, for CI ──────────────────────────────────────────

def _headless(pantheon, token, *args, stdin_text=None, env_extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("PANTHEON_")}
    env.pop("HTTPS_PROXY", None)
    env.pop("https_proxy", None)
    if token is not None:
        env["PANTHEON_TOKEN"] = token
    env.update(env_extra or {})
    url = f"http://127.0.0.1:{pantheon.port}" if pantheon else "http://127.0.0.1:9"
    return subprocess.run([sys.executable, str(BRIDGE), "run", "--url", url, *args],
                          input=stdin_text, capture_output=True, text=True, env=env, timeout=30)


def test_a_headless_run_prints_the_answer_and_exits_zero(pantheon, token):
    got = _headless(pantheon, token, "--workspace", "/home/me/proj", "hello")
    assert got.returncode == 0, got.stderr
    assert got.stdout.strip() == "Hi there."                      # the answer, not the reasoning
    made = pantheon.seen("POST", "/api/session")[0]["form"]
    assert made["name"] == "CI run" and made["model"] == "qwen-coder"
    sent = pantheon.seen("POST", "/api/chat_stream")[0]["form"]
    assert sent["message"] == "hello" and sent["workspace"] == "/home/me/proj" and sent["mode"] == "agent"
    assert token not in got.stdout + got.stderr


def test_a_headless_run_reads_its_message_from_stdin_and_shows_steps_on_stderr(pantheon, token):
    got = _headless(pantheon, token, "--workspace", "/w", "-", stdin_text="tool please\n")
    assert got.returncode == 0, got.stderr
    assert got.stdout.strip() == "Read it."
    assert "[pantheon] " in got.stderr and ": completed" in got.stderr and ": failed" in got.stderr


def test_a_step_that_needs_a_yes_ends_the_run_with_status_three_and_answers_nothing(pantheon, token):
    got = _headless(pantheon, token, "--workspace", "/w", "--json", "approve it")
    assert got.returncode == 3, got.stderr
    lines = [json.loads(x) for x in got.stdout.splitlines() if x.strip()]
    end = lines[-1]
    assert end["type"] == "result" and end["stopReason"] == "needs_a_person" and end["exit"] == 3
    assert end["chat"] == "chat-1" and "rm -rf build" in end["detail"]
    assert all(x["type"] == "update" for x in lines[:-1])
    assert pantheon.stopped.is_set()                                # the run was stopped
    assert not any(r["form"].get("tool_approval_id") for r in pantheon.seen("POST", "/api/chat_stream"))


def test_a_headless_error_says_so_and_exits_one(pantheon, token):
    got = _headless(pantheon, token, "--workspace", "/w", "fail now")
    assert got.returncode == 1
    assert "The model endpoint did not answer." in got.stderr


def test_a_headless_run_with_no_token_or_message_is_a_usage_error(pantheon, token):
    got = _headless(pantheon, None, "hello")
    assert got.returncode == 2 and "PANTHEON_TOKEN" in got.stderr
    got = _headless(pantheon, token, stdin_text="")
    assert got.returncode == 2 and "No message" in got.stderr
    assert not pantheon.seen("POST", "/api/session")
