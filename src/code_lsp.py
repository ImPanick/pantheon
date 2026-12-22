# SPDX-License-Identifier: AGPL-3.0-or-later
"""Language servers for the Code window and the agent (`code-ide` P6, `B2325`).

One language server per project and language runs in the person's own
workstation, as them, as one of the workstation's pipe processes (`code-ide`
P1, `workstation/code_procs.py`). This module is its only client: Pantheon
starts it, keeps each document it knows in step, and asks it things. The
editor and the agent both go through here, so they talk to **the same server
process** and see **the same diagnostics**: an error the editor underlines is
the error the agent is told about after its edit, and the other way round.

Why one client here and not the browser speaking LSP itself: a server has one
view of each document. Two clients (the editor and the agent) each sending
their own `didOpen` and `didChange` would race over versions and leave the
server with whichever text arrived last. Here every change, from a keystroke
in the editor or a write by the agent, is one `didChange` on one document.

What the server may do is what an LSP server does: read the project and answer.
It never edits a file by itself: `workspace/applyEdit` is answered "not
applied", and a rename or a quick fix comes back as edits that the editor (or
the person) applies. Commands a server offers are not run.

Which servers: the ones found in the workstation (`SERVERS`, each with the
commands it is known by, the project's own `node_modules/.bin` first), so a
person who installs `gopls` or `rust-analyzer` gets Go or Rust as they are.
`clangd` and `pylsp` come with the workstation's image.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import posixpath
import shlex
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote, unquote, urlparse

logger = logging.getLogger(__name__)

#: A language server process's title in the workstation; the terminal panel
#: leaves processes with this title out of its tabs.
TITLE_PREFIX = "language server: "
#: The most servers one person keeps running; the least recently used goes.
MAX_PER_ACCOUNT = 4
#: A server unused this long is closed at the next call.
IDLE_S = 20 * 60
#: How long a request waits for its answer.
REQUEST_TIMEOUT_S = 15.0
#: How long `initialize` may take (some servers index the project first).
INIT_TIMEOUT_S = 60.0
#: The most of a document sent, in characters; a bigger file is not opened.
DOC_MAX = 2_000_000
#: The most diagnostics kept per file, and told to the agent per file.
DIAG_MAX = 500
AGENT_DIAG_MAX = 20
#: The most locations, completions or symbols one answer carries.
LIST_MAX = 400


class LspError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


# ── which servers ───────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Server:
    id: str
    name: str
    #: File endings this server reads, each with its LSP language id.
    languages: Dict[str, str]
    #: The commands it is known by, the first found winning.
    commands: Tuple[Tuple[str, ...], ...]
    #: `initializationOptions`, when the server needs some.
    options: Optional[Dict[str, Any]] = None


SERVERS: Tuple[Server, ...] = (
    Server("python", "Python", {".py": "python", ".pyi": "python"},
           (("pyright-langserver", "--stdio"), ("basedpyright-langserver", "--stdio"),
            ("pylsp",), ("jedi-language-server",))),
    Server("typescript", "TypeScript and JavaScript",
           {".ts": "typescript", ".tsx": "typescriptreact", ".mts": "typescript",
            ".cts": "typescript", ".js": "javascript", ".jsx": "javascriptreact",
            ".mjs": "javascript", ".cjs": "javascript"},
           (("typescript-language-server", "--stdio"), ("vtsls", "--stdio"))),
    Server("go", "Go", {".go": "go"}, (("gopls",),)),
    Server("rust", "Rust", {".rs": "rust"}, (("rust-analyzer",),)),
    Server("c", "C and C++", {".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp",
                              ".hpp": "cpp", ".hh": "cpp", ".hxx": "cpp", ".m": "objective-c"},
           (("clangd",),)),
    Server("bash", "Shell", {".sh": "shellscript", ".bash": "shellscript"},
           (("bash-language-server", "start"),)),
    Server("json", "JSON", {".json": "json", ".jsonc": "jsonc"},
           (("vscode-json-language-server", "--stdio"),),
           {"provideFormatter": True}),
    Server("css", "CSS", {".css": "css", ".scss": "scss", ".less": "less"},
           (("vscode-css-language-server", "--stdio"),), {"provideFormatter": True}),
    Server("html", "HTML", {".html": "html", ".htm": "html"},
           (("vscode-html-language-server", "--stdio"),), {"provideFormatter": True}),
    Server("yaml", "YAML", {".yaml": "yaml", ".yml": "yaml"},
           (("yaml-language-server", "--stdio"),)),
    Server("lua", "Lua", {".lua": "lua"}, (("lua-language-server",),)),
    Server("java", "Java", {".java": "java"}, (("jdtls",),)),
    Server("ruby", "Ruby", {".rb": "ruby"}, (("ruby-lsp",), ("solargraph", "stdio"))),
    Server("php", "PHP", {".php": "php"}, (("intelephense", "--stdio"), ("phpactor", "language-server"))),
    Server("zig", "Zig", {".zig": "zig"}, (("zls",),)),
    Server("csharp", "C#", {".cs": "csharp"}, (("csharp-ls",), ("OmniSharp", "-lsp"))),
    Server("kotlin", "Kotlin", {".kt": "kotlin", ".kts": "kotlin"}, (("kotlin-language-server",),)),
    Server("elixir", "Elixir", {".ex": "elixir", ".exs": "elixir"},
           (("elixir-ls",), ("language_server.sh",))),
    Server("haskell", "Haskell", {".hs": "haskell"}, (("haskell-language-server-wrapper", "--lsp"),)),
    Server("terraform", "Terraform", {".tf": "terraform", ".tfvars": "terraform"},
           (("terraform-ls", "serve"),)),
    Server("toml", "TOML", {".toml": "toml"}, (("taplo", "lsp", "stdio"),)),
    Server("dockerfile", "Dockerfile", {"Dockerfile": "dockerfile", ".dockerfile": "dockerfile"},
           (("docker-langserver", "--stdio"),)),
    Server("markdown", "Markdown", {".md": "markdown"}, (("marksman", "server"),)),
    Server("svelte", "Svelte", {".svelte": "svelte"}, (("svelteserver", "--stdio"),)),
    Server("vue", "Vue", {".vue": "vue"}, (("vue-language-server", "--stdio"),)),
    # `code-ide` P33: the languages the editor now names, where a server exists.
    Server("swift", "Swift", {".swift": "swift"}, (("sourcekit-lsp",),)),
    Server("dart", "Dart", {".dart": "dart"}, (("dart", "language-server", "--protocol=lsp"),)),
    Server("fsharp", "F#", {".fs": "fsharp", ".fsi": "fsharp", ".fsx": "fsharp"},
           (("fsautocomplete",), ("fsautocomplete", "--adaptive-lsp-server-enabled"))),
    Server("razor", "Razor", {".cshtml": "aspnetcorerazor", ".razor": "aspnetcorerazor"}, (("rzls",),)),
    # XAML has no server of its own outside Visual Studio; LemMinX reads it as
    # the XML it is (tags, attributes, matching, any schema it names).
    Server("xml", "XML and XAML", {".xml": "xml", ".xsd": "xml", ".xsl": "xml", ".xaml": "xml",
                                   ".axaml": "xml", ".csproj": "xml", ".fsproj": "xml", ".svg": "xml"},
           (("lemminx",),)),
)
_BY_ID = {s.id: s for s in SERVERS}


def server_for(path: str) -> Optional[Tuple[Server, str]]:
    """`(server, language id)` for a file, by its name, or None."""
    base = posixpath.basename(path)
    _, ext = posixpath.splitext(base)
    for s in SERVERS:
        if base in s.languages:
            return s, s.languages[base]
        if ext and ext.lower() in s.languages:
            return s, s.languages[ext.lower()]
    return None


_FIND = r"""
cd -- "$1" 2>/dev/null || exit 0
shift
PATH="$PWD/node_modules/.bin:$HOME/.local/bin:$PATH"
for c in "$@"; do
  p=$(command -v -- "$c" 2>/dev/null) && printf '%s\t%s\n' "$c" "$p"
done
"""


async def find_commands(client, account: str, root: str) -> Dict[str, str]:
    """Which servers' commands the workstation has: `{command: its path}`. A
    login shell, so what the person's profile puts on PATH counts."""
    names = sorted({c[0] for s in SERVERS for c in s.commands})
    script = _FIND
    command = "bash -lc " + shlex.quote(script) + " find " + " ".join(
        shlex.quote(a) for a in [root, *names])
    got = await client.exec(account, command, shell="bash", cwd=root, timeout_s=20)
    out: Dict[str, str] = {}
    for line in str(got.get("stdout") or "").splitlines():
        name, _, path = line.partition("\t")
        if name in names and path.startswith("/"):
            out[name] = path
    return out


_FOUND: Dict[Tuple[str, str], Tuple[float, Dict[str, str]]] = {}
_FOUND_TTL_S = 60.0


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


async def servers(client, account: str, root: str) -> List[Dict[str, Any]]:
    """Every server Pantheon knows, whether this workstation has it, and
    whether it is running for this project."""
    found = await _found(client, account, root, fresh=True)
    out = []
    for s in SERVERS:
        cmd = next((c for c in s.commands if c[0] in found), None)
        sess = _SESSIONS.get((account, root, s.id))
        out.append({"id": s.id, "name": s.name, "extensions": sorted(s.languages),
                    "found": cmd is not None, "command": " ".join(cmd) if cmd else "",
                    "known_as": [" ".join(c) for c in s.commands],
                    "running": _live(sess)})
    return out


# ── positions (LSP counts UTF-16 code units, as the editor does) ────────────

def _u16(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def offset_of(text: str, line: int, character: int) -> int:
    """The index in `text` of an LSP position (0-based line, UTF-16 column)."""
    lines = text.split("\n")
    line = max(0, min(line, len(lines) - 1))
    start = sum(len(x) + 1 for x in lines[:line])
    row = lines[line]
    n = 0
    for i, ch in enumerate(row):
        if n >= character:
            return start + i
        n += 2 if ord(ch) > 0xFFFF else 1
    return start + len(row)


def position_of(text: str, index: int) -> Dict[str, int]:
    before = text[:max(0, min(index, len(text)))]
    line = before.count("\n")
    col = before[before.rfind("\n") + 1:]
    return {"line": line, "character": _u16(col)}


def from_columns(text: str, line1: int, column1: int) -> Dict[str, int]:
    """A 1-based line and character column (as the agent writes them) as an
    LSP position."""
    lines = text.split("\n")
    line = max(0, min(int(line1) - 1, len(lines) - 1))
    row = lines[line] if lines else ""
    col = max(0, min(int(column1) - 1, len(row)))
    return {"line": line, "character": _u16(row[:col])}


def to_columns(text: str, pos: Dict[str, Any]) -> Tuple[int, int]:
    """An LSP position as a 1-based line and character column."""
    i = offset_of(text, int(pos.get("line") or 0), int(pos.get("character") or 0))
    before = text[:i]
    return before.count("\n") + 1, len(before) - (before.rfind("\n") + 1) + 1


def apply_edits(text: str, edits: Sequence[Dict[str, Any]]) -> str:
    """`TextEdit`s applied to `text`, last first so earlier offsets hold."""
    spans = []
    for e in edits:
        r = e.get("range") or {}
        a = offset_of(text, r.get("start", {}).get("line", 0), r.get("start", {}).get("character", 0))
        b = offset_of(text, r.get("end", {}).get("line", 0), r.get("end", {}).get("character", 0))
        spans.append((a, b, str(e.get("newText") or "")))
    spans.sort(key=lambda x: (x[0], x[1]), reverse=True)
    out = text
    last = None
    for a, b, new in spans:
        if last is not None and b > last:
            raise LspError(409, "The server's edits overlap; nothing was changed.")
        out = out[:a] + new + out[b:]
        last = a
    return out


def uri_of(path: str) -> str:
    return "file://" + quote(path)


def path_of(uri: str) -> Optional[str]:
    u = urlparse(str(uri or ""))
    if u.scheme != "file":
        return None
    return unquote(u.path) or None


# ── one server ──────────────────────────────────────────────────────────────

def _frame(msg: Dict[str, Any]) -> bytes:
    body = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body


def parse_frames(buf: bytearray) -> List[Dict[str, Any]]:
    """Whole messages taken off the front of `buf`; a partial one stays."""
    out: List[Dict[str, Any]] = []
    while True:
        head_end = buf.find(b"\r\n\r\n")
        if head_end < 0:
            return out
        length = None
        for line in bytes(buf[:head_end]).split(b"\r\n"):
            k, _, v = line.partition(b":")
            if k.strip().lower() == b"content-length":
                try:
                    length = int(v.strip())
                except ValueError:
                    length = None
        if length is None:
            del buf[:head_end + 4]      # a header block with no length: skip it
            continue
        if len(buf) < head_end + 4 + length:
            return out
        body = bytes(buf[head_end + 4:head_end + 4 + length])
        del buf[:head_end + 4 + length]
        try:
            msg = json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            continue
        if isinstance(msg, dict):
            out.append(msg)


#: The semantic token types and modifiers the client knows (LSP 3.17's own lists).
SEMANTIC_TYPES = ("namespace", "type", "class", "enum", "interface", "struct", "typeParameter",
                  "parameter", "variable", "property", "enumMember", "event", "function",
                  "method", "macro", "keyword", "modifier", "comment", "string", "number",
                  "regexp", "operator", "decorator")
SEMANTIC_MODIFIERS = ("declaration", "definition", "readonly", "static", "deprecated", "abstract",
                      "async", "modification", "documentation", "defaultLibrary")
#: The most semantic tokens one answer carries; past it the editor keeps its own colours.
TOKENS_MAX = 60_000
#: The symbols a reference count is shown over, and the most counted in one answer.
LENS_KINDS = {5, 6, 9, 10, 11, 12, 23}
LENS_MAX = 60
#: Reference questions in flight at once for one lens answer.
LENS_AT_ONCE = 6


CLIENT_CAPABILITIES: Dict[str, Any] = {
    "general": {"positionEncodings": ["utf-16"]},
    "workspace": {
        "applyEdit": False, "configuration": True, "workspaceFolders": True,
        "symbol": {"dynamicRegistration": False},
        "didChangeWatchedFiles": {"dynamicRegistration": False},
    },
    "textDocument": {
        "synchronization": {"didSave": True, "dynamicRegistration": False},
        "completion": {"completionItem": {"snippetSupport": False,
                                          "documentationFormat": ["markdown", "plaintext"],
                                          "insertReplaceSupport": False,
                                          "labelDetailsSupport": True}},
        "hover": {"contentFormat": ["markdown", "plaintext"]},
        "signatureHelp": {"signatureInformation": {"documentationFormat": ["markdown", "plaintext"],
                                                   "parameterInformation": {"labelOffsetSupport": True}}},
        "definition": {"linkSupport": True}, "declaration": {"linkSupport": True},
        "typeDefinition": {"linkSupport": True}, "implementation": {"linkSupport": True},
        "references": {}, "documentSymbol": {"hierarchicalDocumentSymbolSupport": True},
        "rename": {"prepareSupport": True}, "formatting": {}, "rangeFormatting": {},
        "codeAction": {"codeActionLiteralSupport": {"codeActionKind": {"valueSet": [
            "", "quickfix", "refactor", "refactor.extract", "refactor.inline", "refactor.rewrite",
            "source", "source.organizeImports", "source.fixAll"]}}, "isPreferredSupport": True},
        "publishDiagnostics": {"relatedInformation": True, "versionSupport": True},
        "inlayHint": {}, "callHierarchy": {}, "typeHierarchy": {},
        "semanticTokens": {"requests": {"full": True, "range": True},
                           "tokenTypes": list(SEMANTIC_TYPES), "tokenModifiers": list(SEMANTIC_MODIFIERS),
                           "formats": ["relative"], "overlappingTokenSupport": False,
                           "multilineTokenSupport": False},
    },
    "window": {"workDoneProgress": False},
}


class Session:
    """One running server for one project and language."""

    def __init__(self, client, account: str, root: str, server: Server, argv: Sequence[str]):
        self.client = client
        self.account = account
        self.root = root
        self.server = server
        self.argv = list(argv)
        self.pid: Optional[str] = None
        self.alive = False
        self.capabilities: Dict[str, Any] = {}
        self.docs: Dict[str, List[Any]] = {}          # uri -> [version, text]
        self.diags: Dict[str, List[Dict[str, Any]]] = {}
        self.diag_seq: Dict[str, int] = {}
        self.seq = 0                                   # every publish, for watchers
        self.last_used = time.monotonic()
        self._next = 0
        self._pending: Dict[int, asyncio.Future] = {}
        self._buf = bytearray()
        self._since = 0
        self._reader: Optional[asyncio.Task] = None
        self._changed = asyncio.Condition()
        self._write_lock = asyncio.Lock()
        self._doc_lock = asyncio.Lock()
        self.why_ended = ""
        #: The event loop the reader runs on. A server outlives a request but
        #: not its loop: one found from another loop (a test's, a reloaded
        #: worker's) is closed and started again.
        self.loop: Optional[asyncio.AbstractEventLoop] = None

    # -- process -------------------------------------------------------------

    async def start(self) -> None:
        command = ('PATH="$PWD/node_modules/.bin:$HOME/.local/bin:$PATH"; exec '
                   + " ".join(shlex.quote(a) for a in self.argv))
        got = await self.client.proc("proc_open", self.account, {
            "kind": "pipe", "command": command, "cwd": self.root,
            "title": f"{TITLE_PREFIX}{self.server.name} · {posixpath.basename(self.root)}"})
        self.pid = got["id"]
        self.alive = True
        self.loop = asyncio.get_running_loop()
        self._reader = asyncio.create_task(self._read_loop())
        root_uri = uri_of(self.root)
        try:
            init = await self.request("initialize", {
                "processId": None, "rootUri": root_uri, "rootPath": self.root,
                "workspaceFolders": [{"uri": root_uri, "name": posixpath.basename(self.root)}],
                "capabilities": CLIENT_CAPABILITIES,
                "initializationOptions": self.server.options or {},
                "clientInfo": {"name": "Pantheon"},
            }, timeout=INIT_TIMEOUT_S)
        except Exception:
            await self.close()
            raise
        self.capabilities = (init or {}).get("capabilities") or {}
        await self.notify("initialized", {})

    async def close(self) -> None:
        was = self.alive and self.loop is asyncio.get_running_loop()
        self.alive = False
        if was:
            try:
                await asyncio.wait_for(self.request("shutdown", None, timeout=3), 4)
                await self.notify("exit", None)
            except Exception:  # noqa: BLE001 — closing is best effort; the kill follows
                pass
        if self.pid:
            try:
                await self.client.proc("proc_close", self.account, {"id": self.pid})
            except Exception:  # noqa: BLE001
                pass
        if self._reader and not self._reader.done() and self.loop is asyncio.get_running_loop():
            self._reader.cancel()
        for fut in self._pending.values():
            if not fut.done() and fut.get_loop() is asyncio.get_running_loop():
                fut.set_exception(LspError(503, f"The {self.server.name} language server stopped."))
        self._pending.clear()

    async def _read_loop(self) -> None:
        try:
            while self.alive:
                got = await self.client.proc("proc_read", self.account, {
                    "id": self.pid, "since": self._since, "wait_ms": 20_000})
                data = base64.b64decode(got.get("data_b64") or "")
                if got.get("dropped"):
                    self._buf.clear()      # the ring passed us; resync on the next frame
                self._since = int(got.get("next") or self._since)
                if data:
                    self._buf.extend(data)
                    for msg in parse_frames(self._buf):
                        await self._handle(msg)
                if not got.get("running", True):
                    self.why_ended = await self._stderr_tail()
                    break
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — a lost workstation ends the session
            self.why_ended = str(e)[:300]
        self.alive = False
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(LspError(503, self.ended_sentence()))
        self._pending.clear()
        async with self._changed:
            self._changed.notify_all()

    async def _stderr_tail(self) -> str:
        try:
            got = await self.client.proc("proc_read", self.account, {
                "id": self.pid, "stream": "err", "since": 0, "max_bytes": 4000})
            text = base64.b64decode(got.get("data_b64") or "").decode("utf-8", "replace")
            return " ".join(text.split())[-300:]
        except Exception:  # noqa: BLE001
            return ""

    def ended_sentence(self) -> str:
        why = f" It said: {self.why_ended}" if self.why_ended else ""
        return f"The {self.server.name} language server stopped.{why}"

    async def _send(self, msg: Dict[str, Any]) -> None:
        if not self.alive:
            raise LspError(503, self.ended_sentence())
        data = _frame(msg)
        async with self._write_lock:
            await self.client.proc("proc_write", self.account, {
                "id": self.pid, "data_b64": base64.b64encode(data).decode()})

    async def request(self, method: str, params: Any, *, timeout: float = REQUEST_TIMEOUT_S) -> Any:
        self._next += 1
        rid = self._next
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        self.last_used = time.monotonic()
        try:
            await self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise LspError(504, f"The {self.server.name} language server did not answer "
                                f"{method} in {int(timeout)} seconds.")
        finally:
            self._pending.pop(rid, None)

    async def notify(self, method: str, params: Any) -> None:
        msg: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        await self._send(msg)

    async def _handle(self, msg: Dict[str, Any]) -> None:
        if "id" in msg and ("result" in msg or "error" in msg) and "method" not in msg:
            fut = self._pending.get(msg.get("id"))
            if fut and not fut.done():
                if "error" in msg and msg["error"] is not None:
                    err = msg["error"] or {}
                    fut.set_exception(LspError(502, f"The {self.server.name} language server "
                                                    f"said: {str(err.get('message') or err)[:300]}"))
                else:
                    fut.set_result(msg.get("result"))
            return
        method = msg.get("method")
        if "id" in msg:            # the server asks us something
            await self._answer(msg["id"], method, msg.get("params"))
            return
        if method == "textDocument/publishDiagnostics":
            p = msg.get("params") or {}
            uri = str(p.get("uri") or "")
            self.diags[uri] = list(p.get("diagnostics") or [])[:DIAG_MAX]
            self.seq += 1
            self.diag_seq[uri] = self.seq
            async with self._changed:
                self._changed.notify_all()

    async def _answer(self, rid: Any, method: Any, params: Any) -> None:
        result: Any = None
        if method == "workspace/configuration":
            items = (params or {}).get("items") or []
            result = [None for _ in items]
        elif method == "workspace/workspaceFolders":
            result = [{"uri": uri_of(self.root), "name": posixpath.basename(self.root)}]
        elif method == "workspace/applyEdit":
            # A server never edits a file by itself here.
            result = {"applied": False, "failureReason": "Pantheon applies edits itself."}
        try:
            await self._send({"jsonrpc": "2.0", "id": rid, "result": result})
        except LspError as e:
            # The server has gone; its reader notices and the next ask restarts it.
            logger.debug("language server %s: an answer was not sent: %s", self.server.id, e.message)

    # -- documents -----------------------------------------------------------

    async def sync(self, path: str, text: str, language_id: str) -> int:
        """The server's copy of `path` set to `text`; its new version."""
        if len(text) > DOC_MAX:
            raise LspError(413, f"{posixpath.basename(path)} is too big for the language server "
                                f"({len(text):,} characters; the most is {DOC_MAX:,}).")
        uri = uri_of(path)
        async with self._doc_lock:
            held = self.docs.get(uri)
            if held is None:
                self.docs[uri] = [1, text]
                await self.notify("textDocument/didOpen", {"textDocument": {
                    "uri": uri, "languageId": language_id, "version": 1, "text": text}})
                return 1
            if held[1] == text:
                return held[0]
            held[0] += 1
            held[1] = text
            await self.notify("textDocument/didChange", {
                "textDocument": {"uri": uri, "version": held[0]},
                "contentChanges": [{"text": text}]})
            return held[0]

    async def saved(self, path: str) -> None:
        uri = uri_of(path)
        if uri in self.docs:
            await self.notify("textDocument/didSave", {"textDocument": {"uri": uri}})

    async def forget(self, path: str) -> None:
        uri = uri_of(path)
        async with self._doc_lock:
            if self.docs.pop(uri, None) is not None:
                await self.notify("textDocument/didClose", {"textDocument": {"uri": uri}})

    async def wait_diagnostics(self, path: str, after_seq: int, wait_s: float,
                               settle_s: float = 0.4) -> Optional[List[Dict[str, Any]]]:
        """The diagnostics for `path` once the server has published any after
        `after_seq` (and a moment more for a second publish), or None when it
        published nothing in `wait_s`."""
        uri = uri_of(path)
        deadline = time.monotonic() + wait_s
        async with self._changed:
            while self.diag_seq.get(uri, 0) <= after_seq and self.alive:
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                try:
                    await asyncio.wait_for(self._changed.wait(), left)
                except asyncio.TimeoutError:
                    return None
        # Many servers publish twice (a quick syntax pass, then types).
        seen = self.diag_seq.get(uri, 0)
        end = min(deadline, time.monotonic() + settle_s)
        async with self._changed:
            while self.diag_seq.get(uri, 0) == seen and self.alive:
                left = end - time.monotonic()
                if left <= 0:
                    break
                try:
                    await asyncio.wait_for(self._changed.wait(), left)
                except asyncio.TimeoutError:
                    break
        return list(self.diags.get(uri) or [])

    def has(self, capability: str) -> bool:
        v = self.capabilities.get(capability)
        return bool(v) or v == {}


# ── the sessions ────────────────────────────────────────────────────────────

_SESSIONS: Dict[Tuple[str, str, str], Session] = {}
_STARTING: Dict[Tuple[int, str, str, str], asyncio.Lock] = {}


def _live(s: Optional[Session]) -> bool:
    return bool(s is not None and s.alive and s.loop is asyncio.get_running_loop())


async def _close_strays(client, account: str) -> None:
    """Language servers this process no longer holds — left by a Pantheon
    that restarted, or a session whose loop ended — closed, so they never
    count against the workstation's processes (`PROC_MAX_PER_ACCOUNT`)."""
    held = {s.pid for k, s in _SESSIONS.items() if k[0] == account and _live(s)}
    try:
        got = await client.proc("proc_list", account, {})
    except Exception:  # noqa: BLE001 — a list that fails leaves things as they are
        return
    for p in got.get("procs") or []:
        if str(p.get("title") or "").startswith(TITLE_PREFIX) and p.get("id") not in held:
            try:
                await client.proc("proc_close", account, {"id": p["id"]})
            except Exception:  # noqa: BLE001
                pass


async def _sweep(client, account: str) -> None:
    now = time.monotonic()
    mine = [(k, s) for k, s in _SESSIONS.items() if k[0] == account]
    for k, s in mine:
        if not _live(s) or now - s.last_used > IDLE_S:
            _SESSIONS.pop(k, None)
            await s.close()
    await _close_strays(client, account)
    mine = sorted(((k, s) for k, s in _SESSIONS.items() if k[0] == account),
                  key=lambda ks: ks[1].last_used)
    while len(mine) >= MAX_PER_ACCOUNT:
        k, s = mine.pop(0)
        _SESSIONS.pop(k, None)
        await s.close()


async def session_for(client, account: str, root: str, path: str, *,
                      start: bool = True) -> Optional[Tuple[Session, str]]:
    """The running server for `path`'s language in `root` (started when it is
    not), with the file's language id; None where no server reads this kind
    of file or the workstation has none."""
    hit = server_for(path)
    if hit is None:
        return None
    server, language_id = hit
    key = (account, root, server.id)
    s = _SESSIONS.get(key)
    if _live(s):
        s.last_used = time.monotonic()
        return s, language_id
    if not start:
        return None
    if len(_STARTING) > 256:
        _STARTING.clear()
    lock = _STARTING.setdefault((id(asyncio.get_running_loop()), *key), asyncio.Lock())
    async with lock:
        s = _SESSIONS.get(key)
        if _live(s):
            return s, language_id
        if s is not None:
            _SESSIONS.pop(key, None)
            await s.close()
        found = await _found(client, account, root)
        cmd = next((c for c in server.commands if c[0] in found), None)
        if cmd is None:
            return None
        await _sweep(client, account)
        s = Session(client, account, root, server, cmd)
        await s.start()
        _SESSIONS[key] = s
        return s, language_id


async def restart(client, account: str, root: str, server_id: str) -> bool:
    s = _SESSIONS.pop((account, root, server_id), None)
    if s is not None:
        await s.close()
    _FOUND.pop((account, root), None)
    return s is not None


async def restart_all(client, account: str, root: str) -> List[str]:
    """Every server running in the project stopped, to start again as files
    open (`code-ide` P26, `B2442`): the palette's "Restart the language
    servers", which names none."""
    stopped = []
    for k in [k for k in _SESSIONS if k[0] == account and k[1] == root]:
        s = _SESSIONS.pop(k)
        await s.close()
        stopped.append(k[2])
    _FOUND.pop((account, root), None)
    return stopped


async def stop_all(account: str) -> None:
    for k in [k for k in _SESSIONS if k[0] == account]:
        s = _SESSIONS.pop(k)
        await s.close()


# ── answers, in plain shapes ────────────────────────────────────────────────

SEVERITY = {1: "error", 2: "warning", 3: "info", 4: "hint"}


def _rel_or_abs(root: str, path: Optional[str]) -> Tuple[str, bool]:
    if not path:
        return "", False
    if path == root or path.startswith(root.rstrip("/") + "/"):
        return posixpath.relpath(path, root), True
    return path, False


def diagnostics_out(items: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for d in items:
        r = d.get("range") or {}
        out.append({"range": r, "severity": SEVERITY.get(int(d.get("severity") or 1), "error"),
                    "message": str(d.get("message") or "")[:2000],
                    "source": str(d.get("source") or "")[:80],
                    "code": str(d.get("code") if d.get("code") is not None else "")[:80]})
    return out


def locations_out(root: str, result: Any) -> List[Dict[str, Any]]:
    """Location, Location[], LocationLink[] (or null) as `{path, inside, range}`."""
    from src.agent_tools.workstation_tools import _sensitive
    if result is None:
        return []
    items = result if isinstance(result, list) else [result]
    out = []
    for it in items[:LIST_MAX]:
        if not isinstance(it, dict):
            continue
        uri = it.get("uri") or it.get("targetUri")
        rng = it.get("range") or it.get("targetSelectionRange") or it.get("targetRange") or {}
        full = path_of(uri)
        if not full or _sensitive(full):
            continue
        path, inside = _rel_or_abs(root, full)
        out.append({"path": path, "inside": inside, "range": rng})
    return out


def markup_text(contents: Any) -> str:
    """Hover contents (MarkupContent, MarkedString, or a list) as Markdown."""
    if contents is None:
        return ""
    if isinstance(contents, str):
        return contents
    if isinstance(contents, list):
        return "\n\n".join(t for t in (markup_text(c) for c in contents) if t)
    if isinstance(contents, dict):
        if "kind" in contents:
            return str(contents.get("value") or "")
        if "language" in contents:
            return f"```{contents.get('language')}\n{contents.get('value') or ''}\n```"
        return str(contents.get("value") or "")
    return ""


COMPLETION_KIND = {1: "text", 2: "method", 3: "function", 4: "constructor", 5: "field",
                   6: "variable", 7: "class", 8: "interface", 9: "module", 10: "property",
                   11: "unit", 12: "value", 13: "enum", 14: "keyword", 15: "snippet",
                   16: "color", 17: "file", 18: "reference", 19: "folder", 20: "enum",
                   21: "constant", 22: "struct", 23: "event", 24: "operator", 25: "type"}
SYMBOL_KIND = {1: "file", 2: "module", 3: "namespace", 4: "package", 5: "class", 6: "method",
               7: "property", 8: "field", 9: "constructor", 10: "enum", 11: "interface",
               12: "function", 13: "variable", 14: "constant", 15: "string", 16: "number",
               17: "boolean", 18: "array", 19: "object", 20: "key", 21: "null", 22: "enum member",
               23: "struct", 24: "event", 25: "operator", 26: "type parameter"}


def completions_out(result: Any) -> Dict[str, Any]:
    items = result.get("items") if isinstance(result, dict) else result
    incomplete = bool(result.get("isIncomplete")) if isinstance(result, dict) else False
    out = []
    for it in (items or [])[:LIST_MAX]:
        if not isinstance(it, dict):
            continue
        edit = it.get("textEdit")
        if isinstance(edit, dict) and "insert" in edit:     # InsertReplaceEdit
            edit = {"range": edit.get("replace") or edit.get("insert"), "newText": edit.get("newText")}
        doc = it.get("documentation")
        details = it.get("labelDetails") or {}
        out.append({
            "label": str(it.get("label") or ""),
            "kind": COMPLETION_KIND.get(int(it.get("kind") or 1), "text"),
            "detail": str(it.get("detail") or details.get("description") or "")[:300],
            "documentation": markup_text(doc)[:4000] if doc else "",
            "insert": str(it.get("insertText") or it.get("label") or "")
            if int(it.get("insertTextFormat") or 1) == 1 else str(it.get("label") or ""),
            "edit": edit if isinstance(edit, dict) else None,
            "sort": str(it.get("sortText") or ""),
            "filter": str(it.get("filterText") or ""),
            "preselect": bool(it.get("preselect")),
        })
    return {"items": out, "incomplete": incomplete}


def symbols_out(root: str, result: Any) -> List[Dict[str, Any]]:
    """DocumentSymbol[] (flattened, with depth, each with its whole `span`)
    or SymbolInformation[]."""
    out: List[Dict[str, Any]] = []

    def walk(items, depth, container):
        for s in items or []:
            if len(out) >= LIST_MAX or not isinstance(s, dict):
                return
            row = {"name": str(s.get("name") or ""), "kind": SYMBOL_KIND.get(int(s.get("kind") or 13), "symbol"),
                   "depth": depth, "container": container or str(s.get("containerName") or "")}
            if "location" in s:
                loc = locations_out(root, s["location"])
                if not loc:
                    continue
                row.update(loc[0])
            else:
                row["range"] = s.get("selectionRange") or s.get("range") or {}
                if isinstance(s.get("range"), dict):
                    row["span"] = s["range"]       # the whole body: the outline follows the cursor by it
            out.append(row)
            if s.get("children"):
                walk(s["children"], depth + 1, row["name"])

    walk(result if isinstance(result, list) else [], 0, "")
    return out


def edits_out(root: str, edit: Any) -> Dict[str, Any]:
    """A WorkspaceEdit as `{path: [TextEdit]}` inside the project, with what it
    also asked that is not applied here (files outside, file operations)."""
    from src.agent_tools.workstation_tools import _sensitive
    files: Dict[str, List[Dict[str, Any]]] = {}
    skipped: List[str] = []
    if not isinstance(edit, dict):
        return {"files": files, "skipped": skipped}

    def add(uri, edits):
        full = path_of(uri)
        rel, inside = _rel_or_abs(root, full)
        if not full or not inside or _sensitive(full):
            skipped.append(rel or str(uri))
            return
        files.setdefault(rel, []).extend(e for e in edits or [] if isinstance(e, dict))

    for uri, edits in (edit.get("changes") or {}).items():
        add(uri, edits)
    for dc in edit.get("documentChanges") or []:
        if isinstance(dc, dict) and "textDocument" in dc:
            add((dc.get("textDocument") or {}).get("uri"), dc.get("edits"))
        elif isinstance(dc, dict):
            skipped.append(f"{dc.get('kind', 'file operation')} {dc.get('uri') or dc.get('newUri') or ''}".strip())
    return {"files": files, "skipped": skipped}


# ── what the editor and the agent ask ───────────────────────────────────────

ACTIONS = ("hover", "completion", "signature", "definition", "declaration", "type_definition",
           "implementation", "references", "prepare_rename", "rename", "format", "symbols",
           "workspace_symbols", "code_actions", "incoming_calls", "outgoing_calls", "inlay_hints",
           "diagnostics", "lens", "semantic_tokens", "supertypes", "subtypes")

_METHOD = {
    "hover": "textDocument/hover", "completion": "textDocument/completion",
    "signature": "textDocument/signatureHelp", "definition": "textDocument/definition",
    "declaration": "textDocument/declaration", "type_definition": "textDocument/typeDefinition",
    "implementation": "textDocument/implementation", "references": "textDocument/references",
    "prepare_rename": "textDocument/prepareRename", "rename": "textDocument/rename",
}
_NEEDS = {
    "hover": "hoverProvider", "completion": "completionProvider",
    "signature": "signatureHelpProvider", "definition": "definitionProvider",
    "declaration": "declarationProvider", "type_definition": "typeDefinitionProvider",
    "implementation": "implementationProvider", "references": "referencesProvider",
    "prepare_rename": "renameProvider", "rename": "renameProvider",
    "format": "documentFormattingProvider", "symbols": "documentSymbolProvider",
    "workspace_symbols": "workspaceSymbolProvider", "code_actions": "codeActionProvider",
    "incoming_calls": "callHierarchyProvider", "outgoing_calls": "callHierarchyProvider",
    "inlay_hints": "inlayHintProvider", "lens": "referencesProvider",
    "semantic_tokens": "semanticTokensProvider",
    "supertypes": "typeHierarchyProvider", "subtypes": "typeHierarchyProvider",
}


async def _text_of(client, account: str, full: str) -> str:
    got = await client.read(account, full, max_bytes=DOC_MAX * 4)
    if got.get("truncated"):
        raise LspError(413, f"{posixpath.basename(full)} is too big for the language server.")
    return got["data"].decode("utf-8", "replace")


async def ask(client, account: str, root: str, rel: str, action: str, *,
              text: Optional[str] = None, position: Optional[Dict[str, int]] = None,
              new_name: str = "", query: str = "", range_: Optional[Dict[str, Any]] = None,
              wait_s: float = 2.0) -> Dict[str, Any]:
    """One question about `rel` (a file in `root`), its text `text` (the
    editor's, unsaved) or as it is on disk. The answer in plain shapes."""
    if action not in ACTIONS:
        raise LspError(400, f"“action” is one of {', '.join(ACTIONS)}.")
    full = posixpath.join(root, rel)
    got = await session_for(client, account, root, full)
    if got is None:
        hit = server_for(full)
        if hit is None:
            raise LspError(404, f"No language server reads {posixpath.basename(rel) or 'that'} files.")
        raise LspError(404, f"No {hit[0].name} language server is installed in your workstation "
                            f"(Pantheon looks for {', '.join(c[0] for c in hit[0].commands)}).")
    s, language_id = got
    if text is None:
        text = await _text_of(client, account, full)
    before = s.diag_seq.get(uri_of(full), 0)
    version = await s.sync(full, text, language_id)
    uri = uri_of(full)
    doc = {"textDocument": {"uri": uri}}
    base = {"server": s.server.name, "version": version}

    if action == "diagnostics":
        items = await s.wait_diagnostics(full, before, wait_s)
        if items is None:
            items = s.diags.get(uri) or []
        return {**base, "diagnostics": diagnostics_out(items)}
    need = _NEEDS.get(action)
    if need and not s.has(need):
        raise LspError(501, f"The {s.server.name} language server does not offer that "
                            f"({action.replace('_', ' ')}).")
    pos = position or {"line": 0, "character": 0}
    if action in _METHOD:
        params: Dict[str, Any] = {**doc, "position": pos}
        if action == "references":
            params["context"] = {"includeDeclaration": True}
        if action == "rename":
            if not new_name or len(new_name) > 200 or "\n" in new_name:
                raise LspError(400, "A new name is one line of text.")
            params["newName"] = new_name
        result = await s.request(_METHOD[action], params)
        if action == "hover":
            return {**base, "markdown": markup_text((result or {}).get("contents"))[:20_000],
                    "range": (result or {}).get("range")}
        if action == "completion":
            return {**base, **completions_out(result)}
        if action == "signature":
            return {**base, "signatures": _signatures_out(result)}
        if action == "prepare_rename":
            return {**base, "ok": result is not None, "range": (result or {}).get("range", result)
                    if isinstance(result, dict) else None}
        if action == "rename":
            return {**base, **edits_out(root, result)}
        return {**base, "locations": locations_out(root, result)}
    if action == "format":
        result = await s.request("textDocument/formatting", {**doc, "options": {
            "tabSize": 4, "insertSpaces": True, "trimTrailingWhitespace": True,
            "insertFinalNewline": True}})
        return {**base, "edits": list(result or [])}
    if action == "symbols":
        result = await s.request("textDocument/documentSymbol", doc)
        return {**base, "symbols": symbols_out(root, result)}
    if action == "workspace_symbols":
        result = await s.request("workspace/symbol", {"query": str(query or "")[:200]})
        return {**base, "symbols": symbols_out(root, result)}
    if action == "code_actions":
        rng = range_ or {"start": pos, "end": pos}
        diags = [d for d in (s.diags.get(uri) or []) if _overlaps(d.get("range") or {}, rng)]
        result = await s.request("textDocument/codeAction", {**doc, "range": rng,
                                                             "context": {"diagnostics": diags}})
        actions = []
        for a in result or []:
            if not isinstance(a, dict) or "edit" not in a:
                continue        # a bare command is the server's own to run; not run here
            actions.append({"title": str(a.get("title") or "")[:200], "kind": str(a.get("kind") or ""),
                            "preferred": bool(a.get("isPreferred")), **edits_out(root, a.get("edit"))})
        return {**base, "actions": actions}
    if action in ("incoming_calls", "outgoing_calls"):
        items = await s.request("textDocument/prepareCallHierarchy", {**doc, "position": pos})
        calls: List[Dict[str, Any]] = []
        for item in (items or [])[:1]:
            method = "callHierarchy/incomingCalls" if action == "incoming_calls" else "callHierarchy/outgoingCalls"
            for c in (await s.request(method, {"item": item})) or []:
                other = c.get("from") or c.get("to") or {}
                loc = locations_out(root, {"uri": other.get("uri"), "range": other.get("selectionRange")})
                if loc:
                    calls.append({"name": str(other.get("name") or ""),
                                  "kind": SYMBOL_KIND.get(int(other.get("kind") or 12), "symbol"), **loc[0]})
        return {**base, "calls": calls[:LIST_MAX]}
    if action == "inlay_hints":
        rng = range_ or {"start": {"line": 0, "character": 0}, "end": position_of(text, len(text))}
        result = await s.request("textDocument/inlayHint", {**doc, "range": rng})
        hints = []
        for h in (result or [])[:2000]:
            label = h.get("label")
            if isinstance(label, list):
                label = "".join(str(p.get("value") or "") for p in label if isinstance(p, dict))
            hints.append({"position": h.get("position"), "label": str(label or "")[:120],
                          "kind": int(h.get("kind") or 0), "pad_left": bool(h.get("paddingLeft")),
                          "pad_right": bool(h.get("paddingRight"))})
        return {**base, "hints": hints}
    if action in ("supertypes", "subtypes"):
        items = await s.request("textDocument/prepareTypeHierarchy", {**doc, "position": pos})
        types: List[Dict[str, Any]] = []
        for item in (items or [])[:1]:
            for t in (await s.request(f"typeHierarchy/{action}", {"item": item})) or []:
                if not isinstance(t, dict):
                    continue
                loc = locations_out(root, {"uri": t.get("uri"), "range": t.get("selectionRange")})
                if loc:
                    types.append({"name": str(t.get("name") or ""), "detail": str(t.get("detail") or "")[:200],
                                  "kind": SYMBOL_KIND.get(int(t.get("kind") or 5), "symbol"), **loc[0]})
        return {**base, "types": types[:LIST_MAX]}
    if action == "lens":
        if not s.has("documentSymbolProvider"):
            raise LspError(501, f"The {s.server.name} language server does not offer that (lens).")
        return {**base, "lenses": await _lenses(s, doc, await s.request("textDocument/documentSymbol", doc))}
    if action == "semantic_tokens":
        return {**base, **await _semantic(s, doc, range_)}
    raise LspError(400, f"“{action}” is not answered here.")


def lens_symbols(result: Any) -> List[Dict[str, Any]]:
    """The symbols a reference count goes over: classes, methods, functions,
    interfaces, structs, enums and constructors, in document order, at most
    `LENS_MAX`. Each is `{name, kind, position}` with the name's own start."""
    out: List[Dict[str, Any]] = []

    def walk(items):
        for s in items or []:
            if len(out) >= LENS_MAX or not isinstance(s, dict):
                return
            kind = int(s.get("kind") or 0)
            where = s.get("selectionRange") or s.get("range") or (s.get("location") or {}).get("range")
            if kind in LENS_KINDS and isinstance(where, dict) and isinstance(where.get("start"), dict):
                out.append({"name": str(s.get("name") or ""), "kind": SYMBOL_KIND.get(kind, "symbol"),
                            "position": where["start"]})
            walk(s.get("children"))

    walk(result if isinstance(result, list) else [])
    out.sort(key=lambda r: (int(r["position"].get("line") or 0), int(r["position"].get("character") or 0)))
    return out


async def _lenses(s: "Session", doc: Dict[str, Any], symbols: Any) -> List[Dict[str, Any]]:
    """How many places use each lens symbol, asked a few at a time. A count the
    server could not give is None, and the editor shows nothing over it."""
    rows = lens_symbols(symbols)
    gate = asyncio.Semaphore(LENS_AT_ONCE)

    async def count(row):
        async with gate:
            try:
                found = await s.request("textDocument/references", {
                    **doc, "position": row["position"], "context": {"includeDeclaration": False}},
                    timeout=REQUEST_TIMEOUT_S / 2)
            except LspError:
                row["references"] = None
                return
            row["references"] = len(found) if isinstance(found, list) else 0

    await asyncio.gather(*(count(r) for r in rows))
    return rows


def decode_tokens(data: Sequence[int], types: Sequence[str], modifiers: Sequence[str],
                  most: int = TOKENS_MAX) -> List[List[Any]]:
    """LSP's relative token stream (five numbers a token) as absolute rows
    `[line, character, length, type, [modifier, …]]`, the names from the
    server's legend; a type the legend does not name is dropped."""
    out: List[List[Any]] = []
    line = char = 0
    for i in range(0, len(data) - len(data) % 5, 5):
        dl, dc, length, t, bits = (int(x) for x in data[i:i + 5])
        if dl:
            line += dl
            char = dc
        else:
            char += dc
        if not 0 <= t < len(types):
            continue
        mods = [m for b, m in enumerate(modifiers) if bits >> b & 1]
        out.append([line, char, length, str(types[t]), mods])
        if len(out) >= most:
            break
    return out


async def _semantic(s: "Session", doc: Dict[str, Any], range_: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    provider = s.capabilities.get("semanticTokensProvider") or {}
    if not isinstance(provider, dict):
        provider = {}
    legend = provider.get("legend") or {}
    types = [str(t) for t in legend.get("tokenTypes") or []]
    mods = [str(m) for m in legend.get("tokenModifiers") or []]
    if range_ and provider.get("range"):
        result = await s.request("textDocument/semanticTokens/range", {**doc, "range": range_})
    else:
        result = await s.request("textDocument/semanticTokens/full", doc)
    data = (result or {}).get("data") if isinstance(result, dict) else None
    tokens = decode_tokens(data or [], types, mods)
    return {"tokens": tokens, "complete": len(tokens) < TOKENS_MAX}


def _overlaps(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    def key(p):
        return (int((p or {}).get("line") or 0), int((p or {}).get("character") or 0))
    return not (key(a.get("end")) < key(b.get("start")) or key(b.get("end")) < key(a.get("start")))


def _signatures_out(result: Any) -> Dict[str, Any]:
    if not isinstance(result, dict):
        return {"items": [], "active": 0, "parameter": 0}
    items = []
    for sig in result.get("signatures") or []:
        params = []
        label = str(sig.get("label") or "")
        for p in sig.get("parameters") or []:
            lab = p.get("label")
            if isinstance(lab, list) and len(lab) == 2:
                lab = label[int(lab[0]):int(lab[1])]
            params.append(str(lab or ""))
        items.append({"label": label, "documentation": markup_text(sig.get("documentation"))[:4000],
                      "parameters": params,
                      "active_parameter": sig.get("activeParameter")})
    return {"items": items, "active": int(result.get("activeSignature") or 0),
            "parameter": int(result.get("activeParameter") or 0)}


async def sync_editor(client, account: str, root: str, rel: str, text: str, *,
                      wait_s: float = 1.5) -> Dict[str, Any]:
    """The editor's text for `rel` sent to its server (started if need be),
    and the diagnostics the server publishes for it within `wait_s`."""
    full = posixpath.join(root, rel)
    got = await session_for(client, account, root, full)
    if got is None:
        return {"server": None, "diagnostics": []}
    s, language_id = got
    uri = uri_of(full)
    before = s.diag_seq.get(uri, 0)
    version = await s.sync(full, text, language_id)
    items = await s.wait_diagnostics(full, before, wait_s)
    if items is None:
        items = s.diags.get(uri) or []
    return {"server": s.server.name, "version": version, "diagnostics": diagnostics_out(items),
            "seq": s.diag_seq.get(uri, 0)}


async def closed_in_editor(client, account: str, root: str, rel: str, *, disk_text: Optional[str]) -> None:
    """The editor closed `rel`: the server's copy goes back to the file on
    disk (the agent may still ask about it), or is forgotten."""
    full = posixpath.join(root, rel)
    got = await session_for(client, account, root, full, start=False)
    if got is None:
        return
    s, language_id = got
    if disk_text is None:
        await s.forget(full)
    else:
        await s.sync(full, disk_text, language_id)


async def saved_in_editor(client, account: str, root: str, rel: str) -> None:
    full = posixpath.join(root, rel)
    got = await session_for(client, account, root, full, start=False)
    if got is not None:
        await got[0].saved(full)


async def problems(account: str, root: str, *, since: int = 0, wait_s: float = 0.0) -> Dict[str, Any]:
    """Every running server's diagnostics in `root`, by file — the Problems
    panel. With `wait_s`, waits for a publish newer than `since`."""
    mine = [s for k, s in _SESSIONS.items() if k[0] == account and k[1] == root and _live(s)]

    def seq() -> int:
        return sum(s.seq for s in mine)

    if wait_s > 0 and seq() <= since and mine:
        deadline = time.monotonic() + wait_s
        while seq() <= since and time.monotonic() < deadline:
            waits = [asyncio.create_task(_wait_change(s, deadline)) for s in mine]
            done, pending = await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
    files: Dict[str, List[Dict[str, Any]]] = {}
    for s in mine:
        for uri, items in s.diags.items():
            full = path_of(uri)
            rel, inside = _rel_or_abs(root, full)
            if inside and items:
                files.setdefault(rel, []).extend(diagnostics_out(items))
    return {"seq": seq(), "files": files,
            "servers": [{"id": s.server.id, "name": s.server.name} for s in mine]}


async def _wait_change(s: Session, deadline: float) -> None:
    seen = s.seq
    async with s._changed:
        while s.seq == seen and s.alive:
            left = deadline - time.monotonic()
            if left <= 0:
                return
            try:
                await asyncio.wait_for(s._changed.wait(), left)
            except asyncio.TimeoutError:
                return


# ── for the agent ───────────────────────────────────────────────────────────

def _line(text: str, d: Dict[str, Any]) -> str:
    line, col = to_columns(text, (d.get("range") or {}).get("start") or {})
    src = f" ({d['source']}{' ' + d['code'] if d.get('code') else ''})" if d.get("source") else ""
    msg = " ".join(str(d.get("message") or "").split())[:300]
    return f"  {line}:{col} {d['severity']}: {msg}{src}"


async def after_write(client, account: str, root: str, paths: Sequence[str], *,
                      budget_s: float = 8.0) -> str:
    """What the project's language servers say about files the agent just
    wrote: errors and warnings, a few lines each, or that there are none.
    Empty when no server reads these files. Never raises."""
    from src.agent_tools.workstation_tools import _sensitive
    deadline = time.monotonic() + budget_s
    parts: List[str] = []
    for full in list(dict.fromkeys(paths))[:8]:
        left = deadline - time.monotonic()
        if left <= 0.2:
            break
        if not (full == root or full.startswith(root.rstrip("/") + "/")) or _sensitive(full):
            continue
        if server_for(full) is None:
            continue
        rel = posixpath.relpath(full, root)
        try:
            got = await asyncio.wait_for(session_for(client, account, root, full), left)
            if got is None:
                continue
            s, language_id = got
            text = await _text_of(client, account, full)
            uri = uri_of(full)
            before = s.diag_seq.get(uri, 0)
            await s.sync(full, text, language_id)
            items = await s.wait_diagnostics(full, before, max(0.2, deadline - time.monotonic()))
        except Exception as e:  # noqa: BLE001 — a server that fails is said, the write stands
            logger.info("lsp after write: %s", e)
            continue
        if items is None:
            parts.append(f"The {s.server.name} language server had not finished checking {rel}.")
            continue
        serious = [d for d in diagnostics_out(items) if d["severity"] in ("error", "warning")]
        if not serious:
            parts.append(f"The {s.server.name} language server reports no errors in {rel}.")
            continue
        errors = sum(1 for d in serious if d["severity"] == "error")
        head = (f"The {s.server.name} language server reports {errors} error(s) and "
                f"{len(serious) - errors} warning(s) in {rel}:")
        lines = [_line(text, d) for d in sorted(serious, key=lambda d: d["severity"] != "error")]
        more = len(lines) - AGENT_DIAG_MAX
        lines = lines[:AGENT_DIAG_MAX] + ([f"  …and {more} more."] if more > 0 else [])
        parts.append("\n".join([head, *lines]))
    return "\n".join(parts)
