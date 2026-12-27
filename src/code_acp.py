# SPDX-License-Identifier: AGPL-3.0-or-later
"""Outside agents in the Code window (`code-ide` P9, `B2329`).

OpenCode, Claude Agent, Codex, Goose, Gemini CLI or OpenHands, run in the
person's own workstation, as them, in the open project, as one of the
workstation's pipe processes (beside the language servers and debug adapters,
`src/code_lsp.py`, `src/code_dap.py`). Pantheon is the agent's client and
speaks the Agent Client Protocol to it: JSON-RPC 2.0, one message per line, on
the process's standard input and output (agentclientprotocol.com).

**What it may do is what Pantheon's own agent may do.** The agent is told the
client reads and writes files (`fs/read_text_file`, `fs/write_text_file`), so
its file access comes here, and every permission it asks for
(`session/request_permission`) comes here too. Each is put to the same gate as
the same step by Pantheon's own agent (`ToolRunSecurityContext.decision_for`):
the person's trust setting and role floor, their "Never" and "Ask me first"
rules for the project, Computer Use. A step the gate lets through is answered
yes; a "Never" is answered no, and no card lifts it; anything else is a card in
the Code window, answered by the person.

The agent is a program Pantheon does not run and whose reads it cannot see, so
its steps are judged as Pantheon's own agent's are once outside content has
reached the run (`TAINT_KIND_CONTEXT`): at the default setting a write, a
command or a fetch waits for the person's yes, and a read runs.

Its network is the workstation's, behind the workstation's gate, because the
process runs there. What Pantheon cannot hold is a step an agent takes with its
own file or shell calls without asking: each agent is put in the mode that asks
where it has one (`Agent.env`, `Agent.asks`), and a checkpoint is taken before
each message, so a change can be undone.

**What it writes is reviewed however it wrote it** (`B2943`). Claude Agent and
Codex write files with their own tools and tell the client only that a step
finished, so a list kept from `fs/write_text_file` alone stayed empty for them.
The project itself is asked instead: every file that differs from the checkpoint
once a step or a message is over is the agent's, and waits for Accept or Deny
like a change by Pantheon's own agent (`Session.review`); a file it deleted is
recorded, to be put back from the Changes view, as one Pantheon's agent deletes
is. What the person changes meanwhile is kept out of it (`person_write`).
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import posixpath
import secrets
import shlex
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.background_tasks import spawn_tracked

logger = logging.getLogger(__name__)

#: An outside agent's process title; the terminal panel leaves these out.
TITLE_PREFIX = "outside agent: "
#: The protocol version Pantheon speaks.
PROTOCOL_VERSION = 1
#: The most outside agents one person keeps running at once.
MAX_PER_ACCOUNT = 3
#: How long a request to the agent waits for its answer (a prompt has none).
REQUEST_TIMEOUT_S = 60.0
#: Events kept per session.
EVENTS_MAX = 5000
#: The longest message the person may send.
PROMPT_MAX = 64_000
#: Sessions ended this long ago are forgotten at the next call.
ENDED_KEEP_S = 10 * 60
#: How long a card waits for the person before it is answered no.
ASK_TIMEOUT_S = 30 * 60
#: The most a single line from the agent may be before it is dropped.
LINE_MAX = 8_000_000

# Pantheon's own three answers, as its approval card gives them: once (the
# API's plain yes), the rest of this message ("Allow for this task"), the
# rest of this session ("Allow for this chat"), and no.
ANSWERS = ("allow", "allow_turn", "allow_session", "reject")
_YES = ("allow", "allow_turn", "allow_session")

# JSON-RPC error codes.
_METHOD_NOT_FOUND = -32601
_INVALID_PARAMS = -32602
_REFUSED = -32000
_AUTH_REQUIRED = -32000


class AcpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Agent:
    id: str
    name: str
    #: Commands that start it in ACP mode, first found wins.
    commands: Tuple[Tuple[str, ...], ...]
    install: str
    login: str = ""
    #: Set so the agent asks before it acts, where it has such a mode.
    env: Tuple[Tuple[str, str], ...] = ()
    #: Its session mode that asks before every change, by id, best first; set
    #: once the session opens where the agent offers it (`session/set_mode`).
    asks: Tuple[str, ...] = ("default",)


#: The agents, as the ACP registry (cdn.agentclientprotocol.com) starts them.
AGENTS: Tuple[Agent, ...] = (
    Agent("opencode", "OpenCode", (("opencode", "acp"),),
          "curl -fsSL https://opencode.ai/install | bash", "opencode auth login",
          (("OPENCODE_CONFIG_CONTENT",
            json.dumps({"permission": {"edit": "ask", "bash": "ask", "webfetch": "ask"}})),)),
    Agent("claude", "Claude Agent", (("claude-agent-acp",), ("claude-code-acp",)),
          "npm install -g @agentclientprotocol/claude-agent-acp", "claude /login"),
    Agent("codex", "Codex", (("codex-acp",),),
          "npm install -g @agentclientprotocol/codex-acp", "codex login",
          # Left alone it starts in "Auto review", which writes in the project
          # without asking anyone; this one asks before each edit.
          asks=("read-only",)),
    Agent("goose", "Goose", (("goose", "acp"),),
          "see github.com/block/goose for its installer", "goose configure",
          (("GOOSE_MODE", "approve"),)),
    Agent("gemini", "Gemini CLI", (("gemini", "--acp"),),
          "npm install -g @google/gemini-cli", "gemini"),
    Agent("openhands", "OpenHands", (("openhands", "acp"),),
          "uv tool install openhands", "openhands login"),
)

_BY_ID = {a.id: a for a in AGENTS}

_PATH = ('PATH="$PWD/node_modules/.bin:$HOME/.local/bin:$HOME/.opencode/bin:$HOME/.bun/bin:'
         '$HOME/.npm-global/bin:$HOME/.cargo/bin:$PATH"; ')

_FOUND: Dict[Tuple[str, str], Tuple[float, Dict[str, str]]] = {}
_FOUND_TTL_S = 30.0


def agent(agent_id: Any) -> Agent:
    a = _BY_ID.get(str(agent_id or ""))
    if a is None:
        raise AcpError(400, "Pick one of the outside agents: "
                            + ", ".join(x.name for x in AGENTS) + ".")
    return a


async def find_commands(client, account: str, root: str) -> Dict[str, str]:
    """`{command: its path}` for the agents' commands the workstation has."""
    names = sorted({c[0] for a in AGENTS for c in a.commands})
    script = _PATH + 'for c in "$@"; do p=$(command -v "$c" 2>/dev/null) && printf "%s\\t%s\\n" "$c" "$p"; done'
    command = "bash -lc " + shlex.quote(script) + " find " + " ".join(shlex.quote(n) for n in names)
    got = await client.exec(account, command, shell="bash", cwd=root, timeout_s=25)
    out: Dict[str, str] = {}
    for line in str(got.get("stdout") or "").splitlines():
        name, _, path = line.partition("\t")
        if name in names and path.strip():
            out[name] = path.strip()
    return out


async def _found(client, account: str, root: str, *, fresh: bool = False) -> Dict[str, str]:
    key = (account, root)
    hit = _FOUND.get(key)
    if hit and not fresh and time.monotonic() - hit[0] < _FOUND_TTL_S:
        return hit[1]
    found = await find_commands(client, account, root)
    if len(_FOUND) > 512:
        _FOUND.clear()
    _FOUND[key] = (time.monotonic(), found)
    return found


def command_for(a: Agent, found: Dict[str, str]) -> Optional[List[str]]:
    for c in a.commands:
        if c[0] in found:
            return list(c)
    return None


async def agents(client, account: str, root: str) -> List[Dict[str, Any]]:
    """Each outside agent, whether the workstation has it, and how to get it."""
    found = await _found(client, account, root, fresh=True)
    return [{"id": a.id, "name": a.name, "found": command_for(a, found) is not None,
             "install": a.install, "login": a.login} for a in AGENTS]


# ── the gate ───────────────────────────────────────────────────────────────

def security_for(owner: Optional[str], root: str, agent_name: str, *,
                 by_token: bool = False):
    """The gate an outside agent's steps are put to: Pantheon's own agent's, in
    this project, after outside content (the module's docstring says why)."""
    from src.agent_loop import (apply_role_floor, resolve_trust_rung,
                                _resolve_allow_rule_lookup, _resolve_rule_stop_lookup)
    from src.approval_mode import workstation_lift_for
    from src.owner_ids import RunsFor
    from src.tool_capabilities import (TAINT_KIND_CONTEXT, ToolRunSecurityContext,
                                       rung_consults_allow_rules)
    rung = apply_role_floor(resolve_trust_rung(), owner)
    lift = workstation_lift_for(owner, delegated_credential=by_token)
    ctx = ToolRunSecurityContext(
        runs_for=RunsFor(owner),
        external_untrusted_context_seen=True,
        delegated_credential=by_token,
        rung=rung,
        # Every step it asks about runs inside the workstation.
        workstation_lift=lift,
        workstation_lookup=(lambda _tool, _content: True) if lift else None,
        allow_rule_lookup=(_resolve_allow_rule_lookup(owner, None, root)
                           if rung_consults_allow_rules(rung) else None),
        rule_stop_lookup=_resolve_rule_stop_lookup(owner, root),
    )
    ctx._note_taint(f"{agent_name}, an outside agent whose reads Pantheon cannot see",
                    TAINT_KIND_CONTEXT)
    return ctx


def _command_of(raw: Any) -> str:
    if isinstance(raw, dict):
        raw = raw.get("command") if raw.get("command") is not None else raw.get("cmd")
    if isinstance(raw, (list, tuple)):
        return " ".join(shlex.quote(str(x)) for x in raw)
    return str(raw or "").strip()


def step_of(tool_call: Dict[str, Any], root: str) -> Tuple[Optional[str], Dict[str, Any]]:
    """`(tool, arguments)`: the step of Pantheon's own an outside agent's
    permission request is put to the gate as, or `(None, {})` for one Pantheon
    cannot read, which always asks."""
    kind = str(tool_call.get("kind") or "other")
    raw = tool_call.get("rawInput") if isinstance(tool_call.get("rawInput"), dict) else {}
    paths = [str(l.get("path")) for l in (tool_call.get("locations") or [])
             if isinstance(l, dict) and l.get("path")]
    for key in ("path", "file_path", "filePath", "abs_path"):
        if isinstance(raw.get(key), str) and raw[key]:
            paths.append(raw[key])
    path = paths[0] if paths else ""
    if kind == "edit" and path:
        return "write_file", {"path": path, "content": str(raw.get("content") or "")}
    if kind == "read" and path:
        return "read_file", {"path": path}
    if kind == "search":
        return "grep", {"pattern": str(raw.get("pattern") or raw.get("query") or ""),
                        "path": path or root}
    if kind == "delete" and path:
        return "bash", {"command": "rm -rf -- " + shlex.quote(path)}
    if kind == "move" and len(paths) >= 2:
        return "bash", {"command": f"mv -- {shlex.quote(paths[0])} {shlex.quote(paths[1])}"}
    if kind == "execute":
        command = _command_of(raw) or _command_of(raw.get("argv")) or str(tool_call.get("title") or "")
        if command:
            return "bash", {"command": command}
    if kind == "fetch":
        url = str(raw.get("url") or raw.get("uri") or "")
        if url:
            return "web_fetch", {"url": url}
        if raw.get("query"):
            return "web_search", {"query": str(raw["query"])}
    return None, {}


def content_of(tool: str, args: Dict[str, Any]) -> Any:
    """The step's content exactly as Pantheon's own agent's call carries it to
    the gate (`function_call_to_tool_block`): `bash` is its command, and so on."""
    from src.tool_schemas import function_call_to_tool_block
    block = function_call_to_tool_block(tool, json.dumps(args))
    return block.content if block is not None else json.dumps(args)


def judge(ctx, tool: Optional[str], args: Dict[str, Any]) -> Tuple[str, str]:
    """`("allow"|"deny"|"ask", sentence)` for one step, by the gate."""
    from src.tool_capabilities import TOOL_CLASSIFICATION_UNAVAILABLE
    if not tool:
        return "ask", "Pantheon cannot tell what this step does, so it is yours to answer."
    content = content_of(tool, args)
    denied = ctx.denied_by_rule(tool, content)
    if denied:
        return "deny", denied
    d = ctx.decision_for(tool, content)
    if d.allowed:
        return "allow", ""
    if d.classification == TOOL_CLASSIFICATION_UNAVAILABLE:
        return "deny", d.reason or f"'{tool}' is not available here."
    return "ask", d.reason or f"'{tool}' waits for your yes."


# ── a session ──────────────────────────────────────────────────────────────

@dataclass
class Ask:
    id: str
    kind: str                     # "permission", "write" or "read"
    title: str
    detail: str
    sentence: str
    options: List[Dict[str, Any]] = field(default_factory=list)
    paths: List[str] = field(default_factory=list)
    future: Optional[asyncio.Future] = None
    tool: str = ""                # the Pantheon step it was judged as, "" for none
    content: str = ""             # that step's sealed content, as the gate read it
    workspace: str = ""

    def listed(self) -> Dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "title": self.title, "detail": self.detail,
                "sentence": self.sentence, "tool": self.tool, "content": self.content,
                "workspace": self.workspace}


class Session:
    """One outside agent, running in one project."""

    def __init__(self, client, account: str, root: str, a: Agent, argv: Sequence[str], *,
                 owner: Optional[str] = None, security=None, by: str = "person"):
        self.client = client
        self.account = account
        self.owner = owner
        self.root = root.rstrip("/") or "/"
        self.agent = a
        self.argv = list(argv)
        self.by = by
        self.security = security
        self.id = secrets.token_hex(8)
        self.pid: Optional[str] = None
        self.alive = False
        self.status = "starting"           # starting, idle, working, ended
        self.acp_session = ""
        self.agent_info: Dict[str, Any] = {}
        self.events: List[Dict[str, Any]] = []
        self.base = 0
        self.why_ended = ""
        self.ended_at = 0.0
        self.started = time.time()
        self.asks: Dict[str, Ask] = {}
        self._granted: Dict[str, int] = {}     # a path the person said yes to, once
        self._turn_lift = False                 # "allow for this task": lifted until turn_end
        self._next = 0
        self._pending: Dict[Any, asyncio.Future] = {}
        self._buf = bytearray()
        self._since = 0
        self._reader: Optional[asyncio.Task] = None
        self._prompt: Optional[asyncio.Task] = None
        self._changed = asyncio.Condition()
        self._write_lock = asyncio.Lock()
        self._review_lock = asyncio.Lock()
        self._review_task: Optional[asyncio.Task] = None
        self._review_again = False
        self._moved = False                     # the last checkpoint found something changed
        self._added: List[str] = []             # and these files are newly the person's to accept
        self._to_review = False                 # a message has begun since the last full review
        self.loop: Optional[asyncio.AbstractEventLoop] = None

    # -- events ---------------------------------------------------------------

    @property
    def seq(self) -> int:
        return self.base + len(self.events)

    async def _emit(self, event: Dict[str, Any]) -> None:
        self.events.append({**event, "seq": self.seq, "at": time.time()})
        if len(self.events) > EVENTS_MAX:
            drop = len(self.events) - EVENTS_MAX
            del self.events[:drop]
            self.base += drop
        async with self._changed:
            self._changed.notify_all()

    def events_since(self, since: int) -> List[Dict[str, Any]]:
        start = max(0, int(since) - self.base)
        return self.events[start:]

    async def wait_change(self, after: int, wait_s: float) -> None:
        if self.seq > after or wait_s <= 0:
            return
        async with self._changed:
            try:
                await asyncio.wait_for(self._changed.wait_for(lambda: self.seq > after), wait_s)
            except asyncio.TimeoutError:
                pass  # nothing new within the wait: the poll answers with what there is

    # -- process ---------------------------------------------------------------

    def _command(self) -> str:
        return _PATH + "exec " + " ".join(shlex.quote(a) for a in self.argv)

    async def open(self) -> None:
        got = await self.client.proc("proc_open", self.account, {
            "kind": "pipe", "command": self._command(), "cwd": self.root,
            "env": dict(self.agent.env),
            "title": f"{TITLE_PREFIX}{self.agent.name}"[:200]})
        self.pid = got["id"]
        self.alive = True
        self.loop = asyncio.get_running_loop()
        self._reader = asyncio.create_task(self._read_loop())

    async def close(self) -> None:
        live = self.loop is asyncio.get_running_loop()
        self.alive = False
        if self.pid:
            try:
                await self.client.proc("proc_close", self.account, {"id": self.pid})
            except Exception:  # noqa: BLE001 — closing is best effort
                pass
        if live:
            for t in (self._reader, self._prompt):
                if t and not t.done():
                    t.cancel()
        self._fail_pending(f"{self.agent.name} stopped.")
        self._close_asks()
        if live:
            await self._review_last()   # stopped in the middle of its work
        await self._ended("")

    def _fail_pending(self, why: str) -> None:
        for fut in self._pending.values():
            if not fut.done():
                try:
                    fut.set_exception(AcpError(503, why))
                except RuntimeError:
                    pass  # its loop is closed: nobody is waiting on it any more
        self._pending.clear()

    def _close_asks(self) -> None:
        for ask in self.asks.values():
            if ask.future and not ask.future.done():
                try:
                    ask.future.set_result("cancelled")
                except RuntimeError:
                    pass  # its loop is closed: nobody is waiting on the answer any more
        self.asks.clear()

    async def _ended(self, why: str) -> None:
        if self.status != "ended":
            self.status = "ended"
            self.ended_at = time.monotonic()
            if why and not self.why_ended:
                self.why_ended = why
            await self._emit({"type": "ended", "text": self.ended_sentence()})

    def ended_sentence(self) -> str:
        why = f" It said: {self.why_ended}" if self.why_ended else ""
        return f"{self.agent.name} stopped.{why}"

    async def _read_loop(self) -> None:
        try:
            while self.alive:
                got = await self.client.proc("proc_read", self.account, {
                    "id": self.pid, "since": self._since, "wait_ms": 20_000})
                data = base64.b64decode(got.get("data_b64") or "")
                if got.get("dropped"):
                    self._buf.clear()
                self._since = int(got.get("next") or self._since)
                if data:
                    self._buf.extend(data)
                    for msg in self._lines():
                        spawn_tracked(self._dispatch(msg))
                if not got.get("running", True):
                    self.why_ended = self.why_ended or await self._stderr_tail()
                    break
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — a lost workstation ends the session
            self.why_ended = self.why_ended or str(e)[:300]
        self.alive = False
        self._fail_pending(self.ended_sentence())
        self._close_asks()
        await self._review_last()
        await self._ended(self.why_ended)

    def _lines(self) -> List[Dict[str, Any]]:
        out = []
        while True:
            i = self._buf.find(b"\n")
            if i < 0:
                if len(self._buf) > LINE_MAX:
                    self._buf.clear()
                break
            line = bytes(self._buf[:i]).strip()
            del self._buf[:i + 1]
            if not line:
                continue
            try:
                msg = json.loads(line.decode("utf-8", "replace"))
            except ValueError:
                continue   # a line that is not a message: the agent's own chatter
            if isinstance(msg, dict):
                out.append(msg)
        return out

    async def _stderr_tail(self) -> str:
        try:
            got = await self.client.proc("proc_read", self.account, {
                "id": self.pid, "stream": "err", "since": 0, "max_bytes": 4000})
            text = base64.b64decode(got.get("data_b64") or "").decode("utf-8", "replace")
            return " ".join(text.split())[-300:]
        except Exception:  # noqa: BLE001
            return ""

    async def _send(self, msg: Dict[str, Any]) -> None:
        if not self.alive:
            raise AcpError(409, self.ended_sentence())
        msg = {"jsonrpc": "2.0", **msg}
        data = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        async with self._write_lock:
            await self.client.proc("proc_write", self.account, {
                "id": self.pid, "data_b64": base64.b64encode(data).decode()})

    async def request(self, method: str, params: Any, *, timeout: Optional[float] = REQUEST_TIMEOUT_S) -> Any:
        self._next += 1
        rid = self._next
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        try:
            await self._send({"id": rid, "method": method, "params": params})
            if timeout is None:
                return await fut
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise AcpError(504, f"{self.agent.name} did not answer {method} in {int(timeout or 0)} seconds.")
        finally:
            self._pending.pop(rid, None)

    async def notify(self, method: str, params: Any) -> None:
        await self._send({"method": method, "params": params})

    async def _answer(self, rid: Any, result: Any = None, *, error: Optional[Tuple[int, str]] = None) -> None:
        msg: Dict[str, Any] = {"id": rid}
        if error:
            msg["error"] = {"code": error[0], "message": error[1]}
        else:
            msg["result"] = result
        try:
            await self._send(msg)
        except AcpError:
            # The agent is gone: its process ended, and `_read_loop` says why.
            logger.info("an answer to %s didn't reach the agent; it has stopped", self.agent.name)

    # -- what the agent sends ---------------------------------------------------

    async def _dispatch(self, msg: Dict[str, Any]) -> None:
        try:
            await self._handle(msg)
        except Exception:  # noqa: BLE001 — one odd message never ends the session
            logger.debug("outside agent message not handled", exc_info=True)

    async def _handle(self, msg: Dict[str, Any]) -> None:
        method = msg.get("method")
        if method is None:
            fut = self._pending.get(msg.get("id"))
            if fut and not fut.done():
                if isinstance(msg.get("error"), dict):
                    err = msg["error"]
                    e = AcpError(502, str(err.get("message") or "The agent refused."))
                    e.code = err.get("code")   # type: ignore[attr-defined]
                    e.data = err.get("data")   # type: ignore[attr-defined]
                    fut.set_exception(e)
                else:
                    fut.set_result(msg.get("result"))
            return
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        rid = msg.get("id")
        if method == "session/update":
            await self._update(params.get("update") or {})
            return
        handler = {
            "session/request_permission": self._permission,
            "fs/read_text_file": self._read_file,
            "fs/write_text_file": self._write_file,
        }.get(method)
        if handler is None:
            if rid is not None:
                await self._answer(rid, error=(_METHOD_NOT_FOUND,
                                               f"Pantheon does not offer {method}."))
            return
        try:
            result = await handler(params)
        except AcpError as e:
            if rid is not None:
                await self._answer(rid, error=(_REFUSED, e.message))
            return
        if rid is not None:
            await self._answer(rid, result)

    async def _update(self, u: Dict[str, Any]) -> None:
        kind = u.get("sessionUpdate")
        if kind in ("agent_message_chunk", "agent_thought_chunk", "user_message_chunk"):
            content = u.get("content") or {}
            text = content.get("text") if isinstance(content, dict) else ""
            if text:
                role = {"agent_message_chunk": "agent", "agent_thought_chunk": "thought",
                        "user_message_chunk": "user"}[kind]
                await self._emit({"type": "text", "role": role, "text": str(text)})
        elif kind in ("tool_call", "tool_call_update"):
            ev: Dict[str, Any] = {"type": "tool", "id": str(u.get("toolCallId") or "")}
            for key in ("title", "kind", "status"):
                if u.get(key) is not None:
                    ev[key] = str(u.get(key))
            locs = [str(l.get("path")) for l in (u.get("locations") or [])
                    if isinstance(l, dict) and l.get("path")]
            if locs:
                ev["paths"] = [self.rel(p) for p in locs]
            await self._emit(ev)
            # A step that only looked changed nothing; any other, a kind this
            # agent does not name included, may have.
            if ev.get("status") in ("completed", "failed") and ev.get("kind") not in _LOOKS_ONLY:
                self._review_soon()
        elif kind == "plan":
            entries = [{"content": str(e.get("content") or ""), "status": str(e.get("status") or "")}
                       for e in (u.get("entries") or []) if isinstance(e, dict)]
            await self._emit({"type": "plan", "entries": entries})

    def rel(self, path: str) -> str:
        p = posixpath.normpath(str(path or ""))
        if p == self.root:
            return "."
        if p.startswith(self.root + "/"):
            return p[len(self.root) + 1:]
        return p

    def _inside(self, path: Any) -> str:
        p = str(path or "")
        if not p.startswith("/"):
            p = posixpath.join(self.root, p)
        p = posixpath.normpath(p)
        if p != self.root and not p.startswith(self.root + "/"):
            raise AcpError(403, f"{p} is outside the project, so Pantheon does not open it for "
                                f"{self.agent.name}.")
        return p

    async def _put(self, kind: str, title: str, detail: str, sentence: str, *,
                   options: Optional[List[Dict[str, Any]]] = None,
                   paths: Optional[List[str]] = None, tool: Optional[str] = None,
                   content: str = "") -> str:
        """A card in the Code window; the person's answer, or "cancelled"."""
        ask = Ask(secrets.token_hex(6), kind, title[:300], detail[:4000], sentence[:600],
                  options or [], paths or [], tool=tool or "", content=content[:8000],
                  workspace=self.root)
        ask.future = asyncio.get_running_loop().create_future()
        self.asks[ask.id] = ask
        await self._emit({"type": "ask", "ask": ask.listed()})
        try:
            answer = await asyncio.wait_for(ask.future, ASK_TIMEOUT_S)
        except asyncio.TimeoutError:
            answer = "cancelled"
        self.asks.pop(ask.id, None)
        await self._emit({"type": "answered", "id": ask.id, "answer": answer})
        return answer

    def answer(self, ask_id: str, answer: str) -> None:
        if answer not in ANSWERS:
            raise AcpError(400, "Answer allow, allow_turn, allow_session or reject.")
        ask = self.asks.get(str(ask_id or ""))
        if ask is None or ask.future is None or ask.future.done():
            raise AcpError(404, "That question has been answered or has gone.")
        if answer == "allow_session" and self.security is not None:
            # The rest of this session runs without the automatic gate's card,
            # as "allow for the rest of this chat" does; a "Never" still holds.
            self.security.approval_gate_bypassed = True
            self._turn_lift = False
        elif answer == "allow_turn" and self.security is not None and not self.security.approval_gate_bypassed:
            # The rest of this message, as "allow for this task" is the rest of
            # a request: lifted until the turn ends, then asked again.
            self.security.approval_gate_bypassed = True
            self._turn_lift = True
        if answer != "reject":
            for p in ask.paths:
                self._granted[p] = self._granted.get(p, 0) + 1
        ask.future.set_result(answer)

    def _take_grant(self, path: str) -> bool:
        n = self._granted.get(path, 0)
        if n <= 0:
            return False
        if n == 1:
            self._granted.pop(path, None)
        else:
            self._granted[path] = n - 1
        return True

    async def _decide(self, kind: str, title: str, tool: Optional[str], args: Dict[str, Any], *,
                      detail: str = "", paths: Optional[List[str]] = None) -> str:
        """One of ANSWERS, or "cancelled", for one step."""
        verdict, sentence = judge(self.security, tool, args) if self.security else ("ask", "")
        if verdict == "allow":
            return "allow"
        if verdict == "deny":
            await self._emit({"type": "refused", "title": title, "text": sentence})
            return "reject"
        return await self._put(kind, title, detail, sentence, paths=paths, tool=tool,
                               content=content_of(tool, args) if tool else "")

    async def _permission(self, params: Dict[str, Any]) -> Dict[str, Any]:
        call = params.get("toolCall") if isinstance(params.get("toolCall"), dict) else {}
        options = [o for o in (params.get("options") or []) if isinstance(o, dict)]
        tool, args = step_of(call, self.root)
        title = str(call.get("title") or "A step")
        paths = []
        if tool == "write_file":
            try:
                paths = [self._inside(args["path"])]
            except AcpError as e:
                await self._emit({"type": "refused", "title": title, "text": e.message})
                return _outcome(options, "reject")
        detail = args.get("command") or args.get("url") or (self.rel(paths[0]) if paths else "")
        answer = await self._decide("permission", title, tool, args, detail=str(detail),
                                    paths=paths)
        return _outcome(options, answer)

    async def _read_file(self, params: Dict[str, Any]) -> Dict[str, Any]:
        path = self._inside(params.get("path"))
        rel = self.rel(path)
        answer = await self._decide("read", f"Read {rel}", "read_file", {"path": path}, detail=rel)
        if answer not in _YES:
            raise AcpError(403, f"You said no to reading {rel}.")
        from src.workstation_client import WorkstationError
        try:
            got = await self.client.read(self.account, path)
        except WorkstationError as e:
            raise AcpError(404 if e.code == "not_found" else 502, str(e))
        text = got["data"].decode("utf-8", "replace")
        line, limit = params.get("line"), params.get("limit")
        if isinstance(line, int) or isinstance(limit, int):
            lines = text.splitlines(keepends=True)
            start = max(0, int(line or 1) - 1)
            end = start + int(limit) if isinstance(limit, int) and limit > 0 else None
            text = "".join(lines[start:end])
        return {"content": text}

    async def _write_file(self, params: Dict[str, Any]) -> None:
        path = self._inside(params.get("path"))
        content = params.get("content")
        if not isinstance(content, str):
            raise AcpError(400, "“content” is the file's text.")
        rel = self.rel(path)
        args = {"path": path, "content": content}
        title = f"Write {rel}"
        # A write the person already said yes to, on the agent's own card for
        # it, is not asked twice; a "Never" still holds.
        if self.security is not None and self.security.denied_by_rule("write_file", content_of("write_file", args)):
            await self._decide("write", title, "write_file", args, detail=rel)
            raise AcpError(403, f"Your rules do not let {rel} be written.")
        if not self._take_grant(path):
            answer = await self._decide("write", title, "write_file", args, detail=rel)
            if answer not in _YES:
                raise AcpError(403, f"You said no to writing {rel}.")
        from src.workstation_client import WorkstationError
        async with self._review_lock:
            # What it wrote by itself just before is noted with this mark, which
            # would take it in as if it had always been there.
            marked = await self._checkpoint("before", its=True)
            try:
                await self.client.write(self.account, path, content)
            except WorkstationError as e:
                raise AcpError(502, str(e))
            finally:
                if marked:
                    await self._checkpoint("after", its=True, written=[path])
        await self._emit({"type": "wrote", "path": rel})
        return None

    # `code-ide` P26 (`B2441`): an outside agent's write is recorded and waits
    # for the person like Pantheon's own agent's: a checkpoint before and after
    # it, named for the agent, and the file on the pending list with Accept and
    # Deny. Neither ever stops the write.

    def writes(self, written: Sequence[str] = ()):
        from src.code_checkpoints import Writes
        return Writes(f"acp:{self.agent.id}", f"acp-{self.id}", tuple(written))

    async def wrote(self, added: Sequence[str]) -> None:
        """The window reads these files again: they wait for the person now."""
        for rel in added:
            await self._emit({"type": "wrote", "path": rel})

    async def _checkpoint(self, when: str, only: Optional[List[str]] = None, *,
                          its: bool = False, written: Sequence[str] = ()) -> bool:
        """Mark the project; `its`: what changed since the last mark is this
        agent's, and waits for the person."""
        from src import code_checkpoints as C
        from src.agent_tools.workstation_tools import _home_path
        try:
            home = await _home_path(self.client, self.account)
            row = await C.checkpoint(self.client, self.account, home, self.root, when=when,
                                     session=f"acp-{self.id}", tool="write_file", agent=f"acp:{self.agent.id}",
                                     noted=True, only=only, writes=self.writes(written) if its else None)
            self._moved, self._added = row is not None, (row or {}).get("added") or []
        except Exception as e:  # noqa: BLE001 — the write goes ahead; the next mark finds it
            self._moved, self._added = False, []
            logger.info("outside agent's checkpoint %s skipped: %s", when, getattr(e, "message", type(e).__name__))
            return False
        return True

    # `B2943`: the files it changed with its own tools, read from the project.

    async def review(self) -> None:
        """Put what the agent changed since the last checkpoint on the pending
        list, and record it. Nothing changed, nothing happens."""
        async with self._review_lock:
            await self._checkpoint("after", its=True)
            moved, added = self._moved, self._added
        await self.wrote(added)
        if moved and not added:   # more of a file already on the list, or one gone
            await self._emit({"type": "changed"})

    def _review_soon(self) -> None:
        """Review once this step is over, without holding up what the agent
        says next: one at a time, and once more if a step ended meanwhile."""
        if not self._to_review:
            return
        if self._review_task is not None and not self._review_task.done():
            self._review_again = True
            return

        async def go():
            while True:
                self._review_again = False
                await self.review()
                if not self._review_again:
                    return
        self._review_task = spawn_tracked(go())

    async def _review_last(self) -> None:
        """The review a message ends with, however it ended."""
        if not self._to_review:
            return
        try:
            await self.review()
        except Exception as e:  # noqa: BLE001 — the turn has ended either way
            logger.info("outside agent's last review skipped: %s", type(e).__name__)
        # Only once it is through: cancelled halfway (the person pressed Stop as
        # the process went), it is still owed, and `close` does it.
        self._to_review = False

    # -- what the person sends ---------------------------------------------------

    async def begin(self) -> None:
        try:
            got = await self.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "clientCapabilities": {"fs": {"readTextFile": True, "writeTextFile": True},
                                       "terminal": False},
                "clientInfo": {"name": "pantheon", "title": "Pantheon"},
            })
            got = got if isinstance(got, dict) else {}
            self.agent_info = got.get("agentInfo") if isinstance(got.get("agentInfo"), dict) else {}
            version = got.get("protocolVersion")
            if isinstance(version, int) and version < PROTOCOL_VERSION:
                raise AcpError(409, f"This {self.agent.name} speaks an older Agent Client "
                                    "Protocol than Pantheon. Update it.")
            new = await self.request("session/new", {"cwd": self.root, "mcpServers": []})
        except AcpError as e:
            if getattr(e, "code", None) == _AUTH_REQUIRED and "auth" in e.message.lower():
                raise AcpError(401, f"{self.agent.name} needs you to sign in first: run "
                                    f"`{self.agent.login}` in the terminal.")
            raise
        sid = (new or {}).get("sessionId") if isinstance(new, dict) else None
        if not isinstance(sid, str) or not sid:
            raise AcpError(502, f"{self.agent.name} started no session.")
        self.acp_session = sid
        await self._ask_first(new.get("modes"))
        self.status = "idle"
        await self._emit({"type": "ready", "name": self.agent.name})

    async def _ask_first(self, modes: Any) -> None:
        """Put the agent in its own mode that asks before each change, where it
        offers one. The gate can only answer what it is asked: Codex starts in a
        mode that reviews its own edits, Claude Agent in the one its settings
        name. An agent that refuses is left as it is; its changes are reviewed."""
        modes = modes if isinstance(modes, dict) else {}
        offered = {str(m.get("id")) for m in (modes.get("availableModes") or []) if isinstance(m, dict)}
        want = next((m for m in self.agent.asks if m in offered), None)
        if want is None or want == modes.get("currentModeId"):
            return
        try:
            await self.request("session/set_mode", {"sessionId": self.acp_session, "modeId": want})
        except AcpError as e:
            logger.info("%s kept its own mode: %s", self.agent.name, e.message)

    async def prompt(self, text: str) -> None:
        text = str(text or "").strip()
        if not text:
            raise AcpError(400, "Say what the agent should do.")
        if len(text) > PROMPT_MAX:
            raise AcpError(400, f"A message is at most {PROMPT_MAX:,} characters.")
        if self.status == "working":
            raise AcpError(409, f"{self.agent.name} is still working on the last message.")
        if self.status != "idle":
            raise AcpError(409, self.ended_sentence())
        self.status = "working"
        await self._emit({"type": "text", "role": "user", "text": text})
        self._prompt = asyncio.create_task(self._run_prompt(text))

    async def _run_prompt(self, text: str) -> None:
        reason = ""
        try:
            # What the project holds now is where this message starts from, the
            # person's own edits since the last one included; what another
            # outside agent at work here wrote is noted as that one's.
            await settle(self.account, self.root)
            async with self._review_lock:
                self._to_review = await self._checkpoint("before")
            got = await self.request("session/prompt", {
                "sessionId": self.acp_session, "prompt": [{"type": "text", "text": text}]},
                timeout=None)
            reason = str((got or {}).get("stopReason") or "end_turn") if isinstance(got, dict) else "end_turn"
        except AcpError as e:
            await self._emit({"type": "error", "text": e.message})
            reason = "error"
        finally:
            if self.alive:
                await self._review_last()
            if self.status == "working":
                self.status = "idle"
            if self._turn_lift and self.security is not None:
                self.security.approval_gate_bypassed = False
                self._turn_lift = False
            await self._emit({"type": "turn_end", "stop_reason": reason or "end_turn"})

    async def cancel(self) -> None:
        if self.status != "working":
            return
        await self.notify("session/cancel", {"sessionId": self.acp_session})
        self._close_asks()

    def describe(self) -> Dict[str, Any]:
        return {"id": self.id, "agent": self.agent.id, "name": self.agent.name,
                "status": self.status, "root": self.root, "seq": self.seq,
                "asks": [a.listed() for a in self.asks.values()],
                "by": self.by, "started": self.started,
                "version": str(self.agent_info.get("version") or ""),
                "why_ended": self.why_ended if self.status == "ended" else ""}


#: Kinds of step that change nothing (`ToolKind`).
_LOOKS_ONLY = frozenset({"read", "search", "think", "fetch", "switch_mode"})


def _outcome(options: List[Dict[str, Any]], answer: str) -> Dict[str, Any]:
    """The agent's own option for the person's answer. "Allow once" is all a
    yes ever picks, so the agent asks again next time and Pantheon's gate
    answers again; "allow always" would let the agent stop asking."""
    if answer in _YES:
        want = ("allow_once",)
    elif answer == "reject":
        want = ("reject_once", "reject_always")
    else:
        return {"outcome": {"outcome": "cancelled"}}
    for kind in want:
        for o in options:
            if o.get("kind") == kind and o.get("optionId") is not None:
                return {"outcome": {"outcome": "selected", "optionId": o["optionId"]}}
    return {"outcome": {"outcome": "cancelled"}}


# ── the person's sessions ─────────────────────────────────────────────────────

_SESSIONS: Dict[Tuple[str, str], Session] = {}


def _live(s: Optional[Session]) -> bool:
    return bool(s is not None and s.alive and s.loop is asyncio.get_running_loop())


async def _sweep(account: str) -> None:
    now = time.monotonic()
    for key, s in list(_SESSIONS.items()):
        if key[0] != account:
            continue
        if s.status == "ended" and now - (s.ended_at or now) > ENDED_KEEP_S:
            _SESSIONS.pop(key, None)
        elif not _live(s) and s.status != "ended":
            _SESSIONS.pop(key, None)
            await s.close()


def _at_work(account: str, path: str) -> List[Session]:
    """The person's outside agents in the middle of a message, in the project
    `path` is or is in."""
    p = posixpath.normpath(str(path or "/"))
    return [s for (a, _), s in list(_SESSIONS.items())
            if a == account and s._to_review and _live(s)
            and (p == s.root or p.startswith(s.root + "/"))]


def at_work_in(account: str, project: str) -> Optional[Session]:
    """The outside agent whose writes a mark of `project` would find, if any."""
    root = posixpath.normpath(str(project or "/"))
    return next((s for s in _at_work(account, root) if s.root == root), None)


async def settle(account: str, path: str) -> None:
    """Before anything records the project (`code_checkpoints.checkpoint` calls
    this): what an outside agent at work there has written so far is noted as
    its own, or that record would take it in unreviewed."""
    for s in _at_work(account, path):
        await s.review()


@contextlib.asynccontextmanager
async def person_write(account: str, project: str, *paths: str):
    """Around a change the person makes in `project`: with an outside agent at
    work there, its changes are noted before and the person's recorded after, so
    what the person did is never shown to them as the agent's. `paths` are the
    files they change (full paths): only those are recorded, and what the agent
    writes in the same moment stays its own. None named is the whole project."""
    await settle(account, project)
    try:
        yield
    finally:   # a change of several files that failed part way was still theirs
        for s in _at_work(account, project):
            inside = s.root.rstrip("/") + "/"
            async with s._review_lock:
                await s._checkpoint("person", [p[len(inside):] for p in paths if p.startswith(inside)]
                                    if paths else None)


def session(account: str, sid: Any) -> Session:
    """The person's own session by its id; another person's is not found."""
    s = _SESSIONS.get((account, str(sid or "")))
    if s is None or (s.loop is not None and s.loop is not asyncio.get_running_loop()):
        raise AcpError(404, "That outside agent is not one of yours, or it has gone.")
    return s


def sessions(account: str, root: Optional[str] = None) -> List[Dict[str, Any]]:
    return [s.describe() for (a, _), s in sorted(_SESSIONS.items(), key=lambda kv: kv[1].started)
            if a == account and (root is None or s.root == root.rstrip("/"))
            and (s.loop is None or s.loop is asyncio.get_running_loop())]


async def start(client, account: str, root: str, agent_id: Any, *, owner: Optional[str] = None,
                by_token: bool = False, by: str = "person") -> Session:
    await _sweep(account)
    a = agent(agent_id)
    live = [s for (acc, _), s in _SESSIONS.items() if acc == account and _live(s)
            and s.status != "ended"]
    if len(live) >= MAX_PER_ACCOUNT:
        raise AcpError(409, f"You already have {MAX_PER_ACCOUNT} outside agents running. Stop one first.")
    found = await _found(client, account, root)
    argv = command_for(a, found)
    if argv is None:
        raise AcpError(404, f"Your workstation has no {a.name}. To add it, run "
                            f"`{a.install}` in the terminal, then pick it again.")
    security = security_for(owner if owner is not None else account, root, a.name,
                            by_token=by_token)
    s = Session(client, account, root, a, argv, owner=owner, security=security, by=by)
    _SESSIONS[(account, s.id)] = s
    try:
        await s.open()
        await s.begin()
    except AcpError as e:
        tail = await s._stderr_tail() if s.pid else ""
        await s.close()
        _SESSIONS.pop((account, s.id), None)
        if tail and tail not in e.message and e.status != 401:
            raise AcpError(e.status, f"{e.message} {a.name} said: {tail}")
        raise
    except Exception:
        await s.close()
        _SESSIONS.pop((account, s.id), None)
        raise
    return s


async def poll(account: str, sid: Any, *, since: int = 0, wait_s: float = 0.0) -> Dict[str, Any]:
    s = session(account, sid)
    await s.wait_change(int(since), wait_s)
    return {"events": s.events_since(since), "next": s.seq, "session": s.describe()}


async def stop(account: str, sid: Any) -> None:
    s = session(account, sid)
    _SESSIONS.pop((account, s.id), None)
    await s.close()


async def stop_all(account: str) -> None:
    for key, s in list(_SESSIONS.items()):
        if key[0] == account:
            _SESSIONS.pop(key, None)
            await s.close()
