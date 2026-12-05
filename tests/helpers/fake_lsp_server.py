#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small, real language server for the tests (`code-ide` P6, `B2325`).

It speaks LSP over stdin and stdout with Content-Length frames, as every
server does, so Pantheon's client (`src/code_lsp.py`) is driven exactly as it
drives pyright or gopls — but it needs nothing installed, so the tests run on
any machine. It reads Python, and knows just enough to be checked against:

  * diagnostics: a syntax error, and a "type" error where a name annotated
    `int`/`str`/`float`/`bool` is given a literal of another type, or a
    function annotated `-> int` (and so on) returns one. Each diagnostic's
    `code` is this process's id, so a test can tell one server from two;
  * hover: the name under the cursor and its annotation;
  * definition: the `def`, `class` or annotated assignment of that name;
  * references: every whole-word use of the name, in every open document;
  * rename: those uses, as a WorkspaceEdit;
  * documentSymbol, workspace/symbol, completion (names in the document),
    formatting (trailing spaces removed).

Never imported: tests copy it into a workstation's PATH under a server's
name and run it there.
"""
import ast
import json
import os
import re
import sys

DOCS = {}          # uri -> text
PID = str(os.getpid())
_TYPES = {"int": int, "str": str, "float": float, "bool": bool}


def send(msg):
    body = json.dumps(msg).encode("utf-8")
    sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
    sys.stdout.buffer.flush()


def read():
    length = None
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        line = line.strip()
        if not line:
            break
        k, _, v = line.partition(b":")
        if k.lower() == b"content-length":
            length = int(v)
    return json.loads(sys.stdin.buffer.read(length))


def rng(l1, c1, l2, c2):
    return {"start": {"line": l1, "character": c1}, "end": {"line": l2, "character": c2}}


def diagnose(text):
    out = []
    try:
        tree = ast.parse(text)
    except SyntaxError as e:
        line = max(0, (e.lineno or 1) - 1)
        col = max(0, (e.offset or 1) - 1)
        return [{"range": rng(line, col, line, col + 1), "severity": 1, "source": "fake-lsp",
                 "code": PID, "message": f"Syntax error: {e.msg}"}]

    def bad(node, want):
        if not isinstance(node, ast.Constant) or want not in _TYPES:
            return None
        got = type(node.value)
        if got is _TYPES[want] or (want == "float" and got is int):
            return None
        return got.__name__

    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) and isinstance(node.annotation, ast.Name) and node.value:
            got = bad(node.value, node.annotation.id)
            if got:
                v = node.value
                out.append({"range": rng(v.lineno - 1, v.col_offset, v.end_lineno - 1, v.end_col_offset),
                            "severity": 1, "source": "fake-lsp", "code": PID,
                            "message": f'Type "{got}" is not assignable to declared type '
                                       f'"{node.annotation.id}"'})
        if isinstance(node, ast.FunctionDef) and isinstance(node.returns, ast.Name):
            for r in ast.walk(node):
                if isinstance(r, ast.Return) and r.value is not None:
                    got = bad(r.value, node.returns.id)
                    if got:
                        v = r.value
                        out.append({"range": rng(v.lineno - 1, v.col_offset, v.end_lineno - 1,
                                                 v.end_col_offset),
                                    "severity": 1, "source": "fake-lsp", "code": PID,
                                    "message": f'Type "{got}" is not assignable to return type '
                                               f'"{node.returns.id}"'})
        if isinstance(node, ast.Name) and node.id == "TODO":
            out.append({"range": rng(node.lineno - 1, node.col_offset, node.lineno - 1,
                                     node.end_col_offset),
                        "severity": 2, "source": "fake-lsp", "code": PID,
                        "message": "TODO left in the code"})
    return out


def publish(uri):
    send({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics",
          "params": {"uri": uri, "diagnostics": diagnose(DOCS.get(uri, ""))}})


def word_at(text, pos):
    lines = text.split("\n")
    if pos["line"] >= len(lines):
        return None, None
    row = lines[pos["line"]]
    for m in re.finditer(r"[A-Za-z_]\w*", row):
        if m.start() <= pos["character"] <= m.end():
            return m.group(0), (pos["line"], m.start(), m.end())
    return None, None


def uses(name):
    out = []
    for uri, text in DOCS.items():
        for n, row in enumerate(text.split("\n")):
            for m in re.finditer(r"\b%s\b" % re.escape(name), row):
                out.append({"uri": uri, "range": rng(n, m.start(), n, m.end())})
    return out


def defs(name):
    pat = re.compile(r"^\s*(?:def|class)\s+%s\b|^\s*%s\s*:" % (re.escape(name), re.escape(name)))
    for uri, text in DOCS.items():
        for n, row in enumerate(text.split("\n")):
            if pat.search(row):
                c = row.index(name)
                return [{"uri": uri, "range": rng(n, c, n, c + len(name))}]
    return []


def symbols(text):
    out = []
    for n, row in enumerate(text.split("\n")):
        m = re.match(r"^(\s*)(def|class)\s+([A-Za-z_]\w*)", row)
        if m:
            c = row.index(m.group(3))
            out.append({"name": m.group(3), "kind": 12 if m.group(2) == "def" else 5,
                        "range": rng(n, 0, n, len(row)), "selectionRange": rng(n, c, n, c + len(m.group(3)))})
    return out


def answer(method, p):
    doc = (p or {}).get("textDocument", {})
    text = DOCS.get(doc.get("uri"), "")
    if method == "initialize":
        return {"capabilities": {
            "textDocumentSync": 1, "hoverProvider": True, "definitionProvider": True,
            "referencesProvider": True, "renameProvider": True, "documentSymbolProvider": True,
            "workspaceSymbolProvider": True, "documentFormattingProvider": True,
            "completionProvider": {"triggerCharacters": ["."]}},
            "serverInfo": {"name": "fake-lsp", "version": PID}}
    if method == "shutdown":
        return None
    if method == "textDocument/hover":
        name, _ = word_at(text, p["position"])
        if not name:
            return None
        m = re.search(r"\b%s\s*:\s*(\w+)" % re.escape(name), text)
        return {"contents": {"kind": "markdown",
                             "value": f"```python\n{name}: {m.group(1) if m else 'object'}\n```"}}
    if method == "textDocument/definition":
        name, _ = word_at(text, p["position"])
        return defs(name) if name else None
    if method == "textDocument/references":
        name, _ = word_at(text, p["position"])
        return uses(name) if name else []
    if method == "textDocument/rename":
        name, _ = word_at(text, p["position"])
        changes = {}
        for u in uses(name or "\x00"):
            changes.setdefault(u["uri"], []).append({"range": u["range"], "newText": p["newName"]})
        return {"changes": changes}
    if method == "textDocument/documentSymbol":
        return symbols(text)
    if method == "workspace/symbol":
        out = []
        for uri, t in DOCS.items():
            for s in symbols(t):
                if p.get("query", "") in s["name"]:
                    out.append({"name": s["name"], "kind": s["kind"],
                                "location": {"uri": uri, "range": s["selectionRange"]}})
        return out
    if method == "textDocument/completion":
        names = sorted(set(re.findall(r"[A-Za-z_]\w*", text)))
        return {"isIncomplete": False, "items": [{"label": n, "kind": 6} for n in names]}
    if method == "textDocument/formatting":
        edits = []
        for n, row in enumerate(text.split("\n")):
            if row != row.rstrip():
                edits.append({"range": rng(n, len(row.rstrip()), n, len(row)), "newText": ""})
        return edits
    return None


def main():
    while True:
        msg = read()
        if msg is None:
            return
        method = msg.get("method")
        p = msg.get("params") or {}
        if method == "exit":
            return
        if method == "textDocument/didOpen":
            DOCS[p["textDocument"]["uri"]] = p["textDocument"]["text"]
            publish(p["textDocument"]["uri"])
        elif method == "textDocument/didChange":
            DOCS[p["textDocument"]["uri"]] = p["contentChanges"][-1]["text"]
            publish(p["textDocument"]["uri"])
        elif method == "textDocument/didClose":
            DOCS.pop(p["textDocument"]["uri"], None)
        elif "id" in msg and method:
            send({"jsonrpc": "2.0", "id": msg["id"], "result": answer(method, p)})


if __name__ == "__main__":
    main()
