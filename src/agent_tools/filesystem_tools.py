# SPDX-License-Identifier: AGPL-3.0-or-later
import asyncio
import json
import os
import re
import difflib
import fnmatch
import shutil
from typing import Optional, Dict, Any, Tuple, List

from src.constants import MAX_READ_CHARS, MAX_DIFF_LINES, MAX_OUTPUT_CHARS

from . import codenav_walk as _codenav

_CODENAV_SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", "node_modules", "venv", ".venv", "__pycache__",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", "dist", "build",
    ".next", ".cache", "site-packages", ".idea", ".tox",
})
_CODENAV_MAX_HITS = 200
_CODENAV_MAX_LINE = 400


# `P20-03`. The glob translation and both code-nav walks live in
# `codenav_walk.py` now, because the workstation runs the same text; this name is
# kept for anything that reached for it here.
_glob_to_regex = _codenav.glob_to_regex

def _unified_diff(old: str, new: str, path: str) -> Optional[Dict[str, Any]]:
    if old == new:
        return None
    old_lines = old.splitlines()
    new_lines = new.splitlines()
    label = path or "file"
    diff_lines = list(difflib.unified_diff(
        old_lines, new_lines,
        fromfile=f"a/{label}", tofile=f"b/{label}",
        lineterm="",
    ))
    added = sum(1 for line in diff_lines if line.startswith("+") and not line.startswith("+++"))
    removed = sum(1 for line in diff_lines if line.startswith("-") and not line.startswith("---"))
    truncated = False
    if len(diff_lines) > MAX_DIFF_LINES:
        diff_lines = diff_lines[:MAX_DIFF_LINES]
        truncated = True
    text = "\n".join(diff_lines)
    if truncated:
        text += f"\n… diff truncated at {MAX_DIFF_LINES} lines"
    return {
        "text": text,
        "added": added,
        "removed": removed,
        "new_file": old == "",
        "file": os.path.basename(path) or (path or "file"),
    }

# ── `P20-03`: the parts of each file tool that do not care where the file is ──
#
# With the workstation on, these tools run against a file in the person's
# workstation home instead of one on this machine (`workstation_tools.py`).
# Everything below — how the arguments are read, how a file is read into text,
# how an edit or a patch transforms it, how the answer is worded — is shared by
# both, so the two places cannot answer the same call differently. The host
# classes further down call these exactly as their bodies used to run inline.


def _edit_file_args(content: str) -> Tuple[str, Any, Any, bool]:
    """`(path, old_string, new_string, replace_all)` out of an `edit_file` call."""
    try:
        args = json.loads(content) if content.strip().startswith("{") else {}
    except (json.JSONDecodeError, TypeError):
        args = {}
    return ((args.get("path") or "").strip(), args.get("old_string", ""),
            args.get("new_string", ""), bool(args.get("replace_all", False)))


def _edit_args_error(old: Any, new: Any) -> Optional[Dict[str, Any]]:
    """The refusals `edit_file` gives before it touches the file."""
    if old == "":
        return {"error": "edit_file: old_string required (use write_file to create a file)", "exit_code": 1}
    if old == new:
        return {"error": "edit_file: old_string and new_string are identical", "exit_code": 1}
    # `B1785`. The file is read as strict UTF-8, which holds no surrogate, so
    # the edited text can be saved exactly when `new_string` can.
    return _unwritable_text("edit_file", new)


def _unwritable_text(tool: str, text: Any, of: str = "") -> Optional[Dict[str, Any]]:
    """`B1785`. The refusal for a new text that cannot be saved as UTF-8, or
    `None` when it can. Asked before a file is opened: `open(path, "w")`
    empties the file on the way in and the text is encoded only as it is
    written, so a lone surrogate (`\\ud800`, which a model's JSON can carry
    when it under-escapes a backslash in code that spells one) left the
    person's file at 0 bytes behind an error that never said so.

    `of` names the file, for `apply_patch`, whose patch may change several;
    every one is then unchanged."""
    if not isinstance(text, str):
        return None
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as e:
        code = "\\u%04x" % ord(text[e.start])
        what = f"the new text of {of}" if of else "the new text"
        kept = "every file is unchanged" if of else "the file is unchanged"
        return {"error": (f"{tool}: {what} holds a character that cannot be saved as UTF-8 "
                          f"(a lone surrogate, {code} at position {e.start}), so nothing was "
                          f"written and {kept}. If you meant the characters {code} themselves, "
                          f"escape the backslash: \\{code}"),
                "exit_code": 1}
    return None


def _replace_exact(original: str, old: str, new: str, replace_all: bool) -> Tuple[Optional[str], str]:
    """`edit_file`'s transformation: `(updated, "ok")`, or `(None, why)` when
    `old` is missing or ambiguous."""
    count = original.count(old)
    if count == 0:
        return None, "not_found"
    if count > 1 and not replace_all:
        return None, f"not_unique:{count}"
    updated = original.replace(old, new) if replace_all else original.replace(old, new, 1)
    return updated, "ok"


def _edit_result(path: str, original: str, updated: Optional[str], status: str,
                 old: str) -> Dict[str, Any]:
    """What `edit_file` answers once the transformation has run."""
    if status == "not_found":
        return {"error": f"edit_file: old_string not found in {path}. Read the file and match it exactly.", "exit_code": 1}
    if status.startswith("not_unique"):
        n = status.split(":", 1)[1]
        return {"error": f"edit_file: old_string is not unique in {path} ({n} matches). Add surrounding context or set replace_all=true.", "exit_code": 1}

    n = original.count(old)
    result = {"output": f"Edited {path} ({n} replacement{'s' if n != 1 else ''})", "exit_code": 0}
    diff = _unified_diff(original, updated, path)
    if diff:
        result["diff"] = diff
    return result


def _read_file_args(content: str) -> Tuple[str, int, int]:
    """`(path, offset, limit)` out of a `read_file` call — a JSON object, or a
    bare path on the first line."""
    raw_path, offset, limit = content.split("\n", 1)[0].strip(), 0, 0
    _stripped = content.strip()
    if _stripped.startswith("{"):
        try:
            _a = json.loads(_stripped)
            raw_path = str(_a.get("path", "")).strip()
            offset = int(_a.get("offset") or 0)
            limit = int(_a.get("limit") or 0)
        except (json.JSONDecodeError, TypeError, ValueError):
            pass
    return raw_path, offset, limit


def _read_cap() -> Optional[int]:
    """`MAX_READ_CHARS`, or None when the run's caps are lifted (`runtime_limits`)."""
    try:
        from src.runtime_limits import unlimited as _unlimited
        return None if _unlimited() else MAX_READ_CHARS
    except Exception:
        return MAX_READ_CHARS


def _read_text(open_text, offset: int, limit: int, read_cap: Optional[int]) -> str:
    """`read_file`'s read, from whatever `open_text()` opens: a text stream
    decoded as UTF-8 with `errors="replace"` and universal newlines, which is
    what `open(path, "r", ...)` gives and what the workstation's reader gives
    too (it is the same `io.TextIOWrapper` over a different raw layer)."""
    if offset > 0 or limit > 0:
        start = max(offset, 1)
        out, n, budget = [], 0, (MAX_READ_CHARS if read_cap is not None else (1 << 62))
        with open_text() as f:
            for i, line in enumerate(f, 1):
                if i < start:
                    continue
                if limit > 0 and n >= limit:
                    break
                out.append(line)
                n += 1
                budget -= len(line)
                if budget <= 0:
                    out.append(f"\n... [truncated at {MAX_READ_CHARS} chars]")
                    break
        return "".join(out)
    with open_text() as f:
        data = f.read((MAX_READ_CHARS + 1) if read_cap is not None else -1)
    if read_cap is not None and len(data) > MAX_READ_CHARS:
        data = data[:MAX_READ_CHARS] + f"\n... [truncated at {MAX_READ_CHARS} chars]"
    return data


def _write_file_args(content: str) -> Tuple[str, str]:
    """`(path, body)` out of a `write_file` call: the path on the first line and
    the body after it, or a JSON object carrying both."""
    return _write_file_call(content)[:2]


def write_file_content(args: Dict[str, Any]) -> str:
    """`B1672`. A `write_file` call's arguments (a native call's object) as
    the content the tool reads: `path` on the first line and the body after
    it, or — an append — the JSON object `_write_file_call` reads `append`
    from. The one conversion both ways a native call arrives share
    (`tool_schemas.function_call_to_tool_block`, and a raw call leaked into
    text, `tool_parsing`), so neither drops the append.

    `B1783`. A `content` that is given but is not text with something in it
    (`""`, blank, `null`, an object) rides as the call's own JSON, because
    `path\\n` cannot say which it was: an empty `content` declares the file
    empty, while a `null` one is a body the call lost, which must not empty a
    file that holds data (`_write_file_intent`), and an object is written as
    JSON. A call with no `content` keeps the path-line shape, which the reader
    takes as a lost body too. So does a `path` with a line break in it: that
    is how `tool_parsing`'s wrapper readers carry a model's whole path-and-text
    body (`<tool_call><write_file>path`, a line break, the text), and the
    reader splits it at its first line, as it always has."""
    if str(args.get("append")).lower() == "true":
        return json.dumps({"path": args.get("path", ""), "content": args.get("content", ""),
                           "append": True})
    path = args.get("path")
    path = "" if path is None else str(path)
    body = args.get("content")
    if "content" not in args or "\n" in path or (isinstance(body, str) and body.strip()):
        return path + "\n" + (body if isinstance(body, str) else "")
    return json.dumps({"path": path, "content": body})


def _write_file_call(content: str) -> Tuple[str, str, bool]:
    """`(path, body, append)` out of a `write_file` call, the one reading the
    tool, the workstation's and the gate share. `append` (`B1672`) is a JSON
    object's `"append": true`: the body goes on the end of the file, which is
    kept — `D-2026-10-29-03` §2, *"Append-only is not destructive"*, so a
    ledger that only grows is written without replacing it."""
    return _write_file_intent(content)[:3]


def _write_file_intent(content: str) -> Tuple[str, str, bool, bool]:
    """`B1783`. `_write_file_call`'s reading, and one thing more:
    `declared_clear`, whether the call says the file is to be empty, which is
    a JSON `content` that is a string with nothing in it. A path line with
    nothing after it (`path\\n`, or the path alone) and a JSON object whose
    `content` is missing or `null` are what a call looks like when a parser
    lost its body, so none of them declares anything. A `null` body is empty,
    never the four bytes `None`; a `content` that is not a string (an object,
    a list) is written as JSON, the characters it is (`B1727`), never as a
    Python repr."""
    lines = content.split("\n", 1)
    raw_path = lines[0].strip()
    body = lines[1] if len(lines) > 1 else ""
    append = False
    declared_clear = False
    # Decode JSON-object args (the fenced inline-args shape
    # ```write_file {"path": "...", "content": "..."}```), matching
    # ReadFileTool above. Without this the whole JSON string becomes the
    # path and the file is written under a garbage name. This is the live
    # path: there is no filesystem MCP server, so write_file always runs
    # here via _direct_fallback, not through _build_mcp_args.
    _stripped = content.strip()
    if _stripped.startswith("{"):
        try:
            _a = json.loads(_stripped)
            if isinstance(_a, dict) and "path" in _a:
                raw_path = str(_a.get("path", "")).strip()
                given = _a.get("content")
                declared_clear = isinstance(given, str) and not given.strip()
                body = ("" if given is None else given if isinstance(given, str)
                        else json.dumps(given, ensure_ascii=False))
                append = str(_a.get("append")).lower() == "true"
        except (json.JSONDecodeError, TypeError, ValueError):
            pass
    # `B1784`: after `declared_clear` is read from what the call sent, so a
    # fence with nothing in it is a lost body, not a clear.
    body = _unwrap_fenced_source_body(body, raw_path)
    return raw_path, body, append, declared_clear


# `B1784`. Models often put a file's body in a Markdown code fence even when
# the tool asks for the raw text, and a native call carries that fence into
# the file, so `index.html` began with ```html and a JSON file did not parse.
# These are the kinds of file where an outer fence can never be content, so
# only they lose it; a Markdown file, a text file, or a file with no suffix
# keeps a literal fence. This is not `document_processor.LANGUAGE_ALIASES`
# (`B100`, the register of file languages), and must not be derived from it:
# that answers what language a file is, and would add `.rmd` and `.qmd`,
# where a leading ```{r} chunk is content. As upstream Odysseus wrote it
# (cdd28ed9).
_FENCED_SOURCE_SUFFIXES = frozenset({
    ".css", ".csv", ".html", ".htm", ".js", ".json", ".jsx", ".mjs",
    ".py", ".sh", ".sql", ".svg", ".ts", ".tsx", ".xml", ".yaml", ".yml",
})


def _unwrap_fenced_source_body(body: str, path: str) -> str:
    """`B1784`. `body` without an outer Markdown fence, for a file whose kind
    is in `_FENCED_SOURCE_SUFFIXES`; anything else is returned as it is.

    An opening fence is enough: a generation can end inside the call and leave
    the rest of the body usable. The line break before the closing fence
    stays, so a fenced row appended to a ledger still ends its line (`B1672`),
    and a fence with nothing in it is an empty body, which the empty-body
    rule then decides (`B1783`), never the three bytes ```."""
    if os.path.splitext(str(path))[1].casefold() not in _FENCED_SOURCE_SUFFIXES:
        return body
    opened = re.match(r"\s*```[^\r\n]*\r?\n", body)
    if not opened:
        return body
    inner = body[opened.end():]
    if re.fullmatch(r"```[ \t]*\s*", inner):
        return ""
    return re.sub(r"(\r?\n)```[ \t]*\s*\Z", r"\1", inner)


def _previous_text(open_text) -> str:
    """What a file held before `write_file` replaces it, for the diff. Anything
    that cannot be read as UTF-8 text — missing, a directory, binary — is "",
    so the diff shows a new file rather than failing the write."""
    try:
        with open_text() as f:
            return f.read()
    except (FileNotFoundError, IsADirectoryError, UnicodeDecodeError, OSError):
        return ""


def _write_result(path: str, old: str, body: str, append: bool = False) -> Dict[str, Any]:
    """What a write answers: its size, and the diff from what the file held.
    `B1672`: an append's diff is the lines it added at the end."""
    diff = _unified_diff(old, old + body if append else body, path)
    said = (f"Added {len(body)} bytes to the end of {path}" if append
            else f"Wrote {len(body)} bytes to {path}")
    result = {"output": said, "exit_code": 0}
    if diff:
        result["diff"] = diff
    return result


class _EmptyBodyWouldTruncate(Exception):
    """`B1783`. Raised in the write's worker thread when a body the call did
    not declare empty is about to replace a file that holds bytes."""

    def __init__(self, path: str, existing_bytes: int):
        super().__init__(path)
        self.path = path
        self.existing_bytes = existing_bytes


def _empty_body_refusal(path: str, raw_path: str, existing_bytes: int) -> Dict[str, Any]:
    """`B1783`. What `write_file` answers, here and in the workstation, when a
    call that carried no file content would have emptied a file holding
    `existing_bytes`. The likely case comes first: the body was lost on the way
    (a parser cut it, or the key was misnamed), so the call should be sent
    again with the text. The clear comes second, because a model that pasted
    it back after losing its body would empty the file after all. It is JSON
    whatever the path holds (a quote, a backslash), and it works as sent."""
    clear = json.dumps({"path": raw_path, "content": ""})
    return {"error": (f"write_file: the call carried no file content, so nothing was written "
                      f"and the file is unchanged ({path} holds {existing_bytes} bytes). Send "
                      f"it again with the file's text in \"content\". If you mean to empty "
                      f"the file, send exactly: {clear}"),
            "exit_code": 1}


def _held_bytes(path: str) -> Optional[int]:
    """The size on disk of the regular file at `path`, or `None` when there is
    none. On disk, not `_previous_text`'s read, which is "" for a file that is
    not UTF-8 text however many bytes it holds."""
    return os.path.getsize(path) if os.path.isfile(path) else None


def _write_empty_body(path: str, body: str) -> Optional[bool]:
    """`B1783`. Write a body the call did not declare empty ("" or blank)
    without cutting a file that holds data, and answer whether a file was
    there: `False` when this made it, `True` when it was a 0-byte file (which
    loses nothing), or `None` when what is there is not a file (a folder),
    which the plain `open(path, "w")` then answers for as it always has.
    Over a file that holds bytes it raises `_EmptyBodyWouldTruncate`.

    Nothing here opens a file in a mode that cuts it: a missing file is made
    with an exclusive create, and a 0-byte one is added to. So a writer that
    puts bytes there between the look and the write keeps them."""
    held = _held_bytes(path)
    if held is None:
        try:
            with open(path, "x", encoding="utf-8") as f:
                f.write(body)
            return False
        except FileExistsError:
            held = _held_bytes(path)   # made meanwhile, or not a file at all
            if held is None:
                return None
    if held:
        raise _EmptyBodyWouldTruncate(path, held)
    with open(path, "a", encoding="utf-8") as f:
        f.write(body)
    return True


class EditFileTool:
    async def execute(self, content: str, ctx: dict) -> dict:
        from src.tool_execution import _resolve_tool_path, _resolve_search_root, _truncate
        raw_path, old, new, replace_all = _edit_file_args(content)
        if not raw_path:
            return {"error": "edit_file: path required", "exit_code": 1}
        try:
            path = _resolve_tool_path(raw_path)
        except ValueError as e:
            return {"error": f"edit_file: {e}", "exit_code": 1}
        refused = _edit_args_error(old, new)
        if refused:
            return refused

        def _apply():
            """Read, transform (`_replace_exact`, shared with the workstation), write."""
            with open(path, "r", encoding="utf-8") as f:
                original = f.read()
            updated, status = _replace_exact(original, old, new, replace_all)
            if status != "ok":
                return original, None, status
            with open(path, "w", encoding="utf-8") as f:
                f.write(updated)
            return original, updated, "ok"

        try:
            original, updated, status = await asyncio.to_thread(_apply)
        except FileNotFoundError:
            return {"error": f"edit_file: {path}: not found (use write_file to create it)", "exit_code": 1}
        except (IsADirectoryError, UnicodeDecodeError):
            return {"error": f"edit_file: {path}: not an editable text file", "exit_code": 1}
        except PermissionError:
            return {"error": f"edit_file: {path}: permission denied", "exit_code": 1}
        except OSError as e:
            return {"error": f"edit_file: {path}: {e}", "exit_code": 1}

        result = _edit_result(path, original, updated, status, old)
        if updated is None or result.get("exit_code"):
            return result
        # `B2501`: said done only over a file that reads back.
        from src import file_readback
        readback = await asyncio.to_thread(
            file_readback.read_back, lambda: open(path, "r", encoding="utf-8"), updated)
        return file_readback.apply(result, "edit_file", path, readback)

class ReadFileTool:
    async def execute(self, content: str, ctx: dict) -> dict:
        from src.tool_execution import _resolve_tool_path, _resolve_search_root, _truncate
        raw_path, offset, limit = _read_file_args(content)
        try:
            path = _resolve_tool_path(raw_path)
        except ValueError as e:
            return {"error": f"read_file: {e}", "exit_code": 1}
        read_cap = _read_cap()
        try:
            data = await asyncio.to_thread(
                _read_text, lambda: open(path, "r", encoding="utf-8", errors="replace"),
                offset, limit, read_cap)
        except FileNotFoundError:
            return {"error": f"read_file: {path}: not found", "exit_code": 1}
        except PermissionError:
            return {"error": f"read_file: {path}: permission denied", "exit_code": 1}
        except IsADirectoryError:
            return {"error": f"read_file: {path}: is a directory (use ls)", "exit_code": 1}
        except OSError as e:
            return {"error": f"read_file: {path}: {e}", "exit_code": 1}
        return {"output": data, "exit_code": 0}

class WriteFileTool:
    async def execute(self, content: str, ctx: dict) -> dict:
        from src.tool_execution import _resolve_tool_path, _resolve_search_root, _truncate
        raw_path, body, append, declared_clear = _write_file_intent(content)
        try:
            path = _resolve_tool_path(raw_path)
        except ValueError as e:
            return {"error": f"write_file: {e}", "exit_code": 1}
        # `B1785`: before the file is opened, appends included, so this and
        # the workstation give one answer.
        unwritable = _unwritable_text("write_file", body)
        if unwritable:
            return unwritable
        # `B1783`: a body that is empty or blank, from a call that did not say
        # the file is to be empty — a body lost on the way.
        undeclared_empty = not append and not body.strip() and not declared_clear
        try:
            def _write():
                old = _previous_text(lambda: open(path, "r", encoding="utf-8"))
                # `B1660`: whether a file was there, asked before it is opened.
                there = os.path.exists(path)
                d = os.path.dirname(path)
                if d:
                    os.makedirs(d, exist_ok=True)
                if undeclared_empty:
                    was = _write_empty_body(path, body)
                    if was is not None:
                        return old, was
                # `B1672`: an append keeps every byte the file had.
                with open(path, "a" if append else "w", encoding="utf-8") as f:
                    f.write(body)
                return old, there
            old_content, was_there = await asyncio.to_thread(_write)
        except _EmptyBodyWouldTruncate as e:
            return _empty_body_refusal(e.path, raw_path, e.existing_bytes)
        except PermissionError:
            return {"error": f"write_file: {path}: permission denied", "exit_code": 1}
        except OSError as e:
            return {"error": f"write_file: {path}: {e}", "exit_code": 1}
        if not was_there:
            # `B1660`: this run made it, so its next write over it is a plain
            # write, not a replacement of the person's file (`src/run_files.py`).
            from src.run_files import note_made
            note_made(raw_path)
        # `B2501`: said done only over a file that reads back.
        from src import file_readback
        # An undeclared empty body is added, never written over (`B1783`), so
        # what it promises is the append's: the file ends with what was sent.
        readback = await asyncio.to_thread(
            file_readback.read_back, lambda: open(path, "r", encoding="utf-8"), body,
            append=append or undeclared_empty)
        return file_readback.apply(_write_result(path, old_content, body, append),
                                   "write_file", path, readback)

class ApplyPatchTool:
    async def execute(self, content: str, ctx: dict) -> dict:
        """Apply a small Codex-style patch using exact context matching.

        This is deliberately stricter than git-apply: if an update hunk's old
        text is not found exactly once, the whole patch is rejected before any
        file is changed. That keeps agent edits reviewable and avoids fuzzy
        corruption when the model patches stale context.
        """
        from src.tool_execution import _resolve_tool_path

        patch_text = _patch_text(content)
        if not patch_text.strip():
            return {"error": "apply_patch: patch_text required", "exit_code": 1}
        return _run_patch(patch_text, _HostFiles(_resolve_tool_path))


def _patch_text(content: str) -> str:
    """The patch out of an `apply_patch` call: the raw text, or a JSON object's
    `patch_text` (or its `patchText`/`patch` spellings)."""
    patch_text = content or ""
    stripped = patch_text.strip()
    if stripped.startswith("{"):
        try:
            args = json.loads(stripped)
            if isinstance(args, dict):
                patch_text = str(args.get("patch_text") or args.get("patchText") or args.get("patch") or "")
        except (json.JSONDecodeError, TypeError):
            pass
    return patch_text


class _HostFiles:
    """The six file operations a patch needs, on this machine. The workstation
    has its own set (`workstation_tools._WorkstationFiles`); `_run_patch` is
    written against these six so the parse, the all-or-nothing preparation and
    the wording are one implementation (`P20-03`, `Law 14`)."""

    def __init__(self, resolve):
        self.resolve = resolve

    exists = staticmethod(os.path.exists)
    isfile = staticmethod(os.path.isfile)
    remove = staticmethod(os.remove)

    @staticmethod
    def read_text(path: str) -> str:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()

    @staticmethod
    def write_text(path: str, text: str) -> None:
        directory = os.path.dirname(path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)


def _run_patch(patch_text: str, files) -> Dict[str, Any]:
    """Parse, prepare every file, then write — `apply_patch`'s whole body, over
    `files` (`_HostFiles` or the workstation's).

    `B1990`. A write or delete that fails puts back every file the patch
    reached, the failing one too (`_undo_patch`), so a patch answered as
    failed has changed nothing and can be sent again as it was."""
    try:
        ops = _parse_agent_patch(patch_text)
        if not ops:
            return {"error": "apply_patch: no file operations found", "exit_code": 1}
        prepared = []
        for op in ops:
            path = files.resolve(op["path"])
            kind = op["kind"]
            if kind == "add":
                if files.exists(path):
                    return {"error": f"apply_patch: {op['path']}: already exists", "exit_code": 1}
                old = ""
                new = op["content"]
            elif kind == "delete":
                if not files.isfile(path):
                    return {"error": f"apply_patch: {op['path']}: not found", "exit_code": 1}
                old = files.read_text(path)
                new = ""
            else:
                if not files.isfile(path):
                    return {"error": f"apply_patch: {op['path']}: not found", "exit_code": 1}
                old = files.read_text(path)
                new = _apply_patch_hunks(old, op["hunks"], op["path"])
            # `B1785`: every new text can be saved, asked before the first
            # write or delete, so the patch stays all or nothing.
            unwritable = _unwritable_text("apply_patch", new, of=op["path"])
            if unwritable:
                return unwritable
            prepared.append((kind, path, old, new, op["path"]))
        # `B1990`: worked out before the first write, so nothing but a write
        # or a delete can fail once one has landed.
        diffs = [diff for diff in (_unified_diff(old, new, path)
                                   for _kind, path, old, new, _named in prepared) if diff]
    except (ValueError, UnicodeDecodeError, PermissionError, OSError) as e:
        return {"error": f"apply_patch: {e}", "exit_code": 1}

    reached = []
    try:
        for entry in prepared:
            kind, path, _old, new, _named = entry
            # Counted before it runs: a write that fails may have cut the
            # file short first, as a full disk does.
            reached.append(entry)
            if kind == "delete":
                files.remove(path)
            else:
                files.write_text(path, new)
    except (ValueError, UnicodeDecodeError, PermissionError, OSError) as e:
        left = _undo_patch(reached, files)
        if left:
            return {"error": (f"apply_patch: {e}; the patch was not applied, but these files "
                              f"could not be put back as they were and may be changed: "
                              f"{', '.join(left)}"), "exit_code": 1}
        return {"error": f"apply_patch: {e}; the patch was not applied and every file is as it was",
                "exit_code": 1}

    added = sum(int(d.get("added") or 0) for d in diffs)
    removed = sum(int(d.get("removed") or 0) for d in diffs)
    text_parts = [d.get("text", "") for d in diffs if d.get("text")]
    diff_text = "\n".join(text_parts)
    if len(diff_text.splitlines()) > MAX_DIFF_LINES:
        diff_text = "\n".join(diff_text.splitlines()[:MAX_DIFF_LINES]) + f"\n... diff truncated at {MAX_DIFF_LINES} lines"
    result = {
        "output": f"Applied patch ({len(prepared)} file{'s' if len(prepared) != 1 else ''}, +{added}/-{removed})",
        "exit_code": 0,
    }
    if diffs:
        result["diff"] = {
            "text": diff_text,
            "added": added,
            "removed": removed,
            "new_file": any(d.get("new_file") for d in diffs),
            "file": "patch",
        }
    return result


def _undo_patch(reached, files) -> List[str]:
    """`B1990`. Put back the files a failed patch reached, the last first, with
    the same six operations the patch was written with (`_HostFiles` or the
    workstation's): a file it added is removed, one it updated or deleted is
    written back with the text it had. Each is read back to check it; the
    patch's names for those that are not as they were come back, in the
    patch's order. It writes text as a patch does, so a file written back has
    a patch's line endings, a deleted one comes back without its mode, and a
    folder made for an added file stays, empty."""
    left = []
    for kind, path, old, _new, named in reversed(reached):
        try:
            if kind == "add":
                if files.exists(path):
                    files.remove(path)
                back = not files.exists(path)
            else:
                try:
                    back = files.isfile(path) and files.read_text(path) == old
                except (ValueError, OSError):   # e.g. a write cut off inside a character
                    back = False
                if not back:
                    files.write_text(path, old)
                    back = files.isfile(path) and files.read_text(path) == old
        except (ValueError, OSError):
            back = False
        if not back:
            left.append(named)
    return left[::-1]


def _parse_agent_patch(patch_text: str) -> List[Dict[str, Any]]:
    lines = patch_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines or lines[0].strip() != "*** Begin Patch":
        raise ValueError("patch must start with *** Begin Patch")
    if lines[-1].strip() != "*** End Patch":
        raise ValueError("patch must end with *** End Patch")

    ops: List[Dict[str, Any]] = []
    i = 1
    while i < len(lines) - 1:
        line = lines[i]
        if not line:
            i += 1
            continue
        if line.startswith("*** Add File: "):
            path = line[len("*** Add File: "):].strip()
            body = []
            i += 1
            while i < len(lines) - 1 and not lines[i].startswith("*** "):
                if not lines[i].startswith("+"):
                    raise ValueError(f"add file {path}: every content line must start with +")
                body.append(lines[i][1:])
                i += 1
            ops.append({"kind": "add", "path": path, "content": "\n".join(body) + ("\n" if body else "")})
            continue
        if line.startswith("*** Delete File: "):
            path = line[len("*** Delete File: "):].strip()
            ops.append({"kind": "delete", "path": path})
            i += 1
            continue
        if line.startswith("*** Update File: "):
            path = line[len("*** Update File: "):].strip()
            hunks = []
            current = []
            i += 1
            if i < len(lines) - 1 and lines[i].startswith("*** Move to: "):
                raise ValueError("move operations are not supported")
            while i < len(lines) - 1 and not lines[i].startswith("*** "):
                if lines[i].startswith("@@"):
                    if current:
                        hunks.append(current)
                        current = []
                elif lines[i].startswith((" ", "-", "+")):
                    current.append(lines[i])
                elif lines[i] == "":
                    current.append(" ")
                else:
                    raise ValueError(f"update file {path}: invalid patch line {lines[i]!r}")
                i += 1
            if current:
                hunks.append(current)
            if not hunks:
                raise ValueError(f"update file {path}: no hunks")
            ops.append({"kind": "update", "path": path, "hunks": hunks})
            continue
        raise ValueError(f"unexpected patch line: {line!r}")
    return ops

def _apply_patch_hunks(original: str, hunks: List[List[str]], label: str) -> str:
    updated = original
    for idx, hunk in enumerate(hunks, 1):
        old_lines = []
        new_lines = []
        for line in hunk:
            prefix, body = line[:1], line[1:]
            if prefix in (" ", "-"):
                old_lines.append(body)
            if prefix in (" ", "+"):
                new_lines.append(body)
        old_text = "\n".join(old_lines)
        new_text = "\n".join(new_lines)
        if old_text and old_text in updated:
            occurrences = updated.count(old_text)
            if occurrences != 1:
                raise ValueError(f"{label}: hunk {idx} context matched {occurrences} times")
            updated = updated.replace(old_text, new_text, 1)
        elif old_text + "\n" in updated:
            occurrences = updated.count(old_text + "\n")
            if occurrences != 1:
                raise ValueError(f"{label}: hunk {idx} context matched {occurrences} times")
            updated = updated.replace(old_text + "\n", new_text + "\n", 1)
        else:
            raise ValueError(f"{label}: hunk {idx} context not found")
    return updated

def _ls_args(content: str) -> str:
    """The directory an `ls` call names: a JSON object's `path`, or the first line."""
    raw_path = ""
    _s = (content or "").strip()
    if _s.startswith("{"):
        try:
            raw_path = str(json.loads(_s).get("path", "")).strip()
        except json.JSONDecodeError:
            raw_path = ""
    else:
        raw_path = _s.split("\n", 1)[0].strip()
    return raw_path


def _ls_text(root: str, rows: List[Tuple[bool, str, int]]) -> str:
    """`ls`'s listing of `(is_dir, name, size)` rows — directories first, then
    names without regard to case, dotfiles already left out by the caller."""
    rows.sort(key=lambda r: (not r[0], r[1].lower()))
    lines = [f"{root}:"]
    for is_dir, name, size in rows[:_CODENAV_MAX_HITS]:
        lines.append(f"  {name}/" if is_dir else f"  {name}  ({size} B)")
    if len(rows) > _CODENAV_MAX_HITS:
        lines.append(f"  ... [{len(rows) - _CODENAV_MAX_HITS} more]")
    if not rows:
        lines.append("  (empty)")
    return "\n".join(lines)


class LsTool:
    async def execute(self, content: str, ctx: dict) -> dict:
        from src.system_paths import in_install
        from src.tool_execution import (
            _is_install_record,
            _resolve_tool_path,
            _resolve_search_root,
            _truncate,
        )
        raw_path = _ls_args(content)
        try:
            root = _resolve_search_root(raw_path)
        except ValueError as e:
            return {"error": f"ls: {e}", "exit_code": 1}

        def _ls():
            if not os.path.isdir(root):
                return None, f"ls: {root}: not a directory"
            rows = []
            try:
                with os.scandir(root) as it:
                    for entry in it:
                        if entry.name.startswith("."):
                            continue
                        # The install's own records and its `ssh/` are not
                        # listed: `read_file` refuses them (`B1418`), and a
                        # listing of the data directory named them all.
                        if _is_install_record(os.path.realpath(entry.path)):
                            continue
                        # `B2433`: nor is Pantheon's own program or stores.
                        if in_install(os.path.realpath(entry.path)):
                            continue
                        try:
                            is_dir = entry.is_dir(follow_symlinks=False)
                            size = entry.stat(follow_symlinks=False).st_size if not is_dir else 0
                        except OSError:
                            continue
                        rows.append((is_dir, entry.name, size))
            except (PermissionError, OSError) as _e:
                return None, f"ls: {_e}"
            return _ls_text(root, rows), None

        out, err = await asyncio.to_thread(_ls)
        if err:
            return {"error": err, "exit_code": 1}
        return {"output": _truncate(out), "exit_code": 0}

def _codenav_json_args(content: str) -> Dict[str, Any]:
    """A `glob`/`grep` call's arguments: a JSON object, or the bare text as the pattern."""
    args = {}
    _s = (content or "").strip()
    if _s.startswith("{"):
        try:
            args = json.loads(_s)
        except json.JSONDecodeError:
            args = {}
    else:
        args = {"pattern": _s}
    return args


def _glob_result(paths: Optional[List[str]], err: Optional[str], pattern: str,
                 root: str) -> Dict[str, Any]:
    from src.tool_execution import _truncate
    if err:
        return {"error": err, "exit_code": 1}
    if not paths:
        return {"output": f"No files matching {pattern!r} under {root}", "exit_code": 0}
    out = "\n".join(paths)
    if len(paths) >= _CODENAV_MAX_HITS:
        out += f"\n... [capped at {_CODENAV_MAX_HITS} files]"
    return {"output": _truncate(out), "exit_code": 0}


def _grep_options(args: Dict[str, Any]) -> Tuple[bool, str, int]:
    """`(ignore_case, glob, max_hits)` for a `grep` call, read after its pattern
    was found non-empty (the order the tool has always checked them in)."""
    ignore_case = bool(args.get("ignore_case"))
    glob_pat = str(args.get("glob", "") or "").strip()
    try:
        max_hits = int(args.get("max_results") or _CODENAV_MAX_HITS)
    except (TypeError, ValueError):
        max_hits = _CODENAV_MAX_HITS
    max_hits = max(1, min(max_hits, _CODENAV_MAX_HITS))
    return ignore_case, glob_pat, max_hits


def _grep_result(lines: Optional[List[str]], err: Optional[str], pattern: str, root: str,
                 max_hits: int) -> Dict[str, Any]:
    from src.tool_execution import _truncate
    if err:
        return {"error": err, "exit_code": 1}
    if not lines:
        return {"output": f"No matches for {pattern!r} under {root}", "exit_code": 0}
    out = "\n".join(ln[:_CODENAV_MAX_LINE] for ln in lines)
    if len(lines) >= max_hits:
        out += f"\n... [capped at {max_hits} matches]"
    return {"output": _truncate(out), "exit_code": 0}


class GlobTool:
    async def execute(self, content: str, ctx: dict) -> dict:
        from src.tool_execution import (
            _SENSITIVE_BASENAMES,
            _hidden_from_search,
            _resolve_tool_path,
            _resolve_search_root,
            _truncate,
        )
        args = _codenav_json_args(content)
        pattern = str(args.get("pattern", "")).strip()
        if not pattern:
            return {"error": "glob: pattern is required", "exit_code": 1}
        try:
            root = _resolve_search_root(str(args.get("path", "")))
        except ValueError as e:
            return {"error": f"glob: {e}", "exit_code": 1}

        # `P20-03`: the walk is `codenav_walk.glob_walk`, the text the
        # workstation runs too. The rule it applies here is
        # `_hidden_from_search`: `_is_sensitive_path` and the install's own
        # records (`B1418`), the two things `read_file` refuses.
        paths, err = await asyncio.to_thread(
            _codenav.glob_walk, root, pattern, _CODENAV_SKIP_DIRS, _SENSITIVE_BASENAMES,
            _hidden_from_search, _CODENAV_MAX_HITS)
        return _glob_result(paths, err, pattern, root)

class GrepTool:
    async def execute(self, content: str, ctx: dict) -> dict:
        from src.tool_execution import (
            _SENSITIVE_FILE_PATTERNS,
            _hidden_from_search,
            _resolve_tool_path,
            _resolve_search_root,
            _truncate,
        )
        args = _codenav_json_args(content)
        pattern = str(args.get("pattern", "")).strip()
        if not pattern:
            return {"error": "grep: pattern is required", "exit_code": 1}
        ignore_case, glob_pat, max_hits = _grep_options(args)
        try:
            root = _resolve_search_root(str(args.get("path", "")))
        except ValueError as e:
            return {"error": f"grep: {e}", "exit_code": 1}

        # `P20-03`: `codenav_walk.grep_walk` — ripgrep when it is on PATH,
        # Python's `re` over a pruned walk when not — shared with the
        # workstation, which runs the same text. Every hit's file is asked
        # `_hidden_from_search`, the rule `read_file` applies (`B1418`).
        lines, err = await asyncio.to_thread(
            _codenav.grep_walk, root, pattern, ignore_case, glob_pat, max_hits,
            _CODENAV_SKIP_DIRS, _SENSITIVE_FILE_PATTERNS, _hidden_from_search, _CODENAV_MAX_LINE)
        return _grep_result(lines, err, pattern, root, max_hits)

class GetWorkspaceTool:
    """Report the active workspace folder (no args). File tools are confined to
    it; the shell starts there (cwd) but is NOT sandboxed."""
    async def execute(self, content: str, ctx: dict) -> dict:
        from src.tool_execution import get_active_workspace
        ws = get_active_workspace()
        if ws:
            return {
                "output": f"{ws}\n(File tools are confined to this folder; the shell starts "
                          f"here but is not sandboxed and can reach outside it.)",
                "exit_code": 0,
            }
        # `B1417`. **This sentence was the dead end in both of the owner's
        # transcripts.** It is true, and it gave a model nowhere to go: qwen
        # called `get_workspace` twice, read *"use absolute paths"*, had no
        # path to use and concluded *"I don't actually have the capability to
        # create files"*. A model starting a project needs one fact — where
        # projects go — and the answer now carries it, made if missing, with
        # the instruction a person would give: a folder of its own, then work.
        from src.tool_execution import projects_root
        root = projects_root((ctx or {}).get("owner"))  # `B1424`: this person's
        return {
            "output": (
                "No workspace is set. New projects go in "
                f"{root} — create a folder of their own there "
                f"(for example {root}/my-project) and work inside it. For an "
                "existing folder the user names, use the path they give."
            ),
            "projects_root": root,
            "exit_code": 0,
        }
