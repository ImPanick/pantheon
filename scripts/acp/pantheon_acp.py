# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pantheon as an ACP agent: the bridge an editor starts to chat with Pantheon.

Zed, the JetBrains IDEs and other editors speak the Agent Client Protocol
(ACP, https://agentclientprotocol.com, protocol version 1): the editor starts
an "agent" program and the two exchange JSON-RPC 2.0 messages over the
program's stdin and stdout, one JSON message per line. This file is that
program. It holds no model and runs no tools of its own. Each editor session
is a chat in your Pantheon, reached over HTTPS with your Pantheon API token,
so the editor's agent panel shows a Pantheon chat: Pantheon's models, tools,
approvals and workstation.

What it does, message by message:

* ``initialize`` answers protocol version 1, with no sign-in step (the token
  is the sign-in) and the prompt content it can pass on: text, links to
  resources and the text of embedded resources. Images, audio and binary
  resources are not sent, so it does not claim them.
* ``session/new`` makes a chat (``POST /api/session``) and uses its id as the
  ACP session id. ``session/load`` reads a chat's messages
  (``GET /api/history/{id}``) and replays them to the editor.
* ``session/prompt`` sends one turn to ``POST /api/chat_stream`` and turns the
  stream it answers into ``session/update`` notifications: the reply's text,
  its reasoning, each tool Pantheon runs, and Pantheon's plan or to-do list.
* When Pantheon stops for an approval, the bridge asks the editor with
  ``session/request_permission``, offering exactly the choices Pantheon's
  card offers, and sends the editor's answer back to Pantheon. It never
  answers an approval itself. A cancelled request is a "Deny".
* ``session/cancel`` stops the run (``POST /api/chat/stop/{id}``) and the
  turn ends with the stop reason ``cancelled``.

What it does not do. It never reads or writes a file on this computer, and it
does not use the editor's file or terminal methods even when the editor
offers them: Pantheon's tools run in your Pantheon workstation, not here. The
editor's project folder (ACP's ``cwd``) is a path on this computer, which is
usually not a path in your workstation, so the bridge sends a workspace only
when you name one with ``--workspace`` or ``PANTHEON_WORKSPACE``; with none
it says so once, in the first reply of a session. MCP servers the editor
offers are not connected: Pantheon uses its own.

Configuration (environment, or the flag beside it):

* ``PANTHEON_URL`` / ``--url``: your Pantheon's address, ``https://...``.
  Plain ``http://`` is refused except to ``localhost`` / ``127.0.0.1`` /
  ``::1``.
* ``PANTHEON_TOKEN``: the API token (``pan_...``), from the environment only,
  so it is not in the editor's process list. ``PANTHEON_TOKEN_FILE`` may name
  a file that holds it instead. The token is sent only in the
  ``Authorization`` header and is never written to stdout, stderr or a log.
* ``PANTHEON_MODEL`` / ``--model``: the model for new chats, as Pantheon's
  model list names it, or ``<endpoint id>|<model>``. Without it, the first
  model Pantheon lists.
* ``PANTHEON_WORKSPACE`` / ``--workspace``: the folder in your workstation
  that matches the editor's project.
* ``PANTHEON_TIMEOUT``: seconds the bridge waits with nothing heard from
  Pantheon in the middle of a turn before it ends the turn with an error
  (default 300).
* ``PANTHEON_ACP_LOG``: ``debug``, ``info`` or ``warning`` (default).

TLS is always verified, against the system's certificates or the bundle that
``SSL_CERT_FILE`` names. ``HTTPS_PROXY`` and ``NO_PROXY`` are honoured. Stdout
carries protocol messages only; everything else goes to stderr.

Python 3.10 or newer, standard library only: ``python3 pantheon_acp.py``.
"""
from __future__ import annotations

import argparse
import base64
import http.client
import itertools
import json
import logging
import ntpath
import os
import posixpath
import re
import socket
import ssl
import sys
import threading
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

PROTOCOL_VERSION = 1
BRIDGE_VERSION = "0.1.0"

# JSON-RPC 2.0 error codes, and ACP's own (protocol/v1/schema).
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
AUTH_REQUIRED = -32000
RESOURCE_NOT_FOUND = -32002

CONNECT_TIMEOUT = 15.0
REQUEST_TIMEOUT = 60.0
DEFAULT_STREAM_TIMEOUT = 300.0
STOP_GRACE_SECONDS = 5.0
CLIP = 4000

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

# Pantheon's approval decisions (`src/tool_approval_scopes.py`) and the ACP
# option kind each one is. "Allow for this task" lets the run finish the
# request; "Allow for this chat" stops asking at this gate in this chat.
DECISION_KINDS = {
    "approve_task": "allow_once",
    "approve": "allow_always",
    "deny": "reject_once",
}
DENY = "deny"

# ACP tool kinds for Pantheon's tool names; anything else is `other`.
TOOL_KINDS = {
    "read": {"read_file", "ls", "get_workspace", "read_email", "read_chat", "lsp", "vault_get"},
    "edit": {"write_file", "edit_file", "apply_patch", "create_document", "edit_document",
             "update_document", "edit_image"},
    "delete": {"delete_email"},
    "search": {"grep", "glob", "web_search", "search_chats", "search_emails", "vault_search",
               "find_tools", "search_hf_models"},
    "execute": {"bash", "python", "host_shell", "shell_with_login", "git", "manage_bg_jobs"},
    "think": {"update_plan", "todowrite", "ask_teacher"},
    "fetch": {"web_fetch", "api_call", "app_api", "agent_browser"},
}
PATH_TOOLS = {"read_file", "write_file", "edit_file"}

log = logging.getLogger("pantheon_acp")


class RpcError(Exception):
    """An error answered to the editor as a JSON-RPC error."""

    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


class Cancelled(Exception):
    """The editor cancelled the turn."""


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

class Config:
    def __init__(self, url: str, token: str, model: str, workspace: str, stream_timeout: float):
        self.url = url
        self.token = token
        self.model = model
        self.workspace = workspace
        self.stream_timeout = stream_timeout
        self.problem = ""   # why no request can be made, in one sentence

    def check(self) -> None:
        if not self.token:
            self.problem = ("No Pantheon API token: set PANTHEON_TOKEN (or PANTHEON_TOKEN_FILE) "
                            "in the environment the editor starts this agent with.")
            return
        if not self.url:
            self.problem = "No Pantheon address: set PANTHEON_URL or pass --url https://your-pantheon."
            return
        parts = urllib.parse.urlsplit(self.url)
        host = (parts.hostname or "").lower()
        if parts.scheme not in ("https", "http") or not host:
            self.problem = f"PANTHEON_URL must be an https:// address, not {self.url!r}."
            return
        if parts.scheme == "http" and host not in LOCAL_HOSTS:
            self.problem = (f"Refusing plain http to {host}: the API token would travel unencrypted. "
                            "Use https://, or http only to localhost.")
            return
        if parts.username or parts.password:
            self.problem = "PANTHEON_URL must not carry a user name or password."


def load_config(argv: List[str]) -> Config:
    ap = argparse.ArgumentParser(
        prog="pantheon_acp.py",
        description="Pantheon as an Agent Client Protocol agent, over stdio. "
                    "The token is read from PANTHEON_TOKEN (or PANTHEON_TOKEN_FILE) only.",
    )
    ap.add_argument("--url", default=os.environ.get("PANTHEON_URL", ""),
                    help="Pantheon's https address (PANTHEON_URL)")
    ap.add_argument("--model", default=os.environ.get("PANTHEON_MODEL", ""),
                    help="model for new chats: a name, or '<endpoint id>|<model>' (PANTHEON_MODEL)")
    ap.add_argument("--workspace", default=os.environ.get("PANTHEON_WORKSPACE", ""),
                    help="the matching folder in your Pantheon workstation (PANTHEON_WORKSPACE)")
    args = ap.parse_args(argv)
    token = (os.environ.get("PANTHEON_TOKEN") or "").strip()
    token_file = (os.environ.get("PANTHEON_TOKEN_FILE") or "").strip()
    if not token and token_file:
        try:
            with open(os.path.expanduser(token_file), "r", encoding="utf-8") as fh:
                token = fh.read().strip()
        except OSError as e:
            log.warning("PANTHEON_TOKEN_FILE could not be read: %s", e.strerror or e)
    try:
        timeout = float(os.environ.get("PANTHEON_TIMEOUT") or DEFAULT_STREAM_TIMEOUT)
    except ValueError:
        timeout = DEFAULT_STREAM_TIMEOUT
    cfg = Config(args.url.strip().rstrip("/"), token, args.model.strip(),
                 args.workspace.strip(), max(timeout, 5.0))
    cfg.check()
    return cfg


# --------------------------------------------------------------------------
# Talking to Pantheon
# --------------------------------------------------------------------------

def _sentence(status: int, body: bytes) -> str:
    """Pantheon's own sentence out of an error answer."""
    text = body.decode("utf-8", "replace").strip()
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict):
        for key in ("detail", "error", "message"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
            if isinstance(val, list) and val:
                parts = [str(v.get("msg", v)) if isinstance(v, dict) else str(v) for v in val]
                return "; ".join(parts)
    if text and len(text) < 400 and "<" not in text:
        return text
    return f"Pantheon answered HTTP {status}."


class Pantheon:
    """A small HTTPS client for the few routes the bridge calls."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        parts = urllib.parse.urlsplit(cfg.url)
        self.scheme = parts.scheme
        self.host = parts.hostname or ""
        self.port = parts.port or (443 if self.scheme == "https" else 80)
        self.base_path = parts.path.rstrip("/")
        self._ctx: Optional[ssl.SSLContext] = None

    def _context(self) -> ssl.SSLContext:
        if self._ctx is None:
            ctx = ssl.create_default_context()
            cafile = os.environ.get("SSL_CERT_FILE")
            if cafile and os.path.isfile(cafile):
                ctx.load_verify_locations(cafile=cafile)
            self._ctx = ctx
        return self._ctx

    def _connection(self) -> http.client.HTTPConnection:
        if self.scheme == "http":
            return http.client.HTTPConnection(self.host, self.port, timeout=CONNECT_TIMEOUT)
        proxy = self._proxy()
        if proxy:
            pp = urllib.parse.urlsplit(proxy)
            conn = http.client.HTTPSConnection(pp.hostname, pp.port or 8080, timeout=CONNECT_TIMEOUT,
                                               context=self._context())
            hdrs = {}
            if pp.username:
                cred = f"{urllib.parse.unquote(pp.username)}:{urllib.parse.unquote(pp.password or '')}"
                hdrs["Proxy-Authorization"] = "Basic " + base64.b64encode(cred.encode()).decode()
            conn.set_tunnel(self.host, self.port, headers=hdrs)
            return conn
        return http.client.HTTPSConnection(self.host, self.port, timeout=CONNECT_TIMEOUT,
                                           context=self._context())

    def _proxy(self) -> str:
        try:
            if urllib.request.proxy_bypass(self.host):
                return ""
        except Exception:  # noqa: BLE001 — an unreadable bypass list means "use the proxy if one is set"
            pass
        proxy = urllib.request.getproxies().get("https", "")
        if proxy and "://" not in proxy:
            proxy = "http://" + proxy
        if proxy and urllib.parse.urlsplit(proxy).scheme != "http":
            log.warning("Ignoring an HTTPS proxy that is not an http:// proxy")
            return ""
        return proxy

    def _headers(self, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        h = {
            "Authorization": f"Bearer {self.cfg.token}",
            "User-Agent": f"pantheon-acp/{BRIDGE_VERSION}",
            "Accept": "application/json",
        }
        if extra:
            h.update(extra)
        return h

    def _where(self) -> str:
        return self.host if self.port in (80, 443) else f"{self.host}:{self.port}"

    def open(self, method: str, path: str, form: Optional[Dict[str, str]] = None,
             headers: Optional[Dict[str, str]] = None,
             read_timeout: float = REQUEST_TIMEOUT) -> Tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        if self.cfg.problem:
            raise RpcError(INTERNAL_ERROR, self.cfg.problem)
        body = None
        hdrs = self._headers(headers)
        if form is not None:
            body = urllib.parse.urlencode(form).encode("utf-8")
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        conn = self._connection()
        try:
            conn.request(method, self.base_path + path, body=body, headers=hdrs)
            if conn.sock is not None:
                conn.sock.settimeout(read_timeout)
            resp = conn.getresponse()
        except (OSError, http.client.HTTPException) as e:
            conn.close()
            raise RpcError(INTERNAL_ERROR, f"Could not reach Pantheon at {self._where()}: {_net_reason(e)}")
        return conn, resp

    def call(self, method: str, path: str, form: Optional[Dict[str, str]] = None,
             headers: Optional[Dict[str, str]] = None) -> Any:
        conn, resp = self.open(method, path, form=form, headers=headers)
        try:
            raw = resp.read()
        except (OSError, http.client.HTTPException) as e:
            raise RpcError(INTERNAL_ERROR, f"Pantheon at {self._where()} stopped answering: {_net_reason(e)}")
        finally:
            conn.close()
        check_status(resp.status, raw)
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            raise RpcError(INTERNAL_ERROR, "Pantheon answered something that is not JSON.")


def check_status(status: int, raw: bytes) -> None:
    if 200 <= status < 300:
        return
    said = _sentence(status, raw)
    if status == 401:
        raise RpcError(AUTH_REQUIRED, f"Pantheon did not accept the API token: {said}",
                       {"status": status})
    if status == 404:
        raise RpcError(RESOURCE_NOT_FOUND, said, {"status": status})
    raise RpcError(INTERNAL_ERROR, said, {"status": status})


def _net_reason(e: BaseException) -> str:
    if isinstance(e, ssl.SSLCertVerificationError):
        return f"its certificate could not be verified ({e.verify_message}). Set SSL_CERT_FILE to the CA bundle that signed it."
    if isinstance(e, (socket.timeout, TimeoutError)):
        return "no answer in time"
    if isinstance(e, ConnectionRefusedError):
        return "connection refused"
    if isinstance(e, socket.gaierror):
        return "the address could not be resolved"
    return str(e) or e.__class__.__name__


def sse_events(resp: http.client.HTTPResponse) -> Any:
    """`(event name, data text)` for each Server-Sent Event in the answer."""
    name = ""
    data: List[str] = []
    while True:
        line = resp.readline()
        if not line:
            if data:
                yield name, "\n".join(data)
            return
        text = line.decode("utf-8", "replace").rstrip("\r\n")
        if not text:
            if data:
                yield name, "\n".join(data)
            name, data = "", []
            continue
        if text.startswith(":"):
            continue
        field, _, value = text.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if field == "event":
            name = value
        elif field == "data":
            data.append(value)


# --------------------------------------------------------------------------
# The editor side: JSON-RPC over stdio
# --------------------------------------------------------------------------

class Wire:
    """Writes protocol messages to stdout, one per line, and waits on answers
    to the bridge's own requests."""

    def __init__(self, out):
        self._out = out
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._waiting: Dict[Any, Dict[str, Any]] = {}
        self._wlock = threading.Lock()

    def send(self, msg: Dict[str, Any]) -> None:
        line = json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._lock:
            try:
                self._out.write(line.encode("utf-8"))
                self._out.flush()
            except (OSError, ValueError):
                log.warning("The editor's end of stdout is closed")

    def result(self, rid: Any, result: Any) -> None:
        self.send({"jsonrpc": "2.0", "id": rid, "result": result})

    def error(self, rid: Any, code: int, message: str, data: Any = None) -> None:
        err: Dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            err["data"] = data
        self.send({"jsonrpc": "2.0", "id": rid, "error": err})

    def notify(self, method: str, params: Dict[str, Any]) -> None:
        self.send({"jsonrpc": "2.0", "method": method, "params": params})

    def ask(self, method: str, params: Dict[str, Any], give_up: Callable[[], bool]) -> Dict[str, Any]:
        """Send a request to the editor and wait for its answer. Returns the
        answer message, or raises `Cancelled` when `give_up()` turns true."""
        rid = f"pantheon-{next(self._ids)}"
        slot: Dict[str, Any] = {"event": threading.Event(), "answer": None}
        with self._wlock:
            self._waiting[rid] = slot
        self.send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        try:
            while not slot["event"].wait(0.2):
                if give_up():
                    raise Cancelled()
            return slot["answer"]
        finally:
            with self._wlock:
                self._waiting.pop(rid, None)

    def answered(self, msg: Dict[str, Any]) -> None:
        with self._wlock:
            slot = self._waiting.get(msg.get("id"))
        if slot is None:
            log.debug("An answer to no question of ours (id %r)", msg.get("id"))
            return
        slot["answer"] = msg
        slot["event"].set()


# --------------------------------------------------------------------------
# Sessions and turns
# --------------------------------------------------------------------------

class Session:
    def __init__(self, sid: str, cwd: str, route: Optional[Dict[str, str]]):
        self.id = sid
        self.cwd = cwd
        self.route = route
        self.told_no_workspace = False
        self.busy = False
        self.cancelled = threading.Event()
        self.prompt_rpc_id: Any = None
        self.run_id = ""
        self.conn: Optional[http.client.HTTPConnection] = None
        self.stream_done = threading.Event()
        self.lock = threading.Lock()


def _clip(text: Any, limit: int = CLIP) -> str:
    s = str(text or "")
    if len(s) <= limit:
        return s
    return s[:limit] + f"\n... ({len(s) - limit} more characters not shown)"


def tool_kind(tool: str) -> str:
    for kind, names in TOOL_KINDS.items():
        if tool in names:
            return kind
    return "other"


def _path_of(tool: str, command: str) -> str:
    """The file a file tool names: its JSON `path`, or its first line."""
    if tool not in PATH_TOOLS:
        return ""
    text = (command or "").strip()
    if text.startswith("{"):
        try:
            args = json.loads(text)
            if isinstance(args, dict):
                return str(args.get("path") or "").strip()
        except ValueError:
            return ""
    return text.split("\n", 1)[0].strip()


def plan_from_markdown(plan: str) -> List[Dict[str, str]]:
    """ACP plan entries from Pantheon's checklist (`- [ ]` / `- [x]` lines)."""
    entries = []
    for line in str(plan or "").splitlines():
        s = line.strip()
        for mark, status in (("- [x]", "completed"), ("- [X]", "completed"), ("- [ ]", "pending"),
                             ("* [x]", "completed"), ("* [X]", "completed"), ("* [ ]", "pending")):
            if s.startswith(mark):
                text = s[len(mark):].strip()
                if text:
                    entries.append({"content": text, "priority": "medium", "status": status})
                break
    return entries


def prompt_text(blocks: Any) -> str:
    """The turn's message from ACP content blocks. Text passes as it is; a
    linked or embedded resource becomes text that names it."""
    if not isinstance(blocks, list):
        raise RpcError(INVALID_PARAMS, "prompt must be a list of content blocks")
    parts: List[str] = []
    for b in blocks:
        if not isinstance(b, dict):
            continue
        kind = b.get("type")
        if kind == "text":
            parts.append(str(b.get("text") or ""))
        elif kind == "resource_link":
            name = str(b.get("title") or b.get("name") or "")
            uri = str(b.get("uri") or "")
            parts.append(f"Referenced: {name} ({uri})" if name and name != uri else f"Referenced: {uri}")
        elif kind == "resource":
            res = b.get("resource") or {}
            uri = str(res.get("uri") or "")
            if isinstance(res.get("text"), str):
                parts.append(f"Contents of {uri}:\n```\n{res['text']}\n```")
            else:
                parts.append(f"({uri} is binary and was not sent)")
        elif kind in ("image", "audio"):
            parts.append(f"(an {kind} was attached in the editor and was not sent: this bridge sends text only)")
    return "\n\n".join(p for p in parts if p)


class Turn:
    """One `session/prompt`: Pantheon's streams, turned into ACP updates."""

    def __init__(self, bridge: "Bridge", session: Session):
        self.b = bridge
        self.s = session
        self.ids = itertools.count(1)
        self.calls: Dict[str, Dict[str, Any]] = {}
        self.open_by_tool: Dict[str, List[str]] = {}
        self.awaiting: Dict[str, str] = {}   # tool -> call waiting on an approval
        self.stop_reason = "end_turn"

    # -- updates ----------------------------------------------------------
    def update(self, upd: Dict[str, Any]) -> None:
        self.b.wire.notify("session/update", {"sessionId": self.s.id, "update": upd})

    def say(self, text: str, thought: bool = False) -> None:
        if text:
            self.update({"sessionUpdate": "agent_thought_chunk" if thought else "agent_message_chunk",
                         "content": {"type": "text", "text": text}})

    def _locations(self, tool: str, command: str) -> List[Dict[str, Any]]:
        """Where the file is in the editor, when the workspace maps it there."""
        path = _path_of(tool, command)
        ws = self.b.cfg.workspace.rstrip("/")
        cwd = self.s.cwd
        if not path or not ws or not cwd:
            return []
        if path.startswith("/"):
            if path != ws and not path.startswith(ws + "/"):
                return []
            rel = path[len(ws):].lstrip("/")
        else:
            rel = posixpath.normpath(path)
            if rel.startswith(".."):
                return []
        rel = "" if rel == "." else rel
        if _is_windows_path(cwd):
            local = ntpath.join(cwd, *rel.split("/")) if rel else cwd
        else:
            local = posixpath.join(cwd, rel) if rel else cwd
        return [{"path": local}]

    def _new_call(self, tool: str, command: str, status: str, started: bool) -> str:
        cid = f"pantheon-tool-{next(self.ids)}"
        title = f"{tool}: {command.splitlines()[0][:120]}" if command.strip() else tool
        self.calls[cid] = {"tool": tool, "command": command, "started": started, "status": status}
        upd: Dict[str, Any] = {
            "sessionUpdate": "tool_call", "toolCallId": cid, "title": title,
            "kind": tool_kind(tool), "status": status,
            "rawInput": {"tool": tool, "input": _clip(command)},
        }
        locs = self._locations(tool, command)
        if locs:
            upd["locations"] = locs
        self.update(upd)
        return cid

    def _finish(self, cid: str, status: str, text: str) -> None:
        self.calls[cid]["status"] = status
        upd: Dict[str, Any] = {"sessionUpdate": "tool_call_update", "toolCallId": cid, "status": status}
        if text:
            upd["content"] = [{"type": "content", "content": {"type": "text", "text": _clip(text)}}]
        self.update(upd)

    # -- Pantheon's events -------------------------------------------------
    def on_tool_start(self, ev: Dict[str, Any]) -> None:
        tool = str(ev.get("tool") or "tool")
        command = str(ev.get("full_command") or ev.get("command") or "")
        cid = self.awaiting.pop(tool, None)
        if cid:
            self.calls[cid]["started"] = True
            self.calls[cid]["status"] = "in_progress"
            self.update({"sessionUpdate": "tool_call_update", "toolCallId": cid, "status": "in_progress"})
        else:
            cid = self._new_call(tool, command, "in_progress", True)
        self.open_by_tool.setdefault(tool, []).append(cid)

    def on_tool_output(self, ev: Dict[str, Any]) -> None:
        tool = str(ev.get("tool") or "tool")
        exit_code = ev.get("exit_code")
        failed = str(ev.get("status") or "") in ("error", "failed") or (
            isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0)
        status = "failed" if failed else "completed"
        text = str(ev.get("output") or "")
        if ev.get("stderr") and str(ev.get("stderr")) not in text:
            text = f"{text}\n{ev.get('stderr')}".strip()
        queue = self.open_by_tool.get(tool) or []
        if queue:
            cid = queue.pop(0)
            self._finish(cid, status, text)
        else:
            command = str(ev.get("full_command") or ev.get("command") or "")
            cid = self._new_call(tool, command, status, False)
            if text:
                self._finish(cid, status, text)
        if tool == "todowrite" and status == "completed":
            self._todos(self.calls[cid].get("command", ""))

    def on_tool_blocked(self, ev: Dict[str, Any]) -> None:
        tool = str(ev.get("tool") or "tool")
        why = str(ev.get("reason") or ev.get("error") or "Pantheon did not run it.")
        queue = self.open_by_tool.get(tool) or []
        cid = queue.pop(0) if queue else self._new_call(
            tool, str(ev.get("full_command") or ev.get("command") or ""), "failed", False)
        self._finish(cid, "failed", f"Not run: {why}")

    def _todos(self, command: str) -> None:
        try:
            todos = json.loads(command).get("todos")
        except (ValueError, AttributeError):
            return
        if not isinstance(todos, list):
            return
        entries = []
        for t in todos:
            if isinstance(t, dict) and str(t.get("content") or "").strip():
                status = t.get("status") if t.get("status") in ("pending", "in_progress", "completed") else "pending"
                prio = t.get("priority") if t.get("priority") in ("high", "medium", "low") else "medium"
                entries.append({"content": str(t["content"]).strip(), "priority": prio, "status": status})
        self.update({"sessionUpdate": "plan", "entries": entries})

    def on_plan(self, ev: Dict[str, Any]) -> None:
        data = ev.get("data") or {}
        plan = data.get("plan") if isinstance(data, dict) else data
        self.update({"sessionUpdate": "plan", "entries": plan_from_markdown(str(plan or ""))})

    def approval_call(self, card: Dict[str, Any]) -> str:
        """The tool call the card is about: the one Pantheon reported as
        waiting (a `tool_output` with no start), or a new one."""
        action = card.get("action") or {}
        tool = str(action.get("tool") or "tool")
        content = str(action.get("content") or "")
        cid = ""
        for k in reversed(list(self.calls)):
            c = self.calls[k]
            if c["tool"] == tool and not c["started"]:
                cid = k
                break
        if not cid:
            cid = self._new_call(tool, content, "pending", False)
        self.calls[cid]["status"] = "pending"
        self.awaiting[tool] = cid
        return cid

    # -- one stream ---------------------------------------------------------
    def stream(self, form: Dict[str, str]) -> Dict[str, Any]:
        """Run one `POST /api/chat_stream` to its end. Returns what it ended
        on: `{"approval": card}`, `{"denied": True}`, or `{}`."""
        s = self.s
        conn, resp = self.b.pantheon.open("POST", "/api/chat_stream", form=form,
                                          headers={"Accept": "text/event-stream"},
                                          read_timeout=self.b.cfg.stream_timeout)
        if resp.status != 200:
            try:
                raw = resp.read()
            except (OSError, http.client.HTTPException):
                raw = b""
            conn.close()
            check_status(resp.status, raw)
        with s.lock:
            s.conn = conn
            s.run_id = resp.getheader("X-Pantheon-Run-Id") or ""
            s.stream_done.clear()
        ended: Dict[str, Any] = {}
        error = ""
        done = False
        try:
            for name, data in sse_events(resp):
                if data.strip() == "[DONE]":
                    done = True
                    break
                try:
                    ev = json.loads(data)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                kind = ev.get("type")
                if name == "error" or (isinstance(ev.get("error"), str) and not kind):
                    error = str(ev.get("error") or "Pantheon reported an error.")
                    continue
                if isinstance(ev.get("delta"), str) and not kind:
                    self.say(ev["delta"], thought=bool(ev.get("thinking")))
                elif kind == "tool_start":
                    self.on_tool_start(ev)
                elif kind == "tool_output":
                    self.on_tool_output(ev)
                elif kind == "tool_blocked":
                    self.on_tool_blocked(ev)
                elif kind == "plan_update":
                    self.on_plan(ev)
                elif kind == "ask_user":
                    card = ev.get("data") or {}
                    if isinstance(card, dict) and card.get("kind") == "tool_approval" and card.get("approval_id"):
                        ended = {"approval": card}
                    elif isinstance(card, dict):
                        self.say(self._question_options(card))
                elif kind == "tool_approval_resolved":
                    if str(ev.get("decision") or "") == DENY:
                        ended = {"denied": True}
                elif kind == "workspace_rejected":
                    d = ev.get("data") or {}
                    msg = d.get("message") or (
                        f"Pantheon did not accept the workspace {d.get('path')!r}, so this turn has none.")
                    self.say(f"{msg}\n\n")
                elif kind in ("rounds_exhausted", "budget_exceeded"):
                    self.stop_reason = "max_turn_requests"
                elif kind == "agent_terminal":
                    d = ev.get("data") or {}
                    if isinstance(d, dict) and d.get("failed"):
                        f = d.get("failure") or {}
                        error = str((f.get("message") if isinstance(f, dict) else f) or "The run failed.")
        except (OSError, http.client.HTTPException) as e:
            if not s.cancelled.is_set():
                raise RpcError(INTERNAL_ERROR,
                               f"The connection to Pantheon was lost mid-turn: {_net_reason(e)}")
        finally:
            with s.lock:
                s.conn = None
                s.stream_done.set()
            conn.close()
        if s.cancelled.is_set():
            raise Cancelled()
        if error:
            raise RpcError(INTERNAL_ERROR, error)
        if not done and not ended:
            raise RpcError(INTERNAL_ERROR, "Pantheon's answer ended before the turn finished.")
        return ended

    @staticmethod
    def _question_options(card: Dict[str, Any]) -> str:
        """A question Pantheon asks (not an approval): its text is already in
        the reply; its choices, if any, follow it. The next prompt answers."""
        lines = []
        for o in card.get("options") or []:
            label = o.get("label") or o.get("text") if isinstance(o, dict) else o
            if label:
                lines.append(f"- {label}")
        for q in card.get("questions") or []:
            text = q.get("question") if isinstance(q, dict) else q
            if text:
                lines.append(f"- {text}")
        return ("\n\n" + "\n".join(lines)) if lines else ""

    # -- the approval -------------------------------------------------------
    def ask_editor(self, card: Dict[str, Any]) -> str:
        """Ask the editor about Pantheon's card; the decision to send back."""
        cid = self.approval_call(card)
        options = []
        for o in card.get("options") or []:
            if not isinstance(o, dict):
                continue
            value = str(o.get("value") or "").lower()
            if value in DECISION_KINDS and o.get("label"):
                options.append({"optionId": value, "name": str(o["label"]), "kind": DECISION_KINDS[value]})
        if not any(o["optionId"] == DENY for o in options):
            options.append({"optionId": DENY, "name": "Deny", "kind": "reject_once"})
        action = card.get("action") or {}
        said = [str(card.get("question") or "Allow this?"), str(card.get("description") or "")]
        effects = card.get("effect_labels") or []
        if effects:
            said.append("It can: " + ", ".join(str(e) for e in effects))
        said.append(f"{action.get('tool') or 'The tool'} would run with:\n{_clip(action.get('content'), 2000)}")
        tool_call = {
            "toolCallId": cid,
            "title": f"{action.get('tool') or 'tool'}: allow this?",
            "kind": tool_kind(str(action.get("tool") or "")),
            "status": "pending",
            "rawInput": {"tool": action.get("tool"), "input": _clip(action.get("content"))},
            "content": [{"type": "content", "content": {"type": "text", "text": "\n\n".join(x for x in said if x)}}],
        }
        locs = self._locations(str(action.get("tool") or ""), str(action.get("content") or ""))
        if locs:
            tool_call["locations"] = locs
        try:
            answer = self.b.wire.ask("session/request_permission",
                                     {"sessionId": self.s.id, "toolCall": tool_call, "options": options},
                                     give_up=self.s.cancelled.is_set)
        except Cancelled:
            return DENY
        result = answer.get("result") if isinstance(answer, dict) else None
        outcome = (result or {}).get("outcome") if isinstance(result, dict) else None
        if isinstance(outcome, dict) and outcome.get("outcome") == "selected":
            chosen = str(outcome.get("optionId") or "")
            if chosen in {o["optionId"] for o in options}:
                return chosen
        return DENY

    # -- the whole turn -----------------------------------------------------
    def run(self, message: str) -> str:
        base = {"session": self.s.id, "mode": "agent"}
        if self.b.cfg.workspace:
            base["workspace"] = self.b.cfg.workspace
        elif not self.s.told_no_workspace:
            self.s.told_no_workspace = True
            self.say("(No workspace is set for this editor, so Pantheon's tools start in your "
                     "workstation's home, not in this project. Set PANTHEON_WORKSPACE to the "
                     "matching folder in your workstation.)\n\n")
        if self.s.route:
            base["selected_model"] = self.s.route["model"]
            if self.s.route.get("endpoint_id"):
                base["selected_endpoint_id"] = self.s.route["endpoint_id"]
            if self.s.route.get("url"):
                base["selected_endpoint_url"] = self.s.route["url"]
        form = dict(base, message=message)
        try:
            while True:
                ended = self.stream(form)
                card = ended.get("approval")
                if ended.get("denied"):
                    for tool, cid in list(self.awaiting.items()):
                        self._finish(cid, "failed", "Not run: denied in the editor.")
                        self.awaiting.pop(tool, None)
                    return self.stop_reason
                if not card:
                    return self.stop_reason
                decision = self.ask_editor(card)
                form = dict(base, message="", tool_approval_id=str(card["approval_id"]),
                            tool_approval_decision=decision)
                if self.s.cancelled.is_set():
                    # The turn is over; the card is still answered, as a no.
                    form["tool_approval_decision"] = DENY
                    try:
                        self.stream(form)
                    except (RpcError, Cancelled):
                        pass  # the deny is best effort: the run is being cancelled either way
                    raise Cancelled()
        except Cancelled:
            for cid, c in self.calls.items():
                if c["status"] in ("pending", "in_progress"):
                    self._finish(cid, "failed", "Cancelled.")
            return "cancelled"
        except RpcError:
            for cid, c in self.calls.items():
                if c["status"] in ("pending", "in_progress"):
                    self._finish(cid, "failed", "")
            raise


# --------------------------------------------------------------------------
# The bridge
# --------------------------------------------------------------------------

class Bridge:
    def __init__(self, cfg: Config, out):
        self.cfg = cfg
        self.wire = Wire(out)
        self.pantheon = Pantheon(cfg)
        self.sessions: Dict[str, Session] = {}
        self.slock = threading.Lock()
        self._route: Optional[Dict[str, str]] = None
        self._route_lock = threading.Lock()
        self._mcp_told = False
        self.threads: List[threading.Thread] = []

    # -- incoming lines ------------------------------------------------------
    def handle_line(self, raw: bytes) -> None:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            self.wire.error(None, PARSE_ERROR, "Parse error: not UTF-8")
            return
        if not text.strip():
            return
        try:
            msg = json.loads(text)
        except ValueError:
            self.wire.error(None, PARSE_ERROR, "Parse error: not JSON")
            return
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            rid = msg.get("id") if isinstance(msg, dict) and _valid_id(msg.get("id")) else None
            self.wire.error(rid, INVALID_REQUEST, "Invalid Request: expected one JSON-RPC 2.0 object")
            return
        has_id = "id" in msg
        if "method" not in msg:
            if has_id and ("result" in msg or "error" in msg):
                self.wire.answered(msg)
            else:
                self.wire.error(msg.get("id") if _valid_id(msg.get("id")) else None,
                                INVALID_REQUEST, "Invalid Request")
            return
        method = msg.get("method")
        if not isinstance(method, str) or (has_id and not _valid_id(msg.get("id"))):
            self.wire.error(msg.get("id") if _valid_id(msg.get("id")) else None,
                            INVALID_REQUEST, "Invalid Request")
            return
        params = msg.get("params", {})
        if params is None:
            params = {}
        if not has_id:
            self.notification(method, params)
            return
        rid = msg["id"]
        if not isinstance(params, dict):
            self.wire.error(rid, INVALID_PARAMS, "params must be an object")
            return
        handler = self.METHODS.get(method)
        if handler is None:
            self.wire.error(rid, METHOD_NOT_FOUND, f"Method not found: {method}")
            return
        t = threading.Thread(target=self._serve, args=(handler, rid, params),
                             name=f"acp-{method}", daemon=True)
        with self.slock:
            self.threads = [x for x in self.threads if x.is_alive()] + [t]
        t.start()

    def shutdown(self, grace: float = 3.0) -> None:
        """The editor closed stdin: stop any run still going, then let the
        answers already on their way out finish, briefly."""
        with self.slock:
            busy = [s for s in self.sessions.values() if s.busy]
            threads = list(self.threads)
        for s in busy:
            s.cancelled.set()
            with s.lock:
                run_id = s.run_id
            try:
                self.pantheon.call("POST", f"/api/chat/stop/{urllib.parse.quote(s.id, safe='')}",
                                   headers={"X-Pantheon-Run-Id": run_id} if run_id else None)
            except RpcError as e:
                log.warning("Stopping the run: %s", e.message)
        deadline = threading.Event()
        timer = threading.Timer(grace, deadline.set)
        timer.daemon = True
        timer.start()
        for t in threads:
            while t.is_alive() and not deadline.is_set():
                t.join(0.05)
        timer.cancel()

    def _serve(self, handler, rid: Any, params: Dict[str, Any]) -> None:
        try:
            self.wire.result(rid, handler(self, rid, params))
        except RpcError as e:
            self.wire.error(rid, e.code, e.message, e.data)
        except Exception:
            log.exception("Unexpected failure")
            self.wire.error(rid, INTERNAL_ERROR, "Internal error in the Pantheon bridge (see its log).")

    def notification(self, method: str, params: Any) -> None:
        if not isinstance(params, dict):
            return
        if method == "session/cancel":
            self.cancel(str(params.get("sessionId") or ""))
        elif method == "$/cancel_request":
            rid = params.get("requestId")
            with self.slock:
                hit = [s for s in self.sessions.values() if s.busy and s.prompt_rpc_id == rid]
            for s in hit:
                self.cancel(s.id)
        else:
            log.debug("Ignoring notification %s", method)

    # -- methods -----------------------------------------------------------
    def m_initialize(self, rid, params) -> Dict[str, Any]:
        if self.cfg.problem:
            log.warning("%s", self.cfg.problem)
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "agentCapabilities": {
                "loadSession": True,
                "promptCapabilities": {"image": False, "audio": False, "embeddedContext": True},
                "mcpCapabilities": {"http": False, "sse": False},
            },
            "authMethods": [],
            "agentInfo": {"name": "pantheon-acp", "title": "Pantheon", "version": BRIDGE_VERSION},
        }

    def m_authenticate(self, rid, params) -> Dict[str, Any]:
        # No sign-in methods are offered: the API token is the sign-in.
        return {}

    def _cwd(self, params) -> str:
        cwd = params.get("cwd")
        if not isinstance(cwd, str) or not cwd:
            raise RpcError(INVALID_PARAMS, "cwd must be an absolute path")
        if params.get("mcpServers") and not self._mcp_told:
            self._mcp_told = True
            log.info("The editor's MCP servers are not connected: Pantheon uses its own.")
        return cwd

    def _model_route(self) -> Dict[str, str]:
        with self._route_lock:
            if self._route:
                return self._route
            want = self.cfg.model
            want_ep, _, want_model = want.partition("|") if "|" in want else ("", "", want)
            got = self.pantheon.call("GET", "/api/models")
            items = got.get("items") if isinstance(got, dict) else None
            for it in items or []:
                if not isinstance(it, dict) or it.get("offline"):
                    continue
                if want_ep and str(it.get("endpoint_id") or "") != want_ep:
                    continue
                for m in it.get("models") or []:
                    if not want_model or str(m) == want_model:
                        self._route = {"model": str(m), "endpoint_id": str(it.get("endpoint_id") or ""),
                                       "url": str(it.get("url") or "")}
                        log.info("New chats use the model %s", m)
                        return self._route
            if want:
                raise RpcError(INTERNAL_ERROR, f"Pantheon lists no model {want!r} that is answering. "
                                               "Check PANTHEON_MODEL against Pantheon's model menu.")
            raise RpcError(INTERNAL_ERROR, "Pantheon lists no model that is answering. "
                                           "Add or start one in Pantheon first.")

    def m_session_new(self, rid, params) -> Dict[str, Any]:
        cwd = self._cwd(params)
        route = self._model_route()
        folder = (ntpath.basename(cwd.rstrip("/\\")) if _is_windows_path(cwd)
                  else posixpath.basename(cwd.rstrip("/")))
        form = {"name": f"{folder or 'Editor'} (editor)", "model": route["model"], "skip_validation": "true"}
        if route.get("endpoint_id"):
            form["endpoint_id"] = route["endpoint_id"]
        if route.get("url"):
            form["endpoint_url"] = route["url"]
        made = self.pantheon.call("POST", "/api/session", form=form)
        sid = str((made or {}).get("id") or "")
        if not sid:
            raise RpcError(INTERNAL_ERROR, "Pantheon did not return a chat id.")
        with self.slock:
            self.sessions[sid] = Session(sid, cwd, route)
        return {"sessionId": sid}

    def m_session_load(self, rid, params) -> Dict[str, Any]:
        cwd = self._cwd(params)
        sid = params.get("sessionId")
        if not isinstance(sid, str) or not sid:
            raise RpcError(INVALID_PARAMS, "sessionId is required")
        got = self.pantheon.call("GET", f"/api/history/{urllib.parse.quote(sid, safe='')}")
        with self.slock:
            self.sessions[sid] = Session(sid, cwd, None)
        for m in (got or {}).get("history") or []:
            if not isinstance(m, dict) or (m.get("metadata") or {}).get("hidden"):
                continue
            role = m.get("role")
            content = m.get("content")
            if isinstance(content, list):
                content = "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
            if not isinstance(content, str) or not content:
                continue
            kind = {"user": "user_message_chunk", "assistant": "agent_message_chunk"}.get(role)
            if kind:
                self.wire.notify("session/update", {"sessionId": sid, "update": {
                    "sessionUpdate": kind, "content": {"type": "text", "text": content}}})
        return {}

    def m_session_prompt(self, rid, params) -> Dict[str, Any]:
        sid = params.get("sessionId")
        with self.slock:
            s = self.sessions.get(sid) if isinstance(sid, str) else None
        if s is None:
            raise RpcError(RESOURCE_NOT_FOUND, f"No session {sid!r} in this bridge.")
        message = prompt_text(params.get("prompt"))
        if not message.strip():
            raise RpcError(INVALID_PARAMS, "The prompt has no text to send.")
        with s.lock:
            if s.busy:
                raise RpcError(INVALID_REQUEST, "This session is already answering a prompt.")
            s.busy = True
            s.prompt_rpc_id = rid
            s.cancelled.clear()
        try:
            return {"stopReason": Turn(self, s).run(message)}
        finally:
            with s.lock:
                s.busy = False
                s.prompt_rpc_id = None

    METHODS: Dict[str, Callable[..., Any]] = {
        "initialize": m_initialize,
        "authenticate": m_authenticate,
        "session/new": m_session_new,
        "session/load": m_session_load,
        "session/prompt": m_session_prompt,
    }

    # -- cancel --------------------------------------------------------------
    def cancel(self, sid: str) -> None:
        with self.slock:
            s = self.sessions.get(sid)
        if s is None or not s.busy:
            return
        s.cancelled.set()
        threading.Thread(target=self._stop, args=(s,), name="acp-stop", daemon=True).start()

    def _stop(self, s: Session) -> None:
        with s.lock:
            run_id = s.run_id
        try:
            self.pantheon.call("POST", f"/api/chat/stop/{urllib.parse.quote(s.id, safe='')}",
                               headers={"X-Pantheon-Run-Id": run_id} if run_id else None)
        except RpcError as e:
            log.warning("Stopping the run: %s", e.message)
        if not s.stream_done.wait(STOP_GRACE_SECONDS):
            with s.lock:
                conn = s.conn
            if conn is not None:
                try:
                    if conn.sock is not None:
                        conn.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # a socket already closed needs no shutdown; close() follows
                conn.close()


# --------------------------------------------------------------------------
# Headless: one message, for CI (`code-ide` P9, `B2329`)
# --------------------------------------------------------------------------
#
# ``pantheon_acp.py run "message"`` sends one message to Pantheon's agent in a
# new chat and prints what it does, as ``opencode run`` does. Nobody is there
# to answer an approval, and a token may not answer one anyway (`B70`), so a
# step that would wait for a person ends the run instead: the run is stopped,
# the step is printed, and the exit status says so. The chat stays in
# Pantheon, where the person can open it and carry on.

EXIT_DONE = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_NEEDS_A_PERSON = 3
EXIT_STOPPED_SHORT = 4


class NeedsAPerson(Exception):
    """A step waits for a person's yes, and nobody is there."""

    def __init__(self, tool_call: Dict[str, Any]):
        super().__init__("needs a person")
        self.tool_call = tool_call


class HeadlessWire:
    """The bridge's `Wire`, with a terminal or a CI log at the other end."""

    def __init__(self, out, err, as_json: bool):
        self._out = out
        self._err = err
        self._json = as_json
        self.titles: Dict[str, str] = {}
        self._lock = threading.Lock()

    def _line(self, stream, text: str) -> None:
        with self._lock:
            try:
                stream.write(text)
                stream.flush()
            except (OSError, ValueError):
                pass  # a closed stdout (the CI job's pipe went away) can't be told anything more

    def emit(self, obj: Dict[str, Any]) -> None:
        self._line(self._out, json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")

    def notify(self, method: str, params: Dict[str, Any]) -> None:
        upd = params.get("update") if isinstance(params.get("update"), dict) else {}
        if self._json:
            self.emit({"type": "update", "update": upd})
            return
        kind = upd.get("sessionUpdate")
        if kind == "agent_message_chunk":
            text = ((upd.get("content") or {}).get("text")) or ""
            self._line(self._out, text)
        elif kind == "tool_call":
            cid = str(upd.get("toolCallId") or "")
            self.titles[cid] = str(upd.get("title") or "a step")
            self._line(self._err, f"\n[pantheon] {self.titles[cid]}\n")
        elif kind == "tool_call_update" and upd.get("status") in ("completed", "failed"):
            cid = str(upd.get("toolCallId") or "")
            self._line(self._err, f"[pantheon] {self.titles.get(cid, 'a step')}: {upd['status']}\n")

    def ask(self, method: str, params: Dict[str, Any], give_up: Callable[[], bool]) -> Dict[str, Any]:
        raise NeedsAPerson(params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {})


def _headless_args(argv: List[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="pantheon_acp.py run",
        description="Send one message to Pantheon's agent and print what it does. For CI: a step "
                    "that needs a person's yes ends the run with exit status 3. The token is read "
                    "from PANTHEON_TOKEN (or PANTHEON_TOKEN_FILE) only.",
    )
    ap.add_argument("message", nargs="*", help="the message; '-' or nothing reads it from stdin")
    ap.add_argument("--url", default=os.environ.get("PANTHEON_URL", ""))
    ap.add_argument("--model", default=os.environ.get("PANTHEON_MODEL", ""))
    ap.add_argument("--workspace", default=os.environ.get("PANTHEON_WORKSPACE", ""),
                    help="the folder in your Pantheon workstation to work in")
    ap.add_argument("--title", default="", help="the chat's name in Pantheon (default: CI run)")
    ap.add_argument("--json", action="store_true",
                    help="one JSON object per line on stdout, ending with the result")
    return ap.parse_args(argv)


def headless(argv: List[str], stdin=None, out=None, err=None) -> int:
    """`run`: one message, start to finish. Returns the exit status."""
    stdin = stdin if stdin is not None else sys.stdin
    out = out if out is not None else sys.stdout
    err = err if err is not None else sys.stderr
    args = _headless_args(argv)
    message = " ".join(args.message).strip()
    if not message or message == "-":
        message = (stdin.read() or "").strip()
    flags = ["--url", args.url, "--model", args.model, "--workspace", args.workspace]
    cfg = load_config(flags)
    wire = HeadlessWire(out, err, args.json)

    def result(code: int, reason: str, **extra: Any) -> int:
        if args.json:
            wire.emit(dict({"type": "result", "stopReason": reason, "exit": code}, **extra))
        elif extra.get("message"):
            err.write(f"\n[pantheon] {extra['message']}\n")
            err.flush()
        return code

    if not message:
        return result(EXIT_USAGE, "usage", message="No message: pass one, or pipe it on stdin.")
    if cfg.problem:
        return result(EXIT_USAGE, "usage", message=cfg.problem)
    bridge = Bridge(cfg, out)
    bridge.wire = wire  # the turn's updates and questions come here
    s: Optional[Session] = None
    try:
        route = bridge._model_route()
        form = {"name": (args.title or "CI run")[:120], "model": route["model"], "skip_validation": "true"}
        if route.get("endpoint_id"):
            form["endpoint_id"] = route["endpoint_id"]
        if route.get("url"):
            form["endpoint_url"] = route["url"]
        made = bridge.pantheon.call("POST", "/api/session", form=form)
        sid = str((made or {}).get("id") or "")
        if not sid:
            return result(EXIT_ERROR, "error", message="Pantheon did not return a chat id.")
        s = Session(sid, cfg.workspace, route)
        s.told_no_workspace = True   # said here instead, once, if it matters
        if not cfg.workspace:
            err.write("[pantheon] No --workspace: the agent starts in your workstation's home.\n")
        turn = Turn(bridge, s)
        reason = turn.run(message)
    except NeedsAPerson as e:
        if s is not None:
            s.cancelled.set()
            bridge._stop(s)
        call = e.tool_call
        said = ""
        for c in call.get("content") or []:
            said = ((c or {}).get("content") or {}).get("text") or said
        return result(EXIT_NEEDS_A_PERSON, "needs_a_person", chat=s.id if s else "",
                      step=str(call.get("title") or ""), detail=_clip(said, 2000),
                      message=(f"Stopped: a step needs a person's yes, and nobody is here to give it. "
                               f"{call.get('title') or ''}\n{_clip(said, 2000)}\n"
                               f"Open the chat in Pantheon to answer it and carry on."))
    except RpcError as e:
        return result(EXIT_ERROR, "error", chat=s.id if s else "", message=e.message)
    if not args.json:
        out.write("\n")
        out.flush()
    if reason == "end_turn":
        return result(EXIT_DONE, reason, chat=s.id)
    return result(EXIT_STOPPED_SHORT, reason, chat=s.id,
                  message=f"The run stopped before it finished ({reason}).")


def _is_windows_path(path: str) -> bool:
    return bool(re.match(r"^[A-Za-z]:[\\/]", path)) or path.startswith("\\\\")


def _valid_id(v: Any) -> bool:
    return v is None or (isinstance(v, (str, int)) and not isinstance(v, bool))


def main(argv: Optional[List[str]] = None) -> int:
    level = (os.environ.get("PANTHEON_ACP_LOG") or "warning").upper()
    logging.basicConfig(stream=sys.stderr, level=getattr(logging, level, logging.WARNING),
                        format="pantheon-acp %(levelname)s %(message)s")
    args = sys.argv[1:] if argv is None else list(argv)
    if args[:1] == ["run"]:
        return headless(args[1:])
    out = sys.stdout.buffer
    # Anything printed by accident goes to stderr, never into the protocol.
    sys.stdout = sys.stderr
    cfg = load_config(args)
    if cfg.problem:
        log.warning("%s", cfg.problem)
    bridge = Bridge(cfg, out)
    stdin = sys.stdin.buffer
    while True:
        line = stdin.readline()
        if not line:
            break
        try:
            bridge.handle_line(line)
        except Exception:
            log.exception("A message could not be handled")
    bridge.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
